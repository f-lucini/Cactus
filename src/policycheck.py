"""
IAM Access Analyzer checks on a permission request, before the user answers it.

When the agent asks for an AWS permission (`cactus-perm`, see permissions.py)
the tool already prints deterministic warnings of its own. Those are pattern
matches on the action names. Access Analyzer knows the actual IAM grammar and
the actual service authorization reference, so it catches what a pattern cannot:
an action that does not exist, an ARN that cannot match the action it is paired
with, a statement whose condition never applies, a grant that is wider than it
looks.

Two checks, with very different costs:

  ValidatePolicy       free, read-only, no resources needed. Run by default on
                       every request. Its ERROR and SECURITY_WARNING findings
                       are shown with the request; the ones that are fixable by
                       deleting exactly what the finding points at are offered
                       as a corrected set of statements first, so the user
                       approves something clean or nothing.

  CheckAccessNotGranted  billed per call. Answers one question - would this
                       policy grant any of these actions? - against a list of
                       actions that must never be granted. Off by default
                       (`policy_validation.check_access_not_granted`), meant for
                       the grants that matter rather than for every request.

A third source, Access Troubleshooter (GetRequestAuthorizationDetails, free),
runs whatever the checks' settings when the request carries the authorization
ID of the AccessDenied behind it: see the section at the end.

All are advisory: they add to what the user is told, and they never approve or
deny anything on their own. A check that cannot run (no network, no permission,
an unavailable region) is reported as such and the request is shown anyway -
failing to reach Access Analyzer must not become a way to stall the session.
"""

import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

# Findings worth interrupting for. SUGGESTION and WARNING are shown but do not
# change how the request is presented.
BLOCKING_TYPES = ("ERROR", "SECURITY_WARNING")

# Issue codes the automatic fix will act on. The bar is deliberately high: a
# fix may only delete an element whose removal cannot change what the policy
# grants, because the user is about to approve the result.
#
#   INVALID_ACTION / INVALID_SERVICE_IN_ACTION
#       the action does not exist, so it grants nothing; deleting it is a no-op.
#   REDUNDANT_ACTION / REDUNDANT_RESOURCE
#       only when the element is an exact duplicate of another one in the same
#       list (see `_is_exact_duplicate`). Access Analyzer also reports as
#       "redundant" a pair like ["arn:aws:s3:::foo/*", "*"], where the entries
#       are not duplicates at all and deleting the wrong one would WIDEN the
#       grant from one bucket to everything. Those are reported, never fixed.
REMOVABLE_ISSUE_CODES = frozenset({
    "INVALID_ACTION",
    "INVALID_SERVICE_IN_ACTION",
})
DUPLICATE_ISSUE_CODES = frozenset({
    "REDUNDANT_ACTION",
    "REDUNDANT_RESOURCE",
})

MAX_FINDING_CHARS = 600
MAX_FINDINGS = 50
# CheckAccessNotGranted takes at most 100 actions per call.
MAX_CHECK_ACTIONS = 100

POLICY_VERSION = "2012-10-17"


class PolicyCheckError(Exception):
    """The check could not be run. Advisory: the request is still shown."""


@dataclass
class PolicyFinding:
    """One ValidatePolicy finding, reduced to what the user needs to read."""

    finding_type: str
    issue_code: str
    details: str
    # Where it is, as a human-readable path ("statement 1, Action[2]").
    locations: list[str] = field(default_factory=list)
    # The element to delete to fix it: (statement index, "Action"|"Resource", element index).
    removable: Optional[tuple[int, str, int]] = None

    @property
    def blocking(self) -> bool:
        return self.finding_type in BLOCKING_TYPES

    def to_dict(self) -> dict[str, Any]:
        return {"finding_type": self.finding_type, "issue_code": self.issue_code,
                "details": self.details, "locations": self.locations, "fixable": self.removable is not None}

    def describe(self) -> str:
        where = f" ({'; '.join(self.locations)})" if self.locations else ""
        return f"{self.finding_type} {self.issue_code}{where}: {self.details}"


@dataclass
class AccessCheck:
    """The answer CheckAccessNotGranted gave, as it actually gives it."""

    passed: bool
    actions_checked: list[str] = field(default_factory=list)
    # The Sids (or positions) of the statements that grant something critical.
    granting_statements: list[str] = field(default_factory=list)
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"passed": self.passed, "actions_checked": self.actions_checked,
                "granting_statements": self.granting_statements, "message": self.message}

    def describe(self) -> str:
        if self.passed:
            return (f"CheckAccessNotGranted: none of the {len(self.actions_checked)} critical action(s) "
                    "would be granted.")
        where = f" ({', '.join(self.granting_statements)})" if self.granting_statements else ""
        return ("CheckAccessNotGranted: FAIL - these statements grant at least one of the critical actions"
                f"{where}. Checked: {', '.join(self.actions_checked)}")


@dataclass
class CheckOutcome:
    """Everything the checks had to say about one request."""

    findings: list[PolicyFinding] = field(default_factory=list)
    # None means CheckAccessNotGranted was not run.
    access_check: Optional[AccessCheck] = None
    # The statements with every fixable finding applied, when that changes
    # anything and leaves a usable policy. None means nothing to offer.
    fixed_statements: Optional[list[dict[str, Any]]] = None
    # Why a check did not run. Reported next to the request, never fatal.
    errors: list[str] = field(default_factory=list)
    # The AI review of the request (review.py), when the analysis is enabled.
    review: Optional[dict[str, Any]] = None
    # The model refused to review it, wholly or in part (refusal.py): what to tell the user. Never clean.
    review_refused: Optional[str] = None

    @property
    def blocking_findings(self) -> list[PolicyFinding]:
        return [f for f in self.findings if f.blocking]

    @property
    def clean(self) -> bool:
        risky_review = self.review is not None and self.review.get("risk") in ("high", "critical")
        return not self.blocking_findings and (self.access_check is None or self.access_check.passed) \
            and not risky_review and not self.review_refused

    def to_dict(self) -> dict[str, Any]:
        return {
            "findings": [f.to_dict() for f in self.findings],
            "access_check": self.access_check.to_dict() if self.access_check else None,
            "fixed": self.fixed_statements is not None,
            "fixed_statements": self.fixed_statements,
            "errors": self.errors,
            "review": self.review,
            "review_refused": self.review_refused,
        }

    def describe(self) -> list[str]:
        """The lines shown with the request, most important first."""
        lines = [f.describe() for f in sorted(
            self.findings,
            key=lambda f: BLOCKING_TYPES.index(f.finding_type) if f.blocking else len(BLOCKING_TYPES))]
        if self.access_check is not None:
            lines.append(self.access_check.describe())
        if self.review_refused:
            lines.append(f"AI REVIEW {'PARTIAL' if self.review is not None else 'REFUSED'}: {self.review_refused}")
        if self.review is not None:
            from .review import describe_review
            lines += describe_review(self.review)
        lines += [f"check could not run: {e}" for e in self.errors]
        return lines


# --- building the document --------------------------------------------------


def policy_document(statements: list[dict[str, Any]]) -> str:
    """The statements as the identity policy Access Analyzer will be given."""
    return json.dumps({"Version": POLICY_VERSION, "Statement": statements}, separators=(",", ":"))


# --- ValidatePolicy ---------------------------------------------------------


def _path_to_location(path: Any) -> tuple[list[str], Optional[tuple[int, str, int]]]:
    """
    A ValidatePolicy `locations[].path` -> a readable location and, when the
    path names one element of a statement's Action or Resource list, the
    coordinates needed to delete it.

    The path is a list of elements, each holding exactly one of `index`, `key`
    or `value`, e.g. Statement -> 0 -> Action -> 1.
    """
    if not isinstance(path, list):
        return [], None
    parts: list[str] = []
    statement_index: Optional[int] = None
    field_name: Optional[str] = None
    element_index: Optional[int] = None
    for element in path:
        if not isinstance(element, dict):
            continue
        if "value" in element:
            parts.append(str(element["value"]))
            if element["value"] in ("Action", "Resource", "NotAction", "NotResource"):
                field_name, element_index = str(element["value"]), None
        elif "key" in element:
            parts.append(str(element["key"]))
        elif "index" in element:
            try:
                index = int(element["index"])
            except (TypeError, ValueError):
                continue
            parts.append(f"[{index}]")
            if field_name is None:
                statement_index = index
            else:
                element_index = index
    readable = "".join(f".{p}" if not p.startswith("[") else p for p in parts).lstrip(".")
    removable = None
    if (statement_index is not None and field_name in ("Action", "Resource") and element_index is not None):
        removable = (statement_index, field_name, element_index)
    return ([readable] if readable else []), removable


def _is_exact_duplicate(statements: list[dict[str, Any]], coordinates: tuple[int, str, int]) -> bool:
    """True when the located element appears more than once in its own list."""
    statement_index, field_name, element_index = coordinates
    if not 0 <= statement_index < len(statements):
        return False
    values = statements[statement_index].get(field_name)
    if not isinstance(values, list) or not 0 <= element_index < len(values):
        return False
    return values.count(values[element_index]) > 1


def parse_findings(response: dict[str, Any], statements: Optional[list[dict[str, Any]]] = None) -> list[PolicyFinding]:
    """
    The ValidatePolicy response -> findings, bounded and stripped of control
    characters.

    `statements` are the ones that were validated; they are needed to tell a
    genuine duplicate from an overlap the automatic fix must not touch.
    """
    findings = []
    for raw in (response.get("findings") or [])[:MAX_FINDINGS]:
        if not isinstance(raw, dict):
            continue
        locations: list[str] = []
        removable: Optional[tuple[int, str, int]] = None
        for location in raw.get("locations") or []:
            if not isinstance(location, dict):
                continue
            readable, coordinates = _path_to_location(location.get("path"))
            locations += readable
            removable = removable or coordinates
        issue_code = _clean(raw.get("issueCode"), 64)
        if issue_code in REMOVABLE_ISSUE_CODES:
            pass  # deleting a non-existent action cannot change the grant
        elif issue_code in DUPLICATE_ISSUE_CODES and removable is not None and statements is not None:
            removable = removable if _is_exact_duplicate(statements, removable) else None
        else:
            removable = None
        findings.append(PolicyFinding(
            finding_type=_clean(raw.get("findingType"), 32) or "WARNING",
            issue_code=issue_code,
            details=_clean(raw.get("findingDetails"), MAX_FINDING_CHARS),
            locations=locations[:5],
            removable=removable,
        ))
    return findings


def _clean(value: Any, limit: int) -> str:
    text = "".join(ch if ch.isprintable() or ch == "\n" else " " for ch in str(value or "")).strip()
    return text[:limit]


def validate_policy(client: Any, statements: list[dict[str, Any]]) -> list[PolicyFinding]:
    """
    Run ValidatePolicy on the statements as an identity policy.

    Raises:
        PolicyCheckError: the call failed (no permission, no network, ...).
    """
    findings: list[PolicyFinding] = []
    token = None
    for _ in range(5):  # the response is paginated; five pages is far more than a request can produce
        kwargs: dict[str, Any] = {
            "policyDocument": policy_document(statements),
            "policyType": "IDENTITY_POLICY",
        }
        if token:
            kwargs["nextToken"] = token
        try:
            response = client.validate_policy(**kwargs)
        except Exception as e:
            raise PolicyCheckError(f"IAM Access Analyzer ValidatePolicy failed: {e}") from e
        findings += parse_findings(response, statements)
        token = response.get("nextToken")
        if not token:
            break
    return findings[:MAX_FINDINGS]


# --- the automatic fix ------------------------------------------------------


def apply_fixes(statements: list[dict[str, Any]], findings: list[PolicyFinding]) -> Optional[list[dict[str, Any]]]:
    """
    The statements with every fixable finding's element removed.

    Returns None when there is nothing to fix, when the result would be the
    same, or when a statement would be left with no Action or no Resource -
    at that point the request needs rewriting, not patching, and the user is
    better served by the unchanged request and the findings.

    Deletions are applied from the highest index down so earlier removals do
    not shift the ones still to come.
    """
    coordinates = sorted({f.removable for f in findings if f.removable}, reverse=True)
    if not coordinates:
        return None
    fixed = json.loads(json.dumps(statements))  # a copy: the original stays on record
    for statement_index, field_name, element_index in coordinates:
        if not 0 <= statement_index < len(fixed):
            return None
        values = fixed[statement_index].get(field_name)
        if not isinstance(values, list) or not 0 <= element_index < len(values):
            return None
        values.pop(element_index)
    for statement in fixed:
        if not statement.get("Action") or not statement.get("Resource"):
            return None
    return fixed if fixed != statements else None


# --- CheckAccessNotGranted --------------------------------------------------


def check_access_not_granted(client: Any, statements: list[dict[str, Any]], actions: list[str]) -> "AccessCheck":
    """
    Ask Access Analyzer whether the statements would grant any of `actions`.

    The API answers PASS or FAIL and, on FAIL, names the statements responsible
    - not the individual actions. So the result says which statement grants
    something from the critical list, and which actions were asked about; it
    does not claim that every one of them is granted.

    Raises:
        PolicyCheckError: the call failed.
    """
    asked = list(dict.fromkeys(actions))[:MAX_CHECK_ACTIONS]
    if not asked:
        return AccessCheck(passed=True, actions_checked=[])
    try:
        response = client.check_access_not_granted(
            policyDocument=policy_document(statements),
            access=[{"actions": asked}],
            policyType="IDENTITY_POLICY",
        )
    except Exception as e:
        raise PolicyCheckError(f"IAM Access Analyzer CheckAccessNotGranted failed: {e}") from e
    if not isinstance(response, dict):
        raise PolicyCheckError("IAM Access Analyzer CheckAccessNotGranted returned no answer")

    # Anything that is not an explicit PASS is treated as a failure: an answer
    # we cannot read must not be reported as "nothing critical is granted".
    passed = response.get("result") == "PASS"
    where: list[str] = []
    for reason in response.get("reasons") or []:
        if not isinstance(reason, dict):
            continue
        sid = _clean(reason.get("statementId"), 128)
        index = reason.get("statementIndex")
        label = sid or (f"statement {int(index) + 1}" if isinstance(index, int) else "")
        if label and label not in where:
            where.append(label)
    return AccessCheck(passed=passed, actions_checked=asked, granting_statements=where[:MAX_FINDINGS],
                       message=_clean(response.get("message"), 500))


# --- the whole check --------------------------------------------------------


def run_checks(
    statements: list[dict[str, Any]],
    config: Any,
    client_factory: Optional[Callable[[], Any]] = None,
) -> CheckOutcome:
    """
    Everything `policy_validation` asks for, in one call, for one request.

    Args:
        config: a `PolicyCheckConfig`.
        client_factory: returns an `accessanalyzer` client; the default builds
            one on the session's own profile. Injected by the tests.

    Never raises: a check that fails lands in `outcome.errors` and the caller
    shows the request regardless.
    """
    outcome = CheckOutcome()
    if not config.validate and not config.check_access_not_granted:
        return outcome
    try:
        client = (client_factory or _default_client)()
    except Exception as e:
        outcome.errors.append(str(e))
        return outcome

    if config.validate:
        try:
            outcome.findings = validate_policy(client, statements)
            if config.auto_fix:
                outcome.fixed_statements = apply_fixes(statements, outcome.findings)
        except PolicyCheckError as e:
            outcome.errors.append(str(e))
    if config.check_access_not_granted:
        try:
            outcome.access_check = check_access_not_granted(client, statements, list(config.critical_actions))
        except PolicyCheckError as e:
            outcome.errors.append(str(e))
    return outcome


def _default_client() -> Any:
    import boto3

    return boto3.client("accessanalyzer")


def client_for_profile(profile: Optional[str], region: Optional[str] = None) -> Any:
    """An `accessanalyzer` client on a host profile (the session's own)."""
    import boto3

    return boto3.Session(profile_name=profile, region_name=region).client("accessanalyzer")


# --- Access Troubleshooter ----------------------------------------------------
#
# An AccessDenied of a supported service carries an authorization ID; the agent
# forwards it with its request (`authorization_id`), and the host asks IAM what
# was evaluated (iam:GetRequestAuthorizationDetails, free, read-only, with the
# user's own credentials, not the session's). Two things come out of
# it, for the user only: the exact action and resource that were denied, so the
# grant can be that and no wider, and which layer said no. A grant widens the
# session policy and nothing else, so when an SCP, an RCP, a resource policy or
# the user's own permissions denied the call, approving changes nothing, and the
# user is told so. The details (policy ARNs, the request context) stay on the
# host: they are shown to the user and logged, never written to the container.

AUTHORIZATION_ID_PATTERN = r"^[0-9a-z]{1,256}$"
MAX_EVALUATIONS = 20
MAX_TROUBLESHOOT_PAGES = 3

# checkType -> what the user is told denied the call. Only SESSION, as an
# implicit deny, is something a grant can change.
CHECK_LAYERS = {
    "SESSION": "this session's policy",
    "PRINCIPAL": "your own permissions (identity policies)",
    "PERMISSIONS_BOUNDARY": "your permissions boundary",
    "SERVICE_CONTROL_POLICY": "a service control policy (SCP) of the organization",
    "RESOURCE_CONTROL_POLICY": "a resource control policy (RCP) of the organization",
    "RESOURCE": "the resource's own policy",
    "VPC_ENDPOINT": "a VPC endpoint policy",
}
DENY_EFFECTS = ("IMPLICIT_DENY", "EXPLICIT_DENY")
# checkType -> what an implicit deny there means, in a sentence; {at}: the organization targets.
IMPLICIT_LAYERS = {
    "SESSION": "nothing in this session's policy allows it",
    "PRINCIPAL": "nothing in your own permissions (identity policies) allows it",
    "PERMISSIONS_BOUNDARY": "your permissions boundary does not allow it",
    "SERVICE_CONTROL_POLICY": "no service control policy (SCP) of the organization allows it{at}",
    "RESOURCE_CONTROL_POLICY": "no resource control policy (RCP) of the organization allows it{at}",
    "RESOURCE": "the resource's own policy does not allow it",
    "VPC_ENDPOINT": "the VPC endpoint policy does not allow it",
}


def _short_name(uri: str) -> str:
    """A policy or organization target as the console names it: `p-abc`, `AdministratorAccess`, `OU ou-ab12-...`."""
    tail = uri.rsplit("/", 1)[-1]
    if ":organizations::" in uri:
        kind = uri.split(":", 5)[-1].split("/", 1)[0]
        return {"root": f"root {tail}", "ou": f"OU {tail}", "account": f"account {tail}"}.get(kind, tail)
    return tail if uri.startswith("arn:") else uri


@dataclass
class Denial:
    """One denied (action, resource) pair, and the layers that denied it."""

    action: str
    resource: str
    effect: str
    # (checkType, effect, policy URIs that matched) for each check that did not allow; for an SCP or RCP
    # check that nothing allowed, the organization target (root, OU, account) it stands for, when known.
    # Empty: IAM's details did not say which layer denied it (`known`).
    causes: list[tuple[str, str, list[str]]] = field(default_factory=list)

    @property
    def known(self) -> bool:
        return bool(self.causes)

    @property
    def grantable(self) -> bool:
        """Only the session policy's implicit deny stood in the way: a grant fixes it."""
        return bool(self.causes) and all(c == "SESSION" and e == "IMPLICIT_DENY" for c, e, _ in self.causes)

    def describe(self) -> str:
        """What denied it, one clause per layer: an SCP's targets together, policies by their short names."""
        grouped: dict[tuple[str, str], list[str]] = {}
        for check, effect, uris in self.causes:
            names = grouped.setdefault((check, effect), [])
            names += [n for n in (_short_name(u) for u in uris) if n not in names]
        parts = []
        for (check, effect), names in grouped.items():
            listed = ", ".join(names[:4]) + (f" and {len(names) - 4} more" if len(names) > 4 else "")
            if effect == "EXPLICIT_DENY":
                parts.append(f"denied explicitly by {CHECK_LAYERS.get(check, check.lower())}"
                             + (f" ({listed})" if listed else ""))
            elif check in IMPLICIT_LAYERS:
                at = f" at {listed}" if listed and check in ORGANIZATION_CHECKS else ""
                parts.append(IMPLICIT_LAYERS[check].format(at=at)
                             + (f" ({listed})" if listed and check not in ORGANIZATION_CHECKS else ""))
            else:
                parts.append(f"not allowed in {check.lower()}")
        return f"{self.action} on {self.resource or '*'}: " + ("; ".join(parts) or "no layer named")


@dataclass
class Troubleshooting:
    """What GetRequestAuthorizationDetails said about one denial, or why it could not say."""

    authorization_id: str
    denials: list[Denial] = field(default_factory=list)
    error: Optional[str] = None
    # The details were not found (not recorded yet, expired, or another region).
    missing: bool = False
    # The service the call was made through (aws:CalledViaLast), when it was: its denials may name no policy.
    via: str = ""

    @property
    def grantable(self) -> bool:
        return bool(self.denials) and all(d.grantable for d in self.denials)

    def statements(self) -> list[dict[str, Any]]:
        """
        Allow statements for exactly what was denied: one per resource, its actions together. The denials
        the session policy alone made, and those IAM named no layer for (most often that policy too: the
        notes say it is not known), never those another layer denied, which no grant changes.
        """
        by_resource: dict[str, list[str]] = {}
        for denial in self.denials:
            if (denial.grantable or not denial.known) and denial.action:
                actions = by_resource.setdefault(denial.resource or "*", [])
                if denial.action not in actions:
                    actions.append(denial.action)
        return [{"Effect": "Allow", "Action": actions, "Resource": [resource]} for resource, actions in by_resource.items()]

    def notes(self, statements: list[dict[str, Any]]) -> list[str]:
        """Warnings for the user: what was denied, by what, and how the request compares with it."""
        if self.error:
            return [f"Access Troubleshooter ({self.authorization_id}) could not run: {self.error}"]
        if not self.denials:
            return [f"Access Troubleshooter ({self.authorization_id}): no denied call in the details"]
        notes = [f"Access Troubleshooter: denied {d.describe()}" for d in self.denials if d.known]
        unknown = [d for d in self.denials if not d.known]
        if unknown:
            notes.append("Access Troubleshooter: denied " + ", ".join(f"{d.action} on {d.resource or '*'}" for d in unknown)
                         + "; IAM's details name no policy for it"
                         + (f" (a call made through {self.via})" if self.via else "")
                         + ", so which layer denied it is not known: approving helps only if it was this session's policy")
        blocked = [d for d in self.denials if d.known and not d.grantable]
        if blocked:
            notes.append("Access Troubleshooter: approving changes nothing for "
                         + ", ".join(d.action for d in blocked) + ": what denied it is outside this session's policy "
                         "(only that policy is widened by a grant)")
        precise = self.statements()
        if precise and statements and not _covers(statements, precise):
            notes.append("Access Troubleshooter: the statements do not cover the denied call; it needs "
                         + json.dumps(precise, separators=(",", ":")))
        elif precise and statements and _wider(statements, precise):
            notes.append("Access Troubleshooter: the statements are wider than the denied call; it needs only "
                         + json.dumps(precise, separators=(",", ":")))
        return notes

    def to_dict(self) -> dict[str, Any]:
        return {"authorization_id": self.authorization_id, "error": self.error, "via": self.via,
                "denials": [{"action": d.action, "resource": d.resource, "effect": d.effect,
                             "causes": [{"check": c, "effect": e, "policies": u} for c, e, u in d.causes]}
                            for d in self.denials]}


def _as_list(value: Any) -> list[str]:
    return [value] if isinstance(value, str) else [v for v in value or [] if isinstance(v, str)]


def _covers(statements: list[dict[str, Any]], precise: list[dict[str, Any]]) -> bool:
    """Whether some Allow statement matches each precise action and resource (wildcards read as IAM does)."""
    import fnmatch

    def matched(action: str, resource: str) -> bool:
        return any(st.get("Effect") == "Allow" and "Condition" not in st
                   and any(fnmatch.fnmatchcase(action.lower(), a.lower()) for a in _as_list(st.get("Action")))
                   and any(fnmatch.fnmatchcase(resource, r) for r in _as_list(st.get("Resource")))
                   for st in statements)

    return all(matched(a, r) for p in precise for a in p["Action"] for r in p["Resource"])


def _wider(statements: list[dict[str, Any]], precise: list[dict[str, Any]]) -> bool:
    """Whether the request asks for more than the precise statements (another action or resource, or a wildcard)."""
    wanted_actions = {a.lower() for p in precise for a in p["Action"]}
    wanted_resources = {r for p in precise for r in p["Resource"]}
    for st in statements:
        if st.get("Effect") != "Allow":
            continue
        if "NotAction" in st or "NotResource" in st:
            return True
        if any(a.lower() not in wanted_actions for a in _as_list(st.get("Action"))):
            return True
        if any(r not in wanted_resources for r in _as_list(st.get("Resource"))):
            return True
    return False


# The `policies` list's types, as the checks name the layer they belong to.
POLICY_TYPE_CHECKS = {
    "SESSION_POLICY": "SESSION", "IDENTITY_BASED_POLICY": "PRINCIPAL", "PERMISSIONS_BOUNDARY": "PERMISSIONS_BOUNDARY",
    "SERVICE_CONTROL_POLICY": "SERVICE_CONTROL_POLICY", "RESOURCE_CONTROL_POLICY": "RESOURCE_CONTROL_POLICY",
    "RESOURCE_BASED_POLICY": "RESOURCE", "VPC_ENDPOINT_POLICY": "VPC_ENDPOINT",
}
# The checks IAM makes once per organization target (root, OU, account) the policies are attached to.
ORGANIZATION_CHECKS = ("SERVICE_CONTROL_POLICY", "RESOURCE_CONTROL_POLICY")
# attachedTo entries read per policy: an organization is at most a root, five levels of OUs and an account.
MAX_TARGETS = 10


def _checked_causes(evaluation: dict[str, Any]) -> list[tuple[str, str, list[str]]]:
    """The causes the evaluation's `checks` name: every check that did not allow."""
    causes = []
    for check in evaluation.get("checks") or []:
        if not isinstance(check, dict) or check.get("evaluatedEffect") not in DENY_EFFECTS:
            continue
        uris = [_clean(p.get("uri"), 200) for p in check.get("matchedPolicies") or [] if isinstance(p, dict) and p.get("uri")]
        # Nothing matched (an implicit deny): the SCP or RCP target the check stands for says which level.
        target = check.get("targetArn")
        if not uris and isinstance(target, str) and target:
            uris = [_clean(target, 200)]
        causes.append((_clean(check.get("checkType"), 40), str(check["evaluatedEffect"]), uris[:5]))
    return causes


def _inferred_causes(evaluation: dict[str, Any], types: dict[str, str],
                     targets: Optional[dict[str, list[str]]] = None) -> list[tuple[str, str, list[str]]]:
    """
    The causes, when the evaluation has no `checks` (what the API returns for a scoped session, seen live):
    read from the policies its statements matched. A policy with a matching Deny denies explicitly. Without
    one, a layer denies implicitly when none of its policies allowed (identity policies, a boundary), or,
    for session policies, which all have to allow, when one did not. SCPs and RCPs are one check per
    organization target, as IAM evaluates them: each root, OU and account they are attached to (`targets`,
    from the policies' `attachedTo`) needs an allow of its own, so FullAWSAccess on the root does not make
    up for an OU whose own SCPs do not allow the call. Policies with no target known count as one target.

    Only what the details show: an evaluation that matched no policy at all (seen live for a call made
    through CloudFormation, AdministratorAccess and FullAWSAccess unmatched) says nothing of the layers, so
    no cause is given (`Denial.known`). An SCP or RCP layer none of whose policies matched was not evaluated
    for the call (RCPs apply to a few services only), and is not named either.
    """
    targets = targets or {}
    allowed: set[str] = set()
    matched_any: set[str] = set()
    causes = []
    for matched in evaluation.get("matchedPolicies") or []:
        if not isinstance(matched, dict) or not isinstance(matched.get("uri"), str):
            continue
        matched_any.add(matched["uri"])
        effects = {s.get("evaluatedEffect") for s in matched.get("matchedStatements") or [] if isinstance(s, dict)}
        check = POLICY_TYPE_CHECKS.get(types.get(matched["uri"], ""), "")
        if "DENY" in effects and check:
            causes.append((check, "EXPLICIT_DENY", [_clean(matched["uri"], 200)]))
        elif "ALLOW" in effects:
            allowed.add(matched["uri"])
    if causes or evaluation.get("evaluatedEffect") != "IMPLICIT_DENY" or not matched_any:
        return causes
    for policy_type, check in POLICY_TYPE_CHECKS.items():
        uris = [u for u, t in types.items() if t == policy_type]
        if not uris or check in ("RESOURCE", "VPC_ENDPOINT"):  # a resource's own policy need not allow, same account
            continue
        if check in ORGANIZATION_CHECKS:
            if not any(u in matched_any for u in uris):
                continue
            by_target: dict[str, list[str]] = {}
            for uri in uris:
                for target in targets.get(uri) or [""]:
                    by_target.setdefault(target, []).append(uri)
            causes += [(check, "IMPLICIT_DENY", [target] if target else []) for target, attached in by_target.items()
                       if not any(u in allowed for u in attached)]
        elif (check == "SESSION" and any(u not in allowed for u in uris)) or not any(u in allowed for u in uris):
            causes.append((check, "IMPLICIT_DENY", []))
    return causes


def parse_troubleshooting(authorization_id: str, pages: list[dict[str, Any]]) -> Troubleshooting:
    """GetRequestAuthorizationDetails pages -> the denied pairs, bounded and stripped of control characters."""
    result = Troubleshooting(authorization_id)
    for page in pages:
        context = page.get("requestContext")
        via = context.get("aws:CalledViaLast") if isinstance(context, dict) else None
        if isinstance(via, str) and re.fullmatch(r"[a-z0-9.-]{1,100}", via):
            result.via = via
            break
    policies = [p for page in pages for p in page.get("policies") or []
                if isinstance(p, dict) and isinstance(p.get("uri"), str)]
    types = {p["uri"]: str(p.get("type")) for p in policies}
    # Where SCPs and RCPs are attached (root, OUs, account): each of those is a check of its own.
    targets: dict[str, list[str]] = {}
    for p in policies:
        for attached in (p.get("attachedTo") or [])[:MAX_TARGETS]:
            if isinstance(attached, dict) and isinstance(attached.get("arn"), str) and attached["arn"]:
                arn = _clean(attached["arn"], 200)
                if arn not in targets.setdefault(p["uri"], []):
                    targets[p["uri"]].append(arn)
    for page in pages:
        for evaluation in page.get("evaluations") or []:
            if not isinstance(evaluation, dict) or evaluation.get("evaluatedEffect") not in DENY_EFFECTS:
                continue
            if len(result.denials) >= MAX_EVALUATIONS:
                return result
            causes = (_checked_causes(evaluation) if evaluation.get("checks")
                      else _inferred_causes(evaluation, types, targets))
            result.denials.append(Denial(action=_clean(evaluation.get("action"), 200),
                                         resource=_clean(evaluation.get("resource"), 2000),
                                         effect=str(evaluation["evaluatedEffect"]), causes=causes))
    return result


def troubleshoot(client: Any, authorization_id: str) -> Troubleshooting:
    """
    Ask IAM why the call behind `authorization_id` was denied. Never raises: a
    call that fails (no permission, details not recorded yet or expired, another
    region) is reported in `error`, and the request is shown anyway.
    """
    pages: list[dict[str, Any]] = []
    token = None
    try:
        for _ in range(MAX_TROUBLESHOOT_PAGES):
            kwargs = {"authorizationId": authorization_id, **({"nextToken": token} if token else {})}
            response = client.get_request_authorization_details(**kwargs)
            pages.append(response if isinstance(response, dict) else {})
            token = pages[-1].get("nextToken")
            if not token:
                break
    except Exception as e:
        from botocore.exceptions import ClientError

        if isinstance(e, ClientError) and e.response.get("Error", {}).get("Code") == "ResourceNotFoundException":
            return Troubleshooting(authorization_id, missing=True, error=(
                "no details for this ID in this region (recorded a few seconds after the denial, kept 24 hours): "
                "the agent can send the request again, with the denied call's \"region\""))
        return Troubleshooting(authorization_id, error=_clean(str(e), 300))
    return parse_troubleshooting(authorization_id, pages)


def troubleshooter_client(profile: Optional[str], region: Optional[str] = None) -> Any:
    """An `iam-toolbox` client on a host profile, in the region where the call was denied."""
    import boto3

    return boto3.Session(profile_name=profile, region_name=region).client("iam-toolbox")
