"""
Revoke the credentials a session on the optional cactus role already holds.
(Scoped credentials, the default, share the issue time of the user's own
session and cannot be revoked apart from it: credentials.py.)

Re-assuming the role with a narrower policy gives the container new
credentials, but the old ones stay valid until they expire (half an hour as
Cactus asks for them, an hour at most with role chaining):
anyone who copied them keeps the permission that was just removed. STS has no
call to invalidate a session, so this uses the mechanism behind the IAM
console's "Revoke active sessions": a Deny on the role for credentials issued
before a point in time (`aws:TokenIssueTime`).

Unlike the console's version, the deny is scoped to one session: `aws:userid`
of a role session is `<role id>:<session name>`, and the session name is
`session-<session-id>`, so other sessions of the same role - other users, other
workspaces - are not touched. Credentials issued after the cutoff (the ones
the session was just given) are not touched either.

All the entries live in one inline policy on the role, CactusRevokedSessions.
Role chaining caps a session at one hour, so an entry older than that denies
nothing any more. Each write drops those, and every session start tidies the
roles it assumes (`prune_expired`): expired entries go, and the policy itself
is deleted once nothing in it can match, so no cleanup job is needed.

The policy is read, changed and written whole. Sessions on the same computer
take a file lock per role around that (`role_lock`), so none writes over
another's entry; against other computers, a revocation reads its write back
and makes it again until its entry stays.

Everything here runs on the HOST, with the user's own credentials (the host
profile, i.e. the user's Identity Center permission set): never in the
container, and never with the cactus role's credentials. That permission set
needs iam:GetRolePolicy, iam:PutRolePolicy and iam:DeleteRolePolicy on the
cactus roles (examples/identity-center/cactus-role-user-policy.json); the
cactus role itself needs no IAM permission at all.
"""

import fcntl
import hashlib
import json
import re
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from botocore.exceptions import ClientError

REVOKE_POLICY_NAME = "CactusRevokedSessions"
# Role chaining caps a session at one hour; a few minutes of margin for clock skew.
TOKEN_LIFETIME = timedelta(hours=1, minutes=5)
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
# Writes of CactusRevokedSessions until this session's entry stays in it.
WRITE_ATTEMPTS = 3


# Under the cactus directory: one lock file per role (role_lock).
LOCK_DIR = "locks"


class RevokeError(Exception):
    """The deny could not be written; the old credentials stay valid until they expire."""


def statement_id(session_name: str) -> str:
    """A Sid for the session (letters and digits only, as IAM requires)."""
    return "Revoke" + re.sub(r"[^A-Za-z0-9]", "", session_name)


def cutoff_now(now: Optional[datetime] = None) -> datetime:
    """
    The revocation time, truncated to the second: `aws:TokenIssueTime` has no
    finer resolution, and a cutoff in the same second as the replacement
    credentials must not deny them (DateLessThan is strict).
    """
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(microsecond=0)


def issued_at(expiration: datetime, duration_seconds: int) -> datetime:
    """
    When STS issued credentials, by STS's own clock, truncated to the second
    (see cutoff_now): their Expiration less the DurationSeconds asked for.

    The cutoffs come from here rather than from the host's clock, which may be
    off by minutes (WSL2 after a sleep): ahead, a cutoff would deny the
    replacement credentials; behind, it would leave the old ones valid while
    the user is told they are revoked. This assumes Expiration = issue time +
    DurationSeconds, which holds because STS refuses a duration the role does
    not allow rather than shortening it.
    """
    if expiration.tzinfo is None:
        expiration = expiration.replace(tzinfo=timezone.utc)
    return (expiration - timedelta(seconds=duration_seconds)).astimezone(timezone.utc).replace(microsecond=0)


@contextmanager
def role_lock(base: Path, role_arn: str) -> Iterator[None]:
    """
    Hold the computer's lock on the role's CactusRevokedSessions while it is
    read, changed and written: two sessions here (a revocation, a start's
    tidying) never write over each other's entries.
    """
    directory = base / LOCK_DIR
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    name = hashlib.sha256(role_arn.encode()).hexdigest()[:16]
    with open(directory / f"revoke-{name}.lock", "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)  # released when the file is closed
        yield


def revoke_statement(session_name: str, cutoff: datetime) -> dict[str, Any]:
    return {
        "Sid": statement_id(session_name),
        "Effect": "Deny",
        "Action": "*",
        "Resource": "*",
        "Condition": {
            "StringLike": {"aws:userid": f"*:{session_name}"},
            "DateLessThan": {"aws:TokenIssueTime": cutoff.strftime(TIME_FORMAT)},
        },
    }


def _cutoff_of(statement: dict[str, Any]) -> Optional[str]:
    try:
        return statement["Condition"]["DateLessThan"]["aws:TokenIssueTime"]
    except (KeyError, TypeError):
        return None


def _still_needed(statement: dict[str, Any], now: datetime) -> bool:
    """False once every credential the entry could deny has expired anyway."""
    try:
        issued = statement["Condition"]["DateLessThan"]["aws:TokenIssueTime"]
        cutoff = datetime.strptime(issued, TIME_FORMAT).replace(tzinfo=timezone.utc)
    except (KeyError, TypeError, ValueError):
        return True  # not ours, or not understood: never drop what we cannot read
    return cutoff + TOKEN_LIFETIME > now


def merged_statements(
    existing: list[dict[str, Any]], session_name: str, cutoff: datetime, now: Optional[datetime] = None,
) -> list[dict[str, Any]]:
    """The policy's statements with this session's entry replaced and the expired ones dropped."""
    now = now or datetime.now(timezone.utc)
    sid = statement_id(session_name)
    kept = [s for s in existing if s.get("Sid") != sid and _still_needed(s, now)]
    return kept + [revoke_statement(session_name, cutoff)]


def prune_expired(iam: Any, role_name: str, now: Optional[datetime] = None) -> str:
    """
    Drop the entries of the role's CactusRevokedSessions that deny nothing any
    more, and delete the policy when none is left.

    Returns:
        "absent" (no such policy), "unchanged", "pruned" or "deleted".

    Raises:
        ClientError: the policy could not be read, rewritten or deleted.
    """
    now = now or datetime.now(timezone.utc)
    try:
        document = iam.get_role_policy(RoleName=role_name, PolicyName=REVOKE_POLICY_NAME)["PolicyDocument"]
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") == "NoSuchEntity":
            return "absent"
        raise
    if isinstance(document, str):
        document = json.loads(document)
    existing = document.get("Statement") or []
    if isinstance(existing, dict):
        existing = [existing]
    kept = [s for s in existing if _still_needed(s, now)]
    if len(kept) == len(existing):
        return "unchanged"
    if not kept:
        iam.delete_role_policy(RoleName=role_name, PolicyName=REVOKE_POLICY_NAME)
        return "deleted"
    iam.put_role_policy(
        RoleName=role_name, PolicyName=REVOKE_POLICY_NAME,
        PolicyDocument=json.dumps({"Version": "2012-10-17", "Statement": kept}, separators=(",", ":")),
    )
    return "pruned"


def revoke_older_credentials(iam: Any, role_name: str, session_name: str, cutoff: datetime,
                             sleep: Callable[[float], None] = time.sleep) -> None:
    """
    Deny everything to `session_name`'s credentials issued before `cutoff`.

    The policy is read, changed and written whole, so two sessions writing at
    once can each drop the other's entry: the caller holds role_lock against
    the sessions on this computer, and the write is read back, and made again
    (from what is there now) until this session's entry is in it, against the
    ones on other computers.

    Raises:
        RevokeError: the role's inline policy could not be read or written
            (typically AccessDenied: the host principal lacks the IAM actions),
            or this session's entry was not there once written.
    """
    sid, issued = statement_id(session_name), cutoff.strftime(TIME_FORMAT)
    for attempt in range(WRITE_ATTEMPTS):
        if attempt:
            sleep(attempt)
        statements = merged_statements(_read_statements(iam, role_name), session_name, cutoff)
        try:
            iam.put_role_policy(
                RoleName=role_name, PolicyName=REVOKE_POLICY_NAME,
                PolicyDocument=json.dumps({"Version": "2012-10-17", "Statement": statements}, separators=(",", ":")),
            )
        except ClientError as e:
            raise RevokeError(f"cannot write {REVOKE_POLICY_NAME} on role {role_name}: {e}") from e
        if any(st.get("Sid") == sid and _cutoff_of(st) == issued for st in _read_statements(iam, role_name)):
            return
    raise RevokeError(f"{REVOKE_POLICY_NAME} on role {role_name} was written but did not keep this session's entry "
                      f"(another session writing it at the same time)")


def _read_statements(iam: Any, role_name: str) -> list[dict[str, Any]]:
    """The statements of the role's CactusRevokedSessions, [] when there is none (RevokeError if unreadable)."""
    try:
        document = iam.get_role_policy(RoleName=role_name, PolicyName=REVOKE_POLICY_NAME)["PolicyDocument"]
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") != "NoSuchEntity":
            raise RevokeError(f"cannot read {REVOKE_POLICY_NAME} on role {role_name}: {e}") from e
        return []
    if isinstance(document, str):  # boto3 decodes it; a stub may not
        document = json.loads(document)
    existing = document.get("Statement") or []
    return [existing] if isinstance(existing, dict) else existing
