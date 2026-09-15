"""Tests for setup module."""

from pathlib import Path

import pytest

from claude_session.setup import (
    ensure_claude_session_dirs,
    setup_devcontainer,
    DEVCONTAINER_JSON,
)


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
        assert dirs["claude_config"].exists()

    def test_returns_correct_paths(self, tmp_path, monkeypatch):
        """Should return correct path structure."""
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        
        dirs = ensure_claude_session_dirs()
        
        assert dirs["base"] == tmp_path / ".claude-session"
        assert dirs["active"] == tmp_path / ".claude-session" / "active"
        assert dirs["active_aws"] == tmp_path / ".claude-session" / "active" / "aws"
        assert dirs["sessions"] == tmp_path / ".claude-session" / "sessions"
        assert dirs["claude_config"] == tmp_path / ".claude-session" / "claude-config"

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
        import json
        
        setup_devcontainer(tmp_path)
        devcontainer_file = tmp_path / ".devcontainer" / "devcontainer.json"
        
        content = devcontainer_file.read_text()
        data = json.loads(content)  # Should not raise
        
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

    def test_devcontainer_has_protection(self, tmp_path):
        """Should include postCreateCommand that protects devcontainer.json."""
        import json
        
        setup_devcontainer(tmp_path)
        devcontainer_file = tmp_path / ".devcontainer" / "devcontainer.json"
        
        data = json.loads(devcontainer_file.read_text())
        
        assert "postCreateCommand" in data
        assert "chattr" in data["postCreateCommand"] or "chmod 444" in data["postCreateCommand"]
