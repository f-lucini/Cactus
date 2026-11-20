"""Clone mode (src/gitclone.py), with real git: the copy, a push, and what the container can and cannot do."""

import os
import subprocess
from pathlib import Path

import pytest

from cactus import gitclone
from cactus.gitclone import CloneError


@pytest.fixture(autouse=True)
def git_identity(monkeypatch):
    for key, value in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
                       "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_NOSYSTEM": "1"}.items():
        monkeypatch.setenv(key, value)


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def repo(path: Path) -> Path:
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    (path / "app.py").write_text("print('v1')\n")
    git(path, "add", ".")
    git(path, "commit", "-qm", "v1")
    return path


def commit_in(copy: Path, branch: str, text: str) -> str:
    """What the agent does in the container."""
    git(copy, "checkout", "-q", "-B", branch)
    (copy / "app.py").write_text(text)
    git(copy, "commit", "-qam", f"change to {text.strip()}")
    return git(copy, "rev-parse", "HEAD")


class TestCopy:
    def test_a_copy_with_no_shared_inodes_and_no_remote(self, tmp_path):
        source = repo(tmp_path / "project")
        clone = gitclone.create(source, tmp_path / "clones" / "s1" / "project")
        assert (clone.path / "app.py").read_text() == "print('v1')\n"
        assert clone.branch == "main" and clone.head == git(source, "rev-parse", "HEAD")
        assert git(clone.path, "remote") == ""
        ours = {f.stat().st_ino for f in (source / ".git" / "objects").rglob("*") if f.is_file()}
        theirs = {f.stat().st_ino for f in (clone.path / ".git" / "objects").rglob("*") if f.is_file()}
        assert ours and not ours & theirs  # no hardlink: rewriting the copy's objects cannot touch the user's

    def test_uncommitted_changes_are_noted(self, tmp_path):
        source = repo(tmp_path / "project")
        (source / "app.py").write_text("print('local')\n")
        clone = gitclone.create(source, tmp_path / "c" / "project")
        assert "uncommitted changes" in clone.notes[0]
        assert (clone.path / "app.py").read_text() == "print('v1')\n"

    @pytest.mark.parametrize("make", ["not a repo", "a subdirectory", "no commit"])
    def test_only_the_top_of_a_repository_with_a_commit(self, tmp_path, make):
        source = tmp_path / "project"
        if make == "not a repo":
            source.mkdir()
        elif make == "a subdirectory":
            source = repo(source) / "sub"
            source.mkdir()
        else:
            source.mkdir()
            git(source, "init", "-q")
        with pytest.raises(CloneError):
            gitclone.create(source, tmp_path / "c" / "x")


class TestPush:
    def setup(self, tmp_path):
        source = repo(tmp_path / "project")
        return source, gitclone.create(source, tmp_path / "c" / "project")

    def test_a_new_branch_is_shown_then_created(self, tmp_path):
        source, clone = self.setup(tmp_path)
        commit = commit_in(clone.path, "agent/fix", "print('v2')\n")
        incoming = gitclone.fetch(clone, "agent/fix", "7")
        assert incoming.commit == commit and incoming.current is None and incoming.base == clone.head
        assert len(incoming.commits) == 1 and "app.py" in incoming.stat and "+print('v2')" in incoming.diff
        assert git(source, "branch", "--list", "agent/fix") == ""  # nothing of the user's moved yet
        gitclone.push(clone, "agent/fix", incoming)
        gitclone.drop(clone, incoming)
        assert git(source, "rev-parse", "agent/fix") == commit
        assert git(source, "for-each-ref", "refs/cactus/incoming") == ""
        assert (source / "app.py").read_text() == "print('v1')\n"  # the user's working tree is untouched

    def test_an_existing_branch_is_only_fast_forwarded(self, tmp_path):
        source, clone = self.setup(tmp_path)
        commit_in(clone.path, "agent/x", "print('v2')\n")
        gitclone.push(clone, "agent/x", gitclone.fetch(clone, "agent/x", "1"))
        commit_in(clone.path, "agent/x", "print('v3')\n")
        gitclone.push(clone, "agent/x", gitclone.fetch(clone, "agent/x", "2"))  # a fast-forward
        git(clone.path, "reset", "-q", "--hard", clone.head)
        commit_in(clone.path, "agent/x", "print('other')\n")  # history rewritten
        with pytest.raises(CloneError, match="not a fast-forward"):
            gitclone.push(clone, "agent/x", gitclone.fetch(clone, "agent/x", "3"))

    def test_the_branch_checked_out_in_the_users_repository_never_moves(self, tmp_path):
        source, clone = self.setup(tmp_path)
        commit_in(clone.path, "main", "print('v2')\n")
        with pytest.raises(CloneError, match="checked out"):
            gitclone.push(clone, "main", gitclone.fetch(clone, "main", "1"))
        assert (source / "app.py").read_text() == "print('v1')\n"

    def test_the_copys_config_and_hooks_never_run_on_the_host(self, tmp_path):
        source, clone = self.setup(tmp_path)
        commit_in(clone.path, "agent/x", "print('v2')\n")
        marker = tmp_path / "ran"
        for name in ("post-checkout", "pre-push", "reference-transaction", "post-update"):
            (clone.path / ".git" / "hooks" / name).write_text(f"#!/bin/sh\ntouch {marker}\n")
            os.chmod(clone.path / ".git" / "hooks" / name, 0o755)  # an executable hook, on purpose  # nosec B103
        with open(clone.path / ".git" / "config", "a") as f:
            f.write(f"[core]\n\tfsmonitor = touch {marker}\n[uploadpack]\n\tpackObjectsHook = touch {marker}\n"
                    f"[diff \"evil\"]\n\tcommand = touch {marker}\n")
        (clone.path / ".gitattributes").write_text("* diff=evil\n")
        incoming = gitclone.fetch(clone, "agent/x", "1")
        gitclone.push(clone, "agent/x", incoming)
        gitclone.finish(clone, "cactus-0123456789abcdef")
        assert not marker.exists()

    @pytest.mark.parametrize("branch", ["agent/fix-1", "feature/x.y", "a"])
    def test_branch_names(self, branch):
        assert gitclone.valid_branch(branch)

    @pytest.mark.parametrize("branch", ["-f", "--upload-pack=x", "a..b", "a/", "x.lock", "a@{1}", "a b", "/a",
                                        "a//b", "refs/heads/../x", ".hidden/../x"])
    def test_what_is_not_a_plain_branch_name(self, branch):
        assert not gitclone.valid_branch(branch)


class TestFinish:
    def test_branches_with_new_work_are_saved_and_the_copy_deleted(self, tmp_path):
        source = repo(tmp_path / "project")
        clone = gitclone.create(source, tmp_path / "c" / "s" / "project")
        commit = commit_in(clone.path, "agent/left", "print('v9')\n")
        saved = gitclone.finish(clone, "cactus-0123456789abcdef")
        assert saved == ["refs/cactus/cactus-0123456789abcdef/agent/left"]  # main never moved: not kept
        assert git(source, "rev-parse", saved[0]) == commit
        assert not clone.path.exists() and not clone.path.parent.exists()
        assert git(source, "branch", "--list", "agent/*") == ""

    def test_a_link_planted_in_the_copy_is_not_followed(self, tmp_path):
        source = repo(tmp_path / "project")
        clone = gitclone.create(source, tmp_path / "c" / "s" / "project")
        keep = tmp_path / "keep"
        keep.mkdir()
        (keep / "file").write_text("x")
        (clone.path / "link").symlink_to(keep)
        gitclone.finish(clone, "cactus-0123456789abcdef")
        assert (keep / "file").exists()

