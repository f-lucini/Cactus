"""
The Claude Code login, shared between workspaces.

Claude Code keeps its OAuth tokens in `.credentials.json` under its config
directory and rewrites the whole file (a new inode) whenever it refreshes them.
Every workspace has its own config directory, so the login is shared by copying,
on the host: `claude-auth/.credentials.json` and the workspace's copy are kept
equal, newest wins - before the container starts, once a second while the
session runs, once more at stop. Refresh tokens are single-use, so a stale copy
is not merely old, it is dead: a symlink (replaced by the rewrite) or a copy
made only at start did not survive the first refresh.
"""

import os
import stat
import tempfile
from pathlib import Path
from typing import Optional

CREDENTIALS_FILE = ".credentials.json"


def sync_login(shared: Path, local: Path) -> Optional[str]:
    """
    Copy the newer of the two files over the other.

    Only regular files count on either side (the local one sits in a directory
    the container writes to, so a symlink there is never followed; it is
    replaced). Equal content only aligns the timestamps, so nothing ping-pongs.

    Returns:
        "to-local", "to-shared", or None when nothing had to be copied.

    Raises:
        OSError: the copy failed.
    """
    shared_stat, local_stat = _regular_file(shared), _regular_file(local)
    if shared_stat is None and local_stat is None:
        return None
    if local_stat is None or (shared_stat is not None and shared_stat.st_mtime_ns > local_stat.st_mtime_ns):
        return "to-local" if _copy(shared, shared_stat, local) else None
    if shared_stat is None or local_stat.st_mtime_ns > shared_stat.st_mtime_ns:
        return "to-shared" if _copy(local, local_stat, shared) else None
    return None


def has_login(path: Path) -> bool:
    """True if `path` is a regular (non-symlink) credentials file, the only kind the sync handles."""
    return _regular_file(path) is not None


def _regular_file(path: Path) -> Optional[os.stat_result]:
    try:
        st = os.lstat(path)
    except OSError:
        return None
    return st if stat.S_ISREG(st.st_mode) else None


def _copy(source: Path, source_stat: os.stat_result, dest: Path) -> bool:
    """Atomic copy keeping the source timestamp; False if the content was already the same."""
    content = source.read_bytes()
    times = (source_stat.st_atime_ns, source_stat.st_mtime_ns)
    dest_stat = _regular_file(dest)
    if dest_stat is not None and dest_stat.st_size == len(content) and dest.read_bytes() == content:
        os.utime(dest, ns=times)
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}-", suffix=".tmp")
    try:
        os.write(fd, content)
        os.close(fd)
        os.chmod(temp_path, 0o600)
        os.utime(temp_path, ns=times)
        os.replace(temp_path, dest)  # replaces a symlink at `dest` too, never follows it
    except Exception:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise
    return True
