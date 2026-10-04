"""
Clone mode (`git.clone`): the agent works on a copy of the repository, and
only the branches the user approves come back.

The workspace itself is never mounted. At start the host clones it
(`git clone --local --no-hardlinks`) into a directory of its own, and that
copy is the folder the container and the editor open. The agent commits on a
branch and asks for it with `cactus-perm` (`{"type": "git-push", "branch":
...}`); the host shows the commits and the diff, and on approval moves the
user's branch of that name in the workspace's repository to the agent's
commit.

Why this shape:

- No hardlinks. A `--local` clone hardlinks the object files by default, so
  the copy and the user's repository share inodes; the container runs as the
  user's uid, can make such a file writable and rewrite it in place, and
  would change the user's repository under its own hashes. A copy costs the
  size of `.git`, once per session.
- The host never runs git *in* the copy. The container can write its
  config, hooks and attributes, and git on the host would run them (core.
  fsmonitor, a diff driver, a hook). Everything runs in the user's own
  repository, under its own configuration; the copy is only ever a remote
  that git fetches from over the `file://` transport, whose upload-pack is
  meant to be safe against an untrusted repository, and the objects are
  checked as they arrive.
- What comes in lands in a ref of its own first (refs/cactus/incoming/...),
  so the diff is computed and shown before any branch of the user's moves.
  A push only fast-forwards a branch the user allows (`git.push_branches`,
  `agent/*` by default) and that is not checked out anywhere: nothing on the
  user's working tree changes. Pushing on to the server stays the user's.
- At the end, the branches left in the copy are saved under
  refs/cactus/<session id>/ in the user's repository (work is not lost, and
  nothing of the user's changes), and the copy is deleted: a repository the
  container wrote is not left behind for a git command on the host.
"""

import fnmatch
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Sequence

GIT_TIMEOUT = 300
# What the user sees of a push before answering; the whole diff is in the incoming ref.
MAX_DIFF_CHARS = 20_000
MAX_COMMITS = 50
INCOMING_PREFIX = "refs/cactus/incoming"
SAVED_PREFIX = "refs/cactus"
BRANCH_PATTERN = re.compile(r"^[A-Za-z0-9._][A-Za-z0-9._/-]{0,199}$")


class CloneError(Exception):
    """The copy could not be made, or a push could not be applied."""


@dataclass
class GitClone:
    """The session's copy: where the user's repository is, where the copy is, and what it started from."""

    source: Path
    path: Path
    head: str  # the commit the copy was made at
    branch: Optional[str] = None  # the branch checked out in the copy, if any
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"source": str(self.source), "path": str(self.path), "head": self.head, "branch": self.branch}


def _git(args: Sequence[str], cwd: Path, check: bool = True, timeout: int = GIT_TIMEOUT) -> subprocess.CompletedProcess:
    """git in the user's repository (never in the copy), with no prompt."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}
    try:
        result = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, encoding="utf-8",
                                errors="replace", env=env, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise CloneError(f"git {args[0]}: {e}") from e
    if check and result.returncode != 0:
        raise CloneError(f"git {args[0]} failed: {(result.stderr or result.stdout).strip()[-500:]}")
    return result


def create(source: Path, destination: Path) -> GitClone:
    """
    Copy the repository at `source` (the root of a work tree) to
    `destination`, which must not exist. The copy has no remote: the agent
    cannot push from it, it asks.

    Raises:
        CloneError: `source` is not the root of a git work tree, or git failed.
    """
    source = source.resolve()
    top = _git(["rev-parse", "--show-toplevel"], source, check=False)
    if top.returncode != 0 or Path(top.stdout.strip()).resolve() != source:
        raise CloneError(f"{source} is not the top of a git repository: git.clone copies a repository")
    head = _git(["rev-parse", "--verify", "HEAD^{commit}"], source, check=False)
    if head.returncode != 0:
        raise CloneError(f"{source} has no commit yet: git.clone copies the last commit")
    if destination.exists():
        raise CloneError(f"{destination} already exists")
    destination.parent.mkdir(parents=True, exist_ok=True)
    _git(["clone", "--quiet", "--local", "--no-hardlinks", "--no-recurse-submodules", str(source),
          str(destination)], destination.parent)
    # Made by the host a moment ago, before any container: safe to run git in, this once.
    _git(["remote", "remove", "origin"], destination)
    branch = _git(["symbolic-ref", "--quiet", "--short", "HEAD"], source, check=False).stdout.strip() or None
    clone = GitClone(source=source, path=destination, head=head.stdout.strip(), branch=branch)
    if _git(["status", "--porcelain", "--untracked-files=no"], source, check=False).stdout.strip():
        clone.notes.append("the workspace has uncommitted changes: the copy starts from the last commit")
    return clone


def valid_branch(branch: str) -> bool:
    """A plain branch name: what git accepts, minus anything that reads as an option or a revision."""
    return bool(BRANCH_PATTERN.match(branch)) and not (
        ".." in branch or "//" in branch or branch.endswith(("/", ".", ".lock")) or "/." in branch
        or branch.startswith("-") or "@{" in branch)


def allowed(branch: str, patterns: Sequence[str]) -> bool:
    return any(fnmatch.fnmatchcase(branch, p) for p in patterns)


@dataclass
class Incoming:
    """A branch fetched from the copy into the user's repository, not yet anywhere the user works."""

    ref: str
    commit: str
    base: str  # what the diff is against: the user's branch of that name, else where the copy started
    current: Optional[str]  # the user's branch of that name now, if it exists
    commits: list[str]
    stat: str
    diff: str
    truncated: bool


def fetch(clone: GitClone, branch: str, request_id: str) -> Incoming:
    """
    Bring `branch` from the copy into INCOMING_PREFIX/<request_id> of the
    user's repository, and describe it against the user's branch of the same
    name (or the commit the copy started from).

    Raises:
        CloneError: no such branch in the copy, or git failed.
    """
    if not valid_branch(branch):
        raise CloneError(f"{branch!r} is not a branch name")
    ref = f"{INCOMING_PREFIX}/{request_id}"
    _git(["-c", "protocol.file.allow=always", "fetch", "--quiet", "--no-tags", "--no-recurse-submodules",
          "--no-write-fetch-head", _url(clone.path), f"+refs/heads/{branch}:{ref}"], clone.source)
    commit = _git(["rev-parse", "--verify", f"{ref}^{{commit}}"], clone.source).stdout.strip()
    current = _commit(clone.source, f"refs/heads/{branch}")
    base = current or clone.head
    log = _git(["log", "--no-decorate", f"--max-count={MAX_COMMITS}", "--format=%h %s", f"{base}..{commit}"],
               clone.source).stdout.splitlines()
    stat = _git(["diff", "--no-ext-diff", "--no-textconv", "--stat", base, commit], clone.source).stdout.rstrip()
    diff = _git(["diff", "--no-ext-diff", "--no-textconv", base, commit], clone.source).stdout
    return Incoming(ref=ref, commit=commit, base=base, current=current, commits=log, stat=stat,
                    diff=diff[:MAX_DIFF_CHARS], truncated=len(diff) > MAX_DIFF_CHARS)


def push(clone: GitClone, branch: str, incoming: Incoming) -> str:
    """
    Move the user's `branch` to the fetched commit: created if it does not
    exist, fast-forwarded if it does. A branch checked out in any of the
    repository's work trees is never moved (its files would no longer match).

    Raises:
        CloneError: checked out, not a fast-forward, or the branch moved meanwhile.
    """
    ref = f"refs/heads/{branch}"
    checked_out = _git(["worktree", "list", "--porcelain"], clone.source).stdout.splitlines()
    if f"branch {ref}" in checked_out:
        raise CloneError(f"{branch} is checked out in your repository: switch away from it, or ask for another branch")
    if incoming.current and _git(["merge-base", "--is-ancestor", incoming.current, incoming.commit], clone.source,
                                 check=False).returncode != 0:
        raise CloneError(f"{branch} has commits the agent's branch does not: not a fast-forward. Rebase on "
                         f"{incoming.current[:12]} in the copy and ask again, or push to a new branch")
    _git(["update-ref", "-m", "cactus: approved push from a session", ref, incoming.commit,
          incoming.current or "0" * len(incoming.commit)], clone.source)
    return incoming.commit


def drop(clone: GitClone, incoming: Incoming) -> None:
    _git(["update-ref", "-d", incoming.ref], clone.source, check=False)


def finish(clone: GitClone, session_id: str) -> list[str]:
    """
    At the end of the session: save every branch of the copy under
    SAVED_PREFIX/<session_id>/ in the user's repository, then delete the
    copy. Returns the refs saved. The copy is deleted even when saving
    fails, which is reported.

    Raises:
        CloneError: the branches could not be saved (the copy is gone all the same).
    """
    prefix = f"{SAVED_PREFIX}/{session_id}"
    try:
        _git(["-c", "protocol.file.allow=always", "fetch", "--quiet", "--no-tags", "--no-recurse-submodules",
              "--no-write-fetch-head", _url(clone.path), f"+refs/heads/*:{prefix}/*"], clone.source)
        saved = _git(["for-each-ref", "--format=%(refname)", prefix], clone.source).stdout.split()
        # A branch that never moved from where the copy started holds nothing new.
        unchanged = [r for r in saved if _commit(clone.source, r) == clone.head]
        for ref in unchanged:
            _git(["update-ref", "-d", ref], clone.source, check=False)
        return [r for r in saved if r not in unchanged]
    finally:
        remove(clone.path)


def remove(path: Path) -> None:
    """Delete the copy; written by the container, so no link in it is followed (rmtree unlinks symlinks)."""
    if path.is_symlink():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path, ignore_errors=True)
    try:
        path.parent.rmdir()  # the session's directory, when empty
    except OSError:
        pass


def _commit(repo: Path, ref: str) -> Optional[str]:
    result = _git(["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], repo, check=False)
    return result.stdout.strip() if result.returncode == 0 else None


def _url(path: Path) -> str:
    """file:// rather than a path: git's ordinary transport (upload-pack), never the local-clone shortcut."""
    return path.resolve().as_uri()
