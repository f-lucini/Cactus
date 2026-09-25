"""
Host filesystem helpers for the UI: pick a workspace or a policy file
graphically, and the workspaces of recent sessions.

The listing is what a file dialog shows the same user: directories and
(optionally) files, no dotfiles, symlinks reported but never followed.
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


@router.get(
    "/fs/stat",
    response_model=PathStat,
    summary="Whether a path exists",
    description="For the session form: a workspace that does not exist yet is created only after the user confirms.",
    responses={400: {"model": ErrorResponse, "description": "Not an absolute path"}},
)
def stat_path(path: str = Query(..., description="Absolute path")) -> PathStat:
    target = Path(path).expanduser()
    if not target.is_absolute():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="path must be absolute")
    try:
        resolved = target.resolve()
        return PathStat(path=str(resolved), exists=resolved.exists(), is_dir=resolved.is_dir())
    except OSError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"cannot check {target}: {e.strerror}")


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
    hidden: bool = Query(False, description="Include dotfiles"),
) -> DirListing:
    directory = Path(path).expanduser() if path else Path.home()
    if not directory.is_absolute():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="path must be absolute")
    try:
        directory = directory.resolve()
        if not directory.is_dir():
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"{directory} is not a directory")
        names = sorted(os.listdir(directory), key=str.lower)
    except OSError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"cannot read {directory}: {e.strerror}")

    entries: list[DirEntry] = []
    for name in names:
        if name.startswith(".") and not hidden:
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
    if parent is None and os.name == "nt":
        # A drive root has no parent: the other drives are listed first, so
        # the dialog can reach them.
        entries[:0] = [DirEntry(name=drive, path=drive, type="dir") for drive in _other_drives(directory)]
    return DirListing(path=str(directory), parent=parent, entries=entries)


def _other_drives(current: Path) -> list[str]:
    """The Windows drives other than `current`'s, as roots (D:\\)."""
    drives = os.listdrives() if hasattr(os, "listdrives") else [f"{c}:\\" for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                                                                  if os.path.exists(f"{c}:\\")]
    return [d for d in drives if d.upper() != current.anchor.upper()]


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
