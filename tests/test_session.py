"""Tests for session management."""

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from claude_session.session import (
    SessionMetadata,
    build_role_arn,
    extract_source_identity,
    generate_session_id,
    load_metadata,
    save_metadata,
)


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


class TestExtractSourceIdentity:
    """Test source identity extraction from ARNs."""

    def test_sso_assumed_role(self):
        """Should extract username from SSO assumed role ARN."""
        arn = "arn:aws:sts::123456789012:assumed-role/AWSReservedSSO_AdministratorAccess_abc123/user@example.com"
        identity = extract_source_identity(arn)
        assert identity == "user@example.com"

    def test_regular_assumed_role(self):
        """Should extract session name from regular assumed role ARN."""
        arn = "arn:aws:sts::123456789012:assumed-role/MyRole/my-session"
        identity = extract_source_identity(arn)
        assert identity == "my-session"

    def test_iam_user(self):
        """Should handle IAM user ARN."""
        arn = "arn:aws:iam::123456789012:user/my-user"
        identity = extract_source_identity(arn)
        assert identity == "my-user"

    def test_root_user(self):
        """Should handle root user ARN."""
        arn = "arn:aws:iam::123456789012:root"
        identity = extract_source_identity(arn)
        assert identity == "root"


class TestBuildRoleArn:
    """Test role ARN construction."""

    def test_build_role_arn(self):
        """Should build correct role ARN."""
        arn = build_role_arn("123456789012", "ClaudeCodeAgent")
        assert arn == "arn:aws:iam::123456789012:role/ClaudeCodeAgent"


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
