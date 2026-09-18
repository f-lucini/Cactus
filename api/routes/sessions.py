"""Session management API routes."""

from fastapi import APIRouter, HTTPException, Path, status

from claude_session.config import Config
from claude_session.session import SessionError

from ..models import (
    ErrorResponse,
    PermissionRequestInfo,
    PermissionResponseRequest,
    SessionDetail,
    SessionSummary,
    StartSessionRequest,
    validate_session_id,
)
from ..session_manager import get_session_manager


router = APIRouter(prefix="/sessions", tags=["sessions"])


def _validate_session_id(session_id: str) -> str:
    """Validate session_id path parameter."""
    try:
        return validate_session_id(session_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get(
    "",
    response_model=list[SessionSummary],
    summary="List all sessions",
    description="Returns active sessions and recent historical sessions.",
)
async def list_sessions() -> list[SessionSummary]:
    manager = get_session_manager()
    return manager.list_sessions()


@router.post(
    "",
    response_model=dict,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start a new session",
    description="Starts a session asynchronously. Returns the session ID immediately.",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid request"},
        409: {"model": ErrorResponse, "description": "Session already running on workspace"},
    },
)
async def start_session(request: StartSessionRequest) -> dict:
    manager = get_session_manager()
    
    try:
        # Build config overrides from request
        config = Config.load(cli_overrides={
            "profiles": request.profiles,
            "ask_access": request.ask_access,
        })
        
        session_id = manager.start_session(
            workspace=request.workspace,
            config=config,
            launch_ide=request.launch_ide,
        )
        
        return {"session_id": session_id, "status": "starting"}
        
    except SessionError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(e),
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )


@router.get(
    "/{session_id}",
    response_model=SessionDetail,
    summary="Get session details",
    responses={
        404: {"model": ErrorResponse, "description": "Session not found"},
    },
)
async def get_session(session_id: str) -> SessionDetail:
    session_id = _validate_session_id(session_id)
    manager = get_session_manager()
    detail = manager.get_session(session_id)
    
    if detail is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session {session_id} not found",
        )
    
    return detail


@router.delete(
    "/{session_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Stop a session",
    responses={
        404: {"model": ErrorResponse, "description": "Session not found or not running"},
    },
)
async def stop_session(session_id: str) -> None:
    session_id = _validate_session_id(session_id)
    manager = get_session_manager()
    
    if not manager.stop_session(session_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session {session_id} not found or not running",
        )


@router.get(
    "/{session_id}/permissions",
    response_model=list[PermissionRequestInfo],
    summary="List pending permission requests",
    responses={
        404: {"model": ErrorResponse, "description": "Session not found"},
    },
)
async def list_permissions(session_id: str) -> list[PermissionRequestInfo]:
    session_id = _validate_session_id(session_id)
    manager = get_session_manager()
    detail = manager.get_session(session_id)
    
    if detail is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session {session_id} not found",
        )
    
    return detail.pending_permissions


@router.post(
    "/{session_id}/permissions/{request_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Respond to a permission request",
    description="Approve, deny, or always-allow a permission request. "
                "Only one client can respond; others see a WebSocket event.",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid request or statements"},
        404: {"model": ErrorResponse, "description": "Session or request not found"},
        409: {"model": ErrorResponse, "description": "Request already handled"},
    },
)
async def respond_to_permission(
    session_id: str,
    request_id: str,
    response: PermissionResponseRequest,
) -> None:
    session_id = _validate_session_id(session_id)
    request_id = _validate_session_id(request_id)  # Same format validation
    manager = get_session_manager()
    
    try:
        if not manager.respond_to_permission(
            session_id=session_id,
            request_id=request_id,
            action=response.action,
            edited_statements=response.edited_statements,
        ):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Session {session_id} or request {request_id} not found",
            )
    except SessionError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )
