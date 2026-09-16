"""Tests for session management."""

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from claude_session.devcontainer import generate_devcontainer_json
from claude_session.session import (
    CREDENTIALS_FILE,
    SessionMetadata,
    build_role_arn,
    generate_session_id,
    load_metadata,
    migrate_shared_auth,
    powershell_literal,
    save_metadata,
)


class TestMigrateSharedAuth:
    """Only the login token may stay in the shared directory."""

    def test_keeps_the_token(self, tmp_path):
        auth = tmp_path / "claude-auth"
        auth.mkdir()
        (auth / CREDENTIALS_FILE).write_text("{}")

        assert migrate_shared_auth(auth) == []
        assert (auth / CREDENTIALS_FILE).exists()

    def test_moves_leaked_session_state_aside(self, tmp_path):
        """IDE lock files carry a usable websocket token for another session."""
        auth = tmp_path / "claude-auth"
        (auth / "ide").mkdir(parents=True)
        (auth / "ide" / "57608.lock").write_text('{"authToken": "secret"}')
        (auth / "sessions").mkdir()
        (auth / CREDENTIALS_FILE).write_text("{}")

        moved = migrate_shared_auth(auth)

        assert sorted(moved) == ["ide", "sessions"]
        assert not (auth / "ide").exists()
        assert (auth / CREDENTIALS_FILE).exists()
        assert (tmp_path / "claude-auth-legacy" / "ide" / "57608.lock").exists()

    def test_is_idempotent(self, tmp_path):
        auth = tmp_path / "claude-auth"
        (auth / "ide").mkdir(parents=True)
        (auth / CREDENTIALS_FILE).write_text("{}")

        migrate_shared_auth(auth)
        assert migrate_shared_auth(auth) == []

    def test_does_not_follow_symlinks_out(self, tmp_path):
        """A dangling symlink left by an older container is moved, not followed."""
        import sys

        if sys.platform == "win32":
            pytest.skip("symlinks need privileges on Windows")

        outside = tmp_path / "keep-me"
        outside.mkdir()
        (outside / "data").write_text("important")

        auth = tmp_path / "claude-auth"
        auth.mkdir()
        (auth / "projects").symlink_to(outside)

        migrate_shared_auth(auth)

        assert (outside / "data").read_text() == "important"
        assert (tmp_path / "claude-auth-legacy" / "projects").is_symlink()


class TestPowershellLiteral:
    """Workspace directory names reach a host PowerShell command."""

    def test_quotes_plainly(self):
        assert powershell_literal("my-project") == "'my-project'"

    def test_escapes_single_quotes(self):
        assert powershell_literal("it's") == "'it''s'"

    def test_neutralises_injection(self):
        """Quotes are doubled, so the literal never closes early."""
        assert powershell_literal("x'; Remove-Item C:\\") == "'x''; Remove-Item C:\\'"

    def test_strips_control_characters(self):
        assert "\n" not in powershell_literal("a\nb")


class TestDevcontainerIsolation:
    """The mounts are the security boundary between sessions."""

    def test_network_is_pinned_when_available(self, tmp_path):
        config = generate_devcontainer_json(tmp_path, "hash123", "claude-session-hash123")

        assert "--network=claude-session-hash123" in config["runArgs"]

    def test_falls_back_to_default_bridge_without_docker(self, tmp_path):
        config = generate_devcontainer_json(tmp_path, "hash123", None)

        assert not any(a.startswith("--network=") for a in config["runArgs"])

    def test_two_workspaces_get_separate_claude_homes(self, tmp_path):
        a = generate_devcontainer_json(tmp_path, "aaaaaaaaaaaa")
        b = generate_devcontainer_json(tmp_path, "bbbbbbbbbbbb")

        def claude_home_mount(config):
            return next(m for m in config["mounts"] if "target=/home/vscode/.claude," in m)

        assert claude_home_mount(a) != claude_home_mount(b)

    def test_git_mounts_only_when_present(self, tmp_path):
        without = generate_devcontainer_json(tmp_path, "hash123")
        assert not any(".git/hooks" in m for m in without["mounts"])

        (tmp_path / ".git" / "hooks").mkdir(parents=True)
        (tmp_path / ".git" / "config").write_text("[core]\n")

        with_git = generate_devcontainer_json(tmp_path, "hash123")
        assert any(".git/hooks" in m and "readonly" in m for m in with_git["mounts"])
        assert any(".git/config" in m and "readonly" in m for m in with_git["mounts"])


class TestGenerateSessionId:
    """Test session ID generation."""

    def test_format(self):
        """Should generate ID in claude-<hex> format."""
        session_id = generate_session_id()
        assert session_id.startswith("claude-")
        # 8 bytes = 16 hex chars
        assert len(session_id) == len("claude-") + 16

    def test_uniqueness(self):
        """Should generate unique IDs."""
        ids = [generate_session_id() for _ in range(100)]
        assert len(set(ids)) == 100


class TestBuildRoleArn:
    """Test role ARN construction."""

    def test_build_role_arn(self):
        """Should build correct role ARN."""
        arn = build_role_arn("123456789012", "ClaudeCodeSession")
        assert arn == "arn:aws:iam::123456789012:role/ClaudeCodeSession"


class TestSessionMetadata:
    """Test session metadata serialization."""

    def test_to_dict(self):
        """Should serialize to dictionary."""
        metadata = SessionMetadata(
            session_id="claude-test123",
            start_time="2024-01-01T00:00:00+00:00",
            end_time="2024-01-01T01:00:00+00:00",
            profiles=["default"],
            accounts=["123456789012"],
            session_policies={"default": ["arn:aws:iam::aws:policy/ReadOnlyAccess"]},
            task_description="Test task",
            access_key_ids=["ASIATEMP123"],
            workspace_path="/home/user/project",
        )
        
        d = metadata.to_dict()
        
        assert d["session_id"] == "claude-test123"
        assert d["start_time"] == "2024-01-01T00:00:00+00:00"
        assert d["end_time"] == "2024-01-01T01:00:00+00:00"
        assert d["profiles"] == ["default"]
        assert d["accounts"] == ["123456789012"]
        assert d["session_policies"] == {"default": ["arn:aws:iam::aws:policy/ReadOnlyAccess"]}
        assert d["task_description"] == "Test task"
        assert d["access_key_ids"] == ["ASIATEMP123"]
        assert d["workspace_path"] == "/home/user/project"

    def test_from_dict(self):
        """Should deserialize from dictionary."""
        d = {
            "session_id": "claude-test123",
            "start_time": "2024-01-01T00:00:00+00:00",
            "profiles": ["default"],
            "accounts": ["123456789012"],
            "session_policies": {"default": ["arn:aws:iam::aws:policy/ReadOnlyAccess"]},
            "access_key_ids": ["ASIATEMP123"],
        }
        
        metadata = SessionMetadata.from_dict(d)
        
        assert metadata.session_id == "claude-test123"
        assert metadata.profiles == ["default"]
        assert metadata.end_time is None  # Not in dict
        assert metadata.task_description is None

    def test_roundtrip(self):
        """Should survive serialization roundtrip."""
        original = SessionMetadata(
            session_id="claude-test123",
            start_time="2024-01-01T00:00:00+00:00",
            profiles=["dev", "prod"],
            accounts=["123456789012", "210987654321"],
            session_policies={
                "dev": ["arn:aws:iam::aws:policy/ReadOnlyAccess"],
                "prod": ["arn:aws:iam::aws:policy/job-function/ViewOnlyAccess"],
            },
        )
        
        d = original.to_dict()
        restored = SessionMetadata.from_dict(d)
        
        assert restored.session_id == original.session_id
        assert restored.profiles == original.profiles
        assert restored.session_policies == original.session_policies


class TestSaveAndLoadMetadata:
    """Test metadata persistence."""

    def test_save_creates_directory(self, tmp_path):
        """Should create session directory if it doesn't exist."""
        session_dir = tmp_path / "sessions" / "claude-test123"
        
        metadata = SessionMetadata(
            session_id="claude-test123",
            start_time="2024-01-01T00:00:00+00:00",
        )
        
        save_metadata(metadata, session_dir)
        
        assert session_dir.exists()
        assert (session_dir / "meta.json").exists()

    def test_save_file_permissions(self, tmp_path):
        """Should set 0600 permissions on meta.json."""
        session_dir = tmp_path / "sessions" / "claude-test123"
        
        metadata = SessionMetadata(
            session_id="claude-test123",
            start_time="2024-01-01T00:00:00+00:00",
        )
        
        save_metadata(metadata, session_dir)
        
        meta_path = session_dir / "meta.json"
        if hasattr(os, "chmod"):
            mode = os.stat(meta_path).st_mode & 0o777
            assert mode == 0o600

    def test_save_and_load_roundtrip(self, tmp_path):
        """Should survive save and load."""
        session_dir = tmp_path / "sessions" / "claude-test123"
        
        original = SessionMetadata(
            session_id="claude-test123",
            start_time="2024-01-01T00:00:00+00:00",
            profiles=["default"],
            accounts=["123456789012"],
            access_key_ids=["ASIATEMP123", "ASIATEMP456"],
        )
        
        save_metadata(original, session_dir)
        loaded = load_metadata(session_dir)
        
        assert loaded is not None
        assert loaded.session_id == original.session_id
        assert loaded.access_key_ids == original.access_key_ids

    def test_load_missing_file(self, tmp_path):
        """Should return None for missing meta.json."""
        session_dir = tmp_path / "sessions" / "claude-missing"
        session_dir.mkdir(parents=True)
        
        loaded = load_metadata(session_dir)
        
        assert loaded is None

    def test_save_update_existing(self, tmp_path):
        """Should update existing meta.json."""
        session_dir = tmp_path / "sessions" / "claude-test123"
        
        # Save initial
        metadata = SessionMetadata(
            session_id="claude-test123",
            start_time="2024-01-01T00:00:00+00:00",
        )
        save_metadata(metadata, session_dir)
        
        # Update with end time
        metadata.end_time = "2024-01-01T01:00:00+00:00"
        metadata.access_key_ids.append("ASIATEMP123")
        save_metadata(metadata, session_dir)
        
        # Verify update
        loaded = load_metadata(session_dir)
        assert loaded.end_time == "2024-01-01T01:00:00+00:00"
        assert "ASIATEMP123" in loaded.access_key_ids
