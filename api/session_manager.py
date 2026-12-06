"""
Session manager for the API backend.

Wraps core Session class to run sessions as background tasks,
poll for permission requests, and broadcast events via WebSocket.

Permission requests go through the core `Session._handle_request`, the same
code path as the terminal: the UI's answer is fed in place of the keyboard
and an edit in place of the editor. Validation, the audit log
(permission-requests.jsonl), the rollback when GetScopedCredentials fails and the
message returned to the agent are therefore the ones the CLI has.
"""

import asyncio
import json
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from cactus.budget import load_usage
from cactus.limits import load_state as resume_state
from cactus.config import Config, Layout
from cactus.localchat import PhoneHooks
from cactus.requestchat import request_digest
from cactus.permissions import (
    STATUS_DENIED,
    TYPE_GIT_PUSH,
    TYPE_NETWORK,
    Incoming,
    RequestError,
    check_network_request,
    check_request,
    parse_statements,
    pretty_statements,
    request_type,
)
from cactus.policies import PolicyError
from cactus.policycheck import CheckOutcome
from cactus.session import (
    Session,
    SessionError,
    SessionMetadata,
    delete_session_records,
    load_metadata,
    list_sessions as core_list_sessions,
    permission_summary,
    session_agents,
    without_statements,
)

from .models import (
    CredentialInfo,
    CredentialStatus,
    GivenBackInfo,
    GrantInfo,
    PermissionRequestInfo,
    ProfileInfo,
    ReconfigureResult,
    SessionDetail,
    SessionStatus,
    SessionSummary,
    WSEvent,
    WSEventType,
)


# How long a stopping server waits for the sessions it runs to tear down (each
# removes its container and network, closes its editor window, copies its chat
# one last time). They stop in parallel, so this is per session, not a share
# of it. It must fit inside what `cactus-ui --stop` waits before ending the
# server by force (launcher.STOP_TIMEOUT): a thread cut off mid-teardown
# leaves its container behind.
STOP_ALL_TIMEOUT = 45.0


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class RequestChanged(SessionError):
    """An answer given on a version of a request other than the one this server holds: never applied."""


def _unexpected_prompt(_prompt: str) -> str:
    """For requests the core rejects before asking: it must never ask."""
    raise RuntimeError("the core asked for an answer to a request it should have rejected")


def _combination(summary: SessionSummary) -> tuple[str, tuple[str, ...]]:
    """What makes two runs "the same" for the Recent list: the workspace and its permissions."""
    return summary.workspace or "", tuple(sorted(summary.permissions))


def _get_sso_token_expiry() -> Optional[float]:
    """
    Read the SSO token cache to find when the token expires.
    
    Returns the expiration timestamp (seconds since epoch), or None if no valid token found.
    The AWS CLI stores SSO tokens in ~/.aws/sso/cache/ as JSON files.
    """
    cache_dir = Path.home() / ".aws" / "sso" / "cache"
    if not cache_dir.is_dir():
        return None
    
    latest_expiry: Optional[float] = None
    now = time.time()
    
    for cache_file in cache_dir.glob("*.json"):
        try:
            data = json.loads(cache_file.read_text())
            expires_at = data.get("expiresAt")
            if not expires_at:
                continue
            # Parse ISO format: 2024-01-15T10:30:00Z or 2024-01-15T10:30:00+00:00
            if expires_at.endswith("Z"):
                expires_at = expires_at[:-1] + "+00:00"
            exp_dt = datetime.fromisoformat(expires_at)
            exp_ts = exp_dt.timestamp()
            # Only consider non-expired tokens
            if exp_ts > now:
                if latest_expiry is None or exp_ts > latest_expiry:
                    latest_expiry = exp_ts
        except (json.JSONDecodeError, ValueError, OSError):
            continue
    
    return latest_expiry


@dataclass
class ManagedSession:
    """A session being managed by the API backend."""

    session_id: str
    workspace: str
    status: SessionStatus
    session: Optional[Session] = None
    thread: Optional[threading.Thread] = None
    error: Optional[str] = None
    end_time: Optional[str] = None
    pending_requests: dict[str, PermissionRequestInfo] = field(default_factory=dict)
    # The request file as it was read and shown: what the user answers to.
    incoming: dict[str, Incoming] = field(default_factory=dict)
    # Access Analyzer's outcome per request, once it is ready: what the answer
    # is logged with, so the checks never run a second time.
    outcomes: dict[str, CheckOutcome] = field(default_factory=dict)
    # Requests being answered right now: the file is still there while new
    # credentials are scoped, and the poll must not pick it up as new.
    answering: set[str] = field(default_factory=set)
    # Give-backs the poll found (each also in `answering`), with the grant ids they return: applied by
    # _apply_give_backs once the manager lock is released, since applying one scopes new credentials (STS).
    give_backs: list[tuple[Incoming, list[str]]] = field(default_factory=list)
    # profile -> expiration already warned about, so the warning goes out once
    expiry_warned: dict[str, float] = field(default_factory=dict)
    # SSO expiration already warned about (timestamp), so warning goes out once per expiration
    sso_expiry_warned: Optional[float] = None
    _stop_event: threading.Event = field(default_factory=threading.Event)


class SessionManager:
    """
    Manages multiple sessions, polls for permission requests,
    and broadcasts events to connected WebSocket clients.
    """

    POLL_INTERVAL = 1.0  # seconds between permission request polls
    # Credentials are renewed when their renewal threshold remains (15 minutes, or half the life of short ones),
    # checked every CredentialRotator.SLEEP_INTERVAL: below that threshold they are only news once a renewal is
    # this late, i.e. failing (the host's own credentials or sign-in, usually), and never before EXPIRY_WARNING_SECONDS
    # remain. Before, every renewal warned.
    RENEWAL_LATE_SECONDS = 3 * 60
    EXPIRY_WARNING_SECONDS = 10 * 60
    SSO_EXPIRY_WARNING_SECONDS = 30 * 60  # 30 minutes: warn before SSO login expiration

    def __init__(self, layout: Optional[Layout] = None):
        self._layout = layout or Layout()
        self._sessions: dict[str, ManagedSession] = {}
        self._event_callbacks: list[Callable[[WSEvent], None]] = []
        self._lock = threading.Lock()
        self._poll_task: Optional[asyncio.Task] = None

    @property
    def layout(self) -> Layout:
        """The ~/.cactus layout every route reads sessions from."""
        return self._layout

    def add_event_callback(self, callback: Callable[[WSEvent], None]) -> None:
        """Register a callback for session events."""
        self._event_callbacks.append(callback)

    def remove_event_callback(self, callback: Callable[[WSEvent], None]) -> None:
        """Unregister an event callback."""
        if callback in self._event_callbacks:
            self._event_callbacks.remove(callback)

    def _broadcast(self, event: WSEvent) -> None:
        """Send event to all registered callbacks."""
        for callback in self._event_callbacks:
            try:
                callback(event)
            except Exception:  # one bad callback must not stop the others  # nosec B110
                pass  # Don't let one bad callback break others

    async def start_polling(self) -> None:
        """Start the background polling task."""
        if self._poll_task is None or self._poll_task.done():
            self._poll_task = asyncio.create_task(self._poll_loop())

    async def stop_polling(self) -> None:
        """Stop the background polling task."""
        if self._poll_task and not self._poll_task.done():
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                pass

    async def _poll_loop(self) -> None:
        """Poll for permission requests and credential status."""
        while True:
            try:
                await asyncio.sleep(self.POLL_INTERVAL)
                # Disk reads and, for a malformed request, a response file:
                # keep them off the event loop.
                await asyncio.to_thread(self._poll_sessions)
            except asyncio.CancelledError:
                break
            except Exception:  # the poll loop must keep running  # nosec B110
                pass  # Keep polling even on errors

    def _poll_sessions(self) -> None:
        """Check each running session for new permission requests."""
        with self._lock:
            polled = list(self._sessions.values())
            for managed in polled:
                if managed.status != SessionStatus.RUNNING:
                    continue
                if managed.session is None:
                    continue

                # `cactus stop <workspace>` on a session this server runs.
                stop_file = self._layout.stop_request_file(managed.session_id)
                if stop_file.exists():
                    stop_file.unlink(missing_ok=True)
                    managed.status = SessionStatus.STOPPING
                    managed._stop_event.set()
                    continue

                # Poll permission requests
                self._poll_permission_requests(managed)

                # Check credential expiry
                self._check_credentials(managed)
        # STS calls, outside the manager lock: a give-back must not freeze every endpoint meanwhile.
        for managed in polled:
            self._apply_give_backs(managed)

    def _apply_give_backs(self, managed: ManagedSession) -> None:
        """Apply the give-backs the poll queued (Session._give_back): never asked, the agent is answered."""
        with self._lock:
            queued, managed.give_backs = managed.give_backs, []
        for item, grant_ids in queued:
            try:
                managed.session._handle_request(item, _unexpected_prompt)
            except Exception:  # the request file stays: the next poll applies it again  # nosec B112
                continue
            finally:
                with self._lock:
                    managed.answering.discard(item.id)
            self._broadcast(WSEvent(type=WSEventType.PERMISSIONS_REMOVED, session_id=managed.session_id,
                                    data={"grant_ids": grant_ids, "given_back": True}))

    def _poll_permission_requests(self, managed: ManagedSession) -> None:
        """Poll for new permission requests in a session."""
        session = managed.session
        if session._channel is None:
            return

        try:
            incoming = session._channel.pending()
        except Exception:
            return

        for item in incoming:
            if item.id in managed.pending_requests or item.id in managed.answering:
                continue  # Already known

            if request_type(item.data) == TYPE_NETWORK:
                self._poll_network_request(managed, item)
                continue
            if request_type(item.data) == TYPE_GIT_PUSH:
                self._poll_push_request(managed, item)
                continue
            try:
                request, state, removed, _candidate = session.prepare_request(item)
            except (RequestError, PolicyError):
                # Cannot be read or applied as sent: nobody in API mode calls
                # Session.handle_requests, so answer it here or `cactus-perm
                # wait` hangs in the container. The core returns it to the
                # agent (fix and send again) without ever prompting.
                try:
                    session._handle_request(item, _unexpected_prompt)
                except Exception:  # the next poll answers it again  # nosec B110
                    pass
                continue
            if not request.statements:
                # Only gives permissions back: applied at once, never asked (Session._give_back), and listed
                # on the Permissions page as given back by the agent. Queued here, under the manager lock;
                # its STS call runs once the lock is released (_apply_give_backs).
                managed.answering.add(item.id)
                managed.give_backs.append((item, [g.id for g in removed]))
                continue

            info = PermissionRequestInfo(
                id=request.id,
                profile=request.profile,
                reason=request.reason,
                statements=request.statements,
                expected_calls=request.expected_calls,
                warnings=check_request(request),
                remove=[{"id": g.id, "scope": g.scope, "statements": g.statements} for g in removed],
                analysis={"status": "running" if session.checks_enabled and request.statements else "off"},
                received_at=_now(),
            )
            managed.pending_requests[item.id] = info
            managed.incoming[item.id] = item

            # Shown at once; the Access Analyzer findings follow when ready
            # (the UI says the analysis is in progress meanwhile).
            self._broadcast(WSEvent(
                type=WSEventType.PERMISSION_REQUEST,
                session_id=managed.session_id,
                data=info.model_dump(),
            ))
            if info.analysis["status"] == "running":
                threading.Thread(target=self._analyse_request, args=(managed, info, state, request),
                                 daemon=True).start()

    def _poll_network_request(self, managed: ManagedSession, item: Incoming) -> None:
        """A `network` request (hosts for the egress allowlist): shown as is, nothing to analyse."""
        session = managed.session
        try:
            request = session.prepare_network_request(item)
        except RequestError:
            try:
                session._handle_request(item, _unexpected_prompt)  # rejected, never asked
            except Exception:  # the next poll answers it again  # nosec B110
                pass
            return
        info = PermissionRequestInfo(
            id=request.id, type=TYPE_NETWORK, profile="", reason=request.reason, statements=[],
            hosts=request.hosts, expected_calls=request.expected_calls,
            warnings=check_network_request(request), analysis={"status": "off"}, received_at=_now(),
        )
        managed.pending_requests[item.id] = info
        managed.incoming[item.id] = item
        self._broadcast(WSEvent(type=WSEventType.PERMISSION_REQUEST, session_id=managed.session_id,
                                data=info.model_dump()))

    def _poll_push_request(self, managed: ManagedSession, item: Incoming) -> None:
        """A `git-push` request (git clone mode): fetched into the repository and shown with its diff."""
        session = managed.session
        try:
            request, fetched = session.prepare_push_request(item)
        except RequestError:
            try:
                session._handle_request(item, _unexpected_prompt)  # rejected, never asked
            except Exception:  # the next poll answers it again  # nosec B110
                pass
            return
        info = PermissionRequestInfo(
            id=request.id, type=TYPE_GIT_PUSH, profile="", reason=request.reason, statements=[],
            branch=request.branch, commits=fetched.commits, diff=fetched.stat + "\n\n" + fetched.diff
            + ("\n... (cut)" if fetched.truncated else ""),
            warnings=list(request.notes), analysis={"status": "off"}, received_at=_now(),
        )
        managed.pending_requests[item.id] = info
        managed.incoming[item.id] = item
        self._broadcast(WSEvent(type=WSEventType.PERMISSION_REQUEST, session_id=managed.session_id,
                                data=info.model_dump()))

    def _analyse_request(self, managed: ManagedSession, info: PermissionRequestInfo, state: Any, request: Any) -> None:
        """Access Analyzer and the AI review on a pending request, off the poll: never delays showing it, never decides."""
        try:
            outcome = managed.session.checks_for(info.id, state, request, info.warnings)
        except Exception as e:  # advisory: a failed check is reported, the request stays answerable
            outcome = CheckOutcome(errors=[f"the check could not run: {e}"])
        with self._lock:
            managed.outcomes[info.id] = outcome
            if info.id in managed.pending_requests:
                info.analysis = {
                    "status": "done",
                    "clean": outcome.clean,
                    "lines": outcome.describe(),
                    "fixed_statements": outcome.fixed_statements,
                }
        self._broadcast(WSEvent(type=WSEventType.PERMISSION_ANALYSIS, session_id=managed.session_id,
                                data=info.model_dump()))

    def _check_credentials(self, managed: ManagedSession) -> None:
        """Warn once per credential whose renewal is late (failing), and check SSO expiration."""
        session = managed.session
        if not session._states:
            return

        now = time.time()

        # Session credentials: renewed automatically, so worth a warning only when the renewal is overdue.
        for state in [] if session.credentials_revoked else session._states:
            if state.credentials is None:
                continue
            expires_ts = state.credentials.expiration.timestamp()
            remaining = expires_ts - now
            late = session._renewal_threshold(state.credentials) - self.RENEWAL_LATE_SECONDS
            if not 0 < remaining < min(late, self.EXPIRY_WARNING_SECONDS):
                continue
            if managed.expiry_warned.get(state.name) == expires_ts:
                continue  # already warned about this expiration
            managed.expiry_warned[state.name] = expires_ts
            self._broadcast(WSEvent(
                type=WSEventType.CREDENTIALS_EXPIRING,
                session_id=managed.session_id,
                data={
                    "profile": state.name,
                    "expires_in_seconds": int(remaining),
                },
            ))

        # Check SSO token expiration (host SSO login)
        sso_expiry = _get_sso_token_expiry()
        if sso_expiry is not None:
            sso_remaining = sso_expiry - now
            if 0 < sso_remaining < self.SSO_EXPIRY_WARNING_SECONDS:
                # Only warn once per SSO expiration time
                if managed.sso_expiry_warned != sso_expiry:
                    managed.sso_expiry_warned = sso_expiry
                    self._broadcast(WSEvent(
                        type=WSEventType.SSO_EXPIRING,
                        session_id=managed.session_id,
                        data={
                            "expires_in_seconds": int(sso_remaining),
                            "message": f"AWS SSO login expires in {int(sso_remaining // 60)} minutes. Run 'aws sso login' on the host to renew.",
                        },
                    ))

    # The Recent list shows each (workspace, permissions) combination once, the
    # latest run of it, up to this many; the reports page still lists every session.
    RECENT_LIMIT = 10
    # How far back on disk to look for those combinations.
    HISTORY_SCAN = 500

    def list_sessions(self) -> list[SessionSummary]:
        """
        Every live session, then the most recent finished run of each
        workspace + permissions combination (at most RECENT_LIMIT, newest
        first). A combination that is live right now is not repeated below it.
        """
        live: list[SessionSummary] = []
        finished: list[SessionSummary] = []

        with self._lock:
            for managed in self._sessions.values():
                summary = SessionSummary(
                    session_id=managed.session_id,
                    workspace=managed.workspace,
                    status=managed.status,
                    profiles=self._get_profiles(managed),
                    accounts=self._get_accounts(managed),
                    permissions=permission_summary(managed.session.metadata) if managed.session else [],
                    start_time=self._get_start_time(managed),
                    end_time=managed.end_time,
                    has_pending_permissions=len(managed.pending_requests) > 0,
                    **self._agents_and_editor(managed.session.metadata if managed.session else None),
                    error=managed.error,
                    guard_raised=managed.session.metadata.guard_raised if managed.session else {},
                )
                is_live = managed.status in (SessionStatus.STARTING, SessionStatus.RUNNING, SessionStatus.STOPPING)
                if is_live and managed.session:
                    summary.resume = resume_state(managed.session.session_dir)
                (live if is_live else finished).append(summary)

        known = {s.session_id for s in live + finished}
        for meta in core_list_sessions(self._layout, limit=self.HISTORY_SCAN):
            if meta.session_id in known:
                continue
            finished.append(SessionSummary(
                session_id=meta.session_id,
                workspace=meta.workspace_path,
                status=SessionStatus.STOPPED,
                profiles=meta.profiles,
                accounts=meta.accounts,
                permissions=permission_summary(meta),
                start_time=meta.start_time,
                end_time=meta.end_time,
                has_pending_permissions=False,
                **self._agents_and_editor(meta),
                guard_raised=meta.guard_raised,
            ))

        newest_first = lambda s: s.start_time or ""  # noqa: E731
        live.sort(key=newest_first, reverse=True)
        finished.sort(key=newest_first, reverse=True)
        seen = {_combination(s) for s in live}
        hidden = self._hidden_recent()
        removed = self.removed_sessions()
        recent: list[SessionSummary] = []
        for summary in finished:
            key = _combination(summary)
            if summary.session_id in removed or (summary.start_time or "") <= hidden.get(key, ""):
                continue
            if key in seen:
                # An earlier run of one listed: counted on it (Remove from Recent takes them all, and
                # hide_recent picks exactly these, so the count the dialog shows is what it acts on).
                listed = next((r for r in recent if _combination(r) == key), None)
                if listed:
                    listed.runs += 1
                continue
            seen.add(key)
            if len(recent) < self.RECENT_LIMIT:
                recent.append(summary)
            # Past the limit the loop goes on: an older run of a listed combination is still counted on it.
        return live + recent

    # Removed from the Recent list: each (workspace, permissions) combination and the start time of its
    # latest run then. Its records stay (Analysis lists every session); a later run shows again.
    HIDDEN_RECENT_FILE = "recent-hidden.json"
    HIDDEN_RECENT_MAX = 200
    # Removed from Analysis too (and so from Recent), their records kept: session ids.
    REMOVED_FILE = "sessions-removed.json"
    REMOVED_MAX = 5000

    def _hidden_recent(self) -> dict[tuple[str, tuple[str, ...]], str]:
        """The combinations removed from Recent, with the start time up to which their runs stay out."""
        try:
            entries = json.loads((self._layout.base / self.HIDDEN_RECENT_FILE).read_text())
        except (OSError, ValueError):
            return {}
        hidden: dict[tuple[str, tuple[str, ...]], str] = {}
        for entry in entries if isinstance(entries, list) else []:
            if isinstance(entry, dict) and isinstance(entry.get("until"), str) and isinstance(entry.get("permissions"), list):
                hidden[(str(entry.get("workspace") or ""), tuple(sorted(map(str, entry["permissions"]))))] = entry["until"]
        return hidden

    def removed_sessions(self) -> set[str]:
        """The sessions removed from Analysis (and Recent) whose records were kept."""
        try:
            entries = json.loads((self._layout.base / self.REMOVED_FILE).read_text())
        except (OSError, ValueError):
            return set()
        return {e for e in entries if isinstance(e, str)} if isinstance(entries, list) else set()

    def _write_list(self, name: str, entries: list[Any]) -> None:
        path = self._layout.base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(entries))
        temporary.replace(path)

    def _refuse_live(self, session_id: str) -> None:
        with self._lock:
            managed = self._sessions.get(session_id)
            if managed and managed.status in (SessionStatus.STARTING, SessionStatus.RUNNING, SessionStatus.STOPPING):
                raise SessionError("the session is still running: stop it first")

    def remove_from_analysis(self, session_ids: list[str], delete: bool = False) -> list[str]:
        """
        Takes sessions out of Analysis and Recent: their records are kept and only listed no more, or, with
        `delete`, deleted from this computer (journal, report, logs: delete_session_records). Returns the
        ones deleted. Raises SessionError for a session still running, before anything changes.
        """
        from .routes.reports import scan_in_progress  # the routes import this module

        for session_id in session_ids:
            self._refuse_live(session_id)
            if delete and scan_in_progress(self._layout.session_dir(session_id)):
                raise SessionError(f"a scan of {session_id} is running: wait for it")
        deleted =[sid for sid in session_ids if delete and delete_session_records(self._layout, sid)]
        kept = [sid for sid in session_ids if sid not in deleted]
        if kept:
            removed = self.removed_sessions()
            self._write_list(self.REMOVED_FILE, sorted(removed | set(kept))[-self.REMOVED_MAX:])
        return deleted

    def hide_recent(self, session_id: str, analysis: bool = False, delete: bool = False) -> Optional[dict[str, Any]]:
        """
        Removes a finished session's combination from the Recent list, with every earlier run of it. With
        `analysis` those runs leave Analysis too, and with `delete` their records are deleted from this
        computer. None when there is no such session. Raises SessionError for a session still running.
        """
        self._refuse_live(session_id)
        summary = next((s for s in self.list_sessions() if s.session_id == session_id), None)
        if summary is None:
            return None
        key = _combination(summary)
        runs = [session_id]
        hidden = self._hidden_recent()
        if analysis or delete:
            # The runs the Recent entry stands for, as list_sessions counts them (its `runs`, which the dialog
            # shows): the earlier ones of the same combination, without those already out of Recent. A run
            # removed from Recent earlier stays where the user left it, in Analysis, never deleted unasked.
            removed = self.removed_sessions()
            since = hidden.get(key, "")
            runs += [meta.session_id for meta in core_list_sessions(self._layout, limit=self.HISTORY_SCAN)
                     if meta.session_id != session_id and meta.session_id not in removed
                     and since < (meta.start_time or "") <= (summary.start_time or "")
                     and (meta.workspace_path or "", tuple(sorted(permission_summary(meta)))) == key]
        deleted = self.remove_from_analysis(runs, delete=delete) if analysis or delete else []
        hidden[key] = summary.start_time or ""
        entries = [{"workspace": w, "permissions": list(p), "until": u} for (w, p), u in hidden.items()]
        self._write_list(self.HIDDEN_RECENT_FILE, entries[-self.HIDDEN_RECENT_MAX:])
        return {"sessions": runs if analysis or delete else [session_id], "deleted": deleted}

    def get_session(self, session_id: str) -> Optional[SessionDetail]:
        """Get detailed information about a session."""
        with self._lock:
            managed = self._sessions.get(session_id)
            if managed:
                return self._build_session_detail(managed)

        # Try loading from disk
        meta = load_metadata(self._layout.session_dir(session_id))
        if meta:
            return self._build_session_detail_from_meta(meta)

        return None

    def get_metadata(self, session_id: str) -> Optional[SessionMetadata]:
        """
        A session's record: the live one while this server holds the session,
        else meta.json. A start that failed before any credential (an expired
        SSO login, a policy that does not resolve) leaves no meta.json, but
        its record stays here, so the session can still be started again.
        """
        with self._lock:
            managed = self._sessions.get(session_id)
            if managed and managed.session:
                return managed.session.metadata
        return load_metadata(self._layout.session_dir(session_id))

    def _build_session_detail(self, managed: ManagedSession) -> SessionDetail:
        """Build SessionDetail from a managed session."""
        profiles: list[ProfileInfo] = []
        credentials: dict[str, CredentialInfo] = {}

        if managed.session:
            for state in managed.session._states:
                profiles.append(ProfileInfo(
                    name=state.name,
                    account_id=state.account_id,
                    region=state.region,
                    caller_arn=state.caller_arn,
                    role_arn=state.role.role_arn if state.role else None,
                ))

                if state.credentials:
                    now = time.time()
                    expires_ts = state.credentials.expiration.timestamp()
                    remaining = int(expires_ts - now)

                    if remaining <= 0:
                        status = CredentialStatus.EXPIRED
                    elif remaining < 10 * 60:
                        status = CredentialStatus.EXPIRING_SOON
                    else:
                        status = CredentialStatus.ACTIVE

                    credentials[state.name] = CredentialInfo(
                        status=status,
                        expires_at=state.credentials.expiration,
                        expires_in_seconds=max(0, remaining),
                    )

        return SessionDetail(
            session_id=managed.session_id,
            workspace=managed.workspace,
            status=managed.status,
            profiles=profiles,
            permissions=permission_summary(managed.session.metadata) if managed.session else [],
            credentials=credentials,
            start_time=self._get_start_time(managed),
            end_time=managed.end_time,
            pending_permissions=list(managed.pending_requests.values()),
            granted_permissions=[
                GrantInfo(**g.to_dict()) for g in managed.session.grants
            ] if managed.session and managed.status == SessionStatus.RUNNING else [],
            given_back=[GivenBackInfo(**g) for g in managed.session.given_back]
            if managed.session and managed.status == SessionStatus.RUNNING else [],
            credentials_revoked=bool(managed.session and managed.session.credentials_revoked),
            git_findings=list(managed.session.metadata.git_findings) if managed.session else [],
            **self._agents_and_editor(managed.session.metadata if managed.session else None),
            error=managed.error,
            guard_raised=managed.session.metadata.guard_raised if managed.session else {},
            start_options=managed.session.metadata.start_options if managed.session else None,
            budget=load_usage(managed.session.session_dir) if managed.session else None,
            monitor=dict(managed.session.monitor.status) if managed.session and managed.session.monitor
            and managed.status == SessionStatus.RUNNING else None,
            resume=resume_state(managed.session.session_dir) if managed.session else None,
        )

    def _build_session_detail_from_meta(self, meta: SessionMetadata) -> SessionDetail:
        """Build SessionDetail from stored metadata."""
        profiles = [
            ProfileInfo(
                name=p,
                account_id=meta.accounts[i] if i < len(meta.accounts) else None,
                region=meta.regions.get(p),
                caller_arn=meta.caller_arns.get(p),
                role_arn=meta.roles.get(p),
            )
            for i, p in enumerate(meta.profiles)
        ]

        return SessionDetail(
            session_id=meta.session_id,
            workspace=meta.workspace_path,
            status=SessionStatus.STOPPED,
            profiles=profiles,
            permissions=permission_summary(meta),
            credentials={},
            start_time=meta.start_time,
            end_time=meta.end_time,
            pending_permissions=[],
            git_findings=meta.git_findings,
            **self._agents_and_editor(meta),
            guard_raised=meta.guard_raised,
            start_options=meta.start_options,
            budget=load_usage(self._layout.session_dir(meta.session_id)),
            resume=resume_state(self._layout.session_dir(meta.session_id)),
        )

    @staticmethod
    def _agents_and_editor(meta: Optional[SessionMetadata]) -> dict[str, Any]:
        """The agents and the editor a session ran with, from its record ({} before it has one)."""
        if meta is None:
            return {}
        return {"agents": [agent.name for agent in session_agents(meta)], "ide": meta.ide, "attach": meta.attach,
                # Started with its editor (not --ide none): the one Reopen editor can give back.
                "launch_ide": (meta.start_options or {}).get("launch_ide", True) is not False}

    def _get_profiles(self, managed: ManagedSession) -> list[str]:
        if managed.session:
            return [s.name for s in managed.session._states]
        return []

    def _get_accounts(self, managed: ManagedSession) -> list[str]:
        if managed.session:
            return [s.account_id for s in managed.session._states]
        return []

    def _get_start_time(self, managed: ManagedSession) -> Optional[str]:
        if managed.session:
            return managed.session.metadata.start_time
        return None

    def start_session(
        self,
        workspace: str,
        config: Optional[Config] = None,
        launch_ide: bool = True,
        config_path: Optional[Path] = None,
        options: Optional[dict[str, Any]] = None,
    ) -> str:
        """
        Start a new session in a background thread.

        Returns the session_id immediately; the session starts asynchronously.
        `options` is the `cactus start` record kept in meta.json for "start again".
        """
        config = config or Config.load()

        with self._lock:
            # Check for existing session on this workspace
            for existing in self._sessions.values():
                if existing.workspace == workspace and existing.status in (
                    SessionStatus.STARTING, SessionStatus.RUNNING,
                ):
                    raise SessionError(f"Session already running on {workspace}")

            # Create session object (under the lock: two concurrent starts on
            # the same workspace must not both pass the check above)
            session = Session(
                config=config,
                workspace_path=workspace,
                launch_ide=launch_ide,
                layout=self._layout,
                assume_yes=True,  # No terminal prompts in API mode
                config_path=config_path,  # the automatic report reads the same file
                options=options,
            )
            session.api_owned = True
            # channel.notify: the session's chat (localchat.py) acts through this server's own paths.
            session.phone_hooks = self._phone_hooks(session)

            managed = ManagedSession(
                session_id=session.session_id,
                workspace=workspace,
                status=SessionStatus.STARTING,
                session=session,
            )
            self._sessions[session.session_id] = managed

        # Start session in background thread
        thread = threading.Thread(
            target=self._run_session,
            args=(managed,),
            daemon=True,
        )
        managed.thread = thread
        thread.start()

        return session.session_id

    def _phone_hooks(self, session: Session) -> PhoneHooks:
        """How a session's chat answers, revokes and stops: as the Web UI does, so the UI sees it at once."""
        session_id = session.session_id
        return PhoneHooks(answer=lambda request_id, approve, checks, shown: self._phone_answer(
                              session_id, request_id, approve, checks, shown),
                          revoke=lambda: self.revoke_credentials(session_id) or [],
                          stop=session.request_stop,
                          listed=lambda request_id: self._phone_listed(session_id, request_id))

    def _phone_listed(self, session_id: str, request_id: str) -> Optional[Incoming]:
        """
        This server's copy of a request, for the session's chat to show: the
        version the Web UI shows and an answer applies (the chat's own read of
        the file may be another, if the container rewrote it). None when it is
        not waiting for an answer here.
        """
        with self._lock:
            managed = self._sessions.get(session_id)
            if managed is None:
                return None
            if request_id not in managed.pending_requests and request_id not in managed.answering:
                # Seen by the chat before this server's poll listed it: listed now, as the poll does.
                self._poll_permission_requests(managed)
            if request_id not in managed.pending_requests:
                return None
            return managed.incoming.get(request_id)

    def _phone_answer(self, session_id: str, request_id: str, approve: bool,
                      checks: Optional[CheckOutcome], shown: str) -> Optional[str]:
        """An answer from the session's chat on the version it showed (`shown`): None once applied, or why it was not."""
        with self._lock:
            managed = self._sessions.get(session_id)
            if managed is None:
                return "the session is no longer running"
            if request_id not in managed.pending_requests and request_id not in managed.answering:
                # Shown in the chat before this server's poll listed it: listed now, as the poll does.
                self._poll_permission_requests(managed)
        try:
            if not self.respond_to_permission(session_id, request_id, "approve" if approve else "deny",
                                              checks=checks, by="phone", shown=shown):
                return "answered on the computer"
        except RequestChanged:
            return "it changed since it was shown here, so nothing was applied; it is shown again as it stands"
        return None

    def wait_running(self, session_id: str, timeout: float) -> bool:
        """Wait until the session runs (True), or ended, failed or took longer than `timeout` (False)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                managed = self._sessions.get(session_id)
            if managed is None or managed.status in (SessionStatus.ERROR, SessionStatus.STOPPING, SessionStatus.STOPPED):
                return False
            if managed.status == SessionStatus.RUNNING:
                return True
            time.sleep(2)
        return False

    def _run_session(self, managed: ManagedSession) -> None:
        """Run a session in a background thread."""
        session = managed.session
        try:
            session.start()
            managed.status = SessionStatus.RUNNING

            self._broadcast(WSEvent(
                type=WSEventType.SESSION_STARTED,
                session_id=managed.session_id,
                data={"workspace": managed.workspace},
            ))

            # Same loop as Session.wait(), minus the terminal: requests are
            # answered through the API, the Claude login is kept in sync here.
            while not managed._stop_event.is_set():
                session._sync_login()
                session.handle_editor_request()
                # The live monitor's alerts: the UI offers the revocation the
                # terminal would ask about (Session.handle_alerts).
                for alert in session.drain_alerts():
                    self._broadcast(WSEvent(type=WSEventType.MONITOR_ALERT, session_id=managed.session_id,
                                            data=alert.to_dict()))
                managed._stop_event.wait(timeout=1.0)

        except Exception as e:
            managed.status = SessionStatus.ERROR
            managed.error = str(e)

            self._broadcast(WSEvent(
                type=WSEventType.SESSION_ERROR,
                session_id=managed.session_id,
                data={"error": str(e)},
            ))
        finally:
            try:
                session.stop()
            except Exception as e:
                if managed.error is None:
                    managed.error = f"stop failed: {e}"
                    managed.status = SessionStatus.ERROR

            managed.end_time = session.metadata.end_time or _now()
            if managed.status != SessionStatus.ERROR:
                managed.status = SessionStatus.STOPPED
            with self._lock:
                managed.pending_requests.clear()
                managed.incoming.clear()

            self._broadcast(WSEvent(
                type=WSEventType.SESSION_STOPPED,
                session_id=managed.session_id,
                data={"error": managed.error} if managed.error else {},
            ))

    def stop_session(self, session_id: str, timeout: float = 30) -> bool:
        """Stop a running (or still starting) session."""
        with self._lock:
            managed = self._sessions.get(session_id)
            if not managed:
                return False
            if managed.status not in (SessionStatus.STARTING, SessionStatus.RUNNING):
                return False

            if managed.status == SessionStatus.RUNNING:
                managed.status = SessionStatus.STOPPING
            # A starting session notices the flag as soon as start() returns.
            managed._stop_event.set()

        # Wait for thread to finish (with timeout)
        if managed.thread:
            managed.thread.join(timeout=timeout)

        return True

    def stop_all(self, timeout: float = STOP_ALL_TIMEOUT) -> list[str]:
        """
        Tear down every live session (server shutdown), all at once: each is
        asked to stop before any is waited for, and stops in its own thread,
        so every session gets the whole `timeout`, however many there are.

        Returns:
            The sessions still tearing down when the time ran out. Their
            threads die with the server; the next server start ends them
            (clean_up_orphans).
        """
        with self._lock:
            live = [
                m for m in self._sessions.values()
                if m.status in (SessionStatus.STARTING, SessionStatus.RUNNING)
            ]
            for managed in live:
                if managed.status == SessionStatus.RUNNING:
                    managed.status = SessionStatus.STOPPING
                managed._stop_event.set()

        deadline = time.time() + timeout
        for managed in live:
            if managed.thread:
                managed.thread.join(timeout=max(0.0, deadline - time.time()))
        left = [m.session_id for m in live if m.thread and m.thread.is_alive()]
        if left:
            print(f"Sessions still stopping after {timeout:.0f} s: {', '.join(left)}. What they left is cleaned "
                  f"up when this server starts again, or by `cactus stop <workspace>`.")
        return left

    def respond_to_permission(
        self,
        session_id: str,
        request_id: str,
        action: str,
        edited_statements: Optional[list[dict[str, Any]]] = None,
        checks: Optional[CheckOutcome] = None,
        by: str = "ui",
        shown: Optional[str] = None,
    ) -> bool:
        """
        Respond to a permission request.

        The answer is applied by the core `Session._handle_request`: the
        action stands in for the keyboard, `edited_statements` for the
        editor. Returns False when the session or request is unknown (or was
        answered by another client first). `shown` is the fingerprint of the
        version the answer was given on (the session's chat,
        requestchat.request_digest): the one this server holds must be it.

        Raises:
            RequestChanged: the request this server holds is not the version
                that was shown (`shown`); nothing was applied, it stays waiting.
            SessionError: the edited statements are invalid, or applying the
                answer failed.
        """
        # Map action to the letters the terminal prompt takes
        answer_key = {"approve": "y", "always": "a", "deny": "n"}
        if action not in answer_key:
            action = "deny"

        with self._lock:
            managed = self._sessions.get(session_id)
            if not managed or managed.status != SessionStatus.RUNNING:
                return False
            if request_id not in managed.pending_requests:
                return False

            session = managed.session
            if not session or not session._channel:
                return False

            info = managed.pending_requests[request_id]
            item = managed.incoming.get(request_id)
            if item is None:
                return False
            if shown is not None and request_digest(item.data) != shown:
                # What was shown is what is approved: never another version of the file, whatever its id.
                raise RequestChanged(f"request {request_id} is not the version that was shown")

            network = info.type in (TYPE_NETWORK, TYPE_GIT_PUSH)
            if network:
                # Hosts or a branch: nothing to edit or analyse; the core applies the answer.
                del managed.pending_requests[request_id]
                del managed.incoming[request_id]
                managed.answering.add(request_id)
            else:
                state = next((s for s in session._states if s.name == info.profile), None)
                if state is None:
                    return False

                # Validate an edit up front, exactly as the core would, so the
                # editor step below cannot fail and fall back to the unedited request.
                statements: Optional[list[dict[str, Any]]] = None
                if edited_statements is not None and action != "deny":
                    try:
                        _request, _state, removed, _ = session.prepare_request(item)
                        statements = parse_statements(edited_statements, request_id)
                        base = without_statements(state.policy.grants, [st for g in removed for st in g.statements])
                        state.policy.with_grants(base + statements)
                    except (RequestError, PolicyError) as e:
                        raise SessionError(f"Invalid edited statements: {e}") from e
                    if statements == info.statements:
                        statements = None  # nothing changed

                # Only one client answers: the request leaves the pending set now,
                # before the STS call, which runs without the manager lock.
                del managed.pending_requests[request_id]
                del managed.incoming[request_id]
                # The findings the user saw (none if the check had not finished):
                # passed to the core so it neither runs them again nor asks about a fix. Both are
                # this item's: the server's ran on it, the chat's on the version `shown` matched.
                checks = managed.outcomes.pop(request_id, None) or checks or CheckOutcome()
                managed.answering.add(request_id)

        if network:
            try:
                session._handle_request(item, lambda _prompt: answer_key[action])
            except Exception as e:
                raise SessionError(f"Failed to apply the {info.type} request: {e}") from e
            finally:
                with self._lock:
                    managed.answering.discard(request_id)
                self._broadcast(WSEvent(type=WSEventType.PERMISSION_RESPONDED, session_id=session_id,
                                        data={"request_id": request_id, "action": action, "by": by}))
            return True

        answers = (["e"] if statements is not None else []) + [answer_key[action]]

        def prompt_input(_prompt: str) -> str:
            if answers:
                return answers.pop(0)
            # The core asks again only when the edit was not applied: deny
            # rather than grant the statements the user did not approve.
            return "n"

        def open_editor(path: Path) -> None:
            path.write_text(pretty_statements(statements) + "\n", encoding="utf-8")

        credentials_before = state.credentials
        try:
            session._handle_request(item, prompt_input, open_editor, checks=checks)
        except Exception as e:
            raise SessionError(f"Failed to apply permission: {e}") from e
        finally:
            with self._lock:
                managed.answering.discard(request_id)
            # Broadcast that it was handled
            self._broadcast(WSEvent(
                type=WSEventType.PERMISSION_RESPONDED,
                session_id=session_id,
                data={
                    "request_id": request_id,
                    "action": action,
                    "by": by,  # the Web UI (or VS Code), or the session's chat
                },
            ))

        # A grant scopes new credentials and rewrites the credential file.
        if state.credentials is not credentials_before:
            self._broadcast(WSEvent(
                type=WSEventType.CREDENTIALS_RENEWED,
                session_id=session_id,
                data={"profile": state.name},
            ))

        return True

    def remove_grants(self, session_id: str, grant_ids: Optional[list[str]] = None) -> Optional[list[str]]:
        """
        Take granted permissions back (those in `grant_ids`, or all) from a
        running session; see Session.remove_grants. Returns the warnings, or
        None when the session is not running here.

        Raises:
            SessionError: unknown grant, credentials revoked, or GetScopedCredentials failed.
        """
        session = self._running_session(session_id)
        if session is None:
            return None
        # STS and IAM calls: outside the manager lock, like a permission answer.
        warnings = session.remove_grants(grant_ids)
        self._broadcast(WSEvent(
            type=WSEventType.PERMISSIONS_REMOVED, session_id=session_id,
            data={"grant_ids": grant_ids, "warnings": warnings},
        ))
        return warnings

    def reconfigure(self, session_id: str, config: Config, options: dict[str, Any]) -> Optional[ReconfigureResult]:
        """
        Change a running session's AWS access (Session.reconfigure). Returns the warnings, whether anything
        changed and the pending requests denied with a removed profile, or None when the session is not
        running here.

        Raises:
            SessionError: the change cannot be applied; the session keeps what it had.
        """
        session = self._running_session(session_id)
        if session is None:
            return None
        before = [(state, state.credentials) for state in session._states]
        warnings = session.reconfigure(config, options)  # STS calls: outside the manager lock
        # Changed when a profile came, went or was given new credentials: the core keeps the very same
        # state, credentials included, for a profile whose access is the same.
        after = list(session._states)
        changed = session.changed_other or len(after) != len(before) or any(
            state is not old or state.credentials is not credentials
            for state, (old, credentials) in zip(after, before, strict=False))  # lengths compared first
        denied = self._deny_removed_profiles(session_id, session)
        self._broadcast(WSEvent(type=WSEventType.SESSION_RECONFIGURED, session_id=session_id,
                                data={"warnings": warnings, "changed": changed, "denied": denied}))
        return ReconfigureResult(warnings=warnings, changed=changed, denied=denied)

    def _deny_removed_profiles(self, session_id: str, session: Session) -> list[str]:
        """
        Answer as denied the pending requests of profiles the session no longer has: nothing could grant
        them any more (no credentials to scope), so they would stay listed and the agent's `cactus-perm wait`
        would never end. Returns their ids.
        """
        profiles = {state.name for state in session._states}
        with self._lock:
            managed = self._sessions.get(session_id)
            if managed is None:
                return []
            orphans = [info for info in managed.pending_requests.values()
                       if info.type not in (TYPE_NETWORK, TYPE_GIT_PUSH) and info.profile not in profiles]
            for info in orphans:
                del managed.pending_requests[info.id]
                managed.incoming.pop(info.id, None)
                managed.outcomes.pop(info.id, None)
        channel = session._channel
        for info in orphans:
            message = (f"the user removed profile {info.profile} from this session while the request was pending; "
                       f"nothing was granted")
            if channel is not None:
                try:
                    channel.log(info.id, STATUS_DENIED, message, extra={"profile": info.profile})
                    channel.respond(info.id, STATUS_DENIED, message)
                except OSError as e:
                    print(f"Warning: cannot answer request {info.id}: {e}")
            self._broadcast(WSEvent(type=WSEventType.PERMISSION_RESPONDED, session_id=session_id,
                                    data={"request_id": info.id, "action": "deny", "by": "reconfigure"}))
        return [info.id for info in orphans]

    def revoke_credentials(self, session_id: str) -> Optional[list[str]]:
        """
        Revoke a running session's AWS credentials, leaving its container up;
        see Session.revoke_credentials. Returns the warnings, or None when the
        session is not running here.
        """
        session = self._running_session(session_id)
        if session is None:
            return None
        warnings = session.revoke_credentials()
        self._broadcast(WSEvent(
            type=WSEventType.CREDENTIALS_REVOKED, session_id=session_id, data={"warnings": warnings},
        ))
        return warnings

    def _running_session(self, session_id: str) -> Optional[Session]:
        with self._lock:
            managed = self._sessions.get(session_id)
            if not managed or managed.status != SessionStatus.RUNNING or managed.session is None:
                return None
            return managed.session

    def get_active_count(self) -> int:
        """Get the number of active sessions."""
        with self._lock:
            return sum(
                1 for m in self._sessions.values()
                if m.status == SessionStatus.RUNNING
            )


# Singleton instance
_manager: Optional[SessionManager] = None


def get_session_manager() -> SessionManager:
    """Get or create the singleton SessionManager."""
    global _manager
    if _manager is None:
        _manager = SessionManager()
    return _manager
