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
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from stat import S_ISDIR
from typing import Optional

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
    nested_repos: list[str] = field(default_factory=list)


@dataclass
class ApplyOutcome:
    """Where a result went: into the folder, or a new folder when the two changed the same files."""

    written: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    elsewhere: Optional[Path] = None


def is_git_repository(folder: Path) -> bool:
    """True when the folder is inside a git work tree (the user's own repository: never used, only mentioned)."""
    return any((parent / ".git").exists() for parent in (folder, *folder.parents))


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

    def _tree_of_folder(self, worktree: Path) -> tuple[str, Snapshot]:
        """The folder as git would store it, without what is left out; the Snapshot's lists say what was."""
        with tempfile.TemporaryDirectory(prefix="cactus-shadow-") as tmp:
            index = Path(tmp) / "index"
            kept: list[str] = []
            outcome = Snapshot(commit="", files=0, total_bytes=0)
            for path in self.git_paths(index, worktree):
                if path.endswith("/"):
                    outcome.nested_repos.append(path.rstrip("/"))
                    continue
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

    def git_paths(self, index: Path, worktree: Path) -> list[str]:
        """The files git would add from `worktree` (its .gitignore files and DEFAULT_EXCLUDES applied)."""
        out = self.git("ls-files", "-z", "--others", "--exclude-standard", worktree=worktree, index=index)
        return [p for p in out.decode("utf-8", errors="surrogateescape").split("\0") if p]

    # --- snapshot and result -----------------------------------------------------

    def snapshot(self, ref: str, message: str, parent: Optional[str] = None) -> Snapshot:
        """
        Commit the folder as it is now under `ref`: an orphan commit at the
        start (the folder's history is not ours), the result on top of it.
        """
        self.ensure()
        tree, outcome = self._tree_of_folder(self.worktree)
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

    def changed_since(self, commit: str) -> set[str]:
        """The folder's files that differ from `commit` now (added, changed or deleted)."""
        tree, _ = self._tree_of_folder(self.worktree)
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

    def apply(self, base: str, result: str, elsewhere: Path) -> ApplyOutcome:
        """
        The result into the folder when the folder has not changed the same
        files since `base`, and the result writes none of the folder's files
        that were not sent; otherwise all of it into `elsewhere` (a new folder).
        """
        changes = self.changes(base, result)
        outcome = ApplyOutcome()
        mine = self.changed_since(base)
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
