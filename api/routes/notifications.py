"""
Notifications raised by a finished analysis.

The analysis runs detached, minutes after the session ended, so it writes what
it found to `~/.cactus/notifications.jsonl` (src/notify.py) instead of
printing into a terminal nobody is watching. The Web UI and the VS Code
extension poll these routes.

Only sessions with evidence of dangerous actions or a security problem produce
a notification: a clean run writes nothing, so an empty list here is the normal
state and not a sign that something failed.
"""

from fastapi import APIRouter, HTTPException, status

from cactus.config import Layout
from cactus.notify import mark_read, read_notifications

from ..models import ErrorResponse, NotificationsReadRequest, NotificationsResponse


router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get(
    "",
    response_model=NotificationsResponse,
    summary="List analysis notifications",
    description="Newest first. `unread_only` hides the ones already acknowledged.",
)
def get_notifications(unread_only: bool = False, limit: int = 100) -> NotificationsResponse:
    path = Layout().notifications
    records = read_notifications(path, limit=max(1, min(limit, 500)))
    unread = sum(1 for r in records if not r.get("read"))
    if unread_only:
        records = [r for r in records if not r.get("read")]
    return NotificationsResponse(path=str(path), unread=unread, notifications=records)


@router.post(
    "/read",
    response_model=NotificationsResponse,
    summary="Mark notifications as read",
    description="With no ids, marks every notification read.",
    responses={500: {"model": ErrorResponse, "description": "The queue could not be written"}},
)
def acknowledge(request: NotificationsReadRequest) -> NotificationsResponse:
    path = Layout().notifications
    try:
        mark_read(path, request.ids)
    except OSError as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail=f"Cannot update {path}: {e}") from e
    return get_notifications()
