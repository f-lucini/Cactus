"""Tests for setup module."""

import json
from pathlib import Path

import pytest

from claude_session.devcontainer import WorkspaceSafetyError
from claude_session.setup import (
    ensure_claude_session_dirs,
    setup_devcontainer,
)


def read_config(workspace: Path) -> dict:
    """Read the generated devcontainer.json."""
    return json.loads((workspace / ".devcontainer" / "devcontainer.json").read_text())


def mount_for(config: dict, target: str) -> str:
    """Find the mount string whose target is exactly `target`."""
    for mount in config.get("mounts", []):
        for part in mount.split(","):
            if part.strip() == f"target={target}":
                return mount
    raise AssertionError(f"no mount with target={target} in {config.get('mounts')}")


class TestEnsureClaudeSessionDirs:
    """Test directory creation."""

    def test_creates_all_directories(self, tmp_path, monkeypatch):
        """Should create all required directories."""
        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        dirs = ensure_claude_session_dirs()

        assert dirs["base"].exists()
        assert dirs["active"].exists()
        assert dirs["active_aws"].exists()
        assert dirs["sessions"].exists()
        assert dirs["claude_auth"].exists()
        assert dirs["workspaces"].exists()

    def test_returns_correct_paths(self, tmp_path, monkeypatch):
        """Should return correct path structure."""
        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        dirs = ensure_claude_session_dirs()

        assert dirs["base"] == tmp_path / ".claude-session"
        assert dirs["active"] == tmp_path / ".claude-session" / "active"
        assert dirs["active_aws"] == tmp_path / ".claude-session" / "active" / "aws"
        assert dirs["sessions"] == tmp_path / ".claude-session" / "sessions"
        assert dirs["claude_auth"] == tmp_path / ".claude-session" / "claude-auth"

    def test_directories_are_owner_only(self, tmp_path, monkeypatch):
        """Credentials and login tokens live here - no group or world access."""
        import os
        import sys

        if sys.platform == "win32":
            pytest.skip("POSIX permissions only")

        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        dirs = ensure_claude_session_dirs()

        for key in ("base", "active_aws", "claude_auth"):
            mode = os.stat(dirs[key]).st_mode & 0o777
            assert mode == 0o700, f"{key} is {oct(mode)}"

    def test_idempotent(self, tmp_path, monkeypatch):
        """Should be safe to call multiple times."""
        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        dirs1 = ensure_claude_session_dirs()
        dirs2 = ensure_claude_session_dirs()

        assert dirs1 == dirs2


class TestSetupDevcontainer:
    """Test devcontainer.json creation."""

    def test_creates_devcontainer(self, tmp_path):
        """Should create .devcontainer/devcontainer.json."""
        result = setup_devcontainer(tmp_path)

        assert result is True
        devcontainer_file = tmp_path / ".devcontainer" / "devcontainer.json"
        assert devcontainer_file.exists()

    def test_content_is_valid_json(self, tmp_path):
        """Should create valid JSON content."""
        setup_devcontainer(tmp_path)

        data = read_config(tmp_path)

        assert "name" in data
        assert "mounts" in data
        assert "containerEnv" in data

    def test_skips_if_exists(self, tmp_path):
        """Should not overwrite existing devcontainer.json."""
        devcontainer_dir = tmp_path / ".devcontainer"
        devcontainer_dir.mkdir()
        devcontainer_file = devcontainer_dir / "devcontainer.json"
        devcontainer_file.write_text('{"existing": true}')

        result = setup_devcontainer(tmp_path)

        assert result is False
        assert devcontainer_file.read_text() == '{"existing": true}'

    def test_force_overwrites(self, tmp_path):
        """Should overwrite when force=True."""
        devcontainer_dir = tmp_path / ".devcontainer"
        devcontainer_dir.mkdir()
        devcontainer_file = devcontainer_dir / "devcontainer.json"
        devcontainer_file.write_text('{"existing": true}')

        result = setup_devcontainer(tmp_path, force=True)

        assert result is True
        assert devcontainer_file.read_text() != '{"existing": true}'

    def test_creates_directory_if_missing(self, tmp_path):
        """Should create .devcontainer directory if it doesn't exist."""
        assert not (tmp_path / ".devcontainer").exists()

        setup_devcontainer(tmp_path)

        assert (tmp_path / ".devcontainer").exists()
        assert (tmp_path / ".devcontainer").is_dir()

    def test_devcontainer_dir_is_readonly_inside_container(self, tmp_path):
        """The container generates its own confinement; it must not edit it."""
        setup_devcontainer(tmp_path)

        data = read_config(tmp_path)

        mount = mount_for(data, "/workspaces/${localWorkspaceFolderBasename}/.devcontainer")
        assert "readonly" in mount

    def test_refuses_symlinked_devcontainer_dir(self, tmp_path):
        """A symlinked .devcontainer would turn a write into an arbitrary write."""
        import sys

        if sys.platform == "win32":
            pytest.skip("symlink creation needs privileges on Windows")

        target = tmp_path / "elsewhere"
        target.mkdir()
        workspace = tmp_path / "ws"
        workspace.mkdir()
        (workspace / ".devcontainer").symlink_to(target)

        with pytest.raises(WorkspaceSafetyError):
            setup_devcontainer(workspace)

    def test_devcontainer_aws_mount_readonly(self, tmp_path):
        """Should mount AWS credentials directory as read-only."""
        setup_devcontainer(tmp_path)

        data = read_config(tmp_path)

        mount = mount_for(data, "/run/claude-session/aws")
        assert "readonly" in mount

    def test_claude_home_is_per_workspace(self, tmp_path):
        """~/.claude must not be shared: it holds IDE tokens and session keys."""
        setup_devcontainer(tmp_path)

        data = read_config(tmp_path)

        mount = mount_for(data, "/home/vscode/.claude")
        assert "/workspaces/" in mount, "Claude home should come from the per-workspace dir"
        assert "claude-data" in mount

    def test_only_the_login_token_is_shared(self, tmp_path):
        """The shared auth dir is reachable only through one symlink."""
        setup_devcontainer(tmp_path)

        data = read_config(tmp_path)

        mount_for(data, "/run/claude-session/claude-auth")
        post_start = data["postStartCommand"]
        assert "/run/claude-session/claude-auth/.credentials.json" in post_start
        assert "ln -sfn" in post_start

    def test_devcontainer_has_security_runargs(self, tmp_path):
        """Should include security-hardening runArgs."""
        setup_devcontainer(tmp_path)

        data = read_config(tmp_path)
        run_args = data.get("runArgs", [])

        assert "--cap-drop=ALL" in run_args, "Should drop all capabilities"

        has_no_new_privs = any("no-new-privileges" in arg for arg in run_args)
        assert has_no_new_privs, "Should have no-new-privileges security option"

    def test_devcontainer_blocks_imds(self, tmp_path):
        """Should block AWS IMDS access via environment variables."""
        setup_devcontainer(tmp_path)

        env = read_config(tmp_path).get("containerEnv", {})

        assert env.get("AWS_EC2_METADATA_DISABLED") == "true"
        assert env.get("AWS_METADATA_SERVICE_TIMEOUT") == "0"
        assert env.get("AWS_METADATA_SERVICE_NUM_ATTEMPTS") == "0"
