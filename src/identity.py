"""
Who a session really belonged to.

A session's credentials are the user's own, scoped down on the host with
sts:GetScopedCredentials (credentials.py): every event the agent caused
carries the user's own principal (their Identity Center session), exactly as
their own work outside the session does. What tells the two apart is the
access key, which the host recorded as it issued each one (meta.json); who the
user is comes from what AWS itself recorded:

  1. The GetScopedCredentials event that issued the session's access key. Its
     `userIdentity` is the *host* principal STS authenticated - the human's
     SSO session - and its `responseElements` carry the key the session then
     used. CloudTrail writes both; nothing inside the container can influence
     either. (Its ScopedSessionDescription, the session id, is chosen by
     the caller, so it only helps find the event; it proves nothing.)

     A profile on the optional cactus role gets its keys from sts:AssumeRole
     instead: that event serves the same way (its `userIdentity` is the user,
     its response the role session's key), and those events carry the role's
     ARN, not the user's, with the user as source identity where the trust
     policy let it be set. When the guards are scoped onto the role's session,
     the host records the role's key as well, and the GetScopedCredentials
     calls the role session made are not taken for the issuer: their caller
     is the session itself.

     The issuing event's `userIdentity.onBehalfOf`, when there is one, names
     the person behind that principal as AWS asserted it (trusted identity
     propagation): the IAM Identity Center user id, and with Identity Center's
     simplified experience or a TIP-enabled federation, the user name
     (`subject`) and who vouched for it (`issuer`). STS writes it from the
     sign-in, the caller cannot set it, and scoped credentials keep it
     (measured December 2026; a cactus role's AssumeRole does not carry it on
     without the simplified experience). It is the stronger answer to "is this
     the same person?": a session spanning accounts scopes each account's own
     principal, whose role names differ (IAM account access manager's roles are
     not AWSReservedSSO_*), so when every issue names the same person the
     differing ARNs are no conflict, and two different people recorded by the
     same identity store or issuer always are. Two organizations' Identity
     Centers give one person two user ids: across them the callers decide, as
     they did before onBehalfOf.

  2. The host's own record (`meta.json`), used only to cross-check 1. It is
     written by this tool outside the container, but it is not evidence from
     AWS, so a disagreement with CloudTrail is reported rather than resolved in
     its favour.

Everything parsed here comes from CloudTrail, which faithfully records
attacker-chosen strings; it is data, and is clipped and escaped before it is
rendered.
"""

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Optional


# How far around the session's window to look for the GetScopedCredentials
# events that issued its keys. Renewals happen throughout the session, so the
# window is the session's own, widened a little at each end.
ISSUE_MARGIN = timedelta(minutes=10)
MAX_IDENTITY_CHARS = 256
ISSUE_EVENT = "GetScopedCredentials"
# With a cactus role, AssumeRole issues the keys too.
ISSUE_EVENTS = (ISSUE_EVENT, "AssumeRole")

# In order of how much they prove. `unknown` means CloudTrail showed nothing.
ORIGIN_ISSUE_EVENT = "issue_event"
ORIGIN_HOST_RECORD = "host_record"
ORIGIN_UNKNOWN = "unknown"

ORIGIN_DESCRIPTIONS = {
    ORIGIN_ISSUE_EVENT: "the STS event (GetScopedCredentials, or AssumeRole on a cactus role) CloudTrail recorded "
                        "when the session's credentials were issued",
    ORIGIN_HOST_RECORD: "the host tool's own record (meta.json); CloudTrail showed nothing to confirm it",
    ORIGIN_UNKNOWN: "nothing in CloudTrail or the session record identifies the user",
}


def _clip(value: Any) -> str:
    text = "".join(ch if ch.isprintable() else " " for ch in str(value or "")).strip()
    return text[:MAX_IDENTITY_CHARS]


@dataclass
class SessionIdentity:
    """The user behind a session, and how firmly that is established."""

    # The ARN of the principal whose credentials were scoped down (the human's SSO session).
    caller_arn: Optional[str] = None
    # `AROA...:user@example.com` - the SSO user is the part after the colon.
    caller_principal_id: Optional[str] = None
    origin: str = ORIGIN_UNKNOWN
    # The person AWS asserted behind the caller (`onBehalfOf`), when every issue named the same one.
    on_behalf_of: Optional["OriginIdentity"] = None
    # Disagreements worth showing the reader: two different callers for one
    # session, or CloudTrail contradicting the host's record.
    conflicts: list[str] = field(default_factory=list)

    @property
    def user(self) -> Optional[str]:
        """The best single name for the user, or None."""
        if self.caller_principal_id and ":" in self.caller_principal_id:
            return self.caller_principal_id.split(":", 1)[1]
        if self.caller_arn:
            return self.caller_arn.rsplit("/", 1)[-1]
        return None

    @property
    def trusted(self) -> bool:
        """True when AWS itself recorded the identity, with nothing contradicting it."""
        return self.origin == ORIGIN_ISSUE_EVENT and not self.conflicts

    def describe(self) -> str:
        """One line for the report and the evidence."""
        if self.user is None:
            return "unknown (" + ORIGIN_DESCRIPTIONS[ORIGIN_UNKNOWN] + ")"
        line = f"{self.user} - from {ORIGIN_DESCRIPTIONS[self.origin]}"
        if self.on_behalf_of:
            line += f"; on behalf of {self.on_behalf_of.describe()}, as AWS recorded it"
        return line

    def to_dict(self) -> dict[str, Any]:
        return {
            "user": self.user,
            "caller_arn": self.caller_arn,
            "caller_principal_id": self.caller_principal_id,
            "origin": self.origin,
            "on_behalf_of": self.on_behalf_of.to_dict() if self.on_behalf_of else None,
            "trusted": self.trusted,
            "conflicts": self.conflicts,
        }


@dataclass(frozen=True)
class OriginIdentity:
    """
    The person (or workload) AWS recorded behind a principal: CloudTrail's
    `userIdentity.onBehalfOf`, written by STS from the sign-in.
    """

    # The user name (simplified trusted identity propagation, TIP federation), or a workload's id.
    subject: Optional[str] = None
    subject_type: Optional[str] = None
    # Who vouched for the subject: an Identity Center instance ARN, an IdP's issuer.
    issuer: Optional[str] = None
    # The IAM Identity Center user id and its identity store (present on Identity Center sessions).
    user_id: Optional[str] = None
    identity_store_arn: Optional[str] = None

    @property
    def scope(self) -> str:
        """Who keeps the identifiers: the identity store (user ids), else the issuer (subjects)."""
        return (self.identity_store_arn or "") if self.user_id else (self.issuer or "")

    @property
    def key(self) -> tuple:
        """What makes two of these the same person: the store's user id, else the issuer's subject."""
        return (self.scope, self.user_id or "", "" if self.user_id else (self.subject or ""))

    def describe(self) -> str:
        if self.subject:
            return f"{self.subject_type or 'subject'} {self.subject}" + (f" ({self.issuer})" if self.issuer else "")
        return f"Identity Center user {self.user_id}"

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in {
            "subject": self.subject, "subject_type": self.subject_type, "issuer": self.issuer,
            "user_id": self.user_id, "identity_store_arn": self.identity_store_arn,
        }.items() if v}


# --- reading CloudTrail -----------------------------------------------------


def session_name_from_arn(arn: Any) -> str:
    """
    The role session name out of an assumed-role ARN, or "".

        arn:aws:sts::123456789012:assumed-role/AWSReservedSSO_Dev_0123456789abcdef/jane.doe -> jane.doe

    Note the separator is `:assumed-role/`, not `/assumed-role/`: the segment
    before it ends with the account id and a colon.
    """
    text = str(arn or "")
    marker = ":assumed-role/"
    if marker not in text:
        return ""
    rest = text.split(marker, 1)[1]
    return _clip(rest.split("/", 1)[1]) if "/" in rest else ""


def source_identity_of(detail: dict[str, Any]) -> Optional[str]:
    """
    The source identity STS stamped on the principal that made this call, if
    the user's own session carries one (scoped credentials keep it, and cannot
    set or change it): `userIdentity.sessionContext.sourceIdentity`, or
    `userIdentity` itself, since CloudTrail has used both. Shown with each
    event; the session's user is established by the issuing event.
    """
    user_identity = detail.get("userIdentity")
    if not isinstance(user_identity, dict):
        return None
    for holder in (user_identity, user_identity.get("sessionContext")):
        if isinstance(holder, dict) and holder.get("sourceIdentity"):
            return _clip(holder["sourceIdentity"]) or None
    return None


def origin_identity_of(detail: dict[str, Any]) -> Optional[OriginIdentity]:
    """
    `userIdentity.onBehalfOf`: the person AWS recorded behind the caller, or
    None when the event carries none (no Identity Center or TIP sign-in, or a
    service that does not record it). Only the fields that identify someone,
    each clipped: CloudTrail is data here like everywhere else.
    """
    user_identity = detail.get("userIdentity")
    held = user_identity.get("onBehalfOf") if isinstance(user_identity, dict) else None
    if not isinstance(held, dict):
        return None
    field_of = {"subject": "subject", "subjectType": "subject_type", "issuer": "issuer",
                "userId": "user_id", "identityStoreArn": "identity_store_arn"}
    values = {name: _clip(held[key]) for key, name in field_of.items()
              if isinstance(held.get(key), str) and _clip(held[key])}
    if not (values.get("subject") or values.get("user_id")):
        return None
    return OriginIdentity(**values)


def issued_access_keys(detail: dict[str, Any]) -> set[str]:
    """The access key a GetScopedCredentials record handed out, if it names one."""
    response = detail.get("responseElements")
    if not isinstance(response, dict):
        return set()
    credentials = response.get("credentials")
    if isinstance(credentials, dict) and credentials.get("accessKeyId"):
        return {_clip(credentials["accessKeyId"])}
    return set()


def requested_description(detail: dict[str, Any]) -> Optional[str]:
    """The ScopedSessionDescription (AssumeRole: the RoleSessionName) the call asked for: the caller's own words."""
    params = detail.get("requestParameters")
    if not isinstance(params, dict):
        return None
    for key in ("scopedSessionDescription", "roleSessionName"):
        if params.get(key):
            return _clip(params[key])
    return None


def parse_detail(raw: Any) -> dict[str, Any]:
    """`CloudTrailEvent` (a JSON string) -> dict; an empty dict if it will not parse."""
    if isinstance(raw, dict):
        return raw
    try:
        detail = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return detail if isinstance(detail, dict) else {}


@dataclass
class IssueRecord:
    """One GetScopedCredentials (or AssumeRole) event that issued credentials for this session."""

    caller_arn: Optional[str]
    caller_principal_id: Optional[str]
    description: Optional[str]
    access_key_id: Optional[str]
    time: Optional[str] = None
    failed: bool = False
    on_behalf_of: Optional[OriginIdentity] = None


def read_issue(detail: dict[str, Any], session_keys: set[str],
               description: Optional[str] | list[str]) -> Optional[IssueRecord]:
    """
    A GetScopedCredentials or AssumeRole record, but only if it is one that
    issued credentials this session used, and not one the session's own role
    session made (a cactus role's guards scoped onto it).

    Matching on the issued access key is exact. The description (the scoped
    session's description, or the role session's name: one or a list) is
    accepted as well, for a failed call, which issues no key but is still worth
    seeing; a successful call is never matched on it alone, which anyone could
    write.
    """
    if detail.get("eventName") not in ISSUE_EVENTS or detail.get("eventSource") != "sts.amazonaws.com":
        return None
    issued = issued_access_keys(detail)
    asked = requested_description(detail)
    failed = bool(detail.get("errorCode"))
    descriptions = [description] if isinstance(description, str) else list(description or [])
    if not (issued & session_keys) and not (failed and asked and asked in descriptions):
        return None
    user_identity = detail.get("userIdentity") if isinstance(detail.get("userIdentity"), dict) else {}
    caller_session = session_name_from_arn(user_identity.get("arn"))
    if caller_session and caller_session in descriptions:
        # The session's own role session called: the guards the host scoped onto a cactus role's session
        # (GetScopedCredentials on the role's credentials). The user is the AssumeRole before it.
        return None
    return IssueRecord(
        caller_arn=_clip(user_identity.get("arn")) or None,
        caller_principal_id=_clip(user_identity.get("principalId")) or None,
        description=asked,
        access_key_id=next(iter(issued & session_keys), None),
        time=_clip(detail.get("eventTime")) or None,
        failed=failed,
        on_behalf_of=origin_identity_of(detail),
    )


def caller_person(arn: str) -> str:
    """
    Who a caller ARN stands for, the same in every account: a session spanning
    several accounts scopes down each account's own principal, so the callers'
    ARNs always differ there. An IAM Identity Center role session
    (AWSReservedSSO_<set>_<suffix>/<user>) is its user, whatever the account
    and permission set; any other caller is its ARN without the account (a
    role's name and session, a user's name).
    """
    parts = arn.split(":", 5)
    resource = parts[5] if len(parts) == 6 else arn
    found = re.match(r"assumed-role/AWSReservedSSO_[^/]+/(.+)$", resource)
    return f"identity-center:{found.group(1)}" if found else resource


def _two_callers_in_one_account(callers: set[str]) -> bool:
    """Whether one account issued the session's credentials to two different principals."""
    seen: dict[str, str] = {}
    for arn in callers:
        parts = arn.split(":")
        account = parts[4] if len(parts) > 5 else ""
        if account in seen and seen[account] != arn:
            return True
        seen[account] = arn
    return False


def resolve_identity(records: list[IssueRecord], host_caller_arns: Optional[dict[str, str]] = None) -> SessionIdentity:
    """
    Put the two sources together into one answer.

    Args:
        records: what `read_issue` found (the successful ones decide).
        host_caller_arns: `meta.json`'s record, used to cross-check and as
            the last resort.

    Every disagreement is kept in `conflicts` rather than silently resolved:
    two different humans behind one session's credentials is exactly the kind of
    thing the report exists to surface.
    """
    identity = SessionIdentity()
    issued = [r for r in records if not r.failed]
    callers = {r.caller_arn for r in issued if r.caller_arn}
    people = {r.on_behalf_of.key: r.on_behalf_of for r in issued if r.on_behalf_of}
    # AWS named the same person on every issue: callers that differ only by account and role are that person.
    one_person = len(people) == 1 and all(r.on_behalf_of for r in issued)
    # Two people only within one identity store (or issuer): two organizations' Identity Centers give one
    # person two user ids, which says nothing either way; there the callers decide, as without onBehalfOf.
    scopes: dict[str, list[OriginIdentity]] = {}
    for person in people.values():
        scopes.setdefault(person.scope, []).append(person)
    two_people = [p for same_scope in scopes.values() if len(same_scope) > 1 for p in same_scope]
    if two_people:
        identity.conflicts.append(
            "the session's credentials were issued on behalf of more than one person, as AWS recorded it: "
            + ", ".join(sorted(p.describe() for p in two_people)))
    elif (len({caller_person(arn) for arn in callers}) > 1 and not one_person) or _two_callers_in_one_account(callers):
        identity.conflicts.append(
            f"the session's credentials were issued to more than one caller: {', '.join(sorted(callers))}")
    if one_person:
        identity.on_behalf_of = next(iter(people.values()))
    if callers:
        identity.caller_arn = sorted(callers)[0]
        identity.caller_principal_id = next(
            (r.caller_principal_id for r in issued if r.caller_arn == identity.caller_arn and r.caller_principal_id),
            None)
        identity.origin = ORIGIN_ISSUE_EVENT

    recorded_callers = {v for v in (host_caller_arns or {}).values() if v}
    if identity.caller_arn and recorded_callers and identity.caller_arn not in recorded_callers:
        identity.conflicts.append(
            f"CloudTrail says the credentials were issued to {identity.caller_arn}, but the session record "
            f"names {', '.join(sorted(recorded_callers))}")
    if identity.origin == ORIGIN_UNKNOWN and recorded_callers:
        # Nothing in CloudTrail - most likely it has not caught up yet. Fall
        # back to the host's record, and say so.
        identity.caller_arn = sorted(recorded_callers)[0]
        identity.origin = ORIGIN_HOST_RECORD
    return identity


# --- looking the issuing events up --------------------------------------------


def collect_issue_events(
    client_factory: Callable[[str, str], Any],
    profiles_and_regions: list[tuple[str, str]],
    session_keys: set[str],
    description: Optional[str] | list[str],
    start: datetime,
    end: datetime,
    sleep: Optional[Callable[[float], None]] = None,
    min_interval: float = 0.5,
    max_pages: int = 20,
    event_names: tuple[str, ...] = (ISSUE_EVENT,),
) -> tuple[list[IssueRecord], list[str]]:
    """
    The events (`event_names`: GetScopedCredentials, and AssumeRole for a
    session on a cactus role) that issued this session's credentials, from
    CloudTrail LookupEvents in each profile.

    Looked up by event name over the session's window and filtered here on the
    issued access key: LookupEvents cannot filter on a response field, and the
    window plus the name keeps the number of pages small. A lookup that fails
    for one profile is a warning, not an error - the identity then comes from
    the host's record.
    """
    records: list[IssueRecord] = []
    warnings: list[str] = []
    seen: set[tuple] = set()
    for (profile, region), event_name in ((pair, name) for pair in profiles_and_regions for name in event_names):
        try:
            client = client_factory(profile, region)
            token, pages = None, 0
            while pages < max_pages:
                pages += 1
                kwargs: dict[str, Any] = {
                    "LookupAttributes": [{"AttributeKey": "EventName", "AttributeValue": event_name}],
                    "StartTime": start - ISSUE_MARGIN,
                    "EndTime": end + ISSUE_MARGIN,
                    "MaxResults": 50,
                }
                if token:
                    kwargs["NextToken"] = token
                response = client.lookup_events(**kwargs)
                for raw in response.get("Events", []):
                    record = read_issue(parse_detail(raw.get("CloudTrailEvent")), session_keys, description)
                    if record is None:
                        continue
                    key = (record.caller_arn, record.access_key_id, record.time)
                    if key not in seen:
                        seen.add(key)
                        records.append(record)
                token = response.get("NextToken")
                if not token:
                    break
                if sleep:
                    sleep(min_interval)
        except Exception as e:  # one profile's lookup must not sink the report
            warnings.append(f"{event_name} lookup failed for profile {profile} in {region}: {e}")
    return records, warnings
