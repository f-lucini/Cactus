"""
The Claude Code login, shared between workspaces.

Claude Code keeps its OAuth tokens in `.credentials.json` under its config
directory and rewrites the whole file (a new inode) whenever it refreshes them.
Every workspace has its own config directory, so the login is shared by copying,
on the host: `claude-auth/.credentials.json` and the workspace's copy are kept
equal, best-token wins - before the container starts, once a second while the
session runs, once more at stop. Refresh tokens are single-use, so a stale copy
is not merely old, it is dead: a symlink (replaced by the rewrite) or a copy
made only at start did not survive the first refresh.

Token selection priority:
1. Valid (non-expired) tokens, by latest expiresAt - the one that expires last wins
2. Expired tokens that still have tokens (refresh might work), by latest mtime
3. Files without tokens are never selected

One exception to best-token-wins: when a refresh fails (or on /logout) the CLI
rewrites the file with the tokens emptied. Copied around as the newest, that
one file would log every workspace and the report analysis out at once, so a
token-less file never replaces a login; the login is put back over it instead.

A workspace's copy is written by the container, so it is hostile input: each
file is opened once, without following a symlink, and the bytes that were
ranked are the bytes that are copied (a symlink swapped in between the two
cannot make the host copy one of its own files). An `expiresAt` that is not a
number, or lies further ahead than any token Claude Code issues, ranks as an
expired token: a made-up expiry cannot win the shared login for good.

Where a login is looked for (`refresh_shared_login`): the shared copy, every
workspace's copy, and the host's own Claude Code login (`$CLAUDE_CONFIG_DIR` or
`~/.claude`). The best token is copied over the shared one before a
session or an analysis starts, so a login made on the host (or in a workspace
whose session crashed before its copy was synced) is picked up. The host's
file is only ever read: nothing the tool does writes into `~/.claude`.
"""

import json
import os
import stat
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

from .agents import CLAUDE_CODE
from .credentials import replace, same_file
from .host import windows_home

CREDENTIALS_FILE = CLAUDE_CODE.login_file  # ".credentials.json"
HOST_CLAUDE_DIR = ".claude"

# A login file is a few hundred bytes; anything much larger is not one.
MAX_LOGIN_BYTES = 64 * 1024
# Claude Code's access tokens last hours (8 today); an expiry further ahead
# than this was not written by Claude Code.
MAX_EXPIRY_AHEAD_MS = 48 * 3600 * 1000


def host_login_paths() -> list[Path]:
    """
    The host's own Claude Code login file(s).

    Searches in order:
    1. $CLAUDE_CONFIG_DIR (if set)
    2. ~/.claude (Linux/WSL home)
    3. Windows user home/.claude (when running in WSL)
    """
    paths: list[Path] = []
    config_dir = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
    if config_dir:
        paths.append(Path(config_dir).expanduser() / CREDENTIALS_FILE)
    paths.append(Path.home() / HOST_CLAUDE_DIR / CREDENTIALS_FILE)

    # On WSL, also the login of Claude Code on the Windows side
    win_home = windows_home()
    if win_home:
        paths.append(win_home / HOST_CLAUDE_DIR / CREDENTIALS_FILE)

    return list(dict.fromkeys(paths))


@dataclass
class _Login:
    """One login file as read, once: its stat, its bytes and their expiry."""

    path: Path
    stat: os.stat_result
    content: bytes
    expires_at: Optional[int]  # None: no tokens (logged out, or not a login at all)

    @property
    def has_tokens(self) -> bool:
        return self.expires_at is not None

    def score(self, now_ms: int) -> tuple[int, int, int]:
        """Higher is better: has tokens, then valid, then latest expiry (valid) or newest mtime (expired)."""
        if not self.has_tokens:
            return (0, 0, self.stat.st_mtime_ns)
        if self.expires_at > now_ms:
            return (1, 1, self.expires_at)
        return (1, 0, self.stat.st_mtime_ns)


def newest_login(candidates: Iterable[Path]) -> Optional[Path]:
    """
    The candidate that is a regular file with tokens and is the "best" login.

    Selection priority:
    1. Files with valid (non-expired) tokens, by latest expiresAt
    2. If none are valid, files with tokens (may still have a usable refresh token), by latest mtime
    """
    best = _best([_read(path) for path in candidates])
    return best.path if best else None


def _best(logins: list[Optional["_Login"]]) -> Optional[_Login]:
    now_ms = int(time.time() * 1000)
    with_tokens = [login for login in logins if login is not None and login.has_tokens]
    return max(with_tokens, key=lambda login: login.score(now_ms), default=None)


def adopt_newest_login(shared: Path, candidates: Iterable[Path]) -> Optional[Path]:
    """
    Copy the best login among `candidates` over `shared` when it is better than
    the shared one (or the shared one is missing or logged out).

    "Best" means: valid (non-expired) token with latest expiresAt, or if none
    are valid, the newest by mtime that still has tokens.

    Returns:
        The path that was copied, or None when the shared copy was already the best.

    Raises:
        OSError: the copy failed.
    """
    paths = list(dict.fromkeys([*candidates, shared]))
    source = _best([_read(path) for path in paths])
    if source is None or source.path == shared:
        return None
    return source.path if _copy(source, shared) else None


def refresh_shared_login(shared: Path, workspaces_dir: Path) -> Optional[Path]:
    """
    Bring the shared login up to date from every place a login may be: the
    workspaces' copies (`<workspaces_dir>/*/claude-data/.credentials.json`) and
    the host's own Claude Code login. Returns the path adopted, or None.

    Raises:
        OSError: the copy failed.
    """
    candidates: list[Path] = [shared]
    try:
        for entry in sorted(workspaces_dir.iterdir()):
            if entry.is_dir() and not entry.is_symlink():
                candidates.append(entry / "claude-data" / CREDENTIALS_FILE)
    except OSError:
        pass
    candidates += host_login_paths()
    return adopt_newest_login(shared, candidates)


def sync_login(shared: Path, local: Path) -> Optional[str]:
    """
    Copy the better of the two files over the other.

    "Better" means: valid (non-expired) token with later expiresAt wins.
    If both are expired or neither has expiresAt, fall back to mtime.
    A file without tokens never replaces one with tokens.

    Returns:
        "to-local", "to-shared", or None when nothing had to be copied.

    Raises:
        OSError: the copy failed.
    """
    shared_login, local_login = _read(shared), _read(local)
    if shared_login is None and local_login is None:
        return None
    if shared_login is None:
        return "to-shared" if _copy(local_login, shared) else None
    if local_login is None:
        return "to-local" if _copy(shared_login, local) else None
    now_ms = int(time.time() * 1000)
    shared_score, local_score = shared_login.score(now_ms), local_login.score(now_ms)
    if shared_score == local_score:
        return None
    if shared_score > local_score:
        return "to-local" if _copy(shared_login, local) else None
    return "to-shared" if _copy(local_login, shared) else None


def has_login(path: Path) -> bool:
    """True if `path` is a regular (non-symlink) credentials file that holds OAuth tokens."""
    login = _read(path)
    return login is not None and login.has_tokens


def _expires_at(content: bytes) -> Optional[int]:
    """
    The expiresAt (ms) of a file with tokens, or None if logged out / not a
    login. A missing, non-numeric or implausibly distant expiresAt is 0: the
    file still has tokens, and ranks as expired (by mtime).
    """
    try:
        data = json.loads(content)
    except (ValueError, RecursionError):
        return None
    oauth = data.get("claudeAiOauth") if isinstance(data, dict) else None
    if not isinstance(oauth, dict):
        return None
    if not (oauth.get("accessToken") or oauth.get("refreshToken")):
        return None  # logged out
    value = oauth.get("expiresAt")
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return 0
    if value > time.time() * 1000 + MAX_EXPIRY_AHEAD_MS:
        return 0
    return int(value)


def _read(path: Path) -> Optional[_Login]:
    """
    `path` read once, if it is a regular file (a symlink is not followed, a
    FIFO does not block) of a sensible size; None otherwise.
    """
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        before = os.lstat(path)
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        # Windows has no O_NOFOLLOW: what was opened must be what lstat saw.
        if not same_file(before, st) or not stat.S_ISREG(st.st_mode) or st.st_size > MAX_LOGIN_BYTES:
            return None
        chunks, size = [], 0
        while size <= MAX_LOGIN_BYTES:
            chunk = os.read(fd, MAX_LOGIN_BYTES + 1 - size)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        if size > MAX_LOGIN_BYTES:
            return None
    except OSError:
        return None
    finally:
        os.close(fd)
    content = b"".join(chunks)
    return _Login(path=path, stat=st, content=content, expires_at=_expires_at(content))


def _copy(source: _Login, dest: Path) -> bool:
    """Atomic copy of the bytes read, keeping the source timestamp; False if the content was already the same."""
    times = (source.stat.st_atime_ns, source.stat.st_mtime_ns)
    current = _read(dest)
    if current is not None and current.content == source.content:
        # `dest` is in a directory the container writes. Where utime cannot
        # refuse a symlink (Windows), the timestamp is left alone rather than
        # risk setting it on whatever a link swapped in points to.
        if os.utime in os.supports_follow_symlinks:
            os.utime(dest, ns=times, follow_symlinks=False)
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}-", suffix=".tmp")
    try:
        os.write(fd, source.content)
        os.close(fd)
        os.chmod(temp_path, 0o600)
        os.utime(temp_path, ns=times)
        replace(temp_path, dest)  # replaces a symlink at `dest` too, never follows it
    except Exception:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise
    return True
