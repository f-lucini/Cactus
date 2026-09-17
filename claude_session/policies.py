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


# AssumeRole rejects an inline session policy above this many characters
# (before packing). Managed ARNs count toward the packed size as well.
INLINE_POLICY_MAX_CHARS = 2048
INLINE_POLICY_WARN_CHARS = int(INLINE_POLICY_MAX_CHARS * 0.8)
# AssumeRole reports PackedPolicySize as a percentage of the allowed maximum.
PACKED_SIZE_WARN_PERCENT = 80

AWS_MANAGED_PREFIX = "arn:aws:iam::aws:policy/"

# I4: the role template already denies these, but a role deployed by other
# means may not. PowerUserAccess does not exclude STS, so without this deny the
# agent could hop to any role that trusts the account.
ASSUME_ROLE_DENY_SID = "ClaudeSessionDenyAssumeRole"
ASSUME_ROLE_DENY = {
    "Sid": ASSUME_ROLE_DENY_SID,
    "Effect": "Deny",
    "Action": [
        "sts:AssumeRole",
        "sts:AssumeRoleWithSAML",
        "sts:AssumeRoleWithWebIdentity",
        "sts:GetFederationToken",
    ],
    "Resource": "*",
}


class PolicyError(Exception):
    """A session policy could not be resolved. The session must not start."""


@dataclass
class ResolvedPolicy:
    """What is passed to AssumeRole for one profile."""

    managed_arns: list[str]
    inline_document: str  # compact JSON, always contains ASSUME_ROLE_DENY
    inline_file: Optional[str] = None
    warnings: list[str] = field(default_factory=list)
    # The parsed inline file, kept so the document can be recomposed when a
    # permission request is granted mid-session.
    custom: Optional[dict[str, Any]] = None
    # Allow statements granted through permission requests: the workspace's
    # persistent grants first, then the ones approved in this session.
    grants: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """For meta.json."""
        return {
            "managed": list(self.managed_arns),
            "inline": json.loads(self.inline_document),
            "inline_file": self.inline_file,
            "grants": [s.get("Sid", "") for s in self.grants],
        }

    def with_grants(self, grants: list[dict[str, Any]]) -> "ResolvedPolicy":
        """The same policy with `grants` in place of the current ones (raises PolicyError if too large)."""
        document, warnings = compose_inline(self.custom, grants)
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
        if statement.get("Sid") == ASSUME_ROLE_DENY_SID:
            raise PolicyError(f"{where}: Sid {ASSUME_ROLE_DENY_SID!r} is reserved for the tool's own deny")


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
    custom: Optional[dict[str, Any]] = None, grants: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, list[str]]:
    """
    The inline session policy: the custom statements (if any), the granted
    statements (if any) and the role-assumption deny, in that order. Returns
    the compact JSON and any size warnings.
    """
    statements: list[dict[str, Any]] = []
    if custom:
        statements.extend(_statements(custom))
    statements.extend(grants or [])
    statements.append(ASSUME_ROLE_DENY)
    document = json.dumps({"Version": "2012-10-17", "Statement": statements}, separators=(",", ":"))

    warnings = []
    if len(document) > INLINE_POLICY_MAX_CHARS:
        raise PolicyError(
            f"inline session policy is {len(document)} characters; AssumeRole allows {INLINE_POLICY_MAX_CHARS} "
            f"(including the tool's {len(json.dumps(ASSUME_ROLE_DENY, separators=(',', ':')))}-character deny)"
        )
    if len(document) > INLINE_POLICY_WARN_CHARS:
        warnings.append(f"inline session policy is {len(document)}/{INLINE_POLICY_MAX_CHARS} characters")
    return document, warnings


# --- everything together ----------------------------------------------------


def resolve_policy(
    spec: PolicySpec, account_id: str, iam_client: Any, grants: Optional[list[dict[str, Any]]] = None,
) -> ResolvedPolicy:
    """
    Raises:
        PolicyError: a name cannot be resolved, the inline file is bad, or the
            result is too large.
    """
    custom = load_inline_file(spec.inline_file) if spec.inline_file else None
    grants = list(grants or [])
    inline_document, warnings = compose_inline(custom, grants)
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
    )


def _has_allow(document: dict[str, Any]) -> bool:
    return any(s.get("Effect") == "Allow" for s in _statements(document))


def describe_inline(policy: ResolvedPolicy) -> str:
    """The inline column of the policy table: the file and the granted statements."""
    parts = []
    if policy.inline_file:
        parts.append(policy.inline_file)
    if policy.grants:
        parts.append(f"{len(policy.grants)} granted statement(s)")
    return " + ".join(parts) or "(deny sts:AssumeRole* only)"


def describe_managed(arn: str) -> str:
    """Short form for tables: AWS managed by name, everything else as the ARN."""
    return arn[len(AWS_MANAGED_PREFIX):] if arn.startswith(AWS_MANAGED_PREFIX) else arn
