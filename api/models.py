"""Pydantic models for API requests and responses."""

import re
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field, field_validator


# Session ID format: alphanumeric with hyphens, max 64 chars
SESSION_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


def validate_session_id(session_id: str) -> str:
    """Validate session_id format to prevent path traversal."""
    if not SESSION_ID_PATTERN.match(session_id):
        raise ValueError("Invalid session_id format")
    return session_id


def validate_workspace_path(workspace: str) -> str:
    """Validate workspace path is absolute and exists."""
    path = Path(workspace)
    if not path.is_absolute():
        raise ValueError("Workspace must be an absolute path")
    # Resolve to catch .. traversal
    try:
        resolved = path.resolve()
    except (OSError, ValueError):
        raise ValueError("Invalid workspace path")
    # Must be an existing directory
    if not resolved.is_dir():
        raise ValueError("Workspace must be an existing directory")
    return str(resolved)


class SessionStatus(str, Enum):
    """Session lifecycle status."""
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    STOPPED = "stopped"
    ERROR = "error"


class CredentialStatus(str, Enum):
    """Credential health status."""
    ACTIVE = "active"
    EXPIRING_SOON = "expiring_soon"  # < 10 minutes
    EXPIRED = "expired"
    ERROR = "error"


# --- Request Models ---

class StartSessionRequest(BaseModel):
    """Request to start a new session."""
    workspace: str = Field(..., description="Absolute path to workspace directory")
    profiles: Optional[list[str]] = Field(None, description="AWS profiles to use (defaults to config)")
    policies: Optional[dict[str, list[str]]] = Field(None, description="Profile -> managed policy ARNs")
    ask_access: Optional[bool] = Field(None, description="Enable permission requests")
    launch_ide: bool = Field(True, description="Open VS Code in container")
    
    @field_validator("workspace")
    @classmethod
    def validate_workspace(cls, v: str) -> str:
        return validate_workspace_path(v)
    
    
class PermissionResponseRequest(BaseModel):
    """Request to respond to a permission request."""
    action: str = Field(..., pattern="^(approve|deny|always)$", description="Response action")
    edited_statements: Optional[list[dict[str, Any]]] = Field(
        None, description="Modified statements (for approve/always with edits)"
    )
    
    @field_validator("edited_statements")
    @classmethod
    def validate_statements(cls, v: Optional[list[dict[str, Any]]]) -> Optional[list[dict[str, Any]]]:
        if v is None:
            return v
        # Limit number of statements
        if len(v) > 50:
            raise ValueError("Too many statements (max 50)")
        # Validate each statement has required IAM fields
        for stmt in v:
            if not isinstance(stmt, dict):
                raise ValueError("Each statement must be an object")
            # Must have Effect, Action, Resource at minimum
            if "Effect" not in stmt or stmt["Effect"] not in ("Allow", "Deny"):
                raise ValueError("Statement must have Effect of Allow or Deny")
            if "Action" not in stmt and "NotAction" not in stmt:
                raise ValueError("Statement must have Action or NotAction")
            if "Resource" not in stmt and "NotResource" not in stmt:
                raise ValueError("Statement must have Resource or NotResource")
        return v


class ConfigUpdateRequest(BaseModel):
    """Request to update configuration."""
    profiles: Optional[list[str]] = None
    role_name: Optional[str] = None
    roles: Optional[dict[str, str]] = None
    region: Optional[str] = None
    ask_access: Optional[bool] = None
    policies: Optional[dict[str, Any]] = None
    analysis: Optional[dict[str, Any]] = None
    escalation_guard: Optional[dict[str, Any]] = None


# --- Response Models ---

class ProfileInfo(BaseModel):
    """Information about an AWS profile."""
    name: str
    account_id: Optional[str] = None
    region: Optional[str] = None
    role_arn: Optional[str] = None


class CredentialInfo(BaseModel):
    """Credential status (no secrets exposed)."""
    status: CredentialStatus
    expires_at: Optional[datetime] = None
    expires_in_seconds: Optional[int] = None
    error: Optional[str] = None


class SessionSummary(BaseModel):
    """Summary of a session for list views."""
    session_id: str
    workspace: Optional[str] = None
    status: SessionStatus
    profiles: list[str] = []
    accounts: list[str] = []
    start_time: Optional[str] = None
    end_time: Optional[str] = None
    has_pending_permissions: bool = False


class PermissionRequestInfo(BaseModel):
    """A pending permission request."""
    id: str
    profile: str
    reason: str
    statements: list[dict[str, Any]]
    expected_calls: list[str] = []
    warnings: list[str] = []
    received_at: str


class SessionDetail(BaseModel):
    """Full session details."""
    session_id: str
    workspace: Optional[str] = None
    status: SessionStatus
    profiles: list[ProfileInfo] = []
    credentials: dict[str, CredentialInfo] = {}  # profile -> credential status
    start_time: Optional[str] = None
    end_time: Optional[str] = None
    pending_permissions: list[PermissionRequestInfo] = []
    git_findings: list[str] = []


class ReportSummary(BaseModel):
    """Summary of an available report."""
    session_id: str
    workspace: Optional[str] = None
    start_time: Optional[str] = None
    end_time: Optional[str] = None
    profiles: list[str] = []
    has_report: bool = False
    report_generated_at: Optional[str] = None


class ReportContent(BaseModel):
    """Full report content."""
    session_id: str
    markdown: str
    evidence: Optional[dict[str, Any]] = None
    generated_at: Optional[str] = None


class ConfigResponse(BaseModel):
    """Current configuration."""
    profiles: list[str]
    role_name: str
    roles: dict[str, str]
    region: Optional[str]
    ask_access: bool
    policies: dict[str, Any]
    analysis: dict[str, Any]
    escalation_guard: dict[str, Any]
    config_path: Optional[str] = None


class HealthResponse(BaseModel):
    """Health check response."""
    status: str = "ok"
    version: str
    sessions_active: int = 0


class ErrorResponse(BaseModel):
    """Error response."""
    error: str
    detail: Optional[str] = None


# --- WebSocket Event Models ---

class WSEventType(str, Enum):
    """WebSocket event types."""
    SESSION_STARTED = "session_started"
    SESSION_STOPPED = "session_stopped"
    SESSION_ERROR = "session_error"
    PERMISSION_REQUEST = "permission_request"
    PERMISSION_RESPONDED = "permission_responded"
    CREDENTIALS_RENEWED = "credentials_renewed"
    CREDENTIALS_EXPIRING = "credentials_expiring"


class WSEvent(BaseModel):
    """WebSocket event."""
    type: WSEventType
    session_id: str
    data: dict[str, Any] = {}
    timestamp: str = Field(default_factory=lambda: datetime.utcnow().isoformat())
