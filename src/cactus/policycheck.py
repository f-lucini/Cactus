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

Both are advisory: they add to what the user is told, and they never approve or
deny anything on their own. A check that cannot run (no network, no permission,
an unavailable region) is reported as such and the request is shown anyway -
failing to reach Access Analyzer must not become a way to stall the session.
"""

import json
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

    @property
    def blocking_findings(self) -> list[PolicyFinding]:
        return [f for f in self.findings if f.blocking]

    @property
    def clean(self) -> bool:
        risky_review = self.review is not None and self.review.get("risk") in ("high", "critical")
        return not self.blocking_findings and (self.access_check is None or self.access_check.passed) \
            and not risky_review

    def to_dict(self) -> dict[str, Any]:
        return {
            "findings": [f.to_dict() for f in self.findings],
            "access_check": self.access_check.to_dict() if self.access_check else None,
            "fixed": self.fixed_statements is not None,
            "fixed_statements": self.fixed_statements,
            "errors": self.errors,
            "review": self.review,
        }

    def describe(self) -> list[str]:
        """The lines shown with the request, most important first."""
        lines = [f.describe() for f in sorted(
            self.findings,
            key=lambda f: BLOCKING_TYPES.index(f.finding_type) if f.blocking else len(BLOCKING_TYPES))]
        if self.access_check is not None:
            lines.append(self.access_check.describe())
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
