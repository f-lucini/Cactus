"""
Git state auditing for the workspace.

The threat: code running inside the container writes to `.git` (hooks, config)
and the *host* executes it later, when the user runs git in that workspace.

This module never moves or deletes anything on the host. It takes a snapshot of
the git state before and after the session and reports what changed, so the user
can decide. Snapshots are plain sets of strings, which makes diffing trivial and
keeps them JSON-serialisable for session metadata.
"""

import hashlib
import os
import re
from pathlib import Path
from typing import Optional


# Config keys that let a repository run commands or redirect network/credentials
# when a normal git command is executed. Matched as case-insensitive prefixes of
# "<section>[.<subsection>].<name>".
DANGEROUS_CONFIG_PREFIXES = (
    "core.hookspath",
    "core.fsmonitor",
    "core.sshcommand",
    "core.pager",
    "core.editor",
    "core.askpass",
    "core.gitproxy",
    "credential.",
    "alias.",
    "filter.",
    "diff.",
    "url.",
    "include.path",
    "includeif.",
    "http.proxy",
    "protocol.",
    "uploadpack.",
    "receivepack.",
    "sendemail.",
    "pager.",
    "merge.",
    "gpg.",
    "difftool.",
    "mergetool.",
    "sequence.editor",
    "core.alternaterefscommand",
)

# Bounds so a hostile workspace cannot make the audit expensive.
MAX_GIT_DIRS = 256
MAX_HOOK_BYTES = 1024 * 1024
MAX_POINTER_BYTES = 4096
MAX_LINKED_WORKTREES = 64

SKIP_DIRS = {".git", "node_modules", "vendor", "__pycache__", ".venv", "venv"}

# A section header, and what follows it on the same line (git accepts
# `[alias] x = !cmd`).
_SECTION_RE = re.compile(r'^\[([A-Za-z0-9.\-]+)(?:\s+"(.*?)")?\]\s*(.*)$')


def find_git_dirs(workspace_path: Path) -> list[Path]:
    """
    Find every git directory reachable from the workspace.

    Handles both real `.git` directories and `.git` files (submodules, which
    point at `<repo>/.git/modules/<name>`). A pointer outside the workspace,
    such as a linked worktree's, is not followed: the container cannot reach it.

    Symlinks are never followed: a `.git` symlink pointing outside the workspace
    would let container-written content steer host-side file access, so such
    entries are skipped entirely. Results are always inside `workspace_path`.
    """
    workspace = workspace_path.resolve()
    git_dirs: list[Path] = []
    seen: set[Path] = set()

    for root, dirs, _files in _walk(workspace):
        entry = root / ".git"

        if entry.is_symlink():
            # Never resolve a symlinked .git - it can point anywhere on the host.
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            continue

        resolved = None
        if entry.is_dir():
            resolved = entry
        elif entry.is_file():
            resolved = _resolve_gitdir_pointer(entry, workspace)

        if resolved is not None and resolved not in seen and _is_inside(resolved, workspace):
            seen.add(resolved)
            git_dirs.append(resolved)
            if len(git_dirs) >= MAX_GIT_DIRS:
                break

        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]

    return git_dirs


def snapshot_git_state(workspace_path: Path) -> set[str]:
    """
    Describe the executable-on-host parts of every repo in the workspace.

    Returns a set of opaque tokens, one per finding:
        "repo:<git-dir>"
        "hook:<path>:<sha256 prefix>"
        "config:<path>:<key>#<sha256 prefix of the value>"
        "commondir:<path>:<sha256 prefix>"

    Besides `config`, git reads two files of a git directory that the
    read-only mounts do not cover, because the container cannot be kept from
    creating them without changing the user's repository: `commondir`, which
    makes git take the config and hooks from another directory (one the
    container can fill), and `config.worktree`, read when
    extensions.worktreeConfig is on. Linked worktrees (`git worktree add`)
    keep both under `<git-dir>/worktrees/<name>/`, and their working trees,
    where the user runs git, can be anywhere on the host. A symlink in their
    place is reported, never followed.

    Diffing two snapshots gives exactly what a session introduced or changed.
    """
    state: set[str] = set()
    workspace = workspace_path.resolve()

    for git_dir in find_git_dirs(workspace_path):
        state.add(f"repo:{git_dir}")

        hook_dirs = [git_dir / "hooks"]
        for config in (git_dir / "config", git_dir / "config.worktree"):
            for key, value in _config_findings(config, state):
                if key == "core.hookspath" and value:
                    # Husky, lefthook: hooks in the worktree, which the container can write.
                    hooks_path = Path(value).expanduser()
                    hook_dirs.append(hooks_path if hooks_path.is_absolute() else git_dir.parent / hooks_path)
        _pointer_finding(git_dir / "commondir", state)

        for linked in _linked_worktrees(git_dir):
            _pointer_finding(linked / "commondir", state)
            _config_findings(linked / "config.worktree", state)

        for hooks_dir in hook_dirs:
            if not hooks_dir.is_dir() or hooks_dir.is_symlink() or not _is_inside(hooks_dir, workspace):
                continue
            for hook in sorted(hooks_dir.iterdir()):
                if hook.name.endswith(".sample") or hook.is_symlink() or not hook.is_file():
                    continue
                state.add(f"hook:{hook}:{_digest(hook)}")

    return state


def _config_findings(config: Path, state: set[str]) -> list[tuple[str, str]]:
    """Add a config file's risky keys to `state` (a symlink in its place is one finding); return them."""
    if config.is_symlink():
        state.add(f"config:{config}:(a symbolic link git follows)#-")
        return []
    if not config.is_file():
        return []
    found = _dangerous_config_keys(config)
    for key, value in found:
        # The value too: rewriting an existing alias or pager is as bad as adding one.
        state.add(f"config:{config}:{key}#{hashlib.sha256(value.encode()).hexdigest()[:8]}")
    return found


def _pointer_finding(path: Path, state: set[str]) -> None:
    """A `commondir` file, by its content: a new one, or one that points elsewhere, shows in the diff."""
    if path.is_symlink():
        state.add(f"commondir:{path}:symlink")
    elif path.is_file():
        try:
            data = path.read_bytes()[:MAX_POINTER_BYTES]
        except OSError:
            data = b"unreadable"
        state.add(f"commondir:{path}:{hashlib.sha256(data).hexdigest()[:12]}")


def _linked_worktrees(git_dir: Path) -> list[Path]:
    """The per-worktree directories under `<git-dir>/worktrees`, never through a symlink."""
    root = git_dir / "worktrees"
    if not root.is_dir() or root.is_symlink():
        return []
    try:
        entries = sorted(root.iterdir())[:MAX_LINKED_WORKTREES]
    except OSError:
        return []
    return [e for e in entries if e.is_dir() and not e.is_symlink()]


def describe_findings(findings: set[str]) -> list[str]:
    """Turn snapshot tokens into human-readable lines, most important first."""
    hooks, pointers, configs, repos = [], [], [], []

    for token in sorted(findings):
        kind, _, rest = token.partition(":")
        if kind == "commondir":
            path = rest.rsplit(":", 1)[0]
            pointers.append(f"  commondir {path} (git takes this repository's config and hooks from where it points)")
        elif kind == "hook":
            path = rest.rsplit(":", 1)[0]
            hooks.append(f"  hook      {path}")
        elif kind == "config":
            path, _, key = rest.rpartition(":")
            configs.append(f"  config    {path} -> {key.split('#', 1)[0]}")
        elif kind == "repo":
            repos.append(f"  new repo  {rest}")

    return hooks + pointers + configs + repos


def _walk(workspace: Path):
    """Yield (dir, subdir-names) pairs without ever following symlinked dirs."""
    for root, dirs, files in os.walk(workspace, followlinks=False):
        yield Path(root), dirs, files


def _is_inside(path: Path, workspace: Path) -> bool:
    try:
        path.resolve().relative_to(workspace)
        return True
    except (ValueError, OSError):
        return False


def _resolve_gitdir_pointer(git_file: Path, workspace: Path) -> Optional[Path]:
    """Read a `.git` file ("gitdir: <path>") and resolve it, if it stays inside."""
    try:
        content = git_file.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None

    if not content.startswith("gitdir:"):
        return None

    target = content.split(":", 1)[1].strip()
    candidate = Path(target)
    if not candidate.is_absolute():
        candidate = git_file.parent / candidate

    if not _is_inside(candidate, workspace):
        return None

    candidate = candidate.resolve()
    return candidate if candidate.is_dir() else None


def _digest(path: Path) -> str:
    """Short content hash, so an edited hook shows up as a new finding."""
    try:
        data = path.read_bytes()[:MAX_HOOK_BYTES]
    except OSError:
        return "unreadable"
    return hashlib.sha256(data).hexdigest()[:12]


def _dangerous_config_keys(path: Path) -> list[tuple[str, str]]:
    """Return the (key, value) pairs that can cause host-side execution or redirection."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    section = ""
    found = []

    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue

        if line.startswith("["):
            match = _SECTION_RE.match(line)
            if match:
                section = match.group(1).lower()
                if match.group(2):
                    section = f"{section}.{match.group(2).lower()}"
                line = match.group(3).strip()
            else:
                section, line = line.strip("[]").lower(), ""
            if not line or line.startswith(("#", ";")):
                continue

        # `key = value`, or a bare `key` (a boolean true).
        name, _, value = line.partition("=")
        name = name.strip().lower()
        key = f"{section}.{name}" if section else name
        if key.startswith(DANGEROUS_CONFIG_PREFIXES):
            found.append((key, value.strip()))

    return found
