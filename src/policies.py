"""
Session policy resolution (Improve I1, I3, I4).

    profile ──rules──▶ PolicySpec ──account──▶ ResolvedPolicy
                       (names, file)          (ARNs, inline document)

Everything here fails closed: a profile that cannot be given a policy raises
PolicyError, and the session does not start.
"""

import fnmatch
import json
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Optional

from botocore.exceptions import BotoCoreError, ClientError

from .config import MAX_MANAGED_POLICIES, PROFILE_PATTERN, PoliciesConfig, PolicySpec
from .credentials import atomic_write
from .escalation import (ASSUME_ROLE_DENY, ASSUME_ROLE_DENY_SID, DENY_SID_PREFIX, ESCALATION_ACTIONS,
                         ROLE_CHANGE_CHECKED, ROLE_POLICY_CHANGE_CHECKED, ROLE_PROTECTION_SID, broad_iam_actions, guard_level,
                         reserved_sid, role_policies_arn)
from .exfiltration import EXFILTRATION_OFF, exfiltration_level


# The inline `Policy` parameter's plaintext (inline + managed ARNs combined)
# still can't exceed 2048 characters, even though STS now assembles the whole
# session token under a single 4096-byte limit (managed policies, inline policy
# and session tags together, reported as SessionTokenUtilization / the deprecated
# PackedPolicySize). See docs/session-policies.md.
INLINE_POLICY_MAX_CHARS = 2048
INLINE_POLICY_WARN_CHARS = int(INLINE_POLICY_MAX_CHARS * 0.8)
# AssumeRole reports PackedPolicySize (now == SessionTokenUtilization) as a
# percentage of the allowed session-token size.
PACKED_SIZE_WARN_PERCENT = 80

AWS_MANAGED_PREFIX = "arn:aws:iam::aws:policy/"

# I4 / O2: the always-on role-assumption deny (plus, when the escalation guard is
# applied inline, the richer level sets). ASSUME_ROLE_DENY and its Sid come from
# escalation.py and are re-exported here for the modules and tests that import
# them from this module. PowerUserAccess does not exclude STS, so without at least
# this deny the agent could hop to any role that trusts the account.
DEFAULT_DENY_STATEMENTS = [ASSUME_ROLE_DENY]

# `mcp_only`: AWS only through an AWS managed MCP server. The server marks every
# request it forwards with aws:ViaAWSMCPService; a direct call (the CLI, an SDK,
# Terraform) has no such key, and IfExists makes a missing key match, so it is
# denied. Two other requests may carry no such key and are let through: the
# server's check of its own action (aws-mcp:*, aws:IsMcpServiceAction in AWS's
# documentation; in October 2026 that check passed without the exemption, AWS
# being about to drop those actions), and a call a service makes on the
# session's behalf after one that came through the server (S3 decrypting with
# KMS: aws:ViaAWSService), since AWS does not say the MCP key follows it there.
# The keys of one operator are ANDed, and AWS sets all three, never the caller:
# a direct call has none.
# What the MCP server may do is still the rest of the session policy.
MCP_ONLY_SID = f"{DENY_SID_PREFIX}OutsideMcp"
MCP_ONLY_DENY = {"Sid": MCP_ONLY_SID, "Effect": "Deny", "Action": "*", "Resource": "*",
                 "Condition": {"BoolIfExists": {"aws:ViaAWSMCPService": "false", "aws:IsMcpServiceAction": "false",
                                                "aws:ViaAWSService": "false"}}}


class PolicyError(Exception):
    """A session policy could not be resolved. The session must not start."""


@dataclass
class ResolvedPolicy:
    """What is passed to AssumeRole for one profile."""

    managed_arns: list[str]
    inline_document: str  # compact JSON ending with the tool's deny statements; "" when there is none
    inline_file: Optional[str] = None
    warnings: list[str] = field(default_factory=list)
    # The parsed inline file, kept so the document can be recomposed when a
    # permission request is granted mid-session.
    custom: Optional[dict[str, Any]] = None
    # Allow statements granted through permission requests: the workspace's
    # persistent grants first, then the ones approved in this session.
    grants: list[dict[str, Any]] = field(default_factory=list)
    # The tool's own deny statements appended after everything else: the
    # role-assumption deny alone, or the fuller escalation-guard set when it is
    # applied inline (Optional O2). Kept so with_grants recomposes identically.
    deny_statements: list[dict[str, Any]] = field(default_factory=lambda: list(DEFAULT_DENY_STATEMENTS))

    def to_dict(self) -> dict[str, Any]:
        """For meta.json."""
        return {
            "managed": list(self.managed_arns),
            "inline": json.loads(self.inline_document) if self.inline_document else None,
            "inline_file": self.inline_file,
            "grants": [s.get("Sid", "") for s in self.grants],
        }

    def with_grants(self, grants: list[dict[str, Any]]) -> "ResolvedPolicy":
        """The same policy with `grants` in place of the current ones (raises PolicyError if too large)."""
        document, warnings = compose_inline(self.custom, grants, self.deny_statements)
        return replace(self, inline_document=document, warnings=warnings, grants=list(grants))


# --- profiles ---------------------------------------------------------------


def expand_profiles(patterns: list[str], available: list[str]) -> list[str]:
    """
    Turn the configured names/globs into concrete host profile names.

    A plain name is used as is (it need not be listed: `default` often comes
    from environment variables). A glob must match at least one host profile.
    """
    result: list[str] = []
    for pattern in patterns:
        if any(c in pattern for c in "*?["):
            matches = sorted(p for p in available if fnmatch.fnmatchcase(p, pattern))
            if not matches:
                raise PolicyError(f"profile pattern {pattern!r} matches no host profile (available: {', '.join(sorted(available)) or 'none'})")
            for name in matches:
                if not PROFILE_PATTERN.match(name):
                    raise PolicyError(f"host profile {name!r} matched {pattern!r} but its name is not usable as a container profile")
            result.extend(matches)
        else:
            result.append(pattern)
    return list(dict.fromkeys(result))


# --- rule selection ---------------------------------------------------------


def select_spec(profile: str, policies: PoliciesConfig) -> PolicySpec:
    """
    First matching rule wins; `default` is the fallback (`-p PROFILE=POLICY` is
    folded into the rules by `apply_cli_policies`); a `--policy-file` override
    then replaces the inline file of whatever was picked.
    """
    spec = None
    for rule in policies.rules:
        if any(fnmatch.fnmatchcase(profile, pattern) for pattern in rule.match):
            spec = rule.spec
            break
    if spec is None:
        if policies.default is None:
            raise PolicyError(f"no policy rule matches profile {profile!r} and policies.default is null")
        spec = policies.default
    for pattern, path in policies.inline_overrides.items():
        if fnmatch.fnmatchcase(profile, pattern):
            return replace(spec, inline_file=path)
    return spec


# --- managed policies -------------------------------------------------------


def resolve_managed(refs: list[str], account_id: str, iam_client: Optional[Any]) -> list[str]:
    """
    Names to ARNs. A full ARN is kept. A name is looked up as an AWS managed
    policy first, then as a customer managed policy in `account_id`, with
    iam:GetPolicy (read-only) on the host profile. When neither exists under
    that exact name, the short form is tried: `readonly` or `PowerUser` are
    matched case-insensitively against the account's policy names, with
    "Access" appended when needed (`readonly` -> ReadOnlyAccess), through
    iam:ListPolicies. `iam_client` may be None when every ref is already an ARN.
    """
    arns: list[str] = []
    catalog: Optional[PolicyCatalog] = None
    for ref in refs:
        ref = SHORT_FORM_ALIASES.get(normalize_policy_name(ref), ref)
        if ref.startswith("arn:"):
            arns.append(ref)
            continue
        if iam_client is None:
            raise PolicyError(f"managed policy {ref!r} needs an IAM lookup but no IAM client was given")
        candidates = [f"{AWS_MANAGED_PREFIX}{ref}", f"arn:aws:iam::{account_id}:policy/{ref}"]
        for arn in candidates:
            if _policy_exists(arn, iam_client, ref):
                arns.append(arn)
                break
        else:
            catalog = catalog or PolicyCatalog(iam_client)
            arns.append(catalog.match(ref, account_id))
    arns = list(dict.fromkeys(arns))
    if len(arns) > MAX_MANAGED_POLICIES:
        raise PolicyError(f"at most {MAX_MANAGED_POLICIES} managed policies per session, got {len(arns)}")
    return arns


# Short forms that "Access" appended does not reach, as `cactus setup` reads them.
SHORT_FORM_ALIASES = {"admin": "AdministratorAccess", "administrator": "AdministratorAccess"}


def normalize_policy_name(name: str) -> str:
    """What short forms are compared on: lower case, letters and digits only."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


class PolicyCatalog:
    """
    The managed policies visible to one account, listed lazily (AWS managed,
    then customer managed) so a short name can be matched against them.
    """

    def __init__(self, iam_client: Any):
        self._iam = iam_client
        self._listed: dict[str, list[dict[str, str]]] = {}  # scope -> [{name, path, arn}]

    def match(self, ref: str, account_id: str) -> str:
        """
        The one ARN a short name stands for.

        A candidate matches when its name, or its name without the trailing
        "Access", equals `ref` ignoring case and punctuation. A `ref` with a
        path (`job-function/viewonly`) is compared path included. AWS managed
        policies are searched before customer managed ones, and an equal name
        before one that needed "Access" appended.

        Raises:
            PolicyError: no match, or several matches at the same level.
        """
        wanted = normalize_policy_name(ref)
        with_path = "/" in ref
        for scope in ("AWS", "Local"):
            exact, suffixed = [], []
            for policy in self._list(scope, ref):
                name = (policy["path"].strip("/") + "/" + policy["name"]) if with_path else policy["name"]
                have = normalize_policy_name(name)
                if have == wanted:
                    exact.append(policy["arn"])
                elif have == wanted + "access":
                    suffixed.append(policy["arn"])
            for found in (exact, suffixed):
                if len(found) == 1:
                    return found[0]
                if found:
                    raise PolicyError(f"managed policy {ref!r} is ambiguous: {', '.join(sorted(found))}. Use the exact name or the ARN.")
        raise PolicyError(
            f"managed policy {ref!r} is neither an AWS managed policy nor a customer managed policy "
            f"in account {account_id}, also not as a short form (readonly -> ReadOnlyAccess). "
            f"Use the full ARN if it lives elsewhere."
        )

    def _list(self, scope: str, ref: str) -> list[dict[str, str]]:
        if scope not in self._listed:
            try:
                pages = self._iam.get_paginator("list_policies").paginate(Scope=scope)
                self._listed[scope] = [
                    {"name": p["PolicyName"], "path": p.get("Path", "/"), "arn": p["Arn"]}
                    for page in pages for p in page.get("Policies", [])
                ]
            except ClientError as e:
                code = e.response.get("Error", {}).get("Code")
                raise PolicyError(
                    f"cannot resolve managed policy {ref!r}: iam:ListPolicies failed ({code}). "
                    f"Give the exact name or the ARN instead."
                ) from e
            except BotoCoreError as e:
                raise PolicyError(f"cannot resolve managed policy {ref!r}: {e}") from e
        return self._listed[scope]


def _policy_exists(arn: str, iam_client: Any, ref: str) -> bool:
    try:
        iam_client.get_policy(PolicyArn=arn)
        return True
    except ClientError as e:
        code = e.response.get("Error", {}).get("Code")
        if code in ("NoSuchEntity", "NoSuchEntityException"):
            return False
        raise PolicyError(
            f"cannot resolve managed policy {ref!r}: iam:GetPolicy on {arn} failed ({code}). "
            f"Give the full ARN instead, which needs no lookup."
        ) from e
    except BotoCoreError as e:
        raise PolicyError(f"cannot resolve managed policy {ref!r}: {e}") from e


# --- inline policies --------------------------------------------------------


def load_inline_file(path: Path) -> dict[str, Any]:
    """Parse and sanity-check a custom inline policy document."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise PolicyError(f"cannot read inline policy file {path}: {e}") from e
    except ValueError as e:
        raise PolicyError(f"inline policy file {path} is not valid JSON: {e}") from e
    validate_inline_document(document, str(path))
    return document


def validate_inline_document(document: Any, where: str) -> None:
    if not isinstance(document, dict) or "Statement" not in document:
        raise PolicyError(f"{where}: an IAM policy must be an object with 'Version' and 'Statement'")
    if document.get("Version") != "2012-10-17":
        raise PolicyError(f"{where}: 'Version' must be '2012-10-17'")
    statements = document["Statement"]
    if isinstance(statements, dict):
        statements = [statements]
    if not isinstance(statements, list) or not statements:
        raise PolicyError(f"{where}: 'Statement' must be a non-empty list")
    for i, statement in enumerate(statements):
        if not isinstance(statement, dict) or statement.get("Effect") not in ("Allow", "Deny"):
            raise PolicyError(f"{where}: Statement[{i}] must have Effect Allow or Deny")
        if not ({"Action", "NotAction"} & set(statement)):
            raise PolicyError(f"{where}: Statement[{i}] needs Action or NotAction")
        if not ({"Resource", "NotResource"} & set(statement)):
            raise PolicyError(f"{where}: Statement[{i}] needs Resource or NotResource")
        if reserved_sid(statement.get("Sid")):
            raise PolicyError(f"{where}: Sid {statement.get('Sid')!r} is reserved for the tool's own deny statements")


def load_grants(path: Path) -> list[dict[str, Any]]:
    """
    The Allow statements persisted for a workspace by answering `A` to a
    permission request (`workspaces/<hash>/policies/<profile>.json`). A missing
    file means no grants; a present one must be a valid policy document.
    """
    if not path.exists():
        return []
    return _statements(load_inline_file(path))


def save_grant(path: Path, statements: list[dict[str, Any]]) -> None:
    """Append statements to the workspace's persistent grants file (created if needed)."""
    document = load_inline_file(path) if path.exists() else {"Version": "2012-10-17", "Statement": []}
    document["Statement"] = _statements(document) + statements
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)
    except (OSError, NotImplementedError):
        pass
    atomic_write(path, json.dumps(document, indent=2) + "\n", 0o600)


def _statements(document: dict[str, Any]) -> list[dict[str, Any]]:
    statements = document["Statement"]
    return [statements] if isinstance(statements, dict) else list(statements)


def compose_inline(
    custom: Optional[dict[str, Any]] = None,
    grants: Optional[list[dict[str, Any]]] = None,
    deny_statements: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, list[str]]:
    """
    The inline session policy: the custom statements (if any), the granted
    statements (if any) and the tool's deny statements, in that order. Returns
    the compact JSON and any size warnings.

    `deny_statements` defaults to the role-assumption deny alone; the escalation
    guard passes a fuller set when it is applied inline (Optional O2).
    """
    deny = deny_statements if deny_statements is not None else DEFAULT_DENY_STATEMENTS
    statements: list[dict[str, Any]] = []
    if custom:
        statements.extend(_statements(custom))
    statements.extend(grants or [])
    statements.extend(deny)
    if not statements:  # nothing to add to the managed policies: AssumeRole gets no Policy at all
        return "", []
    document = json.dumps({"Version": "2012-10-17", "Statement": statements}, separators=(",", ":"))

    warnings = []
    if len(document) > INLINE_POLICY_MAX_CHARS:
        deny_chars = len(json.dumps({"Version": "2012-10-17", "Statement": deny}, separators=(",", ":")))
        raise PolicyError(
            f"inline session policy is {len(document)} characters; AssumeRole allows {INLINE_POLICY_MAX_CHARS} "
            f"(the tool's own deny statements are ~{deny_chars} of them; a lower escalation_guard level, "
            f"egress.exfiltration_guard account or off, or fewer managed policies leaves more room)"
        )
    if len(document) > INLINE_POLICY_WARN_CHARS:
        warnings.append(f"inline session policy is {len(document)}/{INLINE_POLICY_MAX_CHARS} characters")
    return document, warnings


# --- everything together ----------------------------------------------------


def resolve_policy(
    spec: PolicySpec, account_id: str, iam_client: Any, grants: Optional[list[dict[str, Any]]] = None,
    deny_statements: Optional[list[dict[str, Any]]] = None,
) -> ResolvedPolicy:
    """
    Raises:
        PolicyError: a name cannot be resolved, the inline file is bad, or the
            result is too large.
    """
    deny = list(deny_statements) if deny_statements is not None else list(DEFAULT_DENY_STATEMENTS)
    custom = load_inline_file(spec.inline_file) if spec.inline_file else None
    grants = list(grants or [])
    inline_document, warnings = compose_inline(custom, grants, deny)
    managed_arns = resolve_managed(spec.managed, account_id, iam_client)
    if not managed_arns and not (custom and _has_allow(custom)) and not any(s.get("Effect") == "Allow" for s in grants):
        raise PolicyError("the session policy contains no Allow statement: nothing would be permitted")
    return ResolvedPolicy(
        managed_arns=managed_arns,
        inline_document=inline_document,
        inline_file=str(spec.inline_file) if spec.inline_file else None,
        warnings=warnings,
        custom=custom,
        grants=grants,
        deny_statements=deny,
    )


def _has_allow(document: dict[str, Any]) -> bool:
    return any(s.get("Effect") == "Allow" for s in _statements(document))


def describe_inline(policy: ResolvedPolicy) -> str:
    """The inline column of the policy table: the file, the granted statements, the escalation guard."""
    parts = []
    if policy.inline_file:
        parts.append(policy.inline_file)
    if policy.grants:
        parts.append(f"{len(policy.grants)} granted statement(s)")
    level = guard_level(policy.deny_statements)
    if level != "off":
        parts.append(f"escalation guard {level}")
    exfiltration = exfiltration_level(policy.deny_statements)
    if exfiltration != EXFILTRATION_OFF:
        parts.append(f"exfiltration guard {exfiltration}")
    if any(s.get("Sid") == ROLE_PROTECTION_SID for s in policy.deny_statements):
        parts.append("no change to its role")
    if any(s.get("Sid") == MCP_ONLY_SID for s in policy.deny_statements):
        parts.append("AWS through MCP only")
    if parts:
        return " + ".join(parts)
    if any(s.get("Sid") == ASSUME_ROLE_DENY_SID for s in policy.deny_statements):
        return "(deny sts:AssumeRole* only)"
    return "(none: the role denies sts:AssumeRole*)"


def effective_escalation_actions(iam_client: Any, policy: ResolvedPolicy, role_arn: str) -> list[str]:
    """
    The IAM escalation actions (escalation.ESCALATION_ACTIONS) a session would
    really have: allowed by its session policy AND by the role's own policy.

    The session side is read from the documents (managed policies fetched with
    iam:GetPolicy/GetPolicyVersion, plus the inline document); the role side is
    asked of IAM's policy simulator (iam:SimulatePrincipalPolicy), which knows
    the role's attached and inline policies and its boundary. Only the actions
    the session side allows are simulated, so an ordinary read-only session
    costs a couple of reads and no simulation. Host credentials only.

    The simulator, given no resource, asks about "*": a role allowed
    iam:PassRole on `role/app-*` only comes back implicitDeny, yet it can
    escalate through those roles. Such actions are looked up in the role's
    own policies, read as the session side is (erring towards "allowed");
    without the permission to read them, the simulator's answer stands.

    Raises:
        ClientError / BotoCoreError: an IAM call failed.
    """
    documents = [json.loads(policy.inline_document)] if policy.inline_document else []
    for arn in policy.managed_arns:
        documents.append(_managed_document(iam_client, arn))
    wanted = broad_iam_actions(documents, ESCALATION_ACTIONS)
    if not wanted:
        return []
    results = iam_client.simulate_principal_policy(PolicySourceArn=role_arn, ActionNames=wanted)["EvaluationResults"]
    allowed = {r["EvalActionName"] for r in results if r.get("EvalDecision") == "allowed"}
    unsure = tuple(r["EvalActionName"] for r in results if r.get("EvalDecision") == "implicitDeny")
    if unsure:
        try:
            allowed.update(broad_iam_actions(_role_documents(iam_client, role_arn), unsure))
        except (ClientError, BotoCoreError):
            pass  # no iam:ListAttachedRolePolicies/ListRolePolicies/GetRolePolicy here: the simulator's word
    return [a for a in wanted if a in allowed]


def _managed_document(iam_client: Any, arn: str) -> dict[str, Any]:
    version = iam_client.get_policy(PolicyArn=arn)["Policy"]["DefaultVersionId"]
    document = iam_client.get_policy_version(PolicyArn=arn, VersionId=version)["PolicyVersion"]["Document"]
    return json.loads(document) if isinstance(document, str) else document


def _role_documents(iam_client: Any, role_arn: str) -> list[dict[str, Any]]:
    """The role's attached and inline policies, as documents."""
    name = role_arn.rsplit("/", 1)[-1]
    documents: list[dict[str, Any]] = []
    for list_call, key in ((iam_client.list_attached_role_policies, "AttachedPolicies"),
                           (iam_client.list_role_policies, "PolicyNames")):
        marker: Optional[str] = None
        while True:
            page = list_call(RoleName=name, **({"Marker": marker} if marker else {}))
            for item in page.get(key, []):
                if key == "AttachedPolicies":
                    documents.append(_managed_document(iam_client, item["PolicyArn"]))
                else:
                    document = iam_client.get_role_policy(RoleName=name, PolicyName=item)["PolicyDocument"]
                    documents.append(json.loads(document) if isinstance(document, str) else document)
            marker = page.get("Marker")
            if not page.get("IsTruncated") or not marker:
                break
    return documents


# An account id for a role that is not the session's own (role_self_denies).
PROBE_ACCOUNT = "999999999999"


def role_self_denies(iam_client: Any, role_arn: str) -> set[str]:
    """
    Which of sts:AssumeRole and the changes to the role itself
    (escalation.ROLE_PROTECTION_CHECKED: on the role, and new versions of its
    deny policy) the role's own policies deny, as IAM's policy simulator
    evaluates them: an explicit deny, so no session policy can grant them
    back. Host credentials only.

    Raises:
        ClientError / BotoCoreError: an IAM call failed.
    """
    results = iam_client.simulate_principal_policy(
        PolicySourceArn=role_arn, ActionNames=["sts:AssumeRole", *ROLE_CHANGE_CHECKED], ResourceArns=[role_arn],
    )["EvaluationResults"]
    results += iam_client.simulate_principal_policy(
        PolicySourceArn=role_arn, ActionNames=list(ROLE_POLICY_CHANGE_CHECKED),
        ResourceArns=[role_policies_arn(role_arn, "DenyPrivilegeEscalation")],
    )["EvaluationResults"]
    denied = {r["EvalActionName"] for r in results if r.get("EvalDecision") == "explicitDeny"}
    if "sts:AssumeRole" in denied:
        # Denied on the role itself is not denied on every role: the session's sts:AssumeRole* deny is
        # dropped for all of them, so a role in another account (one that cannot exist) must be denied too.
        partition = role_arn.split(":")[1] if role_arn.count(":") >= 5 else "aws"
        probe = iam_client.simulate_principal_policy(
            PolicySourceArn=role_arn, ActionNames=["sts:AssumeRole"],
            ResourceArns=[f"arn:{partition}:iam::{PROBE_ACCOUNT}:role/cactus-probe"],
        )["EvaluationResults"]
        if not any(r.get("EvalDecision") == "explicitDeny" for r in probe):
            denied.discard("sts:AssumeRole")
    return denied


def describe_managed(arn: str) -> str:
    """Short form for tables: AWS managed by name, everything else as the ARN."""
    return arn[len(AWS_MANAGED_PREFIX):] if arn.startswith(AWS_MANAGED_PREFIX) else arn
