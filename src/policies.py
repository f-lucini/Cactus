"""
Session policy resolution.

    profile ──rules──▶ PolicySpec ──account──▶ ResolvedPolicy
                       (names, file)          (policy layers for GetScopedCredentials)

A session's credentials are the user's own, scoped down (credentials.py) by
policy layers whose intersection is what the agent may do:

    guard layer(s): Allow * with Cactus's denies (escalation and exfiltration
                    guards, mcp_only, the remote instances' accounts)
    session layer:  the named policies' statements, the inline file, the grants

GetScopedCredentials takes inline policies only, 2,048 characters each, and
no managed policy ARNs: a named policy is fetched (iam:GetPolicyVersion, on
the host) and its statements are copied into the session layer. AWS's
ReadOnlyAccess and ViewOnlyAccess are far too large for that, and a policy
cannot name every service's reads with one wildcard (`*:Get*` is refused), so
`readonly` is Cactus's own compact read-only policy (READONLY_SERVICES):
reads of the services a build session uses most; anything else is asked for
with `cactus-perm`.

A profile on the optional cactus role (`role_name`, `roles`) gets one
AssumeRole session policy instead (`role=True`): the named policies by ARN
(PolicyArns, at most ten, no characters spent; `readonly` is AWS's
ReadOnlyAccess there), and one inline document with the tool's denies, the
inline file and the grants, 2,048 characters in all.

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
from .credentials import MAX_SCOPE_LAYERS, atomic_write
from .escalation import (ASSUME_ROLE_DENY, ASSUME_ROLE_DENY_SID, DENY_SID_PREFIX, ESCALATION_ACTIONS,
                         broad_iam_actions, guard_level, reserved_sid, statement_matches)
from .destructive import DESTRUCTIVE_OFF, destructive_level
from .exfiltration import EXFILTRATION_OFF, exfiltration_level


# GetScopedCredentials' Policy parameter: at most 2,048 characters per layer.
# The session token that carries every layer has a size limit of its own,
# reported as SessionTokenUtilization (a percentage).
INLINE_POLICY_MAX_CHARS = 2048
INLINE_POLICY_WARN_CHARS = int(INLINE_POLICY_MAX_CHARS * 0.8)
TOKEN_UTILIZATION_WARN_PERCENT = 80
# The session layer is the last; the guards may take the others.
MAX_GUARD_LAYERS = MAX_SCOPE_LAYERS - 1

AWS_MANAGED_PREFIX = "arn:aws:iam::aws:policy/"
# `readonly` on a cactus role: AWS's own read-only policy, passed by ARN (it costs no characters there).
ROLE_READONLY_ARN = f"{AWS_MANAGED_PREFIX}ReadOnlyAccess"

# What the host calls on each layer's credentials to add the next one.
SCOPE_ACTION = "sts:GetScopedCredentials"

# The guard layer's own allow: a layer must allow what passes through it, and
# this one only takes away (its denies); the session layer says what is allowed.
GUARD_ALLOW = {"Sid": f"{DENY_SID_PREFIX}All", "Effect": "Allow", "Action": "*", "Resource": "*"}
# Last in the session layer (and in a role's inline policy): the agent's credentials cannot mint new ones.
# Measured in November 2026: with a broad session policy, the agent could call GetScopedCredentials on
# its own credentials (DurationSeconds alone adds no layer, so the three-layer limit never stops it) and
# get an access key the host never recorded, whose calls the activity report, finding a session's events
# by its keys, would not see. The session layer is the last one: nothing is added on its credentials.
RESCOPE_DENY = {"Sid": f"{DENY_SID_PREFIX}Rescope", "Effect": "Deny", "Action": SCOPE_ACTION, "Resource": "*"}

# Beside a ceiling, in the first guard layer: the call that adds the next layer on its credentials.
CEILING_SCOPE_ALLOW = {"Sid": f"{DENY_SID_PREFIX}Scope", "Effect": "Allow", "Action": SCOPE_ACTION, "Resource": "*"}

# The always-on role-assumption deny (plus, when the escalation guard is on,
# the richer level sets), from escalation.py.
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
# sts:GetScopedCredentials is left out: the host calls it directly on a guard
# layer's credentials to add the next layer, and this deny would refuse that
# call. Whoever holds the session's credentials can only narrow them with it.
MCP_ONLY_SID = f"{DENY_SID_PREFIX}OutsideMcp"
MCP_ONLY_DENY = {"Sid": MCP_ONLY_SID, "Effect": "Deny", "NotAction": "sts:GetScopedCredentials", "Resource": "*",
                 "Condition": {"BoolIfExists": {"aws:ViaAWSMCPService": "false", "aws:IsMcpServiceAction": "false",
                                                "aws:ViaAWSService": "false"}}}

# `readonly`: Cactus's compact read-only policy, in place of AWS's
# ReadOnlyAccess (tens of thousands of characters). Service -> the read verbs
# it has; reads that return secrets' values are left out (Secrets Manager's),
# as ReadOnlyAccess does. Other services, and their writes, are asked for.
READONLY = "readonly"
READONLY_SERVICES: dict[str, tuple[str, ...]] = {
    "ec2": ("Describe*", "Get*"),
    "s3": ("Get*", "List*"),
    "lambda": ("Get*", "List*"),
    "logs": ("Describe*", "Get*", "List*", "FilterLogEvents"),
    "cloudwatch": ("Describe*", "Get*", "List*"),
    "dynamodb": ("Describe*", "Get*", "List*", "Query", "Scan"),
    "rds": ("Describe*", "List*"),
    "ecs": ("Describe*", "List*"),
    "ecr": ("Describe*", "Get*", "List*"),
    "eks": ("Describe*", "List*"),
    "sns": ("Get*", "List*"),
    "sqs": ("Get*", "List*"),
    "cloudformation": ("Describe*", "Get*", "List*"),
    "iam": ("Get*", "List*"),
    "kms": ("Describe*", "Get*", "List*"),
    "ssm": ("Describe*", "Get*", "List*"),
    "apigateway": ("GET",),
    "events": ("Describe*", "List*"),
    "states": ("Describe*", "List*"),
    "route53": ("Get*", "List*"),
    "elasticloadbalancing": ("Describe*",),
    "autoscaling": ("Describe*",),
    "cloudfront": ("Get*", "List*"),
    "acm": ("Describe*", "List*"),
    "secretsmanager": ("Describe*", "List*"),
    "cloudtrail": ("Describe*", "Get*", "LookupEvents"),
    "athena": ("Get*", "List*"),
    "glue": ("Get*",),
    "elasticache": ("Describe*",),
    "codebuild": ("BatchGet*", "List*"),
    "bedrock": ("Get*", "List*"),
    "organizations": ("Describe*", "List*"),
    "tag": ("Get*",),
}


def readonly_statements() -> list[dict[str, Any]]:
    """The `readonly` policy: one Allow of every service's read verbs."""
    actions = [f"{service}:{verb}" for service, verbs in READONLY_SERVICES.items() for verb in verbs]
    return [{"Effect": "Allow", "Action": actions, "Resource": "*"}]


class PolicyError(Exception):
    """A session policy could not be resolved. The session must not start."""


def _document(statements: list[dict[str, Any]]) -> str:
    return json.dumps({"Version": "2012-10-17", "Statement": statements}, separators=(",", ":"))


@dataclass
class ResolvedPolicy:
    """
    What one profile's credentials are given: for GetScopedCredentials the
    guard layers, then the session layer; on a cactus role (`role`) the
    AssumeRole session policy, the managed ARNs and one inline document.
    """

    # The named policies, as given or resolved (`readonly`, AWS managed or customer managed ARNs).
    managed_arns: list[str]
    inline_document: str  # the session layer (on a role: the inline session policy), compact JSON
    inline_file: Optional[str] = None
    warnings: list[str] = field(default_factory=list)
    # The parsed inline file, kept so the document can be recomposed when a
    # permission request is granted mid-session.
    custom: Optional[dict[str, Any]] = None
    # Allow statements granted through permission requests: the workspace's
    # persistent grants first, then the ones approved in this session.
    grants: list[dict[str, Any]] = field(default_factory=list)
    # The tool's own deny statements, in the guard layer(s).
    deny_statements: list[dict[str, Any]] = field(default_factory=lambda: list(DEFAULT_DENY_STATEMENTS))
    # The named policies' statements: copied into the session layer; on a role, read for the checks only.
    managed_statements: list[dict[str, Any]] = field(default_factory=list)
    # On a cactus role: one AssumeRole session policy, the named policies passed by ARN.
    role: bool = False
    # `ceiling:`'s statements: the first guard layer allows only them (scoped credentials; [] for Allow *).
    ceiling: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """For meta.json."""
        return {
            "managed": list(self.managed_arns),
            "inline": json.loads(self.inline_document) if self.inline_document else None,
            "inline_file": self.inline_file,
            "grants": [s.get("Sid", "") for s in self.grants],
            "guard": ([json.loads(_document(self.deny_statements))] if self.role
                      else [json.loads(layer) for layer in self.guard_layers()]),
            "role": self.role,
            "ceiling": bool(self.ceiling),
        }

    def guard_layers(self) -> list[str]:
        """The layers that carry the tool's denies (raises PolicyError when they do not fit)."""
        return guard_layers(self.deny_statements, self.ceiling)

    def outside_ceiling(self, actions: list[str]) -> list[str]:
        """The `actions` no Allow of the ceiling covers (none without a ceiling): a grant of them stays denied."""
        if not self.ceiling:
            return []
        allows = [s for s in self.ceiling if s.get("Effect") == "Allow"]
        return [a for a in actions if not any(statement_matches(s, a) for s in allows)]

    def layers(self) -> list[str]:
        """Every layer, in the order GetScopedCredentials is called with them."""
        return [*self.guard_layers(), self.inline_document]

    def with_grants(self, grants: list[dict[str, Any]]) -> "ResolvedPolicy":
        """The same policy with `grants` in place of the current ones (raises PolicyError if too large)."""
        if self.role:
            document, warnings = compose_role_inline(self.deny_statements, self.custom, grants)
        else:
            document, warnings = compose_inline(self.custom, grants, self.managed_statements)
        return replace(self, inline_document=document, warnings=warnings, grants=list(grants))

    def with_denies(self, deny_statements: list[dict[str, Any]]) -> "ResolvedPolicy":
        """The same policy with other tool denies (raises PolicyError when they do not fit)."""
        changed = replace(self, deny_statements=list(deny_statements))
        if self.role:
            return changed.with_grants(self.grants)
        changed.guard_layers()
        return changed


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


# --- named policies ---------------------------------------------------------


def is_readonly(ref: str) -> bool:
    """Whether a policy name stands for Cactus's own `readonly`."""
    return normalize_policy_name(ref) == READONLY


def resolve_managed(refs: list[str], account_id: str, iam_client: Optional[Any], role: bool = False) -> list[str]:
    """
    Names to ARNs, `readonly` kept as it is (Cactus's own; on a cactus role,
    `role`, AWS's ReadOnlyAccess, passed by ARN). A full ARN is
    kept. A name is looked up as an AWS managed policy first, then as a
    customer managed policy in `account_id`, with iam:GetPolicy (read-only) on
    the host profile. When neither exists under that exact name, the short
    form is tried: `PowerUser` is matched case-insensitively against the
    account's policy names, with "Access" appended when needed
    (`poweruser` -> PowerUserAccess), through iam:ListPolicies. `iam_client`
    may be None when every ref is `readonly` or an ARN.
    """
    arns: list[str] = []
    catalog: Optional[PolicyCatalog] = None
    for ref in refs:
        ref = SHORT_FORM_ALIASES.get(normalize_policy_name(ref), ref)
        if ref.startswith("arn:") or is_readonly(ref):
            arns.append((ROLE_READONLY_ARN if role else READONLY) if is_readonly(ref) else ref)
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
        raise PolicyError(f"at most {MAX_MANAGED_POLICIES} named policies per session, got {len(arns)}")
    return arns


def managed_statements(arns: list[str], iam_client: Optional[Any]) -> list[dict[str, Any]]:
    """
    The statements of the named policies, to copy into the session layer:
    `readonly`'s, or each policy's default version read with
    iam:GetPolicy/GetPolicyVersion on the host. Their Sids are dropped: they
    cost characters, and two policies may use the same one.

    Raises:
        PolicyError: a policy cannot be read.
    """
    statements: list[dict[str, Any]] = []
    for arn in arns:
        if arn == READONLY:
            statements += readonly_statements()
            continue
        if iam_client is None:
            raise PolicyError(f"managed policy {arn} must be read from IAM but no IAM client was given")
        try:
            document = _managed_document(iam_client, arn)
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code")
            raise PolicyError(f"cannot read managed policy {arn}: {code} (the host profile needs iam:GetPolicy and "
                              f"iam:GetPolicyVersion; or copy its statements into an inline file)") from e
        except BotoCoreError as e:
            raise PolicyError(f"cannot read managed policy {arn}: {e}") from e
        for statement in _statements(document):
            statements.append({k: v for k, v in statement.items() if k != "Sid"})
    return statements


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
            f"in account {account_id}, also not as a short form (poweruser -> PowerUserAccess). "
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
        if code in ("AccessDenied", "AccessDeniedException"):
            raise PolicyError(
                f"cannot read managed policy {ref!r}: your profile may not call iam:GetPolicy (a PowerUserAccess "
                f"permission set cannot, nor an IAM user's session token without MFA). Use readonly, copy the "
                f"statements you need into an inline file, or have iam:GetPolicy and iam:GetPolicyVersion added"
            ) from e
        raise PolicyError(f"cannot resolve managed policy {ref!r}: iam:GetPolicy on {arn} failed ({code})") from e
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
    named: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, list[str]]:
    """
    The session layer: the named policies' statements, the custom statements
    (if any) and the granted statements (if any), in that order. Returns the
    compact JSON and any size warnings.

    Raises:
        PolicyError: nothing in it, or more than one layer takes.
    """
    statements: list[dict[str, Any]] = [*(named or [])]
    if custom:
        statements.extend(_statements(custom))
    statements.extend(grants or [])
    if not statements:
        raise PolicyError("the session policy is empty: name a policy (readonly) or an inline file")
    statements.append(RESCOPE_DENY)
    document = _document(statements)

    warnings = []
    if len(document) > INLINE_POLICY_MAX_CHARS:
        parts = [(what, len(_document(found))) for what, found in (
            ("named policies", named), ("inline file", _statements(custom) if custom else []),
            ("granted statements", grants)) if found]
        raise PolicyError(
            f"the session policy is {len(document)} characters; GetScopedCredentials takes {INLINE_POLICY_MAX_CHARS} "
            f"({', '.join(f'{what} ~{size}' for what, size in parts)}). Name fewer or smaller policies (AWS's "
            f"ReadOnlyAccess and ViewOnlyAccess never fit: readonly is Cactus's own), keep only the statements you "
            f"need in an inline file, or take back grants saved for this workspace (the Web UI's Permissions page)"
        )
    if len(document) > INLINE_POLICY_WARN_CHARS:
        warnings.append(f"session policy is {len(document)}/{INLINE_POLICY_MAX_CHARS} characters")
    return document, warnings


def compose_role_inline(
    deny_statements: list[dict[str, Any]],
    custom: Optional[dict[str, Any]] = None,
    grants: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, list[str]]:
    """
    A cactus role's inline session policy: the tool's denies, the inline
    file's statements and the grants. The named policies are not in it: they
    go by ARN. Only denies is fine: the named policies allow.

    Raises:
        PolicyError: over the 2,048 characters AssumeRole takes.
    """
    statements = [*deny_statements, *(_statements(custom) if custom else []), *(grants or []), RESCOPE_DENY]
    document = _document(statements)
    if len(document) > INLINE_POLICY_MAX_CHARS:
        parts = [(what, len(_document(found))) for what, found in (
            ("Cactus's denies", deny_statements), ("inline file", _statements(custom) if custom else []),
            ("granted statements", grants)) if found]
        raise PolicyError(
            f"the inline session policy is {len(document)} characters; AssumeRole takes {INLINE_POLICY_MAX_CHARS} "
            f"({', '.join(f'{what} ~{size}' for what, size in parts)}). On a cactus role, name managed policies "
            f"instead (they go by ARN and cost no characters), keep only the statements you need in the inline file, "
            f"lower escalation_guard (the role template carries its own guard), use destructive_guard on rather "
            f"than tagged, or take back saved grants")
    warnings = []
    if len(document) > INLINE_POLICY_WARN_CHARS:
        warnings.append(f"inline session policy is {len(document)}/{INLINE_POLICY_MAX_CHARS} characters")
    return document, warnings


def guard_layers(deny_statements: list[dict[str, Any]], ceiling: Optional[list[dict[str, Any]]] = None) -> list[str]:
    """
    The guard layers: `Allow *` with the tool's denies, packed in order into
    as few layers as fit (at most MAX_GUARD_LAYERS, the session layer being
    the last one STS allows). A deny in any layer denies for the whole
    session, so splitting them changes nothing but the size. With a
    `ceiling`, the first layer allows its statements instead of everything
    (and sts:GetScopedCredentials, which the host calls on that layer's
    credentials to add the next one): layers intersect, so no later grant
    goes past it.

    Raises:
        PolicyError: the denies do not fit, or one would refuse the call that
            adds the next layer.
    """
    first = [*ceiling, CEILING_SCOPE_ALLOW] if ceiling else [GUARD_ALLOW]
    if ceiling and len(_document(first)) > INLINE_POLICY_MAX_CHARS:
        raise PolicyError(f"the ceiling is {len(_document(first))} characters; a guard layer takes "
                          f"{INLINE_POLICY_MAX_CHARS}: name a smaller policy, or write a compact one as a file")
    layers: list[list[dict[str, Any]]] = [first]
    for statement in deny_statements:
        # The next layer is added with sts:GetScopedCredentials on this layer's own credentials:
        # a deny that covers it (even a conditional one: the host's call carries no MCP or service
        # keys) leaves the session without credentials, with an AccessDenied that names nothing.
        if statement.get("Effect") == "Deny" and statement_matches(statement, SCOPE_ACTION):
            raise PolicyError(f"deny statement {statement.get('Sid')!r} covers {SCOPE_ACTION}, which Cactus calls on "
                              f"the guard layer's credentials to add the session layer: leave it out (NotAction)")
        if len(_document([*layers[-1], statement])) > INLINE_POLICY_MAX_CHARS:
            if len(layers[-1]) == 1:
                raise PolicyError(f"deny statement {statement.get('Sid')!r} alone is over "
                                  f"{INLINE_POLICY_MAX_CHARS} characters")
            layers.append([GUARD_ALLOW])
        layers[-1].append(statement)
    if len(layers) > MAX_GUARD_LAYERS:
        raise PolicyError(f"the session's denies need {len(layers)} layers of {INLINE_POLICY_MAX_CHARS} characters, "
                          f"and only {MAX_GUARD_LAYERS} are left beside the session policy: a lower escalation_guard "
                          f"level, egress.exfiltration_guard off, or destructive_guard on instead of tagged")
    return [_document(layer) for layer in layers]


# --- everything together ----------------------------------------------------


def resolve_policy(
    spec: PolicySpec, account_id: str, iam_client: Any, grants: Optional[list[dict[str, Any]]] = None,
    deny_statements: Optional[list[dict[str, Any]]] = None, role: bool = False,
    ceiling: Optional[list[dict[str, Any]]] = None,
) -> ResolvedPolicy:
    """
    `role`: for a cactus role's AssumeRole (role_policy) rather than GetScopedCredentials.
    `ceiling`: `ceiling:`'s statements (resolve_ceiling), the first guard layer's allow.

    Raises:
        PolicyError: a name cannot be resolved or read, the inline file is
            bad, a layer is too large, or nothing is allowed.
    """
    deny = list(deny_statements) if deny_statements is not None else list(DEFAULT_DENY_STATEMENTS)
    custom = load_inline_file(spec.inline_file) if spec.inline_file else None
    grants = list(grants or [])
    if role:
        policy = role_policy(spec, account_id, iam_client, custom, grants, deny)
        if ceiling:
            policy.warnings.append("ceiling: not applied on a cactus role, whose own policy is the ceiling")
        return policy
    managed_arns = resolve_managed(spec.managed, account_id, iam_client)
    named = managed_statements(managed_arns, iam_client)
    if not any(s.get("Effect") == "Allow" for s in [*named, *(_statements(custom) if custom else []), *grants]):
        raise PolicyError("the session policy contains no Allow statement: nothing would be permitted")
    inline_document, warnings = compose_inline(custom, grants, named)
    guard_layers(deny, ceiling)  # fails before anything is issued
    return ResolvedPolicy(
        managed_arns=managed_arns,
        inline_document=inline_document,
        inline_file=str(spec.inline_file) if spec.inline_file else None,
        warnings=warnings,
        custom=custom,
        grants=grants,
        deny_statements=deny,
        managed_statements=named,
        ceiling=list(ceiling or []),
    )


def resolve_ceiling(ref: str, account_id: str, iam_client: Optional[Any]) -> list[dict[str, Any]]:
    """
    `ceiling:`'s statements: a JSON policy file's, or a named policy's (as a session policy names it,
    `readonly` included). Their Sids are dropped.

    Raises:
        PolicyError: it cannot be read, or allows nothing.
    """
    if ref.endswith(".json"):
        statements = [{k: v for k, v in s.items() if k != "Sid"}
                      for s in _statements(load_inline_file(Path(ref).expanduser()))]
    else:
        statements = managed_statements(resolve_managed([ref], account_id, iam_client), iam_client)
    if not any(s.get("Effect") == "Allow" for s in statements):
        raise PolicyError(f"ceiling {ref!r} allows nothing")
    return statements


def role_policy(spec: PolicySpec, account_id: str, iam_client: Any, custom: Optional[dict[str, Any]],
                grants: list[dict[str, Any]], deny: list[dict[str, Any]]) -> ResolvedPolicy:
    """
    A cactus role's session policy: the named policies by ARN, the rest inline.
    Their statements are still read, for the checks alone (the escalation
    guard's offer, the requests' review): a profile that cannot read IAM gets
    a warning, not a refusal, since AssumeRole needs only the ARNs.
    """
    managed_arns = resolve_managed(spec.managed, account_id, iam_client, role=True)
    warnings: list[str] = []
    try:
        named = managed_statements([a for a in managed_arns if a != ROLE_READONLY_ARN], iam_client) \
            if iam_client is not None else []
    except PolicyError as e:
        named = []
        warnings.append(f"the named policies cannot be read ({e}); the checks see only the inline policy")
    if not managed_arns and not any(s.get("Effect") == "Allow" for s in [*(_statements(custom) if custom else []), *grants]):
        raise PolicyError("the session policy contains no Allow statement: nothing would be permitted")
    inline_document, size_warnings = compose_role_inline(deny, custom, grants)
    return ResolvedPolicy(
        managed_arns=managed_arns, inline_document=inline_document,
        inline_file=str(spec.inline_file) if spec.inline_file else None, warnings=[*warnings, *size_warnings],
        custom=custom, grants=grants, deny_statements=deny, managed_statements=named, role=True,
    )


def describe_inline(policy: ResolvedPolicy) -> str:
    """The inline column of the policy table: the file, the granted statements, the guards."""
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
    if any(s.get("Sid") == MCP_ONLY_SID for s in policy.deny_statements):
        parts.append("AWS through MCP only")
    destructive = destructive_level(policy.deny_statements)
    if destructive != DESTRUCTIVE_OFF:
        parts.append(f"destructive guard {destructive}")
    if policy.ceiling:
        parts.append("ceiling")
    if parts:
        return " + ".join(parts)
    if any(s.get("Sid") == ASSUME_ROLE_DENY_SID for s in policy.deny_statements):
        return "(deny sts:AssumeRo* only)"
    return "-"


def escalation_actions(policy: ResolvedPolicy) -> list[str]:
    """
    The IAM escalation actions (escalation.ESCALATION_ACTIONS) the session
    layer allows. The user's own permissions are the ceiling, and they are
    not read here: a session policy that allows IAM escalation is taken to
    mean what it says.
    """
    documents = [json.loads(policy.inline_document)] if policy.inline_document else []
    if policy.role and policy.managed_statements:  # passed by ARN, not in the inline document
        documents.append({"Statement": policy.managed_statements})
    return broad_iam_actions(documents, ESCALATION_ACTIONS)


def _managed_document(iam_client: Any, arn: str) -> dict[str, Any]:
    version = iam_client.get_policy(PolicyArn=arn)["Policy"]["DefaultVersionId"]
    document = iam_client.get_policy_version(PolicyArn=arn, VersionId=version)["PolicyVersion"]["Document"]
    return json.loads(document) if isinstance(document, str) else document


def describe_managed(arn: str) -> str:
    """Short form for tables: `readonly` and AWS managed by name, everything else as the ARN."""
    if arn == READONLY:
        return "readonly (cactus)"
    if arn == ROLE_READONLY_ARN:
        return "ReadOnlyAccess"
    return arn[len(AWS_MANAGED_PREFIX):] if arn.startswith(AWS_MANAGED_PREFIX) else arn
