"""
Permission requests from the container (Optional O5, design section 4.8).

    container: claude-perm request  ──▶ sessions/<id>/requests/req-<n>.json   (container: read-write)
    host:      validate, warn, ask Y/N/A, AssumeRole again
    host:      sessions/<id>/responses/req-<n>.json ──▶ claude-perm wait     (container: read-only)

Everything read from `requests/` was written by the agent under review and is
treated as hostile: regular files only, name and size caps, JSON parsed and
re-validated field by field, text stripped of control characters before it
reaches the terminal. The decision is always the user's.
"""

import json
import os
import re
import stat
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .credentials import atomic_write


REQUEST_NAME = re.compile(r"^req-(\d{1,20})\.json$")
MAX_REQUEST_BYTES = 64 * 1024
MAX_PENDING = 20
MAX_STATEMENTS = 10
MAX_REASON_CHARS = 2000
MAX_EXPECTED_CALLS = 20
MAX_CALL_CHARS = 500
MAX_JSON_DEPTH = 8

ACTION_PATTERN = re.compile(r"^(\*|[a-zA-Z0-9-]{1,64}:[a-zA-Z0-9*]{1,128})$")
RESOURCE_PATTERN = re.compile(r"^(\*|arn:[a-zA-Z0-9-]*:[a-zA-Z0-9-]*:[a-zA-Z0-9-]*:[0-9]*:[^\s]{1,2000})$")

# (pattern on "service:Action", warning). Warnings inform the user; they never decide.
SENSITIVE_ACTIONS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"^(iam|sts|organizations|sso|sso-admin|identitystore):", re.I), "identity action (IAM/STS/Identity Center)"),
    (re.compile(r"^(cloudtrail|config|guardduty|securityhub|access-analyzer):", re.I), "audit or security service"),
    (re.compile(r"^kms:", re.I), "KMS action"),
    (re.compile(r":(Delete|Terminate|Purge|Remove|Revoke|Disable|Stop|Deregister)", re.I), "destructive or disruptive action"),
    (re.compile(r":(Put|Delete)Bucket(Policy|Acl|PublicAccessBlock)|:Authorize|^ec2:Modify", re.I), "exposure or configuration change"),
    (re.compile(r"^(ssm:(SendCommand|StartSession)|ecs:ExecuteCommand|codebuild:StartBuild|lambda:(Update|Create)Function.*|lambda:Invoke)", re.I), "code execution"),
]

STATUS_APPROVED = "approved"
STATUS_DENIED = "denied"
STATUS_REJECTED = "rejected"  # malformed, oversize, unknown profile, too large a policy: never reached the user


class RequestError(Exception):
    """The request is malformed. It is rejected without asking the user."""


@dataclass
class PermissionRequest:
    """A validated `aws-policy` request."""

    id: str
    profile: str
    reason: str
    statements: list[dict[str, Any]]
    expected_calls: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "profile": self.profile, "reason": self.reason,
                "statements": self.statements, "expected_calls": self.expected_calls}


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
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(fd, "rb") as f:
                raw = f.read(MAX_REQUEST_BYTES + 1)
        except OSError as e:
            return Incoming(request_id, path, error=f"cannot read: {e.strerror}")
        if len(raw) > MAX_REQUEST_BYTES:
            return Incoming(request_id, path, error=f"larger than {MAX_REQUEST_BYTES} bytes")
        try:
            return Incoming(request_id, path, data=json.loads(raw.decode("utf-8")))
        except (ValueError, UnicodeDecodeError) as e:
            return Incoming(request_id, path, error=f"not valid JSON: {e}")

    def respond(self, request_id: str, status: str, message: str) -> None:
        """Answer the container and forget the request file."""
        self._seen.add(request_id)
        atomic_write(
            self.responses_dir / f"req-{request_id}.json",
            json.dumps({"id": request_id, "status": status, "message": message}, indent=2),
            0o600,  # the container user is mapped to the host user, like the credential files
        )
        _unlink(self.requests_dir / f"req-{request_id}.json")

    def log(self, request_id: str, status: str, message: str, request: Optional[PermissionRequest] = None,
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


def parse_request(request_id: str, data: Any, profiles: list[str]) -> PermissionRequest:
    """
    Turn untrusted JSON into a PermissionRequest.

    Raises:
        RequestError: anything unexpected. Allow statements with Action and
            Resource only: NotAction, NotResource, Principal and Deny are not
            accepted, so what the user approves is exactly what is added.
    """
    if not isinstance(data, dict):
        raise RequestError("the request must be a JSON object")
    _check_depth(data, 0)
    unknown = sorted(set(data) - {"profile", "reason", "statements", "expected_calls", "type"})
    if unknown:
        raise RequestError(f"unknown fields: {', '.join(unknown)}")
    if data.get("type", "aws-policy") != "aws-policy":
        raise RequestError("only requests of type 'aws-policy' are supported")

    profile = data.get("profile")
    if profile is None and len(profiles) == 1:
        profile = profiles[0]
    if not isinstance(profile, str) or profile not in profiles:
        raise RequestError(f"'profile' must be one of the session profiles: {', '.join(profiles)}")

    reason = data.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise RequestError("'reason' must be a non-empty string")
    if len(reason) > MAX_REASON_CHARS:
        raise RequestError(f"'reason' is longer than {MAX_REASON_CHARS} characters")

    statements = data.get("statements")
    if isinstance(statements, dict):
        statements = [statements]
    if not isinstance(statements, list) or not statements:
        raise RequestError("'statements' must be a non-empty list of Allow statements")
    if len(statements) > MAX_STATEMENTS:
        raise RequestError(f"at most {MAX_STATEMENTS} statements per request")
    clean = [_parse_statement(s, i, request_id) for i, s in enumerate(statements)]

    calls = data.get("expected_calls", [])
    if isinstance(calls, str):
        calls = [calls]
    if not isinstance(calls, list) or not all(isinstance(c, str) for c in calls):
        raise RequestError("'expected_calls' must be a list of strings")
    if len(calls) > MAX_EXPECTED_CALLS or any(len(c) > MAX_CALL_CHARS for c in calls):
        raise RequestError(f"at most {MAX_EXPECTED_CALLS} expected calls of {MAX_CALL_CHARS} characters each")

    return PermissionRequest(
        id=request_id,
        profile=profile,
        reason=clean_text(reason),
        statements=clean,
        expected_calls=[clean_text(c) for c in calls],
    )


def _parse_statement(statement: Any, index: int, request_id: str) -> dict[str, Any]:
    where = f"statements[{index}]"
    if not isinstance(statement, dict):
        raise RequestError(f"{where} must be an object")
    unknown = sorted(set(statement) - {"Sid", "Effect", "Action", "Resource", "Condition"})
    if unknown:
        raise RequestError(f"{where}: {', '.join(unknown)} not allowed (only Effect, Action, Resource, Condition)")
    if statement.get("Effect") != "Allow":
        raise RequestError(f"{where}: Effect must be Allow")
    actions = _string_list(statement.get("Action"), f"{where}.Action")
    for action in actions:
        if not ACTION_PATTERN.match(action):
            raise RequestError(f"{where}.Action: {action!r} is not an IAM action (service:Name)")
    resources = _string_list(statement.get("Resource"), f"{where}.Resource")
    for resource in resources:
        if not RESOURCE_PATTERN.match(resource):
            raise RequestError(f"{where}.Resource: {resource!r} is not an ARN or *")
    clean: dict[str, Any] = {
        # A stable, unique Sid ties the statement to the request in meta.json and the log.
        "Sid": f"Grant{request_id}" + (f"S{index}" if index else ""),
        "Effect": "Allow",
        "Action": actions,
        "Resource": resources,
    }
    condition = statement.get("Condition")
    if condition is not None:
        if not isinstance(condition, dict) or not condition:
            raise RequestError(f"{where}.Condition must be a non-empty object")
        clean["Condition"] = condition
    return clean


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


# --- checks -----------------------------------------------------------------


def check_request(request: PermissionRequest) -> list[str]:
    """Deterministic warnings for the user. They inform the decision, they never make it."""
    warnings: list[str] = []
    for i, statement in enumerate(request.statements):
        where = f"statement {i + 1}"
        has_condition = "Condition" in statement
        if any(a == "*" or a.endswith(":*") for a in statement["Action"]):
            warnings.append(f"{where}: wildcard action" + ("" if has_condition else " without a condition"))
        elif any("*" in a for a in statement["Action"]):
            warnings.append(f"{where}: partial wildcard in an action")
        if any(r == "*" for r in statement["Resource"]) and not has_condition:
            warnings.append(f"{where}: Resource * without a condition")
        for action in statement["Action"]:
            for pattern, why in SENSITIVE_ACTIONS:
                if pattern.search(action):
                    warnings.append(f"{where}: {action}: {why}")
                    break
    if not request.expected_calls:
        warnings.append("no expected_calls listed: the scope cannot be compared with what the agent intends to run")
    return warnings


# --- terminal ---------------------------------------------------------------


def format_request(request: PermissionRequest, account_id: str, warnings: list[str], inline_chars: int, inline_max: int) -> str:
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
        *([f"  - {c}" for c in request.expected_calls] or ["  (none listed)"]),
        "Statements to add to the inline session policy (within the role's ceiling):",
        json.dumps(request.statements, indent=2, ensure_ascii=True),
        f"Inline session policy after approval: {inline_chars}/{inline_max} characters.",
    ]
    if warnings:
        out += ["Warnings:", *(f"  ! {w}" for w in warnings)]
    return "\n".join(out)


PROMPT = "Grant it? [y] yes, this session  [a] always on this workspace  [N] no: "


def ask(prompt_input=input) -> str:
    """'session', 'always', 'deny' or 'no-terminal'. Anything unclear is a deny."""
    try:
        answer = prompt_input(PROMPT).strip().lower()
    except EOFError:
        return "no-terminal"
    return {"y": "session", "yes": "session", "a": "always", "always": "always"}.get(answer, "deny")
