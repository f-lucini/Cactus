"""
Auditing what runs outside the container: the workspace's git state, the
agents' and editors' project files, and the agent's home kept for the next
session.

The threat: code running inside the container writes files that something
else runs later, with more than the session's access:

- `.git` (hooks, config): the *host's* git runs them when the user runs git in
  that workspace;
- the project files of agents, editors and commit tools (`.claude/`,
  `.mcp.json`, `.vscode/tasks.json`, `.cursor/`, `.kiro/`, a nested
  `.devcontainer/`, `.pre-commit-config.yaml`...): an agent or editor opened on
  the folder on the host runs or obeys them, with the host's credentials;
- the agent's home, kept per workspace (hooks, MCP servers, permissions,
  instructions): every later session on the workspace runs them, whatever
  its profiles.

This module never moves or deletes anything on the host. It takes a snapshot
before and after the session (and at every check of live monitoring) and
reports what changed, so the user can decide. Snapshots are plain sets of
strings, which makes diffing trivial and keeps them JSON-serialisable for
session metadata. Everything it reads was written by the container: no
symlink is followed, sizes and counts are capped.
"""

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Iterator, Optional, Sequence

from .agents import Agent
from .journal import _open_regular, _read_regular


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
    "interactive.",  # interactive.diffFilter
    "tar.",  # tar.<format>.command
    "trailer.",  # trailer.<token>.command and .cmd
    "browser.",  # browser.<tool>.cmd and .path
    "man.",  # man.<tool>.cmd and .path
    "guitool.",  # guitool.<name>.cmd
    "instaweb.",  # instaweb.httpd
)
# The same for keys whose dangerous part is the name after a subsection:
# (section prefix, name suffix) of "<section>.<subsection>.<name>".
DANGEROUS_CONFIG_NAMES = (
    ("submodule.", ".update"),  # submodule.<name>.update = !command (its url and the rest run nothing)
    ("remote.", ".uploadpack"),
    ("remote.", ".receivepack"),
    ("remote.", ".proxy"),
    ("http.", ".proxy"),  # http.<url>.proxy
)

# Bounds so a hostile workspace cannot make the audit expensive.
MAX_GIT_DIRS = 256
# Files are hashed whole up to this size, in chunks; past it, only their size is recorded.
MAX_DIGEST_BYTES = 16 * 1024 * 1024
MAX_CONFIG_BYTES = 1024 * 1024
MAX_POINTER_BYTES = 4096
MAX_LINKED_WORKTREES = 64
MAX_REMOTE_REFS = 256
MAX_PACKED_REFS_BYTES = 1024 * 1024

SKIP_DIRS = {".git", "node_modules", "vendor", "__pycache__", ".venv", "venv"}
# Not walked, for their size, but a repository directly in them or in one of
# their entries is still found (a package installed from git keeps its .git,
# and the host's git runs its hooks there too).
SHALLOW_DIRS = {"node_modules", "vendor", ".venv", "venv"}
MAX_SHALLOW_ENTRIES = 4096

# Files and directories of a workspace that something on the host runs or
# obeys when the folder is opened there, outside the container, with what that
# is. Anywhere in the workspace, since a subfolder can be opened on its own.
# The container can write all of them; the workspace's own `.devcontainer` is
# the exception when the editor attaches with Dev Containers (mounted
# read-only, and written by the tool at start: own_devcontainer). Over SSH the
# tool writes none there, so one in the workspace is reviewed like the rest.
HOST_TOOL_FILES = {
    ".claude": "Claude Code's project settings, hooks, commands and agents",
    ".mcp.json": "MCP servers Claude Code starts",
    ".codex": "Codex's project settings",
    ".cursor": "Cursor's hooks, rules and MCP servers",
    ".kiro": "Kiro's hooks, steering and MCP servers",
    ".gemini": "Gemini CLI's settings",
    ".vscode": "tasks, launch configurations and settings of VS Code, Cursor and Kiro",
    ".devcontainer": "a dev container configuration: its initializeCommand runs on your machine",
    ".devcontainer.json": "a dev container configuration: its initializeCommand runs on your machine",
    ".pre-commit-config.yaml": "commands pre-commit runs at a commit",
    "lefthook.yml": "commands lefthook runs at a commit",
    ".lefthook.yml": "commands lefthook runs at a commit",
}
MAX_TOOL_FILES = 512
MAX_TOOL_DEPTH = 4
# The agent's settings files are parsed: .claude.json holds its whole state.
MAX_SETTINGS_BYTES = 4 * 1024 * 1024
MAX_SETTINGS_ENTRIES = 256

# A section header, and what follows it on the same line (git accepts
# `[alias] x = !cmd`).
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")
_SECTION_RE = re.compile(r'^\[([A-Za-z0-9.\-]+)(?:\s+"([^"\\]*)")?\]\s*(.*)$')
_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]*$")
# git's whitespace (isspace in C): Python's str.strip() would remove more.
_GIT_SPACE = " \t\v\f\r"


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
    return _scan(workspace_path)[0]


def _scan(workspace_path: Path, own_devcontainer: bool = True) -> tuple[list[Path], list[Path]]:
    """One walk of the workspace: its git directories, and the HOST_TOOL_FILES entries in it."""
    workspace = workspace_path.resolve()
    git_dirs: list[Path] = []
    tool_entries: list[Path] = []
    seen: set[Path] = set()

    def add_git_dir(entry: Path) -> None:
        if entry.is_symlink():
            return  # never resolve a symlinked .git - it can point anywhere on the host
        resolved = None
        if entry.is_dir():
            resolved = entry
        elif entry.is_file():
            resolved = _resolve_gitdir_pointer(entry, workspace)
        if resolved is not None and resolved not in seen and _is_inside(resolved, workspace) \
                and len(git_dirs) < MAX_GIT_DIRS:
            seen.add(resolved)
            git_dirs.append(resolved)

    for root, dirs, files in _walk(workspace):
        for name in sorted(HOST_TOOL_FILES.keys() & (set(dirs) | set(files))):
            if own_devcontainer and root == workspace and name == ".devcontainer":
                continue
            tool_entries.append(root / name)
        add_git_dir(root / ".git")
        for name in sorted(SHALLOW_DIRS & set(dirs)):
            for entry in _shallow_entries(root / name):
                add_git_dir(entry / ".git")

        # The tool directories are hashed whole by _tree_findings.
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and d not in HOST_TOOL_FILES]

    return git_dirs, tool_entries


# Entries of those that hold packages one level further down: npm's scopes
# (node_modules/@scope/pkg) and pip's editable checkouts (.venv/src/pkg).
def _holds_packages(name: str) -> bool:
    return name.startswith("@") or name == "src"


def _shallow_entries(directory: Path) -> list[Path]:
    """
    A skipped directory and its subdirectories, one level (two under _holds_packages), never through a
    symlink (MAX_SHALLOW_ENTRIES in all).
    """
    if directory.is_symlink() or not directory.is_dir():
        return []
    found = [directory]
    pending = [(directory, True)]
    while pending:
        parent, top = pending.pop(0)
        try:
            with os.scandir(parent) as entries:
                for entry in entries:
                    if len(found) > MAX_SHALLOW_ENTRIES:
                        return found
                    if entry.is_dir(follow_symlinks=False):
                        found.append(Path(entry.path))
                        if top and _holds_packages(entry.name):
                            pending.append((Path(entry.path), False))
        except OSError:
            pass
    return found


def snapshot_state(workspace_path: Path, agent_homes: Sequence[tuple[Path, Agent]] = (),
                   own_devcontainer: bool = True) -> set[str]:
    """Everything this module audits: the workspace's (snapshot_git_state) and the agents' homes'."""
    return snapshot_git_state(workspace_path, own_devcontainer) | snapshot_agent_homes(agent_homes)


def snapshot_git_state(workspace_path: Path, own_devcontainer: bool = True) -> set[str]:
    """
    Describe the executable-on-host parts of the workspace: every repo's git
    state, and the files agents and editors run (HOST_TOOL_FILES).

    Returns a set of opaque tokens, one per finding:
        "repo:<git-dir>"
        "hook:<path>:<sha256 prefix>"
        "config:<path>:<key>#<sha256 prefix of the value>"
            (or :(lines the review cannot read)#<sha256 prefix of the file>, :(too large to review)#<size>)
        "gitdir:<git-dir>:<device>:<inode>" (the workspace's own .git: another
            directory in its place is the same path with another inode)
        "commondir:<path>:<sha256 prefix>"
        "tool:<path>#<sha256 prefix>" (or #symlink, never followed)
        "remote:<git-dir>:<ref>#<commit>"

    Besides `config`, git reads two files of a git directory that the
    read-only mounts do not cover, because the container cannot be kept from
    creating them without changing the user's repository: `commondir`, which
    makes git take the config and hooks from another directory (one the
    container can fill), and `config.worktree`, read when
    extensions.worktreeConfig is on. Linked worktrees (`git worktree add`)
    keep both under `<git-dir>/worktrees/<name>/`, and their working trees,
    where the user runs git, can be anywhere on the host. A symlink in their
    place is reported, never followed.

    The remote-tracking branches (`refs/remotes/`) are not run by anything:
    one that moved during the session is code the session pushed (or
    fetched), which other sessions, CI or a colleague may fetch and run with
    more access than this session had.

    Diffing two snapshots gives exactly what a session introduced or changed.
    """
    state: set[str] = set()
    workspace = workspace_path.resolve()
    git_dirs, tool_entries = _scan(workspace_path, own_devcontainer)
    own = workspace / ".git"
    if not own.is_symlink() and own.is_dir():
        # .git is a mount point in the container, which cannot be renamed (devcontainer.py); should it still
        # be replaced, by a host process or an engine where that does not hold, the new directory's config
        # and hooks would look like the old ones to a diff by path.
        stat = own.stat()
        state.add(f"gitdir:{own}:{stat.st_dev}:{stat.st_ino}")

    budget = [MAX_TOOL_FILES]
    for entry in tool_entries:
        _tree_findings(entry, "tool", state, budget)

    for git_dir in git_dirs:
        state.add(f"repo:{git_dir}")

        hook_dirs = [git_dir / "hooks"]
        for config in (git_dir / "config", git_dir / "config.worktree"):
            for key, value in _config_findings(config, state):
                if key == "core.hookspath" and value:
                    # Husky, lefthook: hooks in the worktree, which the container can write.
                    try:
                        hooks_path = Path(value).expanduser()
                    except RuntimeError:
                        # `~nobody/hooks`: a home that does not exist, so no hooks to list there. The key is
                        # already a finding; a value the container wrote must not end the whole review.
                        continue
                    hook_dirs.append(hooks_path if hooks_path.is_absolute() else git_dir.parent / hooks_path)
        _pointer_finding(git_dir / "commondir", state)
        _remote_refs(git_dir, state)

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


def snapshot_agent_homes(agent_homes: Sequence[tuple[Path, Agent]]) -> set[str]:
    """
    What in each agent home (the workspace's copy of ~/.claude or ~/.codex,
    on the host) runs commands or instructs the agent in every later session
    on the workspace: the settings keys and paths the Agent record names.

    Tokens:
        "agentkey:<file>:<key>#<sha256 prefix of the value>" (an empty value is none)
        "agentfile:<path>#<sha256 prefix>" (or #symlink, #too-large, #not-json)
    """
    state: set[str] = set()
    budget = [MAX_TOOL_FILES]
    for home, agent in agent_homes:
        if home.is_symlink() or not home.is_dir():
            continue
        for name, keys in agent.persistent_settings:
            _settings_findings(home / name, keys, state)
        for rel in agent.persistent_paths:
            _tree_findings(home / rel, "agentfile", state, budget,
                           skip=frozenset(home / s for s in agent.persistent_skip))
    return state


def _settings_findings(path: Path, keys: Sequence[str], state: set[str]) -> None:
    """The listed keys of a JSON settings file; `a.*.b` is key b of every entry of a."""
    if path.is_symlink():
        state.add(f"agentfile:{path}#symlink")
        return
    data = _read_regular(path, MAX_SETTINGS_BYTES + 1)
    if data is None:
        return
    if len(data) > MAX_SETTINGS_BYTES:
        state.add(f"agentfile:{path}#too-large")
        return
    try:
        document = json.loads(data)
    except (ValueError, RecursionError):
        state.add(f"agentfile:{path}#not-json")
        return
    for key, value in _settings_values(document, keys):
        if value in (None, "", [], {}):
            continue  # Claude Code writes an empty mcpServers for every project
        encoded = json.dumps(value, sort_keys=True, ensure_ascii=True, default=str)
        state.add(f"agentkey:{path}:{key}#{hashlib.sha256(encoded.encode()).hexdigest()[:8]}")


def _settings_values(document: Any, keys: Sequence[str]) -> Iterator[tuple[str, Any]]:
    if not isinstance(document, dict):
        return
    for spec in keys:
        head, _, rest = spec.partition(".*.")
        value = document.get(head)
        if not rest:
            if head in document:
                yield spec, value
        elif isinstance(value, dict):
            for name, entry in list(value.items())[:MAX_SETTINGS_ENTRIES]:
                if isinstance(entry, dict) and rest in entry:
                    yield f"{head}.{name}.{rest}", entry[rest]


def _tree_findings(entry: Path, kind: str, state: set[str], budget: list[int], skip: frozenset = frozenset()) -> None:
    """
    A file, or every file of a directory (MAX_TOOL_DEPTH deep), by content.
    `budget` is the number of files the whole snapshot may still hash.
    """
    def add(path: Path, digest: str) -> None:
        if budget[0] > 0:
            budget[0] -= 1
            state.add(f"{kind}:{path}#{digest}")

    if entry.is_symlink():
        add(entry, "symlink")
    elif entry.is_file():
        add(entry, _digest(entry))
    elif entry.is_dir():
        base_depth = len(entry.parts)
        for root, dirs, files in _walk(entry):
            if root in skip or len(root.parts) - base_depth >= MAX_TOOL_DEPTH:
                dirs[:] = []
                continue
            for name in sorted(dirs):
                if (root / name).is_symlink():
                    add(root / name, "symlink")
            for name in sorted(files):
                path = root / name
                add(path, "symlink" if path.is_symlink() else _digest(path))
            if budget[0] <= 0:
                return


def _config_findings(config: Path, state: set[str]) -> list[tuple[str, str]]:
    """Add a config file's risky keys to `state` (a symlink in its place is one finding); return them."""
    if config.is_symlink():
        state.add(f"config:{config}:(a symbolic link git follows)#-")
        return []
    if not config.is_file():
        return []
    data = _read_regular(config, MAX_CONFIG_BYTES + 1)
    if data is None:
        return []
    if len(data) > MAX_CONFIG_BYTES:
        state.add(f"config:{config}:(too large to review)#{config.stat().st_size}")
        return []
    found, unread = _dangerous_config_keys(data)
    for key, value in found:
        # The value too: rewriting an existing alias or pager is as bad as adding one.
        state.add(f"config:{config}:{key}#{hashlib.sha256(value.encode()).hexdigest()[:8]}")
    if unread:
        # A line this parser does not read the way git does may hide any key: the whole file, by content.
        state.add(f"config:{config}:(lines the review cannot read)#{hashlib.sha256(data).hexdigest()[:8]}")
    return found


def _pointer_finding(path: Path, state: set[str]) -> None:
    """A `commondir` file, by its content: a new one, or one that points elsewhere, shows in the diff."""
    if path.is_symlink():
        state.add(f"commondir:{path}:symlink")
    elif path.is_file():
        data = _read_regular(path, MAX_POINTER_BYTES)
        state.add(f"commondir:{path}:{hashlib.sha256(b'unreadable' if data is None else data).hexdigest()[:12]}")


def _remote_refs(git_dir: Path, state: set[str]) -> None:
    """The remote-tracking branches and the commits they point at, loose and packed (MAX_REMOTE_REFS)."""
    refs: dict[str, str] = {}
    packed = _read_regular(git_dir / "packed-refs", MAX_PACKED_REFS_BYTES)
    for line in (packed or b"").decode("utf-8", errors="replace").splitlines():
        commit, _, ref = line.partition(" ")
        if ref.startswith("refs/remotes/") and _COMMIT_RE.match(commit):
            refs[ref.strip()] = commit
    root = git_dir / "refs" / "remotes"
    if root.is_dir() and not root.is_symlink():
        for directory, _dirs, files in _walk(root):
            for name in sorted(files):
                data = _read_regular(directory / name, 128)
                commit = (data or b"").decode("ascii", errors="replace").strip()
                if _COMMIT_RE.match(commit):  # not a symbolic ref (origin/HEAD)
                    refs[(directory / name).relative_to(git_dir).as_posix()] = commit
            if len(refs) > MAX_REMOTE_REFS:
                break
    for ref, commit in sorted(refs.items())[:MAX_REMOTE_REFS]:
        state.add(f"remote:{git_dir}:{ref}#{commit}")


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


def introduced(now: set[str], start: set[str] | Sequence[str]) -> set[str]:
    """
    What a session introduced: the tokens of `now` not in the `start` snapshot. A `.git` that did not
    exist at the start is a new repository (`git init`, reported as one), not a replaced one: its
    identity counts only where the start had one.
    """
    start = set(start)
    had = {_gitdir_path(token) for token in start if token.startswith("gitdir:")}
    return {token for token in now - start if not token.startswith("gitdir:") or _gitdir_path(token) in had}


def _gitdir_path(token: str) -> str:
    return token.removeprefix("gitdir:").rsplit(":", 2)[0]


def describe_findings(findings: set[str]) -> list[str]:
    """Turn the tokens introduced() returns into human-readable lines, most important first."""
    hooks, pointers, configs, tools, agent, remotes, repos = [], [], [], [], [], [], []

    for token in sorted(findings):
        kind, _, rest = token.partition(":")
        if kind == "gitdir":
            pointers.insert(0, f"  replaced  {_gitdir_path(token)} (another directory: git takes its config and hooks)")
        elif kind == "commondir":
            path = rest.rsplit(":", 1)[0]
            pointers.append(f"  commondir {path} (git takes this repository's config and hooks from where it points)")
        elif kind == "hook":
            path = rest.rsplit(":", 1)[0]
            hooks.append(f"  hook      {path}")
        elif kind == "config":
            path, _, key = rest.rpartition(":")
            configs.append(f"  config    {path} -> {key.split('#', 1)[0]}")
        elif kind == "tool":
            path, _, digest = rest.rpartition("#")
            tools.append(f"  file      {path} ({_tool_hint(path)}){_digest_note(digest)}")
        elif kind == "agentkey":
            path, _, key = rest.rpartition("#")[0].rpartition(":")
            agent.append(f"  agent     {path} -> {key} (every later session on this workspace)")
        elif kind == "agentfile":
            path, _, digest = rest.rpartition("#")
            agent.append(f"  agent     {path} (every later session on this workspace){_digest_note(digest)}")
        elif kind == "remote":
            where, _, commit = rest.rpartition("#")
            git_dir, _, ref = where.rpartition(":")
            remotes.append(f"  pushed    {ref.removeprefix('refs/remotes/')} at {commit[:12]} in {git_dir} "
                           f"(or fetched: code others may run)")
        elif kind == "repo":
            repos.append(f"  new repo  {rest}")

    return hooks + pointers + configs + tools + agent + remotes + repos


def _digest_note(digest: str) -> str:
    if digest.startswith("too-large"):
        return " too large to read"
    return {"symlink": " a symbolic link", "not-json": " not JSON"}.get(digest, "")


def is_git_finding(token: str) -> bool:
    """A hook, a risky setting or a `commondir`: what the host's git runs at its next command."""
    return token.startswith(("hook:", "config:", "commondir:", "gitdir:"))


def _tool_hint(path: str) -> str:
    for part in reversed(Path(path).parts):
        if part in HOST_TOOL_FILES:
            return HOST_TOOL_FILES[part]
    return "a file agents or editors read"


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
    data = _read_regular(git_file, MAX_POINTER_BYTES)
    if data is None:
        return None
    content = data.decode("utf-8", errors="replace").strip()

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
    """
    Content hash, so an edited hook shows up as a new finding: the whole file, read in chunks, up to
    MAX_DIGEST_BYTES (past it, "too-large-<size>": only the size is told). A symlink is never read.
    """
    fd = _open_regular(path)
    if fd is None:
        return "unreadable"
    try:
        size = os.fstat(fd).st_size
        if size > MAX_DIGEST_BYTES:
            return f"too-large-{size}"
        digest, read = hashlib.sha256(), 0
        while read <= MAX_DIGEST_BYTES:
            chunk = os.read(fd, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            read += len(chunk)
        if read > MAX_DIGEST_BYTES:  # it grew while being read
            return f"too-large-{read}"
        return digest.hexdigest()[:12]
    except OSError:
        return "unreadable"
    finally:
        os.close(fd)


def _dangerous_config_keys(data: bytes) -> tuple[list[tuple[str, str]], bool]:
    """
    The (key, value) pairs that can cause host-side execution or redirection, and whether any line was
    not one this parser reads exactly as git does (a quoted subsection with escapes, a continued value,
    a key git would not accept...): such a line may hide a key, so it is reported on its own.
    """
    # git skips a UTF-8 byte order mark at the start; it splits lines on "\n" only.
    text = data.decode("utf-8", errors="replace").removeprefix("\ufeff")
    section = ""
    found = []
    unread = False

    for raw in text.split("\n"):
        line = raw.strip(_GIT_SPACE)
        if not line or line.startswith(("#", ";")):
            continue

        if line.startswith("["):
            match = _SECTION_RE.match(line)
            if match:
                section = match.group(1).lower()
                if match.group(2):
                    section = f"{section}.{match.group(2).lower()}"
                line = match.group(3).strip(_GIT_SPACE)
            else:
                section, line, unread = line.strip("[]").lower(), "", True
            if not line or line.startswith(("#", ";")):
                continue

        # `key = value`, or a bare `key` (a boolean true).
        name, _, value = line.partition("=")
        name = name.strip(_GIT_SPACE).lower()
        value = value.strip(_GIT_SPACE)
        if not _KEY_RE.match(name) or (len(value) - len(value.rstrip("\\"))) % 2:
            unread = True  # an odd number of backslashes at the end continues the value on the next line
        key = f"{section}.{name}" if section else name
        if key.startswith(DANGEROUS_CONFIG_PREFIXES) or \
                any(key.startswith(head) and key.endswith(tail) for head, tail in DANGEROUS_CONFIG_NAMES):
            found.append((key, value))

    return found, unread
