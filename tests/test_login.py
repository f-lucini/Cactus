"""The shared Claude login: two copies, newest wins."""

import os

from claude_session.login import sync_login

from .conftest import requires_posix


def write(path, text, mtime):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    os.utime(path, ns=(mtime, mtime))


class TestSyncLogin:
    def test_nothing_on_either_side(self, tmp_path):
        assert sync_login(tmp_path / "shared", tmp_path / "local") is None
        assert not (tmp_path / "shared").exists() and not (tmp_path / "local").exists()

    def test_missing_local_gets_the_shared_copy(self, tmp_path):
        shared, local = tmp_path / "auth" / "c.json", tmp_path / "ws" / "c.json"
        write(shared, "shared", 1_000)
        assert sync_login(shared, local) == "to-local"
        assert local.read_text() == "shared"
        assert os.stat(local).st_mtime_ns == 1_000  # timestamps travel with the content
        assert sync_login(shared, local) is None

    def test_missing_shared_gets_the_local_copy(self, tmp_path):
        """First sign-in happens inside a container: the workspace copy is the only one."""
        shared, local = tmp_path / "auth" / "c.json", tmp_path / "ws" / "c.json"
        write(local, "signed in", 5_000)
        assert sync_login(shared, local) == "to-shared"
        assert shared.read_text() == "signed in"

    def test_newest_wins_in_both_directions(self, tmp_path):
        shared, local = tmp_path / "shared", tmp_path / "local"
        write(shared, "old", 1_000)
        write(local, "refreshed in the container", 2_000)
        assert sync_login(shared, local) == "to-shared"
        assert shared.read_text() == "refreshed in the container"

        write(shared, "refreshed by another session", 3_000)
        assert sync_login(shared, local) == "to-local"
        assert local.read_text() == "refreshed by another session"
        assert sync_login(shared, local) is None

    def test_same_content_only_aligns_timestamps(self, tmp_path):
        shared, local = tmp_path / "shared", tmp_path / "local"
        write(shared, "same", 1_000)
        write(local, "same", 2_000)
        assert sync_login(shared, local) is None
        assert os.stat(shared).st_mtime_ns == 2_000

    @requires_posix
    def test_copies_are_owner_only(self, tmp_path):
        shared, local = tmp_path / "shared", tmp_path / "local"
        write(shared, "x", 1_000)
        os.chmod(shared, 0o644)
        sync_login(shared, local)
        assert os.stat(local).st_mode & 0o777 == 0o600

    @requires_posix
    def test_symlinks_are_replaced_never_followed(self, tmp_path):
        """A symlink is what the previous versions left in claude-data; the container could plant one too."""
        outside = tmp_path / "outside"
        outside.write_text("do not touch")
        shared, local = tmp_path / "shared", tmp_path / "local"
        write(shared, "shared", 1_000)
        local.symlink_to(outside)

        assert sync_login(shared, local) == "to-local"

        assert not local.is_symlink() and local.read_text() == "shared"
        assert outside.read_text() == "do not touch"

    @requires_posix
    def test_a_symlinked_shared_copy_counts_as_missing(self, tmp_path):
        outside = tmp_path / "outside"
        outside.write_text("elsewhere")
        shared, local = tmp_path / "shared", tmp_path / "local"
        shared.symlink_to(outside)
        write(local, "local", 1_000)
        assert sync_login(shared, local) == "to-shared"
        assert not shared.is_symlink() and shared.read_text() == "local"
        assert outside.read_text() == "elsewhere"
