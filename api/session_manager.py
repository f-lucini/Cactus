"""
Session manager for the API backend.

Wraps core Session class to run sessions as background tasks,
poll for permission requests, and broadcast events via WebSocket.
"""

import asyncio
import json
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from claude_session.config import Config, Layout
from claude_session.credentials import DEFAULT_RENEWAL_THRESHOLD
from claude_session.permissions import (
    Incoming,
    RequestChannel,
    RequestError,
    check_request,
    parse_request,
    parse_statements,
)
from claude_session.session import (
    Session,
    SessionError,
    SessionMetadata,
    load_metadata,
    list_sessions as core_list_sessions,
)

from .models import (
    CredentialInfo,
    CredentialStatus,
    PermissionRequestInfo,
    ProfileInfo,
    SessionDetail,
    SessionStatus,
    SessionSummary,
    WSEvent,
    WSEventType,
)


@dataclass
class ManagedSession:
    """A session being managed by the API backend."""
    
    session_id: str
    workspace: str
    status: SessionStatus
    session: Optional[Session] = None
    thread: Optional[threading.Thread] = None
    error: Optional[str] = None
    pending_requests: dict[str, PermissionRequestInfo] = field(default_factory=dict)
    _stop_event: threading.Event = field(default_factory=threading.Event)


class SessionManager:
    """
    Manages multiple sessions, polls for permission requests,
    and broadcasts events to connected WebSocket clients.
    """
    
    POLL_INTERVAL = 1.0  # seconds between permission request polls
    
    def __init__(self, layout: Optional[Layout] = None):
        self._layout = layout or Layout()
        self._sessions: dict[str, ManagedSession] = {}
        self._event_callbacks: list[Callable[[WSEvent], None]] = []
        self._lock = threading.Lock()
        self._poll_task: Optional[asyncio.Task] = None
        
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
            except Exception:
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
                self._poll_sessions()
            except asyncio.CancelledError:
                break
            except Exception:
                pass  # Keep polling even on errors
    
    def _poll_sessions(self) -> None:
        """Check each running session for new permission requests."""
        with self._lock:
            for managed in list(self._sessions.values()):
                if managed.status != SessionStatus.RUNNING:
                    continue
                if managed.session is None:
                    continue
                    
                # Poll permission requests
                self._poll_permission_requests(managed)
                
                # Check credential expiry
                self._check_credentials(managed)
    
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
            if item.id in managed.pending_requests:
                continue  # Already known
                
            try:
                if item.error:
                    raise RequestError(item.error)
                request = parse_request(
                    item.id, item.data,
                    [s.name for s in session._states]
                )
                warnings = check_request(request)
                
                info = PermissionRequestInfo(
                    id=request.id,
                    profile=request.profile,
                    reason=request.reason,
                    statements=request.statements,
                    expected_calls=request.expected_calls,
                    warnings=warnings,
                    received_at=datetime.now(timezone.utc).isoformat(),
                )
                managed.pending_requests[item.id] = info
                
                # Broadcast the new request
                self._broadcast(WSEvent(
                    type=WSEventType.PERMISSION_REQUEST,
                    session_id=managed.session_id,
                    data=info.model_dump(),
                ))
            except RequestError:
                # Invalid request - will be handled by the session's own logic
                pass
    
    def _check_credentials(self, managed: ManagedSession) -> None:
        """Check if credentials are expiring soon."""
        session = managed.session
        if not session._states:
            return
            
        now = time.time()
        warn_threshold = 5 * 60  # Warn 5 minutes before expiry
        
        for state in session._states:
            if state.credentials is None:
                continue
            remaining = state.credentials.expiration.timestamp() - now
            if 0 < remaining < warn_threshold:
                self._broadcast(WSEvent(
                    type=WSEventType.CREDENTIALS_EXPIRING,
                    session_id=managed.session_id,
                    data={
                        "profile": state.name,
                        "expires_in_seconds": int(remaining),
                    },
                ))
    
    def list_sessions(self) -> list[SessionSummary]:
        """List all sessions (active and historical)."""
        result: list[SessionSummary] = []
        
        # Active sessions from memory
        with self._lock:
            for managed in self._sessions.values():
                result.append(SessionSummary(
                    session_id=managed.session_id,
                    workspace=managed.workspace,
                    status=managed.status,
                    profiles=self._get_profiles(managed),
                    accounts=self._get_accounts(managed),
                    start_time=self._get_start_time(managed),
                    end_time=None,
                    has_pending_permissions=len(managed.pending_requests) > 0,
                ))
        
        active_ids = {s.session_id for s in result}
        
        # Historical sessions from disk
        for meta in core_list_sessions(self._layout):
            if meta.session_id in active_ids:
                continue
            result.append(SessionSummary(
                session_id=meta.session_id,
                workspace=meta.workspace_path,
                status=SessionStatus.STOPPED,
                profiles=meta.profiles,
                accounts=meta.accounts,
                start_time=meta.start_time,
                end_time=meta.end_time,
                has_pending_permissions=False,
            ))
        
        # Sort by start time, newest first
        result.sort(key=lambda s: s.start_time or "", reverse=True)
        return result
    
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
                    role_arn=state.params.role_arn,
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
            credentials=credentials,
            start_time=self._get_start_time(managed),
            end_time=None,
            pending_permissions=list(managed.pending_requests.values()),
            git_findings=[],
        )
    
    def _build_session_detail_from_meta(self, meta: SessionMetadata) -> SessionDetail:
        """Build SessionDetail from stored metadata."""
        profiles = [
            ProfileInfo(
                name=p,
                account_id=meta.accounts[i] if i < len(meta.accounts) else None,
                region=meta.regions.get(p),
                role_arn=meta.roles.get(p),
            )
            for i, p in enumerate(meta.profiles)
        ]
        
        return SessionDetail(
            session_id=meta.session_id,
            workspace=meta.workspace_path,
            status=SessionStatus.STOPPED,
            profiles=profiles,
            credentials={},
            start_time=meta.start_time,
            end_time=meta.end_time,
            pending_permissions=[],
            git_findings=meta.git_findings,
        )
    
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
    ) -> str:
        """
        Start a new session in a background thread.
        
        Returns the session_id immediately; the session starts asynchronously.
        """
        config = config or Config.load()
        
        # Create session object
        session = Session(
            config=config,
            workspace_path=workspace,
            launch_ide=launch_ide,
            layout=self._layout,
            assume_yes=True,  # No terminal prompts in API mode
        )
        
        managed = ManagedSession(
            session_id=session.session_id,
            workspace=workspace,
            status=SessionStatus.STARTING,
            session=session,
        )
        
        with self._lock:
            # Check for existing session on this workspace
            for existing in self._sessions.values():
                if existing.workspace == workspace and existing.status == SessionStatus.RUNNING:
                    raise SessionError(f"Session already running on {workspace}")
            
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
    
    def _run_session(self, managed: ManagedSession) -> None:
        """Run a session in a background thread."""
        try:
            managed.session.start()
            managed.status = SessionStatus.RUNNING
            
            self._broadcast(WSEvent(
                type=WSEventType.SESSION_STARTED,
                session_id=managed.session_id,
                data={"workspace": managed.workspace},
            ))
            
            # Wait for stop signal
            while not managed._stop_event.is_set():
                # Handle permission requests inline (no terminal prompts)
                # The actual responses come via the API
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
                managed.session.stop()
            except Exception:
                pass
            
            managed.status = SessionStatus.STOPPED
            
            self._broadcast(WSEvent(
                type=WSEventType.SESSION_STOPPED,
                session_id=managed.session_id,
                data={},
            ))
    
    def stop_session(self, session_id: str) -> bool:
        """Stop a running session."""
        with self._lock:
            managed = self._sessions.get(session_id)
            if not managed:
                return False
            if managed.status != SessionStatus.RUNNING:
                return False
            
            managed.status = SessionStatus.STOPPING
            managed._stop_event.set()
        
        # Wait for thread to finish (with timeout)
        if managed.thread:
            managed.thread.join(timeout=30)
        
        return True
    
    def respond_to_permission(
        self,
        session_id: str,
        request_id: str,
        action: str,
        edited_statements: Optional[list[dict[str, Any]]] = None,
    ) -> bool:
        """
        Respond to a permission request.
        
        This writes the response file that the container reads.
        """
        with self._lock:
            managed = self._sessions.get(session_id)
            if not managed or managed.status != SessionStatus.RUNNING:
                return False
            if request_id not in managed.pending_requests:
                return False
            
            session = managed.session
            if not session or not session._channel:
                return False
            
            request_info = managed.pending_requests[request_id]
            
            # Map action to internal format
            action_map = {
                "approve": "session",
                "deny": "deny",
                "always": "always",
            }
            internal_action = action_map.get(action, "deny")
            
            # If edited, validate the new statements
            statements = request_info.statements
            if edited_statements is not None:
                try:
                    statements = parse_statements(edited_statements, request_id)
                except RequestError as e:
                    raise SessionError(f"Invalid edited statements: {e}")
            
            # Find the matching state and handle the response
            state = None
            for s in session._states:
                if s.name == request_info.profile:
                    state = s
                    break
            
            if not state:
                return False
            
            # Write response file (this is what the container reads)
            if internal_action == "deny":
                session._channel.respond(
                    request_id, "denied", "denied via UI"
                )
            else:
                # For approve/always, we need to update the policy and re-assume
                from claude_session.policies import PolicyError
                
                try:
                    candidate = state.policy.with_grants(state.policy.grants + statements)
                    state.policy = candidate
                    state.params.inline_policy = candidate.inline_document
                    
                    with session._lock:
                        session._assume(state)
                        session._write_credentials()
                    
                    if internal_action == "always":
                        from claude_session.policies import save_grant
                        path = session.layout.workspace_policy_file(
                            session.ws_hash, state.name
                        )
                        save_grant(path, statements)
                    
                    session.metadata.session_policies[state.name] = state.policy.to_dict()
                    from claude_session.session import save_metadata
                    save_metadata(session.metadata, session.session_dir)
                    session._write_context()
                    
                    session._channel.respond(
                        request_id, "approved",
                        "approved via UI",
                        {"granted_statements": statements},
                    )
                    
                    self._broadcast(WSEvent(
                        type=WSEventType.CREDENTIALS_RENEWED,
                        session_id=session_id,
                        data={"profile": state.name},
                    ))
                    
                except (PolicyError, Exception) as e:
                    session._channel.respond(
                        request_id, "rejected",
                        f"failed to apply: {e}",
                    )
                    raise SessionError(f"Failed to apply permission: {e}")
            
            # Remove from pending
            del managed.pending_requests[request_id]
            
            # Broadcast that it was handled
            self._broadcast(WSEvent(
                type=WSEventType.PERMISSION_RESPONDED,
                session_id=session_id,
                data={
                    "request_id": request_id,
                    "action": action,
                    "by": "ui",  # Could track which client
                },
            ))
            
            return True
    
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
