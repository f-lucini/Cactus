"""
The permissions saved for a workspace with "Always" (workspaces/<hash>/policies/<profile>.json): what every
later session there gets on top of its policy, whatever policy it starts with. Listed for the Permissions
page's Workspace tab and the start form's note, and removed from there. Reading and removing touch only
the host's own files: nothing reaches AWS or a running session (a session running on the workspace keeps
what it has until it is taken back on the Requests tab).
"""

from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field

from cactus.session import SessionError, remove_saved_grant, saved_grants

from ..session_manager import get_session_manager

router = APIRouter(prefix="/permissions", tags=["permissions"])


class SavedGrants(BaseModel):
    """One workspace's saved statements for one profile."""
    workspace_hash: str
    workspace: Optional[str] = Field(None, description="The workspace's path, from the sessions' records")
    profile: str
    statements: list[dict[str, Any]] = []
    error: Optional[str] = Field(None, description="Why the file could not be read")


class RemoveSavedRequest(BaseModel):
    workspace_hash: str = Field(..., pattern="^[0-9a-f]{12}$")
    profile: str = Field(..., max_length=128)
    statement: Optional[dict[str, Any]] = Field(None, description="The statement to remove; none: all of them")


@router.get("/saved", response_model=list[SavedGrants], summary="Permissions saved for workspaces")
def list_saved(workspace: Optional[str] = Query(None, max_length=4096,
                                                description="Only this workspace's (its path)")) -> list[SavedGrants]:
    return [SavedGrants(**entry) for entry in saved_grants(get_session_manager().layout, workspace)]


@router.post("/saved/remove", status_code=status.HTTP_204_NO_CONTENT,
             summary="Remove a saved permission (or all of a profile's) from a workspace")
def remove_saved(request: RemoveSavedRequest) -> None:
    try:
        remove_saved_grant(get_session_manager().layout, request.workspace_hash, request.profile, request.statement)
    except SessionError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
