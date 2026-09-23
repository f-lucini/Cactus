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
from pathlib import Path
from typing import Iterable, Optional

CREDENTIALS_FILE = ".credentials.json"
HOST_CLAUDE_DIR = ".claude"


def _get_windows_home_from_wsl() -> Optional[Path]:
    """Get the Windows user home directory when running inside WSL."""
    # Check if we're in WSL
    try:
        with open("/proc/version", "r") as f:
            if "microsoft" not in f.read().lower():
                return None
    except (OSError, IOError):
        return None
    
    # Try to get Windows username from environment or wslpath
    win_userprofile = os.environ.get("USERPROFILE", "").strip()
    if win_userprofile:
        # Convert Windows path to WSL path
        try:
            import subprocess
            result = subprocess.run(
                ["wslpath", "-u", win_userprofile],
                capture_output=True, text=True, timeout=5
            )
            if result.returncode == 0:
                return Path(result.stdout.strip())
        except (subprocess.SubprocessError, FileNotFoundError, OSError):
            pass
    
    # Fallback: try common mount points with wslvar
    try:
        import subprocess
        result = subprocess.run(
            ["wslvar", "USERPROFILE"],
            capture_output=True, text=True, timeout=5
        )
        if result.returncode == 0:
            win_path = result.stdout.strip()
            result2 = subprocess.run(
                ["wslpath", "-u", win_path],
                capture_output=True, text=True, timeout=5
            )
            if result2.returncode == 0:
                return Path(result2.stdout.strip())
    except (subprocess.SubprocessError, FileNotFoundError, OSError):
        pass
    
    # Last fallback: try to find Windows home in /mnt/c/Users/
    mnt_users = Path("/mnt/c/Users")
    if mnt_users.is_dir():
        # Look for a user directory that has .claude
        for user_dir in mnt_users.iterdir():
            if user_dir.is_dir() and not user_dir.name.startswith(("Default", "Public", "All Users")):
                claude_dir = user_dir / HOST_CLAUDE_DIR
                if claude_dir.is_dir():
                    return user_dir
    
    return None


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
    
    # When running in WSL, also check Windows host credentials
    win_home = _get_windows_home_from_wsl()
    if win_home:
        paths.append(win_home / HOST_CLAUDE_DIR / CREDENTIALS_FILE)
    
    return list(dict.fromkeys(paths))


def newest_login(candidates: Iterable[Path]) -> Optional[Path]:
    """
    The candidate that is a regular file with tokens and is the "best" login.
    
    Selection priority:
    1. Files with valid (non-expired) tokens, by latest expiresAt
    2. If none are valid, files with tokens (may still have a usable refresh token), by latest mtime
    """
    valid: list[tuple[int, Path]] = []  # (expiresAt, path) for non-expired tokens
    fallback: list[tuple[int, Path]] = []  # (mtime_ns, path) for expired but present tokens
    now_ms = int(time.time() * 1000)
    
    for path in candidates:
        st = _regular_file(path)
        if st is None:
            continue
        expires_at = _get_expires_at(path)
        if expires_at is None:
            continue  # no tokens at all
        if expires_at > now_ms:
            valid.append((expires_at, path))
        else:
            fallback.append((st.st_mtime_ns, path))
    
    # Prefer valid tokens with the latest expiration
    if valid:
        valid.sort(key=lambda x: x[0], reverse=True)
        return valid[0][1]
    # Fall back to expired tokens (refresh might still work), newest by mtime
    if fallback:
        fallback.sort(key=lambda x: x[0], reverse=True)
        return fallback[0][1]
    return None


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
    # Include shared in the candidates to compare fairly
    all_candidates = list(candidates)
    if shared not in all_candidates:
        all_candidates.append(shared)
    
    source = newest_login(all_candidates)
    if source is None or source == shared:
        return None
    source_stat = _regular_file(source)
    if source_stat is None:
        return None
    return source if _copy(source, source_stat, shared) else None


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
    shared_stat, local_stat = _regular_file(shared), _regular_file(local)
    if shared_stat is None and local_stat is None:
        return None
    
    shared_expires = _get_expires_at(shared) if shared_stat else None
    local_expires = _get_expires_at(local) if local_stat else None
    now_ms = int(time.time() * 1000)
    
    # Determine which is "better"
    def score(expires_at: Optional[int], stat: Optional[os.stat_result], has_tokens: bool) -> tuple[int, int, int]:
        """
        Return a tuple for comparison: (has_tokens, is_valid, tiebreaker).
        Higher is better.
        """
        if stat is None:
            return (-1, 0, 0)  # missing file
        if expires_at is None:
            # No parseable OAuth tokens - use mtime as tiebreaker, but rank below files with tokens
            return (0, 0, stat.st_mtime_ns if stat else 0)
        is_valid = 1 if expires_at > now_ms else 0
        # For valid tokens, tiebreaker is expiresAt (later is better)
        # For expired tokens, tiebreaker is mtime (newer is better)
        tiebreaker = expires_at if is_valid else (stat.st_mtime_ns if stat else 0)
        return (1 if has_tokens else 0, is_valid, tiebreaker)
    
    shared_has_tokens = _has_tokens(shared) if shared_stat else False
    local_has_tokens = _has_tokens(local) if local_stat else False
    
    shared_score = score(shared_expires, shared_stat, shared_has_tokens)
    local_score = score(local_expires, local_stat, local_has_tokens)
    
    # Special case: if neither has tokens (raw content sync for backward compat), use mtime only
    if not shared_has_tokens and not local_has_tokens:
        if shared_stat is None and local_stat is not None:
            return "to-shared" if _copy(local, local_stat, shared) else None
        if local_stat is None and shared_stat is not None:
            return "to-local" if _copy(shared, shared_stat, local) else None
        if shared_stat is not None and local_stat is not None:
            # Both exist, newer wins (by mtime)
            if shared_stat.st_mtime_ns > local_stat.st_mtime_ns:
                return "to-local" if _copy(shared, shared_stat, local) else None
            elif local_stat.st_mtime_ns > shared_stat.st_mtime_ns:
                return "to-shared" if _copy(local, local_stat, shared) else None
        return None
    
    # At least one has tokens - use the scoring logic
    if shared_score == local_score:
        return None
    
    if shared_score > local_score:
        if shared_stat is None:
            return None
        return "to-local" if _copy(shared, shared_stat, local) else None
    else:
        if local_stat is None:
            return None
        return "to-shared" if _copy(local, local_stat, shared) else None


def has_login(path: Path) -> bool:
    """True if `path` is a regular (non-symlink) credentials file that holds OAuth tokens."""
    return _regular_file(path) is not None and _has_tokens(path)


def _has_tokens(path: Path) -> bool:
    """A credentials file with an access or refresh token; a logged-out one has neither."""
    try:
        data = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return False
    oauth = data.get("claudeAiOauth") if isinstance(data, dict) else None
    return isinstance(oauth, dict) and bool(oauth.get("accessToken") or oauth.get("refreshToken"))


def _get_expires_at(path: Path) -> Optional[int]:
    """
    Return the expiresAt timestamp (ms) if the file has tokens, or None if logged out / invalid.
    A file with tokens but expiresAt=0 or missing is treated as having tokens (returns 0).
    """
    try:
        data = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return None
    oauth = data.get("claudeAiOauth") if isinstance(data, dict) else None
    if not isinstance(oauth, dict):
        return None
    if not (oauth.get("accessToken") or oauth.get("refreshToken")):
        return None  # logged out
    return oauth.get("expiresAt", 0) or 0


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
