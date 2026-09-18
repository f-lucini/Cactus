"""Pydantic models for API requests and responses."""

from datetime import datetime
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field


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
    
    
class PermissionResponseRequest(BaseModel):
    """Request to respond to a permission request."""
    action: str = Field(..., pattern="^(approve|deny|always)$", description="Response action")
    edited_statements: Optional[list[dict[str, Any]]] = Field(
        None, description="Modified statements (for approve/always with edits)"
    )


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
