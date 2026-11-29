"""
Host filesystem helpers for the UI: pick a workspace or a policy file
graphically, and the workspaces of recent sessions.

The listing is what a file dialog shows the same user: directories and
(optionally) files, never dotfiles (~/.aws, ~/.ssh: no workspace or policy
is picked there), symlinks never followed.

Not confined to a directory: a workspace can be anywhere the user keeps one
(a WSL user's /mnt/c, another disk), and the caller is that user, with the
API token, on loopback (auth.py, security.py). What is asked for must be an
absolute path, taken as its normal form.
"""

import os
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, status

from cactus.session import list_sessions

from ..models import DirEntry, DirListing, ErrorResponse, PathStat
from ..session_manager import get_session_manager


router = APIRouter(tags=["filesystem"])

MAX_ENTRIES = 2000


def _absolute(path: str) -> Path:
    """
    The absolute path the request names, normalised (no `.` or `..` left), or
    400; `~` is the user's home, as typed in the workspace field. A NUL byte
    would make the filesystem calls raise ValueError, a 500, instead of
    saying what is wrong.
    """
    if "\0" in path:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="path must not contain a NUL character")
    target = os.path.normpath(os.path.expanduser(path))
    # Absolute: on the platforms Cactus runs on (Linux, macOS, WSL), a normal path that starts at the root.
    if not target.startswith("/"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="path must be absolute")
    return Path(target)


@router.get(
    "/fs/stat",
    response_model=PathStat,
    summary="Whether a path exists",
    description="For the session form: a workspace that does not exist yet is created only after the user confirms.",
    responses={400: {"model": ErrorResponse, "description": "Not an absolute path"}},
)
def stat_path(path: str = Query(..., description="Absolute path")) -> PathStat:
    target = _absolute(path)
    try:
        resolved = target.resolve()
        return PathStat(path=str(resolved), exists=resolved.exists(), is_dir=resolved.is_dir())
    except OSError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"cannot check {target}: {e.strerror}") from e


@router.get(
    "/fs/list",
    response_model=DirListing,
    summary="List a directory",
    description="Subdirectories (and files, with files=true) of a directory on the host; hidden entries are omitted.",
    responses={400: {"model": ErrorResponse, "description": "Not a readable directory"}},
)
def list_directory(
    path: Optional[str] = Query(None, description="Absolute directory; the home directory when omitted"),
    files: bool = Query(False, description="Include files"),
) -> DirListing:
    directory = _absolute(path) if path else Path.home()
    try:
        directory = directory.resolve()
        if not directory.is_dir():
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"{directory} is not a directory")
        names = sorted(os.listdir(directory), key=str.lower)
    except OSError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"cannot read {directory}: {e.strerror}") from e

    entries: list[DirEntry] = []
    for name in names:
        if name.startswith("."):
            continue
        entry = directory / name
        try:
            if entry.is_symlink():
                continue  # never followed: a workspace must be a real directory
            if entry.is_dir():
                entries.append(DirEntry(name=name, path=str(entry), type="dir"))
            elif files and entry.is_file():
                entries.append(DirEntry(name=name, path=str(entry), type="file"))
        except OSError:
            continue
        if len(entries) >= MAX_ENTRIES:
            break
    entries.sort(key=lambda e: (e.type != "dir", e.name.lower()))
    parent = str(directory.parent) if directory.parent != directory else None
    return DirListing(path=str(directory), parent=parent, entries=entries)


@router.get(
    "/workspaces",
    response_model=list[str],
    summary="Recent workspaces",
    description="Workspace directories of recent sessions, most recent first, that still exist.",
)
def recent_workspaces() -> list[str]:
    seen: list[str] = []
    for meta in list_sessions(get_session_manager().layout, limit=50):
        ws = meta.workspace_path
        if ws and ws not in seen and Path(ws).is_dir():
            seen.append(ws)
    return seen
