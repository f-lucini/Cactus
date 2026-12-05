"""
Permission requests from the container (Optional O5, design section 4.8).

    container: cactus-perm request  ──▶ sessions/<id>/requests/req-<n>.json   (container: read-write)
    host:      validate, warn, ask Y/A/E/N (E: edit the statements in $EDITOR), scope again
    host:      sessions/<id>/responses/req-<n>.json ──▶ cactus-perm wait     (container: read-only)

A request of type `network` asks for host names instead (egress allowlist):
approving it adds them to the session's proxy, which picks the change up at
once; `a` also keeps them for the workspace's later sessions.

Everything read from `requests/` was written by the agent under review and is
treated as hostile: regular files only, name and size caps, JSON parsed and
re-validated field by field, text stripped of control characters before it
reaches the terminal. The decision is always the user's, and so can be the
policy: `e` opens the statements in the user's editor, the edited text goes
through the same validation as the request, and the diff is shown to the user
and returned to the agent with the answer.
"""

import difflib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .config import EGRESS_HOST_PATTERN
from .credentials import atomic_write, same_file
from .policycheck import AUTHORIZATION_ID_PATTERN


REQUEST_NAME = re.compile(r"^req-(\d{1,20})\.json$")
MAX_REQUEST_BYTES = 64 * 1024
MAX_PENDING = 20
MAX_STATEMENTS = 10
MAX_REASON_CHARS = 2000
MAX_EXPECTED_CALLS = 20
MAX_CALL_CHARS = 500
MAX_JSON_DEPTH = 8

ACTION_PATTERN = re.compile(r"^(\*|[a-zA-Z0-9-]{1,64}:[a-zA-Z0-9*]{1,128})$")
# IAM accepts wildcards in every segment of a resource ARN, region and account
# included (arn:aws:cloudformation:*:123456789012:stackset/name-*:*).
RESOURCE_PATTERN = re.compile(r"^(\*|arn:[a-zA-Z0-9*?-]*:[a-zA-Z0-9*?-]*:[a-zA-Z0-9*?-]*:[0-9*?]*:[^\s]{1,2000})$")
# What an AccessDenied message gives to call GetRequestAuthorizationDetails with (its API's own pattern).
AUTHORIZATION_ID = re.compile(AUTHORIZATION_ID_PATTERN)
REGION_PATTERN = re.compile(r"^[a-z]{2}(-[a-z]+)+-[0-9]{1,2}$")

# (pattern on "service:Action", warning). Warnings inform the user; they never decide.
SENSITIVE_ACTIONS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"^(iam|sts|organizations|sso|sso-admin|identitystore|signin|credentialbroker):", re.I),
     "identity action (IAM/STS/Identity Center, sign-in, credentials)"),
    (re.compile(r"^aws-external-anthropic:(.*Profile|AssumeConsole|.*Key)", re.I),
     "access to Claude Platform on AWS for people or keys"),
    (re.compile(r"^(cloudtrail|config|guardduty|securityhub|access-analyzer):", re.I), "audit or security service"),
    (re.compile(r"^kms:", re.I), "KMS action"),
    (re.compile(r":(Delete|Terminate|Purge|Remove|Revoke|Disable|Stop|Deregister|Disassociate|Detach|Release|"
                r"Unsubscribe)", re.I), "destructive or disruptive action"),
    (re.compile(r":(Put|Delete)Bucket(Policy|Acl|PublicAccessBlock)|:Authorize|^ec2:Modify", re.I), "exposure or configuration change"),
    (re.compile(r"^(ssm:(SendCommand|StartSession)|ecs:ExecuteCommand|codebuild:StartBuild|lambda:(Update|Create)Function.*|lambda:Invoke)", re.I), "code execution"),
]

# `type` of a request: an AWS permission (the default), or hosts to reach.
TYPE_AWS = "aws-policy"
TYPE_NETWORK = "network"
TYPE_GIT_PUSH = "git-push"  # git.clone: a branch of the session's copy, for the user's repository
MAX_HOSTS = 10

STATUS_APPROVED = "approved"
STATUS_DENIED = "denied"
STATUS_REJECTED = "rejected"  # could not be read or applied as sent (too large, unknown profile): send it again
# In the log only (the agent is answered `approved`): a request that only gave permissions back, applied at once.
STATUS_GIVEN_BACK = "given_back"


class RequestError(Exception):
    """
    The request cannot be read or applied as sent: not a JSON object, an unknown
    profile, a statement without Action or Resource. It goes back to the agent
    to be fixed and sent again. Anything merely unusual is a warning for the
    user instead: the user decides, the tool does not.
    """


class EditorError(Exception):
    """The user's editor could not be run; the statements are unchanged."""


@dataclass
class PermissionRequest:
    """A validated `aws-policy` request."""

    id: str
    profile: str
    reason: str
    statements: list[dict[str, Any]]
    expected_calls: list[str] = field(default_factory=list)
    # Ids of permissions granted earlier (request ids, or `saved-<profile>`)
    # the agent no longer needs: taken back when this request is approved.
    remove: list[str] = field(default_factory=list)
    # What was unusual in the request as sent: shown to the user as warnings.
    notes: list[str] = field(default_factory=list)
    # The authorization ID of the AccessDenied behind the request, and the region
    # of the denied call (None: the profile's): read on the host with
    # GetRequestAuthorizationDetails (policycheck.troubleshoot).
    authorization_id: Optional[str] = None
    region: Optional[str] = None
    # True when the host built the statements from that denial (the agent sent none).
    from_denial: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "profile": self.profile, "reason": self.reason,
                "statements": self.statements, "expected_calls": self.expected_calls,
                **({"remove": self.remove} if self.remove else {}),
                **({"authorization_id": self.authorization_id} if self.authorization_id else {}),
                **({"region": self.region} if self.region else {}),
                **({"from_denial": True} if self.from_denial else {})}


@dataclass
class NetworkRequest:
    """A validated `network` request: host names (or `*.domain`) for the session's egress allowlist."""

    id: str
    reason: str
    hosts: list[str]
    expected_calls: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "type": TYPE_NETWORK, "reason": self.reason, "hosts": self.hosts,
                "expected_calls": self.expected_calls}


@dataclass
class PushRequest:
    """A validated `git-push` request: a branch of the session's copy (git.clone)."""

    id: str
    reason: str
    branch: str
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "type": TYPE_GIT_PUSH, "reason": self.reason, "branch": self.branch}


def request_type(data: Any) -> str:
    """The `type` a request names; anything unreadable is left to the AWS parser to reject."""
    if isinstance(data, dict) and data.get("type") in (TYPE_NETWORK, TYPE_GIT_PUSH):
        return data["type"]
    return TYPE_AWS


@dataclass
class Incoming:
    """One file found in the requests directory: parsed JSON, or why it could not be."""

    id: str
    path: Path
    data: Any = None
    error: Optional[str] = None


# --- the channel ------------------------------------------------------------


class RequestChannel:
    """Reads `requests/` defensively, writes `responses/` atomically, logs everything."""

    def __init__(self, requests_dir: Path, responses_dir: Path, log_file: Path):
        self.requests_dir = requests_dir
        self.responses_dir = responses_dir
        self.log_file = log_file
        self._seen: set[str] = set()
        self._warned: set[str] = set()

    def pending(self) -> list[Incoming]:
        """
        The requests to handle, oldest id first. Regular files named
        req-<n>.json only; symlinks, `.tmp` files and anything else are
        ignored (a bad name is mentioned once). Duplicates of an id already
        answered are deleted unread.
        """
        try:
            names = sorted(os.listdir(self.requests_dir))
        except OSError:
            return []
        found: list[Incoming] = []
        for name in names:
            match = REQUEST_NAME.match(name)
            if not match:
                if not name.endswith(".tmp") and name not in self._warned:
                    self._warned.add(name)
                    print(f"\nPermission requests: ignoring {name!r} (not a req-<n>.json file)")
                continue
            request_id = match.group(1)
            path = self.requests_dir / name
            if request_id in self._seen:
                _unlink(path)
                continue
            if len(found) >= MAX_PENDING:
                break
            found.append(self._read(request_id, path))
        return found

    @staticmethod
    def _read(request_id: str, path: Path) -> Incoming:
        try:
            st = os.lstat(path)
            if not stat.S_ISREG(st.st_mode):
                return Incoming(request_id, path, error="not a regular file")
            if st.st_size > MAX_REQUEST_BYTES:
                return Incoming(request_id, path, error=f"larger than {MAX_REQUEST_BYTES} bytes")
            # No symlink, and no blocking on a FIFO swapped in after the lstat;
            # what was opened is checked again on the descriptor itself.
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
            with os.fdopen(fd, "rb") as f:
                # Windows has no O_NOFOLLOW: what was opened must be what lstat saw.
                if not same_file(st, os.fstat(f.fileno())):
                    return Incoming(request_id, path, error="not a regular file")
                raw = f.read(MAX_REQUEST_BYTES + 1)
        except OSError as e:
            return Incoming(request_id, path, error=f"cannot read: {e.strerror}")
        if len(raw) > MAX_REQUEST_BYTES:
            return Incoming(request_id, path, error=f"larger than {MAX_REQUEST_BYTES} bytes")
        try:
            return Incoming(request_id, path, data=json.loads(raw.decode("utf-8")))
        except (ValueError, UnicodeDecodeError, RecursionError) as e:  # RecursionError: "[[[[..." nested too deep
            return Incoming(request_id, path, error=f"not valid JSON: {'nested too deeply' if isinstance(e, RecursionError) else e}")

    def respond(self, request_id: str, status: str, message: str, extra: Optional[dict[str, Any]] = None) -> None:
        """Answer the container and forget the request file. `extra` adds fields (the granted statements, a diff)."""
        self._seen.add(request_id)
        answer = {"id": request_id, "status": status, "message": message}
        answer.update(extra or {})
        atomic_write(
            self.responses_dir / f"req-{request_id}.json",
            json.dumps(answer, indent=2),
            0o600,  # the container user is mapped to the host user, like the credential files
        )
        _unlink(self.requests_dir / f"req-{request_id}.json")

    def log(self, request_id: str, status: str, message: str,
            request: Optional["PermissionRequest | NetworkRequest | PushRequest"] = None,
            warnings: Optional[list[str]] = None, answer: Optional[str] = None, extra: Optional[dict[str, Any]] = None) -> None:
        entry: dict[str, Any] = {
            "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "id": request_id,
            "status": status,
            "answer": answer,
            "message": message,
            "warnings": warnings or [],
            "request": request.to_dict() if request else None,
        }
        entry.update(extra or {})
        with open(self.log_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        try:
            self.log_file.chmod(0o600)
        except OSError:
            pass


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def read_log(log_file: Path) -> list[dict[str, Any]]:
    """The entries of permission-requests.jsonl, for the activity report."""
    if not log_file.is_file() or log_file.is_symlink():
        return []
    entries = []
    for line in log_file.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries


# --- validation -------------------------------------------------------------


GRANT_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,80}$")


def parse_request(request_id: str, data: Any, profiles: list[str]) -> PermissionRequest:
    """
    Turn untrusted JSON into a PermissionRequest.

    Only what makes a request impossible to read or apply raises (see
    RequestError). Everything else - a Deny or NotAction statement, a key a
    session policy cannot hold, an action or ARN that does not look right, a
    missing reason - is kept or dropped as described in `notes`, which the user
    sees as warnings before deciding.
    """
    if not isinstance(data, dict):
        raise RequestError("the request must be a JSON object")
    _check_depth(data, 0)
    notes: list[str] = []
    unknown = sorted(set(data) - {"profile", "reason", "statements", "expected_calls", "type", "remove",
                                  "authorization_id", "region"})
    if unknown:
        notes.append(f"fields ignored: {_named(unknown)}")
    if data.get("type", TYPE_AWS) != TYPE_AWS:
        raise RequestError(f"'type' must be {TYPE_AWS!r} (an AWS permission, the default), {TYPE_NETWORK!r} "
                           f"(hosts to reach) or {TYPE_GIT_PUSH!r} (a branch to push, in git clone mode)")

    profile = data.get("profile")
    if profile is None and len(profiles) == 1:
        profile = profiles[0]
    if not isinstance(profile, str) or profile not in profiles:
        raise RequestError(f"'profile' must be one of the session profiles: {', '.join(profiles)}")

    reason = data.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        notes.append("no reason given")
        reason = "(no reason given)"
    elif len(reason) > MAX_REASON_CHARS:
        notes.append(f"the reason was cut to {MAX_REASON_CHARS} characters")
        reason = reason[:MAX_REASON_CHARS]

    remove = data.get("remove") or []
    if isinstance(remove, (str, int)):
        remove = [remove]
    if not isinstance(remove, list) or not all(isinstance(r, (str, int)) and GRANT_ID_PATTERN.match(str(r)) for r in remove):
        raise RequestError("'remove' must list the ids of permissions granted earlier (request ids)")
    remove = list(dict.fromkeys(str(r) for r in remove))

    authorization_id = data.get("authorization_id")
    if authorization_id is not None and not (isinstance(authorization_id, str)
                                             and AUTHORIZATION_ID.fullmatch(authorization_id)):
        notes.append("authorization_id ignored: not the ID an AccessDenied message gives (lower-case letters and digits)")
        authorization_id = None
    region = data.get("region")
    if region is not None and not (isinstance(region, str) and REGION_PATTERN.fullmatch(region)):
        notes.append("region ignored: not an AWS region name")
        region = None

    clean = parse_statements(data.get("statements"), request_id, notes,
                             allow_empty=bool(remove) or authorization_id is not None)

    calls = data.get("expected_calls", [])
    if isinstance(calls, str):
        calls = [calls]
    if not isinstance(calls, list) or not all(isinstance(c, str) for c in calls):
        notes.append("expected_calls ignored: not a list of strings")
        calls = []
    if len(calls) > MAX_EXPECTED_CALLS or any(len(c) > MAX_CALL_CHARS for c in calls):
        notes.append(f"expected_calls cut to {MAX_EXPECTED_CALLS} of {MAX_CALL_CHARS} characters each")
        calls = [c[:MAX_CALL_CHARS] for c in calls[:MAX_EXPECTED_CALLS]]

    return PermissionRequest(
        id=request_id,
        profile=profile,
        reason=clean_text(reason),
        statements=clean,
        expected_calls=[clean_text(c) for c in calls],
        remove=remove,
        notes=notes,
        authorization_id=authorization_id,
        region=region,
    )


def parse_network_request(request_id: str, data: Any) -> NetworkRequest:
    """
    Turn an untrusted `network` request into a NetworkRequest: up to
    MAX_HOSTS host names or `*.domain` patterns, the form `egress.allow`
    takes (no scheme, port or path: the proxy allows HTTPS on 443 only).
    """
    if not isinstance(data, dict):
        raise RequestError("the request must be a JSON object")
    _check_depth(data, 0)
    notes: list[str] = []
    unknown = sorted(set(data) - {"type", "reason", "hosts", "expected_calls"})
    if unknown:
        notes.append(f"fields ignored: {_named(unknown)}")
    hosts = data.get("hosts")
    if isinstance(hosts, str):
        hosts = [hosts]
    if not isinstance(hosts, list) or not hosts or not all(isinstance(h, str) for h in hosts):
        raise RequestError("'hosts' must be a non-empty list of host names (example.com, *.example.com)")
    if len(hosts) > MAX_HOSTS:
        raise RequestError(f"at most {MAX_HOSTS} hosts per request")
    bad = [h for h in hosts if not EGRESS_HOST_PATTERN.match(h.lower())]
    if bad:
        raise RequestError(f"{clean_text(bad[0])[:100]!r} is not a host name or *.domain "
                           "(no scheme, port or path: HTTPS on port 443 is what the proxy allows)")
    reason = data.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        notes.append("no reason given")
        reason = "(no reason given)"
    calls = data.get("expected_calls", [])
    if isinstance(calls, str):
        calls = [calls]
    if not isinstance(calls, list) or not all(isinstance(c, str) for c in calls):
        notes.append("expected_calls ignored: not a list of strings")
        calls = []
    return NetworkRequest(
        id=request_id,
        reason=clean_text(reason[:MAX_REASON_CHARS]),
        hosts=list(dict.fromkeys(h.lower() for h in hosts)),
        expected_calls=[clean_text(c[:MAX_CALL_CHARS]) for c in calls[:MAX_EXPECTED_CALLS]],
        notes=notes,
    )


def parse_push_request(request_id: str, data: Any) -> PushRequest:
    """Turn an untrusted `git-push` request into a PushRequest: one branch name, and why."""
    if not isinstance(data, dict):
        raise RequestError("the request must be a JSON object")
    _check_depth(data, 0)
    notes: list[str] = []
    unknown = sorted(set(data) - {"type", "reason", "branch"})
    if unknown:
        notes.append(f"fields ignored: {_named(unknown)}")
    branch = data.get("branch")
    if not isinstance(branch, str) or not branch:
        raise RequestError("'branch' must name the branch of your copy to push")
    reason = data.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        notes.append("no reason given")
        reason = "(no reason given)"
    return PushRequest(id=request_id, reason=clean_text(reason[:MAX_REASON_CHARS]), branch=branch[:200], notes=notes)


def format_push_request(request: PushRequest, target: str, commits: list[str], stat: str, diff: str,
                        truncated: bool, incoming_ref: str) -> str:
    """What the user sees before answering a `git-push` request: the commits, the files, the diff."""
    bar = "=" * 60
    out = [
        "",
        bar,
        f"PUSH REQUEST {request.id}  (branch {clean_text(request.branch)} -> your repository, {target})",
        bar,
        "Reason:",
        *(f"  {line}" for line in request.reason.splitlines()),
        f"Commits ({len(commits)}):",
        *([f"  {clean_text(c)[:200]}" for c in commits] or ["  (none: the branch is where it was)"]),
        "Files:",
        *(f"  {_printable(line)}" for line in stat.splitlines()),
        "Diff:",
        *(_printable(line) for line in diff.splitlines()),
    ]
    if truncated:
        out.append(f"  ... (cut: the whole diff is `git diff <base> {incoming_ref}` in your repository)")
    out += ["Warnings:", *(f"  ! {clean_line(w)}" for w in request.notes)] if request.notes else []
    return "\n".join(out)


def _printable(line: str) -> str:
    """A line the agent wrote (its diff), for the terminal: no control characters, indentation kept."""
    return "".join(ch if ch.isprintable() else " " for ch in line)[:500]


PUSH_PROMPT = "Push it to your repository? [y] yes  [N] no: "


def ask_push(prompt_input=input) -> str:
    """'session' (push it), 'deny' or 'no-terminal'."""
    try:
        answer = prompt_input(PUSH_PROMPT).strip().lower()
    except EOFError:
        return "no-terminal"
    return "session" if answer in ("y", "yes", "a", "always") else "deny"


def check_network_request(request: NetworkRequest) -> list[str]:
    """Deterministic warnings for the user about the hosts asked for. They never decide."""
    warnings = list(request.notes)
    for host in request.hosts:
        if host.startswith("*."):
            warnings.append(f"{host}: a wildcard, every host under {host[2:]}")
    warnings.append("an allowed host is a way out for data as well as in: approve the hosts the task needs, "
                    "and only services you trust with what the session can read")
    return warnings


def parse_statements(statements: Any, request_id: str, notes: Optional[list[str]] = None,
                     allow_empty: bool = False) -> list[dict[str, Any]]:
    """
    The `statements` of a request, or the text the user edited them into:
    the same rules either way, up to MAX_STATEMENTS, with stable Sids. What is
    unusual lands in `notes` (warnings for the user) rather than failing.
    """
    notes = notes if notes is not None else []
    if statements is None and allow_empty:
        return []
    if isinstance(statements, dict):
        statements = [statements]
    if not isinstance(statements, list) or (not statements and not allow_empty):
        raise RequestError("'statements' must be a non-empty list of statements (or use 'remove' alone)")
    if len(statements) > MAX_STATEMENTS:
        raise RequestError(f"at most {MAX_STATEMENTS} statements per request")
    return [_parse_statement(s, i, request_id, notes) for i, s in enumerate(statements)]


def _parse_statement(statement: Any, index: int, request_id: str, notes: list[str]) -> dict[str, Any]:
    where = f"statements[{index}]"
    if not isinstance(statement, dict):
        raise RequestError(f"{where} must be an object")
    effect = statement.get("Effect")
    if effect not in ("Allow", "Deny"):
        raise RequestError(f"{where}: Effect must be Allow or Deny")
    if effect == "Deny":
        notes.append(f"{where} is a Deny: it only takes access away")
    dropped = sorted(set(statement) - {"Sid", "Effect", "Action", "NotAction", "Resource", "NotResource", "Condition"})
    if dropped:
        notes.append(f"{where}: {_named(dropped)} dropped (not valid in a session policy)")
    clean: dict[str, Any] = {
        # A stable, unique Sid ties the statement to the request in meta.json and the log.
        "Sid": f"Grant{request_id}" + (f"S{index}" if index else ""),
        "Effect": effect,
    }
    for positive, negative, pattern, what in (("Action", "NotAction", ACTION_PATTERN, "an IAM action (service:Name)"),
                                              ("Resource", "NotResource", RESOURCE_PATTERN, "an ARN or *")):
        key = positive if positive in statement else negative if negative in statement else None
        if key is None or (positive in statement and negative in statement):
            raise RequestError(f"{where} needs exactly one of {positive} or {negative}")
        values = _string_list(statement[key], f"{where}.{key}")
        if key == negative and effect == "Allow":
            notes.append(f"{where}: Allow with {negative} grants everything EXCEPT what it lists")
        odd = [v for v in values if not pattern.match(v)]
        if odd:
            notes.append(f"{where}.{key}: {_named(odd, 3)} does not look like {what}; AWS may refuse the policy")
        clean[key] = values
    condition = statement.get("Condition")
    if condition is not None:
        # Dropping a condition would widen the grant: never done silently.
        if not isinstance(condition, dict) or not condition:
            raise RequestError(f"{where}.Condition must be a non-empty object")
        clean["Condition"] = condition
    return clean


def statement_actions(statement: dict[str, Any]) -> list[str]:
    """Action or NotAction, whichever the statement has."""
    return list(statement.get("Action") or statement.get("NotAction") or [])


def statement_resources(statement: dict[str, Any]) -> list[str]:
    return list(statement.get("Resource") or statement.get("NotResource") or [])


def _string_list(value: Any, where: str) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not value or not all(isinstance(v, str) and v for v in value):
        raise RequestError(f"{where} must be a string or a non-empty list of strings")
    return value


def _check_depth(value: Any, depth: int) -> None:
    if depth > MAX_JSON_DEPTH:
        raise RequestError("the request is nested too deeply")
    if isinstance(value, dict):
        for v in value.values():
            _check_depth(v, depth + 1)
    elif isinstance(value, list):
        for v in value:
            _check_depth(v, depth + 1)


def clean_text(text: str) -> str:
    """Agent-written text goes to the terminal: no escape sequences, no control characters."""
    return "".join(ch if ch.isprintable() or ch == "\n" else " " for ch in text).strip()


def clean_line(text: str) -> str:
    """As `clean_text`, on one line: a warning or a list item cannot start a line of its own making."""
    return clean_text(text).replace("\n", " ")


def _named(values: list[str], limit: int = 5) -> str:
    """
    Names the agent wrote (a JSON key, an action, an ARN), quoted in a
    warning: they reach the terminal just before the question, so they are
    cleaned as the reason is, and neither long nor many.
    """
    shown = ", ".join(clean_line(str(v))[:200] for v in values[:limit])
    return shown + (f" and {len(values) - limit} more" if len(values) > limit else "")


# --- checks -----------------------------------------------------------------


def check_request(request: PermissionRequest) -> list[str]:
    """Deterministic warnings for the user. They inform the decision, they never make it."""
    warnings: list[str] = list(request.notes)
    for i, statement in enumerate(request.statements):
        if statement.get("Effect") == "Deny":
            continue
        where = f"statement {i + 1}"
        has_condition = "Condition" in statement
        actions, resources = statement_actions(statement), statement_resources(statement)
        if any(a == "*" or a.endswith(":*") for a in actions):
            warnings.append(f"{where}: wildcard action" + ("" if has_condition else " without a condition"))
        elif any("*" in a for a in actions):
            warnings.append(f"{where}: partial wildcard in an action")
        if any(r == "*" for r in resources) and not has_condition:
            warnings.append(f"{where}: Resource * without a condition")
        for action in actions:
            for pattern, why in SENSITIVE_ACTIONS:
                if pattern.search(action):
                    warnings.append(f"{where}: {_named([action])}: {why}")
                    break
    if request.statements and not request.expected_calls:
        warnings.append("no expected_calls listed: the scope cannot be compared with what the agent intends to run")
    return warnings


# --- terminal ---------------------------------------------------------------


def format_request(request: PermissionRequest, account_id: str, warnings: list[str], inline_chars: int,
                   inline_max: int, analyzer_lines: Optional[list[str]] = None,
                   removing: Optional[list[str]] = None) -> str:
    """What the user sees before answering: the complete request, nothing summarised away."""
    bar = "=" * 60
    out = [
        "",
        bar,
        f"PERMISSION REQUEST {request.id}  (profile {request.profile}, account {account_id})",
        bar,
        "Reason:",
        *(f"  {line}" for line in request.reason.splitlines()),
        "Expected calls:",
        *([f"  - {clean_line(c)}" for c in request.expected_calls] or ["  (none listed)"]),
    ]
    if removing:
        out += ["Permissions granted earlier that the agent gives back (taken away, new credentials issued at once):",
                *(f"  - {line}" for line in removing)]
    if request.statements:
        out += ["Statements to add to the session policy (never beyond your own permissions):",
                json.dumps(request.statements, indent=2, ensure_ascii=True)]
    out.append(f"Session policy after approval: {inline_chars}/{inline_max} characters.")
    if warnings:
        out += ["Warnings:", *(f"  ! {clean_line(w)}" for w in warnings)]
    if analyzer_lines:
        out += ["IAM Access Analyzer:", *(f"  * {line}" for line in analyzer_lines)]
    return "\n".join(out)


FIX_PROMPT = ("IAM Access Analyzer can correct the statements above. Apply the fix before you decide? "
              "[y] yes  [N] no, keep the request as sent: ")


def ask_fix(prompt_input=input) -> bool:
    """Whether to apply Access Analyzer's automatic fix. Anything unclear is a no."""
    try:
        return prompt_input(FIX_PROMPT).strip().lower() in ("y", "yes")
    except EOFError:
        return False


PROMPT = "Grant it? [y] yes, this session  [a] always on this workspace  [e] edit the statements first  [N] no: "


def ask(prompt_input=input) -> str:
    """'session', 'always', 'edit', 'deny' or 'no-terminal'. Anything unclear is a deny."""
    try:
        answer = prompt_input(PROMPT).strip().lower()
    except EOFError:
        return "no-terminal"
    return {"y": "session", "yes": "session", "a": "always", "always": "always", "e": "edit", "edit": "edit"}.get(answer, "deny")


def format_network_request(request: NetworkRequest, warnings: list[str]) -> str:
    """What the user sees before answering a `network` request."""
    bar = "=" * 60
    out = [
        "",
        bar,
        f"NETWORK REQUEST {request.id}  (egress allowlist, HTTPS on port 443)",
        bar,
        "Reason:",
        *(f"  {line}" for line in request.reason.splitlines()),
        "Expected calls:",
        *([f"  - {clean_line(c)}" for c in request.expected_calls] or ["  (none listed)"]),
        "Hosts to allow:",
        *(f"  - {h}" for h in request.hosts),
    ]
    if warnings:
        out += ["Warnings:", *(f"  ! {clean_line(w)}" for w in warnings)]
    return "\n".join(out)


NETWORK_PROMPT = "Allow these hosts? [y] yes, this session  [a] always on this workspace  [N] no: "


def ask_network(prompt_input=input) -> str:
    """'session', 'always', 'deny' or 'no-terminal', as `ask`; there is nothing to edit."""
    try:
        answer = prompt_input(NETWORK_PROMPT).strip().lower()
    except EOFError:
        return "no-terminal"
    return {"y": "session", "yes": "session", "a": "always", "always": "always"}.get(answer, "deny")


# --- editing ----------------------------------------------------------------
#
# `e` opens the statements in the user's editor. The file is the user's own
# text and is validated exactly like the agent's request (Allow statements
# only, same caps, Sids regenerated), so an edit can only produce what a
# request could. Nothing else in the request is editable: the reason and the
# expected calls are the agent's words and stay on record as such.

FALLBACK_EDITORS = ("nano", "vi")


@dataclass
class EditOutcome:
    """What came back from the editor: a new request, nothing, or a problem."""

    request: Optional[PermissionRequest] = None
    error: Optional[str] = None  # the edit was not accepted; the statements are unchanged

    @property
    def changed(self) -> bool:
        return self.request is not None


def editor_command(preferred: Optional[str] = None) -> list[str]:
    """
    The configured `editor`, else $VISUAL, else $EDITOR, else the first of
    FALLBACK_EDITORS on PATH. `preferred` is the tool's `editor` config value.
    """
    for value in (preferred, os.environ.get("VISUAL", ""), os.environ.get("EDITOR", "")):
        if value and value.strip():
            argv = shlex.split(value)
            if argv:
                return argv
    for name in FALLBACK_EDITORS:
        if shutil.which(name):
            return [name]
    raise EditorError(f"no editor found: set `editor` in the config, $EDITOR, or install {' or '.join(FALLBACK_EDITORS)}")


def run_editor(path: Path, preferred: Optional[str] = None) -> None:
    """Open `path` in the user's editor on this terminal and wait until it is closed."""
    argv = editor_command(preferred)
    if not sys.stdin.isatty():
        raise EditorError("no terminal to open an editor on")
    try:
        result = subprocess.run([*argv, str(path)])
    except OSError as e:
        raise EditorError(f"cannot run {argv[0]}: {e.strerror or e}") from e
    if result.returncode != 0:
        raise EditorError(f"{argv[0]} exited with status {result.returncode}")


def pretty_statements(statements: list[dict[str, Any]]) -> str:
    return json.dumps(statements, indent=2, ensure_ascii=True)


def edit_statements(request: PermissionRequest, open_editor: Optional[Callable[[Path], None]] = None) -> EditOutcome:
    """
    Let the user rewrite the statements of `request` in their editor.

    The statements are written pretty-printed to a private temporary file
    (mode 0600, deleted afterwards), the editor runs on it, and the result is
    parsed and validated like a request. An empty file, or one whose
    statements come back equal, means no change.

    Args:
        open_editor: runs the editor on a path and returns when it is closed
            (tests inject one); default `run_editor`.
    """
    open_editor = open_editor or run_editor
    with tempfile.TemporaryDirectory(prefix="cactus-perm-") as directory:
        path = Path(directory) / f"req-{request.id}-statements.json"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(pretty_statements(request.statements) + "\n")
        try:
            open_editor(path)
        except EditorError as e:
            return EditOutcome(error=str(e))
        try:
            if os.lstat(path).st_size > MAX_REQUEST_BYTES:
                return EditOutcome(error=f"the edited file is larger than {MAX_REQUEST_BYTES} bytes")
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            return EditOutcome(error=f"cannot read the edited file: {e}")
    if not text.strip():
        return EditOutcome()
    try:
        data = json.loads(text)
        _check_depth(data, 0)
        statements = parse_statements(data, request.id)
    except ValueError as e:  # json.JSONDecodeError is a ValueError
        return EditOutcome(error=f"not valid JSON: {e}")
    except RequestError as e:
        return EditOutcome(error=str(e))
    if statements == request.statements:
        return EditOutcome()
    return EditOutcome(request=replace(request, statements=statements))


def statements_diff(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> str:
    """Unified diff of two statement lists as the user saw them; empty when they are equal."""
    if before == after:
        return ""
    lines = difflib.unified_diff(
        pretty_statements(before).splitlines(), pretty_statements(after).splitlines(),
        fromfile="requested", tofile="edited-by-user", lineterm="", n=2,
    )
    return "\n".join(lines)
