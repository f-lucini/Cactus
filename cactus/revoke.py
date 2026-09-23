"""
Revoke the credentials a session already holds.

Re-assuming the role with a narrower policy gives the container new
credentials, but the old ones stay valid until they expire (up to an hour):
anyone who copied them keeps the permission that was just removed. STS has no
call to invalidate a session, so this uses the mechanism behind the IAM
console's "Revoke active sessions": a Deny on the role for credentials issued
before a point in time (`aws:TokenIssueTime`).

Unlike the console's version, the deny is scoped to one session: `aws:userid`
of a role session is `<role id>:<session name>`, and the session name is
`claude-<session-id>`, so other sessions of the same role - other users, other
workspaces - are not touched. Credentials issued after the cutoff (the ones
the session was just given) are not touched either.

All the entries live in one inline policy on the role, CactusRevokedSessions.
Role chaining caps a session at one hour, so an entry older than that denies
nothing any more; each write drops those, which keeps the policy small without
a cleanup job.

The host principal needs iam:GetRolePolicy and iam:PutRolePolicy on the role
(see docs/SETUP.md).
"""

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from botocore.exceptions import ClientError

REVOKE_POLICY_NAME = "CactusRevokedSessions"
# Role chaining caps a session at one hour; a few minutes of margin for clock skew.
TOKEN_LIFETIME = timedelta(hours=1, minutes=5)
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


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


def revoke_older_credentials(iam: Any, role_name: str, session_name: str, cutoff: datetime) -> None:
    """
    Deny everything to `session_name`'s credentials issued before `cutoff`.

    Raises:
        RevokeError: the role's inline policy could not be read or written
            (typically AccessDenied: the host principal lacks the IAM actions).
    """
    try:
        document = iam.get_role_policy(RoleName=role_name, PolicyName=REVOKE_POLICY_NAME)["PolicyDocument"]
        if isinstance(document, str):  # boto3 decodes it; a stub may not
            document = json.loads(document)
        existing = document.get("Statement") or []
        if isinstance(existing, dict):
            existing = [existing]
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") != "NoSuchEntity":
            raise RevokeError(f"cannot read {REVOKE_POLICY_NAME} on role {role_name}: {e}") from e
        existing = []

    statements = merged_statements(existing, session_name, cutoff)
    try:
        iam.put_role_policy(
            RoleName=role_name, PolicyName=REVOKE_POLICY_NAME,
            PolicyDocument=json.dumps({"Version": "2012-10-17", "Statement": statements}, separators=(",", ":")),
        )
    except ClientError as e:
        raise RevokeError(f"cannot write {REVOKE_POLICY_NAME} on role {role_name}: {e}") from e
