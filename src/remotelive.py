"""
A running remote session, from the computer, over the SSH that Bring back
already uses (remote.Connection): no listener, no new service.

Three things go over it:

- What the session shows. The instance's host writes `live.json` beside its
  state every few seconds (host-only: the container cannot reach it): the
  requests waiting, as the Web UI's request card shows them, the tool calls
  waiting, the grants, what the agent gave back, the monitor's status, the
  budget.
- What the computer decides. One command at a time, written into the host's
  `control/` directory (memory only, beside the session's secrets: a change
  of access carries source credentials) and applied by its main loop, the loop that applies
  the chat's answers, so the first answer wins and the other side is told:
  a request answered on the version shown (its fingerprint) and, as in a
  local session, approved as edited; a tool call answered; grants taken
  back; the AWS credentials revoked; the AWS access or the allowlist changed
  (Session.reconfigure, as for a local session: new profiles bring their
  source credentials, made here as at the start).
- The agents' logins, kept equal both ways, the better token winning
  (login.sync_login), as a local session keeps its workspace's copy. A
  refresh token is good for one refresh, and Claude Code refreshes by itself
  five minutes before its access token expires: whichever side refreshes
  first leaves the other's copy dead until the new token reaches it. The Web
  UI's server exchanges them when one side may have refreshed (sync_due):
  the computer's copy changed, or the instance's reached its refresh time.
  With the computer off, the session's end keeps its newest login for the
  computer, which Bring back and Continue take back (take_back_logins).

The computer is the user's: its answers need no authenticator code, as the
Web UI's for a local session. What comes back is the instance's writing,
partly the container's (a request's text, a login copy): sizes capped, read
as data, the logins through login.py's checks. Every exchange starts with
the check Bring back makes (remote.WAYS_IN_SCRIPT): with another way into
the instance, nothing is read from it or sent to it.

A session without a chat refuses its requests at once (nobody would be
told one waits), so only one with a chat has requests to answer here.
"""

import json
import re
import secrets
import shutil
import tempfile
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .agents import CLAUDE_CODE, CODEX
from .credentials import atomic_write

LIVE_FILE = "live.json"
CONTROL_DIR = "control"
# Where a session's end keeps the agents' newest login for the computer (remotehost.keep_login_for_computer),
# until Bring back or Continue takes it (take_back_logins) and deletes it.
RETURN_DIR = "login-return"
LIVE_SECONDS = 2.0  # how often the host rewrites live.json when something changed
LIVE_REFRESH_SECONDS = 30.0  # and at least this often, so its time says it is alive
CONTROL_WAIT_SECONDS = 140  # what a command waits for the host's loop (a change of AWS access calls STS)
MAX_LIVE_BYTES = 4_000_000
MAX_COMMAND_BYTES = 4_000_000
MAX_LOGIN_BYTES = 64 * 1024
MAX_SHOWN_CHARS = 20_000
NONCE = re.compile(r"^[0-9a-f]{32}$")
SOURCE_KEYS = ("AccessKeyId", "SecretAccessKey", "SessionToken", "Expiration")
REGION = re.compile(r"^[a-z]{2}(-[a-z]+)+-\d$")
# Claude Code refreshes its token this long before it expires (its own margin, five minutes).
REFRESH_MARGIN_MS = 5 * 60 * 1000
SYNC_FILE = "sync.json"
SYNC_FALLBACK_SECONDS = 30 * 60  # an exchange at least this often while a session runs
# Past the instance's refresh time, until a newer token is seen: its CLI refreshes only when it runs (a turn).
EXPIRED_POLL_SECONDS = 5 * 60
LOGIN_AGENTS = (CLAUDE_CODE, CODEX)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _fail(error: str) -> dict[str, Any]:
    return {"ok": False, "error": error}


# --- on the instance ------------------------------------------------------------------


class LiveControl:
    """
    The host's side (a mixin of remotehost.RemoteHost, which has `root`,
    `secrets`, `data`, `config`, `layout`, `session`, `sent`, `asks`,
    `busy`, `turns`, `ends_by`, and the chat's methods).
    """

    root: Path
    secrets: Path
    data: dict[str, Any]
    config: Any
    layout: Any
    session: Any
    sent: dict[str, Any]
    asks: dict[int, Any]
    busy: bool
    turns: int
    ends_by: datetime
    _live_written = 0.0
    _live_last = ""

    def live_snapshot(self) -> dict[str, Any]:
        from .budget import load_usage

        session = self.session
        monitor = getattr(session, "monitor", None) if session else None
        return {
            "version": 1,
            "status": "ended" if getattr(self, "finished", False) else "running" if session is not None
            else "starting",
            "busy": self.busy,
            "turns": self.turns,
            "ends_by": self.ends_by.isoformat(),
            "session_id": session.session_id if session else None,
            "pending": [{**p.info, "digest": p.digest, "alias": p.alias, "tier": p.tier}
                        for p in self.sent.values() if p.info],
            "asks": [{"number": a.number, "tool": a.tool, "shown": a.shown[:MAX_SHOWN_CHARS],
                      "clipped": len(a.shown) > MAX_SHOWN_CHARS} for a in self.asks.values()],
            "grants": [g.to_dict() for g in session.grants] if session else [],
            "given_back": list(session.given_back) if session else [],
            "credentials_revoked": bool(session and session.credentials_revoked),
            "profiles": [s.name for s in session._states] if session else [],
            # What the instance has source credentials for: a profile added later needs its own sent.
            "source_profiles": list(self.data.get("profiles") or []),
            "monitor": dict(monitor.status) if monitor is not None else None,
            "budget": load_usage(session.session_dir) if session else None,
        }

    def write_live(self, force: bool = False) -> None:
        """live.json, when something changed (every LIVE_SECONDS at most) or every LIVE_REFRESH_SECONDS."""
        now = time.monotonic()
        if not force and now - self._live_written < LIVE_SECONDS:
            return
        try:
            body = json.dumps(self.live_snapshot(), default=str)
        except Exception as e:  # never let the computer's view take the session down
            print(f"live: {e}", flush=True)
            return
        if not force and body == self._live_last and now - self._live_written < LIVE_REFRESH_SECONDS:
            return
        self._live_written, self._live_last = now, body
        atomic_write(self.root / LIVE_FILE, json.dumps({"time": _now(), **json.loads(body)}) + "\n", 0o600)

    def process_controls(self) -> None:
        """
        The computer's commands, oldest first, each answered in a file of its
        own. In the memory-only directory: a change of access carries source
        credentials, a login its tokens.
        """
        directory = self.secrets / CONTROL_DIR
        if not directory.is_dir() or directory.is_symlink():
            return
        for path in sorted(directory.glob("cmd-*.json"), key=lambda p: p.stat().st_mtime):
            nonce = path.name[len("cmd-"):-len(".json")]
            if not NONCE.match(nonce) or path.is_symlink():
                path.unlink(missing_ok=True)
                continue
            try:
                command = json.loads(path.read_bytes()[:MAX_COMMAND_BYTES])
            except (OSError, ValueError):
                command = None
            path.unlink(missing_ok=True)
            try:
                result = self.control(command) if isinstance(command, dict) else _fail("not a command")
            except Exception as e:  # reported to the computer, never fatal here
                result = _fail(f"{type(e).__name__}: {e}")
            atomic_write(directory / f"res-{nonce}.json", json.dumps(result, default=str) + "\n", 0o600)
            self.write_live(force=True)

    def control(self, command: dict[str, Any]) -> dict[str, Any]:
        if self.session is None:
            return _fail("the session has not started yet")
        action = command.get("action")
        if action == "answer":
            return self.answer_from_computer(str(command.get("request", "")), str(command.get("digest", "")),
                                             command.get("verdict") == "approve", command.get("edited"))
        if action == "tool":
            return self.tool_from_computer(command.get("number"), str(command.get("verdict", "")))
        if action == "remove_grants":
            grants = command.get("grants")
            if grants is not None and not (isinstance(grants, list) and all(isinstance(g, str) for g in grants)):
                return _fail("grants must be a list of ids")
            warnings = self.session.remove_grants(grants)
            self.send("Your computer took back " + ("every permission granted" if grants is None else
                                                     f"permission(s) {', '.join(grants)}") + ".")
            return {"ok": True, "warnings": warnings}
        if action == "revoke":
            notes = self.revoke()
            return {"ok": True, "warnings": notes} if notes is not None else _fail("revoking failed (the chat says why)")
        if action == "reconfigure":
            return self.reconfigure_from_computer(command)
        if action == "login":
            return self.take_logins(command.get("files"))
        return _fail(f"unknown action {action!r}")

    def answer_from_computer(self, request_id: str, digest: str, approve: bool, edited: Any) -> dict[str, Any]:
        """
        A request answered on the computer, as the chat answers it (and, with
        statements edited there, as a local session's Web UI applies them):
        only the version the computer showed, no code asked for.
        """
        from .permissions import RequestError, parse_statements, pretty_statements
        from .policies import PolicyError
        from .session import without_statements

        pending = self.sent.get(request_id)
        if pending is None:
            return _fail(f"request {request_id} is no longer waiting (answered already, or withdrawn)")
        if pending.digest != digest:
            return _fail(f"request {request_id} changed since it was shown here: nothing was applied")
        statements = None
        if approve and edited is not None and pending.kind == "aws":
            try:
                request, state_unused, removed, _ = self.session.prepare_request(pending.incoming)
                statements = parse_statements(edited, request_id)
                state = next(s for s in self.session._states if s.name == request.profile)
                base = without_statements(state.policy.grants, [st for g in removed for st in g.statements])
                state.policy.with_grants(base + statements)
            except (RequestError, PolicyError, StopIteration) as e:
                return _fail(f"Invalid edited statements: {e}")
            if statements == request.statements:
                statements = None
        if statements is not None:
            answers = ["e", "y"]

            def prompt(_prompt: str) -> str:
                return answers.pop(0) if answers else "n"  # asked again only if the edit failed: denied

            def editor(path: Path) -> None:
                path.write_text(pretty_statements(statements) + "\n", encoding="utf-8")

            self.session._handle_request(pending.incoming, prompt, editor, checks=pending.checks)
        else:
            self.apply_answer(pending, approve)
        self.sent.pop(request_id, None)
        self.buttons.revoke(request_id)
        messenger = self.messenger
        if pending.message_id and messenger and messenger.supports_buttons:
            self._quietly(lambda: messenger.clear_buttons(pending.message_id))
        self.log_decision(action="approve" if approve else "deny", request=request_id, tier=pending.tier,
                          kind=pending.kind, digest=pending.digest, by="computer", edited=statements is not None)
        self.send(f"{pending.alias}: {'approved' + (' as edited' if statements is not None else '') if approve else 'denied'}"
                  f" on your computer.")
        return {"ok": True}

    def tool_from_computer(self, number: Any, verdict: str) -> dict[str, Any]:
        """A tool call answered on the computer, as from the chat."""
        from .journal import EDIT_TOOLS

        if not isinstance(number, int) or number not in self.asks:
            return _fail(f"tool call t{number} is no longer waiting")
        if verdict not in ("allow", "always", "deny"):
            return _fail("the answer is allow, always or deny")
        if verdict == "always" and self.asks[number].tool in EDIT_TOOLS:
            return _fail("a write outside the folder or into the agent's settings is allowed one at a time")
        self.answer_ask(number, verdict, None)
        return {"ok": True}

    def reconfigure_from_computer(self, command: dict[str, Any]) -> dict[str, Any]:
        """
        The session's AWS access or allowlist changed on the computer
        (Session.reconfigure). Git stays as the session started: on the
        instance its files are the start's.
        """
        from .config import Config
        from .remote import decode
        from .remotehost import PROFILE_NAME

        options = command.get("options")
        if not isinstance(options, dict):
            return _fail("options missing")
        config = decode(Config, command.get("config"))
        config = replace(config, git=self.session.config.git)
        credentials = command.get("credentials") or {}
        regions = command.get("regions") or {}
        if not isinstance(credentials, dict) or not isinstance(regions, dict):
            return _fail("credentials and regions must be mappings")
        for profile, value in credentials.items():
            if not PROFILE_NAME.match(str(profile)) or not isinstance(value, dict) or \
                    not all(isinstance(value.get(k), str) for k in SOURCE_KEYS):
                return _fail(f"the source credentials of {profile!r} are not usable")
        if credentials:
            directory = self.secrets / "aws"
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            for profile, value in credentials.items():
                atomic_write(directory / f"{profile}.json", json.dumps(value) + "\n", 0o600)
            self.data["profiles"] = list(dict.fromkeys([*(self.data.get("profiles") or []), *credentials]))
            known = self.data.setdefault("regions", {})
            for profile in credentials:
                region = regions.get(profile)
                known[profile] = region if isinstance(region, str) and REGION.match(region) else known.get(profile)
            self.write_aws_config()
        before = [(state, state.credentials) for state in self.session._states]
        warnings = self.session.reconfigure(config, options)
        self.config = self.session.config
        after = list(self.session._states)
        changed = self.session.changed_other or len(after) != len(before) or any(
            state is not old or state.credentials is not creds
            for state, (old, creds) in zip(after, before, strict=False))  # lengths compared first
        denied = self.deny_removed_profiles()
        if changed:
            self.send("Your computer changed this session's AWS access or allowlist.")
        return {"ok": True, "warnings": warnings, "changed": changed, "denied": denied}

    def deny_removed_profiles(self) -> list[str]:
        """The requests waiting for a profile the session no longer has: nothing could grant them now."""
        from .permissions import STATUS_DENIED

        profiles = {state.name for state in self.session._states}
        denied = []
        for request_id, pending in list(self.sent.items()):
            profile = pending.info.get("profile")
            if pending.kind != "aws" or profile in profiles:
                continue
            message = (f"the user removed profile {profile} from this session while the request was pending; "
                       f"nothing was granted")
            channel = self.session._channel
            if channel is not None:
                try:
                    channel.log(request_id, STATUS_DENIED, message, extra={"profile": profile})
                    channel.respond(request_id, STATUS_DENIED, message)
                except OSError as e:
                    print(f"Warning: cannot answer request {request_id}: {e}", flush=True)
            self.dropped(request_id, "its profile was removed from the session on your computer")
            denied.append(request_id)
        return denied

    def take_logins(self, files: Any) -> dict[str, Any]:
        """The computer's logins, better than the instance's: kept as login.py keeps a workspace's copy."""
        from .login import sync_login

        if not isinstance(files, dict):
            return _fail("files must be a mapping")
        taken = []
        for agent in self.config.agent_records:
            text = files.get(agent.name)
            if not isinstance(text, str) or not text or len(text) > MAX_LOGIN_BYTES:
                continue
            incoming = self.secrets / f"login-from-computer-{agent.name}"
            self.secrets.mkdir(parents=True, exist_ok=True, mode=0o700)
            atomic_write(incoming, text, 0o600)
            try:
                if sync_login(self.layout.agent_auth(agent) / agent.login_file, incoming, agent) == "to-shared":
                    taken.append(agent.name)
            finally:
                incoming.unlink(missing_ok=True)
        if taken:
            self.session._sync_login()  # into the workspace's copy now, which the next turn's CLI reads
        return {"ok": True, "taken": taken}


def envelope(host: Any) -> dict[str, Any]:
    """What `remotehost live` prints: live.json and the agents' logins as the instance holds them."""
    live = None
    path = host.root / LIVE_FILE
    if path.is_file() and not path.is_symlink():
        try:
            live = json.loads(path.read_bytes()[:MAX_LIVE_BYTES])
        except (OSError, ValueError):
            live = None
    logins = {}
    for agent in host.config.agent_records:
        # While the session runs, its shared copy; once it ended, the one its end kept for the computer.
        for login in (host.layout.agent_auth(agent) / agent.login_file,
                      host.root / RETURN_DIR / agent.auth_dir / agent.login_file):
            if login.is_file() and not login.is_symlink() and login.stat().st_size <= MAX_LOGIN_BYTES:
                logins[agent.name] = login.read_text(encoding="utf-8", errors="replace")
                break
    return {"live": live, "logins": logins}


def relay(host: Any, data: bytes, timeout: float = CONTROL_WAIT_SECONDS,
          sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """What `remotehost control` does: the command into the host's loop, its answer back."""
    if len(data) > MAX_COMMAND_BYTES:
        return _fail("the command is too large")
    try:
        command = json.loads(data)
    except ValueError:
        return _fail("not JSON")
    if not isinstance(command, dict):
        return _fail("not a command")
    if not host.secrets.is_dir():
        return _fail("the session has ended")  # its memory-only directory went with its secrets
    directory = host.secrets / CONTROL_DIR
    directory.mkdir(mode=0o700, exist_ok=True)
    nonce = secrets.token_hex(16)
    request, answer = directory / f"cmd-{nonce}.json", directory / f"res-{nonce}.json"
    atomic_write(request, json.dumps(command), 0o600)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if answer.is_file():
            try:
                result = json.loads(answer.read_text(encoding="utf-8"))
            except ValueError:
                result = _fail("the session's answer could not be read")
            answer.unlink(missing_ok=True)
            return result if isinstance(result, dict) else _fail("the session's answer could not be read")
        sleep(0.5)
    if request.exists():
        request.unlink(missing_ok=True)
        return _fail("the session did not take the command (it may be ending)")
    return _fail("the session took the command but did not answer in time: look again in a moment")


# --- on the computer --------------------------------------------------------------------


class RemoteLink:
    """One running remote session, reached from this computer."""

    def __init__(self, layout: Any, remote_id: str, connection: Any = None, state: Any = None):
        from .remote import STATUS_LAUNCHED, Connection, RemoteError, aws_session, load_state

        self.layout = layout
        self.state = state or load_state(layout, remote_id)
        if self.state.status != STATUS_LAUNCHED or not self.state.instance_id or not self.state.endpoint:
            raise RemoteError(f"remote session {remote_id} is not running on its instance")
        if connection is None:
            connection = Connection(layout.remote_dir(remote_id), self.state.instance_id, self.state.profile,
                                    self.state.region, aws_session(self.state.profile, self.state.region),
                                    self.state.endpoint)
            connection.prepare()
        self.connection = connection

    def _call(self, sub: str, stdin: Optional[bytes] = None, timeout: float = 90) -> dict[str, Any]:
        from .remote import PACKAGE_DIR, PYTHON, REMOTE_ROOT, WAYS_IN_SCRIPT, RemoteError

        remote_id = self.state.id
        script = (f"ways=$({WAYS_IN_SCRIPT}); ways=$(echo $ways); "
                  f"if [ \"$ways\" != checked ]; then echo \"cactus-ways-in: $ways\" >&2; exit 4; fi; "
                  f"PYTHONPATH={PACKAGE_DIR} {PYTHON} -m cactus.remotehost {sub} {REMOTE_ROOT}/{remote_id}/bundle.json")
        result = self.connection.ssh(script, stdin=stdin, timeout=timeout, check=False)
        detail = (result.stderr or b"").decode("utf-8", errors="replace").strip()
        if result.returncode == 4 and "cactus-ways-in:" in detail:
            found = detail.split("cactus-ways-in:", 1)[1].strip().replace(" checked", "")
            raise RemoteError(f"the instance has another way in now ({found}): someone may have changed it, so "
                              f"nothing was read from it or sent to it. Terminate it: cactus stop --discard {remote_id}")
        if result.returncode != 0:
            raise RemoteError(f"the session on the instance did not answer ({detail[-300:] or 'no reason given'})")
        try:
            data = json.loads((result.stdout or b"")[:MAX_LIVE_BYTES + 2 * MAX_LOGIN_BYTES])
        except ValueError as e:
            raise RemoteError("the session's answer could not be read") from e
        if not isinstance(data, dict):
            raise RemoteError("the session's answer could not be read")
        return data

    def snapshot(self) -> dict[str, Any]:
        """What the session shows now (live.json), the logins kept equal on the way."""
        found = self._call("live")
        logins = found.get("logins")
        if isinstance(logins, dict):
            self.sync_logins(logins)
        live = found.get("live")
        return live if isinstance(live, dict) else {}

    def send(self, command: dict[str, Any], timeout: float = CONTROL_WAIT_SECONDS + 30) -> dict[str, Any]:
        """One command, applied by the session's loop; its answer ({"ok": ..., "error"/"warnings"...})."""
        return self._call("control", stdin=json.dumps(command, default=str).encode(), timeout=timeout)

    def sync_logins(self, logins: dict[str, Any], push: bool = True) -> list[str]:
        """
        The instance's logins against this computer's shared ones (login.py),
        the better token winning on both sides: one refreshed there comes
        here, one refreshed here goes there (not with `push` False: the
        session ended). Returns the agents sent there.
        """
        from .login import sync_login

        directory = self.layout.remote_dir(self.state.id) / "logins"
        pushed: dict[str, str] = {}
        expiries: list[int] = []
        for agent in LOGIN_AGENTS:
            text = logins.get(agent.name)
            if not isinstance(text, str) or not text or len(text.encode()) > MAX_LOGIN_BYTES:
                continue  # the instance has none of this agent: it was not sent one, nothing to keep equal
            mirror = directory / agent.auth_dir / agent.login_file
            self.layout.ensure_dirs(directory, mirror.parent, self.layout.agent_auth(agent))
            atomic_write(mirror, text, 0o600)
            shared = self.layout.agent_auth(agent) / agent.login_file
            try:
                if sync_login(shared, mirror, agent) == "to-local":
                    pushed[agent.name] = mirror.read_text(encoding="utf-8")
            finally:
                mirror.unlink(missing_ok=True)  # a staging copy only: the shared one holds the better
            expiry = login_expiry(shared, agent)
            if expiry:
                expiries.append(expiry)
        if pushed and push:
            result = self.send({"action": "login", "files": pushed}, timeout=60)
            if not result.get("ok"):
                print(f"remote {self.state.id}: the login could not be sent: {result.get('error')}")
        record_sync(self.layout, self.state.id, min(expiries) if expiries else None)
        return list(pushed) if push else []


def take_back_logins(layout: Any, remote_id: str, connection: Any, state: Any,
                     say: Callable[[str], None] = print) -> None:
    """
    Bring back and Continue, once the session on the instance has ended: the
    login its end kept for this computer (or, with its process gone, the
    one it left) compared with this computer's, the better kept here, then
    deleted there. A token the instance refreshed while this computer was
    off is the only good one left: this computer's copy has a spent refresh
    token, which would sign every later session out.
    """
    from .remote import REMOTE_ROOT

    try:
        link = RemoteLink(layout, remote_id, connection=connection, state=state)
        logins = link._call("live").get("logins")
        if isinstance(logins, dict) and logins:
            link.sync_logins(logins, push=False)
    except Exception as e:  # the work matters more: said, and it goes on
        say(f"The agent's login was not compared with the instance's ({e}).")
    finally:
        try:
            connection.ssh(f"rm -rf {REMOTE_ROOT}/{remote_id}/{RETURN_DIR}", check=False)
        except Exception as e:  # unreachable now: its disk goes with Terminate, and the next start deletes it
            say(f"The login kept on the instance was not deleted ({e}).")


def login_expiry(path: Path, agent: Any) -> Optional[int]:
    """The access token's expiry (ms) of a login file, or None."""
    from .login import _expires_at

    try:
        if path.is_symlink() or not path.is_file():
            return None
        return _expires_at(path.read_bytes()[:MAX_LOGIN_BYTES], agent) or None
    except OSError:
        return None


def _shared_mtime(layout: Any) -> float:
    found = 0.0
    for agent in LOGIN_AGENTS:
        path = layout.agent_auth(agent) / agent.login_file
        try:
            found = max(found, path.stat().st_mtime)
        except OSError:
            continue
    return found


def _sync_record(layout: Any, remote_id: str) -> Optional[dict[str, Any]]:
    try:
        record = json.loads((layout.remote_dir(remote_id) / "logins" / SYNC_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def record_sync(layout: Any, remote_id: str, expiry: Optional[int], now: Optional[float] = None) -> None:
    """
    When the logins were last exchanged with a session, and what the token
    both sides then held expires at (None: not looked at, the last known kept).
    """
    if expiry is None:
        expiry = (_sync_record(layout, remote_id) or {}).get("expires_ms")
    directory = layout.remote_dir(remote_id) / "logins"
    layout.ensure_dirs(directory)
    atomic_write(directory / SYNC_FILE, json.dumps({"at": now or time.time(), "expires_ms": expiry,
                                                    "shared_mtime": _shared_mtime(layout)}) + "\n", 0o600)


def sync_due(layout: Any, remote_id: str, now: Optional[float] = None) -> bool:
    """
    Whether the logins should be exchanged with a running session now: this
    computer's copy changed since (refreshed here: the instance needs it); the
    token has reached the time Claude Code refreshes it, looked at once then
    and every EXPIRED_POLL_SECONDS until a newer one is seen (the instance's
    CLI refreshes at its next turn); or nothing for SYNC_FALLBACK_SECONDS.
    """
    now = now or time.time()
    record = _sync_record(layout, remote_id)
    if record is None:
        return True
    at = float(record.get("at") or 0)
    if _shared_mtime(layout) > float(record.get("shared_mtime") or 0) + 0.5:
        return True
    expires = record.get("expires_ms")
    if isinstance(expires, (int, float)) and not isinstance(expires, bool):
        refresh_at = (expires - REFRESH_MARGIN_MS) / 1000 + 60
        if now >= refresh_at:
            return at < refresh_at or now - at >= EXPIRED_POLL_SECONDS
    return now - at >= SYNC_FALLBACK_SECONDS


def reconfigure_remote(layout: Any, remote_id: str, config: Any, options: dict[str, Any],
                       record: Optional[dict[str, Any]] = None, link: Optional[RemoteLink] = None) -> dict[str, Any]:
    """
    A running remote session's AWS access and allowlist changed: its config
    made for the instance as at the start (remote.remote_config: the files it
    names sent, under a prefix of their own), the source credentials of a
    profile it does not have yet made here, then applied there. `record`:
    the start options this computer keeps for it from then on (Start again).
    """
    import boto3

    from .policies import PolicyError, expand_profiles
    from .remote import (REMOTE_ROOT, SECRETS_ROOT, Bundle, RemoteError, encode, export_credentials,
                         long_term_profiles, profile_identities, remote_config, resolve_named_here, tar_directory,
                         upload)

    link = link or RemoteLink(layout, remote_id)
    profiles: list[str] = []
    if config.profiles and not config.no_aws:
        try:
            profiles = expand_profiles(config.profiles, list(boto3.session.Session().available_profiles))
        except PolicyError as e:
            raise RemoteError(str(e)) from e
    known = link.snapshot().get("source_profiles") or []
    staging = Path(tempfile.mkdtemp(prefix="cactus-change-"))
    try:
        bundle = Bundle(public=staging / "public", secret=staging / "secret")
        for directory in (bundle.public, bundle.secret):
            directory.mkdir(mode=0o700)
        sent = remote_config(config, profiles, bundle, remote_id, link.state.read_only,
                             prefix=f"c{datetime.now():%Y%m%d%H%M%S}-")
        iam_users = long_term_profiles(profiles)
        if iam_users:
            identities = profile_identities(iam_users)
            resolve_named_here(sent, config, iam_users, {p: identities[p][0] for p in iam_users}, bundle, remote_id)
        for local, target in ((bundle.public / "files", f"{REMOTE_ROOT}/{remote_id}/files"),
                              (bundle.secret / "files", f"{SECRETS_ROOT}/{remote_id}/files")):
            if local.is_dir() and any(local.iterdir()):
                upload(link.connection, tar_directory(local), target)
        added = [p for p in profiles if p not in known]
        credentials = {p: export_credentials(p, config.remote.max_hours) for p in added}
        regions = {p: boto3.Session(profile_name=p).region_name or config.region for p in added}
        result = link.send({"action": "reconfigure", "config": encode(sent),
                            "options": {**options, "remote": True, "remote_id": remote_id},
                            "credentials": credentials, "regions": regions})
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    if result.get("ok"):
        link.state.start_options = record or options
        link.state.save(layout)
        result["warnings"] = [*bundle.notes, *(result.get("warnings") or [])]
    return result


def keep_logins(layout: Any, say: Callable[[str], None] = print, now: Optional[float] = None) -> list[str]:
    """
    One pass of the Web UI's server over the running remote sessions: the
    logins exchanged with each that is due (sync_due). Returns the ids
    looked at. A failure is said once and retried at the next fallback.
    """
    from .remote import STATUS_LAUNCHED, InstanceUnreachable, list_states

    looked = []
    for state in list_states(layout):
        if state.status != STATUS_LAUNCHED or not state.instance_id or not sync_due(layout, state.id, now):
            continue
        looked.append(state.id)
        try:
            RemoteLink(layout, state.id, state=state).snapshot()
        except InstanceUnreachable:  # stopped, its run over: Bring back or Continue takes its login back
            record_sync(layout, state.id, None, now)
        except Exception as e:  # an instance still booting, or a signed-out profile: next time
            record_sync(layout, state.id, None, now)
            say(f"remote {state.id}: the agent's login was not compared ({e})")
    return looked


