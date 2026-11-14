"""
Who a session really belonged to.

The report used to take the user's name from the RoleSessionName, which does
not establish anything: a RoleSessionName is a free-text parameter chosen by
whoever calls AssumeRole. Anyone allowed to assume the role could put a
colleague's name in it, and CloudTrail would record that name faithfully. The
session name now carries no user at all (`session.session_role_name`), and the
identity is resolved here, from what AWS itself recorded:

  1. `sourceIdentity` - set by STS on the AssumeRole request and stamped on
     every event of the session. A session cannot set or change its own, and it
     survives further role assumptions, so it is the strongest evidence. It
     needs `sts:SetSourceIdentity` in the role's trust policy for the assuming
     principal; IAM Identity Center does not provide one on its own, so it is
     often absent (see `Session._assume`).

  2. The AssumeRole event that minted the session's access key. Its
     `userIdentity` is the *host* principal STS authenticated - the human's SSO
     session - and its `responseElements` carry the key the session then used.
     CloudTrail writes both; nothing inside the container can influence either.

  3. The host's own record (`meta.json`), used only to cross-check 1 and 2.
     It is written by this tool outside the container, but it is not evidence
     from AWS, so a disagreement with CloudTrail is reported rather than
     resolved in its favour.

Everything parsed here comes from CloudTrail, which faithfully records
attacker-chosen strings; it is data, and is clipped and escaped before it is
rendered.
"""

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Optional


# How far around the session's start to look for the AssumeRole events that
# minted its keys. Renewals happen throughout the session, so the window is the
# session's own, widened a little at each end.
ASSUME_ROLE_MARGIN = timedelta(minutes=10)
MAX_IDENTITY_CHARS = 256

# In order of how much they prove. `unknown` means CloudTrail showed nothing.
ORIGIN_SOURCE_IDENTITY = "source_identity"
ORIGIN_ASSUME_ROLE_EVENT = "assume_role_event"
ORIGIN_HOST_RECORD = "host_record"
ORIGIN_STATED_BY_INSTANCE = "stated_by_instance"
ORIGIN_INSTANCE_LAUNCHER = "instance_launcher"
ORIGIN_UNKNOWN = "unknown"

ORIGIN_DESCRIPTIONS = {
    ORIGIN_SOURCE_IDENTITY: "sts:SourceIdentity, stamped by STS on every event of the session",
    ORIGIN_ASSUME_ROLE_EVENT: "the AssumeRole event CloudTrail recorded when the session's credentials were issued",
    ORIGIN_HOST_RECORD: "the host tool's own record (meta.json); CloudTrail showed nothing to confirm it",
    ORIGIN_STATED_BY_INSTANCE: ("the source identity a remote instance's role stated (remote sessions, the role "
                                "way): whatever runs with that role could state another, so AWS proves nothing"),
    ORIGIN_INSTANCE_LAUNCHER: ("the source identity a remote instance's role stated, matching who launched that "
                               "instance (its RunInstances event in CloudTrail)"),
    ORIGIN_UNKNOWN: "nothing in CloudTrail or the session record identifies the user",
}


def _clip(value: Any) -> str:
    text = "".join(ch if ch.isprintable() else " " for ch in str(value or "")).strip()
    return text[:MAX_IDENTITY_CHARS]


# The session name of an EC2 instance's role credentials: the instance's id.
INSTANCE_SESSION = re.compile(r"^i-[0-9a-f]{8,17}$")


@dataclass
class SessionIdentity:
    """The user behind a session, and how firmly that is established."""

    source_identity: Optional[str] = None
    # The ARN of the principal that called AssumeRole (the human's SSO session).
    caller_arn: Optional[str] = None
    # `AROA...:user@example.com` - the SSO user is the part after the colon.
    caller_principal_id: Optional[str] = None
    origin: str = ORIGIN_UNKNOWN
    # The EC2 instance whose role stated the source identity (remote sessions, the role way), when
    # origin is ORIGIN_STATED_BY_INSTANCE.
    instance_id: Optional[str] = None
    # Disagreements worth showing the reader: two different callers for one
    # session, or CloudTrail contradicting the host's record.
    conflicts: list[str] = field(default_factory=list)

    @property
    def user(self) -> Optional[str]:
        """The best single name for the user, or None."""
        if self.source_identity:
            return self.source_identity
        if self.caller_principal_id and ":" in self.caller_principal_id:
            return self.caller_principal_id.split(":", 1)[1]
        if self.caller_arn:
            return self.caller_arn.rsplit("/", 1)[-1]
        return None

    @property
    def trusted(self) -> bool:
        """True when AWS itself recorded the identity, with nothing contradicting it."""
        return self.origin in (ORIGIN_SOURCE_IDENTITY, ORIGIN_ASSUME_ROLE_EVENT, ORIGIN_INSTANCE_LAUNCHER) \
            and not self.conflicts

    def describe(self) -> str:
        """One line for the report and the evidence."""
        if self.user is None:
            return "unknown (" + ORIGIN_DESCRIPTIONS[ORIGIN_UNKNOWN] + ")"
        return f"{self.user} - from {ORIGIN_DESCRIPTIONS[self.origin]}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "user": self.user,
            "source_identity": self.source_identity,
            "caller_arn": self.caller_arn,
            "caller_principal_id": self.caller_principal_id,
            "origin": self.origin,
            "trusted": self.trusted,
            "conflicts": self.conflicts,
        }


# --- reading CloudTrail -----------------------------------------------------


def session_name_from_arn(arn: Any) -> str:
    """
    The RoleSessionName out of an assumed-role ARN, or "".

        arn:aws:sts::123456789012:assumed-role/CactusAgentRole/session-abc123 -> session-abc123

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
    The source identity STS stamped on the principal that made this call.

    For an event made *by* a session that has one, CloudTrail puts it at
    `userIdentity.sessionContext.sourceIdentity` (measured); `userIdentity`
    itself is checked too, since CloudTrail has used both.

    This is deliberately not where the AssumeRole call records it - that one
    carries the *requested* value in `requestParameters`, which is only
    established once the call has succeeded. See `requested_source_identity`.
    """
    user_identity = detail.get("userIdentity")
    if not isinstance(user_identity, dict):
        return None
    for holder in (user_identity, user_identity.get("sessionContext")):
        if isinstance(holder, dict) and holder.get("sourceIdentity"):
            return _clip(holder["sourceIdentity"]) or None
    return None


def requested_source_identity(detail: dict[str, Any]) -> Optional[str]:
    """
    The source identity an AssumeRole call asked for, but only if the call
    succeeded.

    CloudTrail records it under `requestParameters.sourceIdentity`. A request
    is not proof on its own - anyone may ask for any value - but STS accepts it
    only from a principal the trust policy allows to set one, and then stamps it
    on the session immutably. So on an event with no `errorCode` the requested
    value IS the session's source identity; on a failed one it is merely what
    someone tried, and is ignored here.
    """
    if detail.get("errorCode"):
        return None
    params = detail.get("requestParameters")
    if isinstance(params, dict) and params.get("sourceIdentity"):
        return _clip(params["sourceIdentity"]) or None
    return None


def issued_access_keys(detail: dict[str, Any]) -> set[str]:
    """The access key an AssumeRole record handed out, if it names one."""
    response = detail.get("responseElements")
    if not isinstance(response, dict):
        return set()
    credentials = response.get("credentials")
    if isinstance(credentials, dict) and credentials.get("accessKeyId"):
        return {_clip(credentials["accessKeyId"])}
    return set()


def requested_session_name(detail: dict[str, Any]) -> Optional[str]:
    params = detail.get("requestParameters")
    if isinstance(params, dict) and params.get("roleSessionName"):
        return _clip(params["roleSessionName"])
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
class AssumeRoleRecord:
    """One AssumeRole event that issued credentials for this session."""

    caller_arn: Optional[str]
    caller_principal_id: Optional[str]
    source_identity: Optional[str]
    session_name: Optional[str]
    access_key_id: Optional[str]
    time: Optional[str] = None


def read_assume_role(detail: dict[str, Any], session_keys: set[str], session_name: Optional[str]) -> Optional[AssumeRoleRecord]:
    """
    An AssumeRole record, but only if it is one that issued credentials this
    session used.

    Matching on the issued access key is exact. The session name is accepted as
    well, because it is unique to this session on this host and because a failed
    AssumeRole issues no key but is still worth seeing.
    """
    if detail.get("eventName") != "AssumeRole" or detail.get("eventSource") != "sts.amazonaws.com":
        return None
    issued = issued_access_keys(detail)
    requested = requested_session_name(detail)
    if not (issued & session_keys) and not (session_name and requested == session_name):
        return None
    user_identity = detail.get("userIdentity") if isinstance(detail.get("userIdentity"), dict) else {}
    return AssumeRoleRecord(
        caller_arn=_clip(user_identity.get("arn")) or None,
        caller_principal_id=_clip(user_identity.get("principalId")) or None,
        # On the AssumeRole event the value lives in requestParameters; the
        # userIdentity form is checked too, in case the caller was itself a
        # session that already carried one (role chaining propagates it).
        source_identity=requested_source_identity(detail) or source_identity_of(detail),
        session_name=requested,
        access_key_id=next(iter(issued & session_keys), None) or next(iter(issued), None),
        time=_clip(detail.get("eventTime")) or None,
    )


def caller_person(arn: str) -> str:
    """
    Who a caller ARN stands for, the same in every account: a session spanning
    several accounts is issued its credentials by each account's own principal,
    so the callers' ARNs always differ there. An IAM Identity Center role
    session (AWSReservedSSO_<set>_<suffix>/<user>) is its user, whatever the
    account and permission set; any other caller is its ARN without the
    account (a role's name and session, a user's name).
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


def resolve_identity(
    events: list[dict[str, Any]],
    assume_role_records: list[AssumeRoleRecord],
    host_source_identities: Optional[dict[str, Optional[str]]] = None,
    host_caller_arns: Optional[dict[str, str]] = None,
) -> SessionIdentity:
    """
    Put the three sources together into one answer.

    Args:
        events: the session's normalised events (report.normalise_event), which
            carry the `source_identity` CloudTrail stamped on each of them.
        assume_role_records: what `read_assume_role` found.
        host_source_identities, host_caller_arns: `meta.json`'s record, used to
            cross-check and as the last resort.

    Every disagreement is kept in `conflicts` rather than silently resolved:
    two different humans behind one session's credentials is exactly the kind of
    thing the report exists to surface.
    """
    identity = SessionIdentity()

    stamped = {e["source_identity"] for e in events if e.get("source_identity")}
    stamped |= {r.source_identity for r in assume_role_records if r.source_identity}
    if len(stamped) > 1:
        identity.conflicts.append(
            f"the session's events carry more than one source identity: {', '.join(sorted(stamped))}")
    if stamped:
        identity.source_identity = sorted(stamped)[0]
        identity.origin = ORIGIN_SOURCE_IDENTITY

    callers = {r.caller_arn for r in assume_role_records if r.caller_arn}
    if len({caller_person(arn) for arn in callers}) > 1 or _two_callers_in_one_account(callers):
        identity.conflicts.append(
            f"the session's credentials were issued to more than one caller: {', '.join(sorted(callers))}")
    if callers:
        identity.caller_arn = sorted(callers)[0]
        identity.caller_principal_id = next(
            (r.caller_principal_id for r in assume_role_records
             if r.caller_arn == identity.caller_arn and r.caller_principal_id), None)
        if identity.origin == ORIGIN_UNKNOWN:
            identity.origin = ORIGIN_ASSUME_ROLE_EVENT
    else:
        # A cross-account AssumeRole is recorded in the role's account with no caller ARN (userIdentity type
        # AWSAccount: only principalId and accountId), so the principal id is all there is to say who called.
        identity.caller_principal_id = next(
            iter(sorted(r.caller_principal_id for r in assume_role_records if r.caller_principal_id)), None)

    recorded_callers = {v for v in (host_caller_arns or {}).values() if v}
    if identity.caller_arn and recorded_callers and identity.caller_arn not in recorded_callers:
        identity.conflicts.append(
            f"CloudTrail says the credentials were issued to {identity.caller_arn}, but the session record "
            f"names {', '.join(sorted(recorded_callers))}")
    recorded_source = {v for v in (host_source_identities or {}).values() if v}
    if identity.source_identity and recorded_source and identity.source_identity not in recorded_source:
        identity.conflicts.append(
            f"CloudTrail stamped the source identity {identity.source_identity}, but the session record "
            f"names {', '.join(sorted(recorded_source))}")

    instances = _instance_callers(assume_role_records, recorded_callers)
    if identity.origin == ORIGIN_SOURCE_IDENTITY and instances:
        # A caller is an EC2 instance's role (its session is the instance's id): no person signed in to
        # state that source identity, the instance did, so it is a claim (remote sessions, the role way).
        # Any sign of an instance is enough (fail closed): the caller ARN is missing from a cross-account
        # AssumeRole, or when the lookup found nothing, and the source identity must not then pass as proven.
        identity.origin = ORIGIN_STATED_BY_INSTANCE
        identity.instance_id = instances[0]
    if identity.origin == ORIGIN_UNKNOWN and (recorded_source or recorded_callers):
        # Nothing in CloudTrail - most likely it has not caught up yet. Fall
        # back to the host's record, and say so.
        identity.source_identity = sorted(recorded_source)[0] if recorded_source else None
        identity.caller_arn = sorted(recorded_callers)[0] if recorded_callers else None
        identity.origin = ORIGIN_HOST_RECORD
    return identity


def _instance_callers(records: list[AssumeRoleRecord], recorded_callers: set[str]) -> list[str]:
    """
    The EC2 instance ids among the session's callers: the session name at the end of a caller ARN (CloudTrail's
    or the host's record) or after the colon of a principal id (`AROA...:i-0123...`).
    """
    names = {r.caller_arn.rsplit("/", 1)[-1] for r in records if r.caller_arn}
    names |= {r.caller_principal_id.split(":", 1)[1] for r in records
              if r.caller_principal_id and ":" in r.caller_principal_id}
    names |= {arn.rsplit("/", 1)[-1] for arn in recorded_callers}
    return sorted(n for n in names if INSTANCE_SESSION.match(n))


# --- remote sessions, the role way: who launched the instance -----------------------


def stating_instance(identity: SessionIdentity) -> Optional[str]:
    """The EC2 instance whose role stated the source identity (remote sessions, the role way), or None."""
    if identity.origin != ORIGIN_STATED_BY_INSTANCE:
        return None
    return identity.instance_id


def read_run_instances(detail: dict[str, Any], instance_id: str) -> Optional[tuple[str, Optional[str]]]:
    """(caller ARN, its source identity) of a RunInstances event that launched `instance_id`, else None."""
    if detail.get("eventName") != "RunInstances" or detail.get("errorCode"):
        return None
    items = (((detail.get("responseElements") or {}).get("instancesSet") or {}).get("items") or [])
    if not any(isinstance(i, dict) and i.get("instanceId") == instance_id for i in items):
        return None
    user = detail.get("userIdentity") if isinstance(detail.get("userIdentity"), dict) else {}
    return _clip(user.get("arn")), source_identity_of(detail)


def confirm_launcher(identity: SessionIdentity, launcher: Optional[tuple[str, Optional[str]]],
                     instance_id: str) -> None:
    """
    The role way's source identity checked against who launched the instance
    that stated it: the same user, and it is established (an instance's role
    is only on instances someone launched, and only the user's key opens
    theirs); someone else, and it is a conflict; nothing found, and it stays
    a claim.
    """
    if launcher is None:
        return
    arn, source = launcher
    name = source or arn.rsplit("/", 1)[-1]
    if name and name == identity.source_identity:
        identity.origin = ORIGIN_INSTANCE_LAUNCHER
    else:
        identity.conflicts.append(f"the instance {instance_id} stated the source identity {identity.source_identity}, "
                                  f"but CloudTrail says {arn} launched it")


def lookup_launcher(client: Any, instance_id: str, start: datetime,
                    end: datetime) -> Optional[tuple[str, Optional[str]]]:
    """The RunInstances event of `instance_id` in its account's CloudTrail (LookupEvents, by resource name)."""
    for page in client.get_paginator("lookup_events").paginate(
            LookupAttributes=[{"AttributeKey": "ResourceName", "AttributeValue": instance_id}],
            StartTime=start, EndTime=end):
        for raw in page.get("Events", []):
            found = read_run_instances(parse_detail(raw.get("CloudTrailEvent")), instance_id)
            if found:
                return found
    return None


# --- looking the AssumeRole events up --------------------------------------


def collect_assume_role_events(
    client_factory: Callable[[str, str], Any],
    profiles_and_regions: list[tuple[str, str]],
    session_keys: set[str],
    session_name: Optional[str],
    start: datetime,
    end: datetime,
    sleep: Optional[Callable[[float], None]] = None,
    min_interval: float = 0.5,
    max_pages: int = 20,
) -> tuple[list[AssumeRoleRecord], list[str]]:
    """
    The AssumeRole events that issued this session's credentials, from
    CloudTrail LookupEvents in each profile.

    Looked up by event name over the session's window and filtered here on the
    issued access key: LookupEvents cannot filter on a response field, and the
    window plus the name keeps the number of pages small. A lookup that fails
    for one profile is a warning, not an error - the identity then comes from
    the next source down.
    """
    records: list[AssumeRoleRecord] = []
    warnings: list[str] = []
    seen: set[tuple] = set()
    for profile, region in profiles_and_regions:
        try:
            client = client_factory(profile, region)
            token, pages = None, 0
            while pages < max_pages:
                pages += 1
                kwargs: dict[str, Any] = {
                    "LookupAttributes": [{"AttributeKey": "EventName", "AttributeValue": "AssumeRole"}],
                    "StartTime": start - ASSUME_ROLE_MARGIN,
                    "EndTime": end + ASSUME_ROLE_MARGIN,
                    "MaxResults": 50,
                }
                if token:
                    kwargs["NextToken"] = token
                response = client.lookup_events(**kwargs)
                for raw in response.get("Events", []):
                    record = read_assume_role(parse_detail(raw.get("CloudTrailEvent")), session_keys, session_name)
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
            warnings.append(f"AssumeRole lookup failed for profile {profile} in {region}: {e}")
    return records, warnings
