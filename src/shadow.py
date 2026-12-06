"""
The shadow repository: how a remote session's files go to the instance and
come back, for any folder, a git repository or not.

A remote session moves files with git, over SSH through an EC2 Instance Connect Endpoint
(remote.py). Rather than turning the user's folder into a repository, or
using theirs, cactus keeps git's data for the folder elsewhere, under
~/.cactus/remote/shadow/<workspace hash>.git, and runs git with that
directory and the folder as its work tree. The folder gets no `.git`, and a
repository's own history, branches and index are never touched: a snapshot is
the files as they are, uncommitted changes included.

What goes: the files git would add (the folder's .gitignore files apply, and
a list of build and cache directories), minus what looks like a secret (.env,
keys, Terraform state, cloud and package-manager credentials) and files over
the size cap. Those are listed to the user before anything leaves, and stay
on the computer.

What comes back is a commit the instance made of the folder after the session
(remotehost.py), on top of the snapshot. It is applied to the folder only
where the folder has not changed since the snapshot; otherwise the whole
result goes to a new folder next to it and nothing of the user's is
overwritten. Git writes the files (it refuses a path through a symbolic
link); files the result deletes are removed only inside the folder.

Git here never reads the folder's own git configuration or hooks: only the
shadow repository's, with hooks and fsmonitor off and no system or global
config.
"""

import fnmatch
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from stat import S_ISDIR
from typing import Any, Optional

# Never sent: build output, caches and dependencies that are rebuilt anyway.
DEFAULT_EXCLUDES = (
    "node_modules/", ".venv/", "venv/", "__pycache__/", "*.pyc", ".terraform/", ".pytest_cache/", ".mypy_cache/",
    ".ruff_cache/", ".tox/", ".DS_Store", ".devcontainer/devcontainer.json",
)
# What looks like a secret, by name. Matched on the file name (`id_rsa`), or on
# the path for the patterns with a slash.
SECRET_PATTERNS = (
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore", "*.kdbx",
    "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*",
    "*.tfstate", "*.tfstate.*", "*.tfvars", "*.tfvars.json",
    "credentials", ".git-credentials", ".netrc", ".npmrc", ".pypirc", ".dockercfg", "kubeconfig",
    ".aws/*", ".kube/*", ".ssh/*", ".docker/config.json",
    "secrets.yaml", "secrets.yml", "secrets.json", "secrets.env",
)
# Look like secrets by name, are not: examples and templates.
NOT_SECRETS = ("*.example", "*.sample", "*.template", "*.dist", "*.pub")
# The repositories inside the folder, whose files go in as the folder's (their own .gitignore applied), this deep
# and this many at most: going, the user's own (SEND_MAX_NESTED_REPOS, a monorepo may hold many: the rest is
# named in the plan); coming back, those the agent made (MAX_NESTED_REPOS, the instance's writing: bounded work).
MAX_NESTED_DEPTH = 5
MAX_NESTED_REPOS = 50
SEND_MAX_NESTED_REPOS = 200
MAX_FILE_BYTES = 50 * 1024 * 1024
WARN_TOTAL_BYTES = 500 * 1024 * 1024
GIT_TIMEOUT = 600
IDENTITY = ("-c", "user.name=cactus", "-c", "user.email=cactus@localhost")


class ShadowError(Exception):
    """git failed on the shadow repository."""


def looks_secret(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    if any(fnmatch.fnmatchcase(name, p) for p in NOT_SECRETS):
        return False
    return any(fnmatch.fnmatchcase(path if "/" in p else name, p) or ("/" in p and fnmatch.fnmatchcase(path, "*/" + p))
               for p in SECRET_PATTERNS)


@dataclass
class Snapshot:
    """What a snapshot holds, and what it left out on purpose."""

    commit: str
    files: int
    total_bytes: int
    secrets: list[str] = field(default_factory=list)
    too_large: list[str] = field(default_factory=list)
    nested_repos: list[str] = field(default_factory=list)  # every repository of its own found inside
    nested_left: list[str] = field(default_factory=list)  # those whose files did not go in (beyond the limits)


@dataclass
class ApplyOutcome:
    """Where a result went: into the folder, or a new folder when the two changed the same files."""

    written: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    elsewhere: Optional[Path] = None
    notes: list[str] = field(default_factory=list)  # what happened to the agent's commits (remote.git_history)


def is_git_repository(folder: Path) -> bool:
    """True when the folder is inside a git work tree (the user's own repository: never used, only mentioned)."""
    return any((parent / ".git").exists() for parent in (folder, *folder.parents))


# --- the folder's own history (remote.git_history) ------------------------------------------
#
# Off by default, a remote session sends files only. With remote.git_history the folder's current branch goes
# too: the instance makes the folder a repository at the same commit, the agent commits there, and the
# instance's host takes back only commits and branch names (never a configuration or a hook). Here they reach
# the user's repository at Apply, onto the branch when that is a fast-forward nothing of the user's is in the
# way of, else as refs to look at (`bring_history`).

MAX_HISTORY_BRANCHES = 20
BRANCH_NAME = re.compile(r"^(?!-)(?!.*\.\.)(?!.*//)(?!.*@\{)[A-Za-z0-9._/-]{1,200}(?<![./])$")
# Remotes the agent may fetch from: an https URL with no credentials in it, or an SSH one (git.credentials
# turns those into HTTPS for a host it has a token for). Local paths and helpers (codecommit::) mean nothing
# on the instance.
REMOTE_URL = re.compile(r"^(https://[A-Za-z0-9.-]+(:\d{1,5})?/[A-Za-z0-9._~/%+-]+"
                        r"|ssh://([A-Za-z0-9._-]+@)?[A-Za-z0-9.-]+(:\d{1,5})?/[A-Za-z0-9._~/%+-]+"
                        r"|[A-Za-z0-9._-]+@[A-Za-z0-9.-]+:[A-Za-z0-9._~][A-Za-z0-9._~/%+-]*)$")
REMOTE_NAME = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


def user_git(folder: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    """The user's own git on their repository, with its hooks and fsmonitor off: cactus only reads and moves refs."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    command = ["git", "-c", "core.hooksPath=" + os.devnull, "-c", "core.fsmonitor=false", "-C", str(folder), *args]
    try:
        result = subprocess.run(command, capture_output=True, env=env, timeout=GIT_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ShadowError(f"git {args[0]}: {e}") from e
    if check and result.returncode != 0:
        raise ShadowError(f"git {args[0]} failed: {result.stderr.decode('utf-8', errors='replace').strip()[-500:]}")
    return result


@dataclass
class FolderBranch:
    """The folder's current branch, as a remote session with its history takes it."""

    branch: str
    head: str
    remotes: dict[str, str] = field(default_factory=dict)


def folder_branch(folder: Path) -> tuple[Optional[FolderBranch], str]:
    """
    The branch checked out in `folder` and its commit, with the remotes worth
    giving the agent; (None, why not) when the folder is not the top of a
    repository on a branch with a commit.
    """
    try:
        top = user_git(folder, "rev-parse", "--show-toplevel", check=False)
        if top.returncode != 0:
            return None, "the folder is not a git repository"
        if os.path.realpath(top.stdout.decode("utf-8", errors="replace").strip()) != os.path.realpath(folder):
            return None, "the folder is inside a repository, not its top"
        branch = user_git(folder, "symbolic-ref", "-q", "--short", "HEAD", check=False).stdout.decode().strip()
        head = user_git(folder, "rev-parse", "-q", "--verify", "HEAD^{commit}", check=False).stdout.decode().strip()
    except ShadowError as e:
        return None, str(e)
    if not branch or not BRANCH_NAME.match(branch):
        return None, "no branch is checked out (a detached HEAD)"
    if not re.fullmatch(r"[0-9a-f]{40}", head):
        return None, "the branch has no commit yet"
    remotes: dict[str, str] = {}
    try:
        listed = user_git(folder, "config", "--get-regexp", r"^remote\..*\.url$", check=False).stdout
    except ShadowError:
        listed = b""
    for line in listed.decode("utf-8", errors="replace").splitlines():
        key, _, url = line.partition(" ")
        name = key[len("remote."):-len(".url")]
        if REMOTE_NAME.match(name) and REMOTE_URL.match(url) and len(remotes) < 10:
            remotes[name] = url
    return FolderBranch(branch=branch, head=head, remotes=remotes), ""


class ShadowRepo:
    """git's data for a folder, kept outside it."""

    def __init__(self, git_dir: Path, worktree: Path):
        self.git_dir = git_dir
        self.worktree = worktree

    # --- git ------------------------------------------------------------------

    def _env(self, index: Optional[Path] = None, extra: Optional[dict[str, str]] = None) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
                    "GIT_DIR": str(self.git_dir)})
        if index is not None:
            env["GIT_INDEX_FILE"] = str(index)
        env.update(extra or {})
        return env

    def git(self, *args: str, worktree: Optional[Path] = None, index: Optional[Path] = None, stdin: bytes = b"",
            extra_env: Optional[dict[str, str]] = None) -> bytes:
        command = ["git", "-c", "core.hooksPath=" + os.devnull, "-c", "core.fsmonitor=false",
                   "-c", "core.untrackedCache=false", "-c", "transfer.fsckObjects=true", *IDENTITY,
                   "--work-tree", str(worktree or self.worktree), *args]
        try:
            result = subprocess.run(command, input=stdin, capture_output=True, env=self._env(index, extra_env),
                                    cwd=str(worktree or self.worktree), timeout=GIT_TIMEOUT)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise ShadowError(f"git {args[0]}: {e}") from e
        if result.returncode != 0:
            detail = result.stderr.decode("utf-8", errors="replace").strip()[-800:]
            raise ShadowError(f"git {args[0]} failed: {detail}")
        return result.stdout

    def ensure(self) -> None:
        if not (self.git_dir / "HEAD").is_file():
            self.git_dir.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                subprocess.run(["git", "init", "--quiet", "--bare", str(self.git_dir)], capture_output=True,
                               check=True, timeout=60, env=self._env())
            except (OSError, subprocess.SubprocessError) as e:
                raise ShadowError(f"cannot create the shadow repository {self.git_dir}: {e}") from e
        info = self.git_dir / "info"
        info.mkdir(exist_ok=True)
        (info / "exclude").write_text("# Written by cactus: never sent to a remote session.\n"
                                      + "\n".join(DEFAULT_EXCLUDES) + "\n", encoding="utf-8")

    # --- the folder as a tree ----------------------------------------------------

    def _tree_of_folder(self, worktree: Path, nested: bool = False, max_repos: int = MAX_NESTED_REPOS,
                        keep: frozenset[str] = frozenset()) -> tuple[str, Snapshot]:
        """
        The folder as git would store it, without what is left out; the
        Snapshot's lists say what was. A repository of its own inside it
        (a directory with its own `.git`) is left out, or with `nested` its
        files go in as the folder's (up to `max_repos` of them, and those
        `keep` names whatever their number), its `.git` still left out.
        """
        with tempfile.TemporaryDirectory(prefix="cactus-shadow-") as tmp:
            index = Path(tmp) / "index"
            kept: list[str] = []
            outcome = Snapshot(commit="", files=0, total_bytes=0)
            for path in self._folder_paths(Path(tmp), worktree, nested, outcome, max_repos, keep):
                if looks_secret(path):
                    outcome.secrets.append(path)
                    continue
                try:
                    size = os.lstat(worktree / path).st_size
                except OSError:
                    continue
                if size > MAX_FILE_BYTES:
                    outcome.too_large.append(path)
                    continue
                kept.append(path)
                outcome.total_bytes += size
            if kept:
                self.git("update-index", "--add", "-z", "--stdin", worktree=worktree, index=index,
                         stdin="\0".join(kept).encode("utf-8", errors="surrogateescape") + b"\0")
            tree = self.git("write-tree", worktree=worktree, index=index).decode().strip()
            outcome.files = len(kept)
            return tree, outcome

    def _folder_paths(self, tmp: Path, worktree: Path, nested: bool, outcome: Snapshot,
                      max_repos: int = MAX_NESTED_REPOS, keep: frozenset[str] = frozenset()) -> list[str]:
        """
        The files `git_paths` lists, a nested repository's own (git lists only
        its directory) included with `nested`: listed with that directory as
        the work tree, so its .gitignore files apply and its `.git` is
        skipped as git skips every one. Each is noted in `nested_repos`.
        """
        paths: list[str] = []
        pending = [("", 0)]
        listings = 0
        while pending:
            prefix, depth = pending.pop()
            listings += 1  # an index of its own, empty, for each listing
            for path in self.git_paths(tmp / f"listing-{listings}", worktree / prefix if prefix else worktree):
                if not path.endswith("/"):
                    paths.append(prefix + path)
                    continue
                inner = prefix + path
                outcome.nested_repos.append(inner.rstrip("/"))
                # Only a real directory: the agent's folder could hold a link to anywhere on the instance.
                taken = False
                # `keep`: the user's own, sent at the start, whatever the agent added meanwhile: one left out of a
                # result would read as its files deleted.
                counted = len([p for p in outcome.nested_repos if p not in keep])
                if nested and depth < MAX_NESTED_DEPTH and (inner.rstrip("/") in keep or counted <= max_repos):
                    try:
                        taken = S_ISDIR(os.lstat(worktree / inner).st_mode)
                    except OSError:
                        taken = False
                if taken:
                    pending.append((inner, depth + 1))
                else:
                    outcome.nested_left.append(inner.rstrip("/"))
        return paths

    def git_paths(self, index: Path, worktree: Path) -> list[str]:
        """The files git would add from `worktree` (its .gitignore files and DEFAULT_EXCLUDES applied)."""
        out = self.git("ls-files", "-z", "--others", "--exclude-standard", worktree=worktree, index=index)
        return [p for p in out.decode("utf-8", errors="surrogateescape").split("\0") if p]

    # --- snapshot and result -----------------------------------------------------

    def snapshot(self, ref: str, message: str, parent: Optional[str] = None,
                 worktree: Optional[Path] = None, nested: bool = False,
                 max_repos: int = MAX_NESTED_REPOS, keep: frozenset[str] = frozenset()) -> Snapshot:
        """
        Commit the folder as it is now under `ref`: an orphan commit at the
        start (the folder's history is not ours), the result on top of it.
        `worktree`: another folder, left out the same way (a remote session's
        read_only_folders, which go along with the workspace). `nested`: the
        files of the repositories inside it too (the result of a remote
        session, where the agent may have cloned one into the folder).
        """
        self.ensure()
        tree, outcome = self._tree_of_folder(worktree or self.worktree, nested, max_repos, keep)
        commit = self.git("commit-tree", tree, *(("-p", parent) if parent else ()), "-m", message).decode().strip()
        self.git("update-ref", ref, commit)
        outcome.commit = commit
        return outcome

    def empty_snapshot(self, ref: str, message: str) -> Snapshot:
        """A snapshot of no files: the start of a session on a new folder, whose files the instance makes."""
        self.ensure()
        tree = self.git("mktree", stdin=b"").decode().strip()
        commit = self.git("commit-tree", tree, "-m", message).decode().strip()
        self.git("update-ref", ref, commit)
        return Snapshot(commit=commit, files=0, total_bytes=0)

    # --- the folder's history (remote.git_history) ----------------------------------

    def take_history(self, folder: Path, branch: str, ref: str) -> None:
        """The folder's `branch`, its history included, into this repository as `ref` (to be pushed to the instance)."""
        self.ensure()
        self.git("fetch", "-q", "--no-tags", "--no-write-fetch-head", "--", str(folder), f"+refs/heads/{branch}:{ref}")

    def history_secrets(self, ref: str, limit: int = 20) -> list[str]:
        """Paths in the history of `ref` that look like secrets: they go with it, whatever the snapshot leaves out."""
        out = self.git("log", "--format=", "--name-only", "--no-renames", "-z", ref)
        found: list[str] = []
        for path in dict.fromkeys(out.decode("utf-8", errors="surrogateescape").replace("\n", "\0").split("\0")):
            if path and looks_secret(path):
                found.append(path)
                if len(found) >= limit:
                    break
        return found

    def refs_under(self, prefix: str) -> dict[str, str]:
        """{name after the prefix: commit} for the refs under `prefix` (ending in /)."""
        out = self.git("for-each-ref", "--format=%(objectname) %(refname)", prefix).decode("utf-8", errors="replace")
        refs = {}
        for line in out.splitlines():
            commit, _, name = line.partition(" ")
            refs[name[len(prefix):]] = commit
        return refs

    def drop_refs(self, prefix: str) -> None:
        for name in self.refs_under(prefix):
            self.git("update-ref", "-d", prefix + name)

    def bring_history(self, folder: Path, remote_id: str, branch: str, base: str, snapshot: str,
                      written: list[str], in_place: bool, source: Optional[str] = None,
                      prefix: str = "") -> list[str]:
        """
        The agent's commits, fetched from the instance under
        refs/cactus/history/<id>/, into the user's repository at `folder`, once
        the result's files are in it. Notes for the user on what went where.

        Its own branch moves (a fast-forward, the working tree untouched, the
        index reset to it) only when that is safe: the result went into the
        folder; the folder is still on `branch` at `base`, with nothing staged;
        the agent's commits come after `base`; and they change no file of the
        folder's that was never sent (a secret, an ignored file), whose content
        would otherwise appear as the user's change against them. Another
        branch is made only under a name the repository does not have. The
        rest stays under refs/cactus/remote/<id>/, said so.

        A repository inside the folder (bring_nested): its branches from
        `source`, and `prefix` its path in the folder (the snapshot's and the
        result's paths are the folder's); `written` stays the folder's.
        """
        source = source or f"refs/cactus/history/{remote_id}/"
        heads = {name: commit for name, commit in self.refs_under(source).items() if BRANCH_NAME.match(name)}
        heads = dict(list(heads.items())[:MAX_HISTORY_BRANCHES])
        if not heads:
            return []
        kept = f"refs/cactus/remote/{remote_id}/"
        user_git(folder, "-c", "transfer.fsckObjects=true", "fetch", "-q", "--no-tags", "--no-write-fetch-head", "--",
                 str(self.git_dir), *(f"+{source}{name}:{kept}{name}" for name in heads))
        notes: list[str] = []
        left: list[str] = []
        for name, tip in heads.items():
            if name == branch:
                if tip == base:
                    user_git(folder, "update-ref", "-d", kept + name)
                    continue
                why = self._fast_forward_refused(folder, branch, base, tip, snapshot, set(written), in_place, prefix)
                if why is None:
                    user_git(folder, "update-ref", "-m", f"cactus: remote session {remote_id}", f"refs/heads/{branch}",
                             tip, base)
                    user_git(folder, "reset", "-q")  # the index to the new commit; the files are the result's
                    user_git(folder, "update-ref", "-d", kept + name)
                    count = user_git(folder, "rev-list", "--count", f"{base}..{tip}").stdout.decode().strip()
                    notes.append(f"The agent's {count} commit(s) are on {branch} now ({base[:7]}..{tip[:7]}): "
                                 f"git status shows only what it left uncommitted.")
                else:
                    left.append(name)
                    notes.append(f"The agent's commits on {branch} were not put on it ({why}): they are in "
                                 f"{kept}{name}, to merge or cherry-pick.")
                continue
            exists = user_git(folder, "rev-parse", "-q", "--verify", f"refs/heads/{name}", check=False).returncode == 0
            if exists:
                left.append(name)
                notes.append(f"The agent's branch {name} is in {kept}{name}: your repository has a {name} already.")
            else:
                user_git(folder, "update-ref", "-m", f"cactus: remote session {remote_id}", f"refs/heads/{name}", tip,
                         "0" * 40)
                user_git(folder, "update-ref", "-d", kept + name)
                notes.append(f"The agent's new branch {name} is in your repository ({tip[:7]}).")
        return notes

    def bring_nested(self, folder: Path, remote_id: str, nested: list[dict[str, Any]],
                     sent: Optional[dict[str, dict[str, str]]] = None, snapshot: str = "",
                     written: Optional[list[str]] = None, in_place: bool = False) -> list[str]:
        """
        The repositories inside a remote session's folder, their branches fetched under
        refs/cactus/nested/<id>/<n>/, once their files are in `folder`:

        - one of the user's that went with its branch's history (`sent`: path -> its branch and the commit it
          started from): the agent's commits come into it as the folder's own do (bring_history: its branch
          moved only by a fast-forward nothing of the user's is in the way of, the rest kept under
          refs/cactus/remote/<id>/);
        - one the agent made (a clone): made a repository again, `git init`, its branches (checked as they
          arrive), the branch the agent left checked out, the index reset to it (the files are the result's,
          so `git status` shows what the agent left uncommitted), and `origin` when the instance named an
          acceptable one;
        - any other with a `.git` of the user's already there: left alone, the agent's branches kept here.

        Notes for the user.
        """
        sent = sent or {}
        notes: list[str] = []
        root = os.path.realpath(folder)
        for item in nested:
            path, source = item["path"], f"refs/cactus/nested/{remote_id}/{item['index']}/"
            heads = {name: commit for name, commit in self.refs_under(source).items() if BRANCH_NAME.match(name)}
            heads = dict(list(heads.items())[:MAX_HISTORY_BRANCHES])
            if not heads:
                continue
            target = folder / path
            real = os.path.realpath(target)
            if target.is_symlink() or not target.is_dir() or not real.startswith(root + os.sep):
                notes.append(f"{path}: not a folder here, so the agent's clone stays as its branches in "
                             f"{self.git_dir} under {source}.")
                continue
            if os.path.lexists(target / ".git"):
                went = sent.get(path)
                if went and in_place:
                    try:
                        notes += [f"{path}: {note}" for note in self.bring_history(
                            target, remote_id, went["branch"], went["base"], snapshot, written or [], True,
                            source=source, prefix=path + "/")]
                    except ShadowError as e:
                        notes.append(f"{path}: the agent's commits could not be brought into your repository ({e}); "
                                     f"they stay in {self.git_dir} under {source}.")
                else:
                    notes.append(f"{path} is a repository of yours: the agent's branches ({', '.join(heads)}) stay "
                                 f"in {self.git_dir} under {source}, to fetch from there.")
                continue
            branch = item["branch"] if item["branch"] in heads else next(iter(heads))
            user_git(target, "init", "-q")
            user_git(target, "-c", "transfer.fsckObjects=true", "fetch", "-q", "--no-tags", "--update-head-ok",
                     "--no-write-fetch-head", "--", str(self.git_dir),
                     *(f"+{source}{name}:refs/heads/{name}" for name in heads))
            user_git(target, "symbolic-ref", "HEAD", f"refs/heads/{branch}")
            user_git(target, "reset", "-q")  # the index to the branch; the files stay the result's
            url = item.get("url")
            if url and REMOTE_URL.match(url):
                user_git(target, "remote", "add", "origin", url)
            notes.append(f"{path}: the agent's clone is a repository again, on {branch} "
                         f"({len(heads)} branch{'es' if len(heads) > 1 else ''})"
                         + (f", origin {url}" if url else "") + ": git status shows what it left uncommitted.")
        return notes

    def _fast_forward_refused(self, folder: Path, branch: str, base: str, tip: str, snapshot: str,
                              written: set[str], in_place: bool, prefix: str = "") -> Optional[str]:
        """Why the agent's commits cannot move `branch` from `base` to `tip`, or None when they can."""
        if not in_place:
            return "the result went to another folder"
        head = user_git(folder, "symbolic-ref", "-q", "HEAD", check=False).stdout.decode().strip()
        if head != f"refs/heads/{branch}":
            return f"the folder is no longer on {branch}"
        now = user_git(folder, "rev-parse", "-q", "--verify", "HEAD", check=False).stdout.decode().strip()
        if now != base:
            return f"{branch} moved since the start"
        if user_git(folder, "merge-base", "--is-ancestor", base, tip, check=False).returncode != 0:
            return "they do not follow the commit the session started from"
        if user_git(folder, "diff", "--cached", "--quiet", check=False).returncode != 0:
            return "something is staged in the folder"
        sent = set(self.git("ls-tree", "-r", "--name-only", "-z", snapshot)
                   .decode("utf-8", errors="surrogateescape").split("\0"))
        changed = user_git(folder, "diff-tree", "-r", "--no-renames", "--name-only", "-z", base, tip).stdout
        for path in changed.decode("utf-8", errors="surrogateescape").split("\0"):
            whole = prefix + path  # as the snapshot and the result name it
            if path and whole not in sent and whole not in written and os.path.lexists(folder / path):
                return f"they change {path}, which was never sent"
        return None

    def changed_since(self, commit: str, nested: bool = False) -> set[str]:
        """
        The folder's files that differ from `commit` now (added, changed or deleted), read as `commit` was made:
        with `nested`, the files of the repositories inside it too (a snapshot that sent them).
        """
        tree, _ = self._tree_of_folder(self.worktree, nested, SEND_MAX_NESTED_REPOS)
        return set(self._names(commit, tree))

    def _names(self, old: str, new: str) -> list[str]:
        out = self.git("diff-tree", "-r", "--no-renames", "--name-only", "-z", old, new)
        return [p for p in out.decode("utf-8", errors="surrogateescape").split("\0") if p]

    def changes(self, base: str, result: str) -> list[tuple[str, str]]:
        """(status, path) for what the result changed: A, M, D or T."""
        out = self.git("diff-tree", "-r", "--no-renames", "--name-status", "-z", base, result)
        parts = [p for p in out.decode("utf-8", errors="surrogateescape").split("\0") if p]
        return [(parts[i][0], parts[i + 1]) for i in range(0, len(parts) - 1, 2)]

    def stat(self, base: str, result: str) -> str:
        return self.git("diff", "--stat", "--no-renames", base, result).decode("utf-8", errors="replace")

    def symlinks(self, commit: str, paths: list[str]) -> list[str]:
        """The paths that are symbolic links in `commit` (shown to the user before they are written)."""
        if not paths:
            return []
        out = self.git("ls-tree", "-r", "-z", commit)
        links = []
        for entry in out.decode("utf-8", errors="surrogateescape").split("\0"):
            if entry.startswith("120000 ") and "\t" in entry:
                links.append(entry.split("\t", 1)[1])
        wanted = set(paths)
        return [p for p in links if p in wanted]

    def materialize(self, commit: str, destination: Path) -> None:
        """Every file of `commit` into a new folder."""
        destination.mkdir(parents=True, exist_ok=False)
        with tempfile.TemporaryDirectory(prefix="cactus-shadow-") as tmp:
            index = Path(tmp) / "index"
            self.git("read-tree", commit, worktree=destination, index=index)
            self.git("checkout-index", "-a", "-f", worktree=destination, index=index)

    def write_changes(self, base: str, result: str, folder: Path) -> tuple[list[str], list[str]]:
        """
        The result's changes on `base` written into `folder` (a new one, over
        fresh clones of the repositories `base` was made from): git writes the
        files, refusing a path through a symbolic link, and a deletion removes
        only a file inside the folder. (written, deleted).
        """
        changes = self.changes(base, result)
        write = [path for status, path in changes if status != "D"]
        if write:
            with tempfile.TemporaryDirectory(prefix="cactus-shadow-") as tmp:
                index = Path(tmp) / "index"
                self.git("read-tree", result, index=index, worktree=folder)
                self.git("checkout-index", "-f", "-z", "--stdin", index=index, worktree=folder,
                         stdin="\0".join(write).encode("utf-8", errors="surrogateescape") + b"\0")
        deleted = []
        root = os.path.realpath(folder)
        for status, path in changes:
            if status != "D":
                continue
            target = folder / path
            parent = os.path.realpath(target.parent)
            if parent != root and not parent.startswith(root + os.sep):
                continue
            try:
                if target.is_symlink() or target.is_file():
                    target.unlink()
                    deleted.append(path)
            except OSError:
                continue
        return write, deleted

    def _over_unsent(self, path: str, sent: set[str]) -> bool:
        """
        Whether writing `path` would replace something of the folder's that
        was never sent, at one of its parent directories: a file there (a
        secret, an ignored file) or a link, which checkout-index would delete
        to make the directory. What was sent is the result's to change.
        """
        parts = path.split("/")
        for i in range(1, len(parts)):
            parent = "/".join(parts[:i])
            if parent in sent:
                continue
            try:
                mode = os.lstat(self.worktree / parent).st_mode
            except FileNotFoundError:
                return False  # nothing there, nor below it
            except OSError:
                return True  # cannot tell: not overwritten
            if not S_ISDIR(mode):
                return True
        return False

    def apply(self, base: str, result: str, elsewhere: Path, nested: bool = False) -> ApplyOutcome:
        """
        The result into the folder when the folder has not changed the same
        files since `base`, and the result writes none of the folder's files
        that were not sent; otherwise all of it into `elsewhere` (a new folder).
        `nested`: `base` holds the files of the repositories inside the folder.
        """
        changes = self.changes(base, result)
        outcome = ApplyOutcome()
        mine = self.changed_since(base, nested)
        # A file the result writes that the snapshot did not have, but the folder does: one that was never
        # sent (ignored, a secret, too large, in a repository of its own). Never overwritten.
        sent = set(self.git("ls-tree", "-r", "--name-only", "-z", base).decode("utf-8", errors="surrogateescape")
                   .split("\0"))
        unsent = {path for status, path in changes
                  if status != "D" and (path not in sent and os.path.lexists(self.worktree / path)
                                        or self._over_unsent(path, sent))}
        outcome.conflicts = sorted((mine & {path for _, path in changes}) | unsent)
        if outcome.conflicts:
            self.materialize(result, elsewhere)
            outcome.elsewhere = elsewhere
            return outcome
        write = [path for status, path in changes if status != "D"]
        if write:
            with tempfile.TemporaryDirectory(prefix="cactus-shadow-") as tmp:
                index = Path(tmp) / "index"
                self.git("read-tree", result, index=index)
                self.git("checkout-index", "-f", "-z", "--stdin", index=index,
                         stdin="\0".join(write).encode("utf-8", errors="surrogateescape") + b"\0")
            outcome.written = write
        root = os.path.realpath(self.worktree)
        for status, path in changes:
            if status != "D":
                continue
            target = self.worktree / path
            parent = os.path.realpath(target.parent)
            if parent != root and not parent.startswith(root + os.sep):
                continue  # through a link out of the folder: left alone
            try:
                if target.is_symlink() or target.is_file():
                    target.unlink()
                    outcome.deleted.append(path)
            except OSError:
                continue
        return outcome
