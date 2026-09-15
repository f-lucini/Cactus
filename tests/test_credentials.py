"""Tests for credential management."""

import json
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from botocore.stub import Stubber

from claude_session.credentials import (
    AssumeRoleParams,
    CredentialRotator,
    SessionCredentials,
    assume_role,
    delete_credential_files,
    write_aws_config,
    write_credential_file,
    DEFAULT_RENEWAL_THRESHOLD,
)


class TestSessionCredentials:
    """Test SessionCredentials data class."""

    def test_to_credential_process_json(self):
        """Should produce valid credential_process format."""
        expiration = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        creds = SessionCredentials(
            access_key_id="AKIAIOSFODNN7EXAMPLE",
            secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
            session_token="FwoGZXIvYXdz...",
            expiration=expiration,
        )
        
        result = creds.to_credential_process_json()
        
        assert result["Version"] == 1
        assert result["AccessKeyId"] == "AKIAIOSFODNN7EXAMPLE"
        assert result["SecretAccessKey"] == "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
        assert result["SessionToken"] == "FwoGZXIvYXdz..."
        assert result["Expiration"] == "2024-01-01T12:00:00+00:00"

    def test_is_expired_false(self):
        """Should return False when not expired."""
        future = datetime.now(timezone.utc) + timedelta(hours=1)
        creds = SessionCredentials(
            access_key_id="AKIA...",
            secret_access_key="secret",
            session_token="token",
            expiration=future,
        )
        assert not creds.is_expired()

    def test_is_expired_true(self):
        """Should return True when expired."""
        past = datetime.now(timezone.utc) - timedelta(hours=1)
        creds = SessionCredentials(
            access_key_id="AKIA...",
            secret_access_key="secret",
            session_token="token",
            expiration=past,
        )
        assert creds.is_expired()

    def test_needs_renewal_false(self):
        """Should return False when expiration is far away."""
        future = datetime.now(timezone.utc) + timedelta(hours=1)
        creds = SessionCredentials(
            access_key_id="AKIA...",
            secret_access_key="secret",
            session_token="token",
            expiration=future,
        )
        assert not creds.needs_renewal()

    def test_needs_renewal_true(self):
        """Should return True when within threshold."""
        # 10 minutes from now (within 20 minute threshold)
        soon = datetime.now(timezone.utc) + timedelta(minutes=10)
        creds = SessionCredentials(
            access_key_id="AKIA...",
            secret_access_key="secret",
            session_token="token",
            expiration=soon,
        )
        assert creds.needs_renewal()

    def test_needs_renewal_custom_threshold(self):
        """Should respect custom threshold."""
        # 10 minutes from now
        soon = datetime.now(timezone.utc) + timedelta(minutes=10)
        creds = SessionCredentials(
            access_key_id="AKIA...",
            secret_access_key="secret",
            session_token="token",
            expiration=soon,
        )
        # With 5 minute threshold, should not need renewal
        assert not creds.needs_renewal(threshold_seconds=5 * 60)
        # With 15 minute threshold, should need renewal
        assert creds.needs_renewal(threshold_seconds=15 * 60)


class TestAssumeRole:
    """Test assume_role function with stubbed STS client."""

    def test_assume_role_success(self):
        """Should successfully assume role and return credentials."""
        import boto3
        
        sts = boto3.client("sts", region_name="us-east-1")
        stubber = Stubber(sts)
        
        expiration = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        # AccessKeyId must be at least 16 chars for botocore validation
        stubber.add_response(
            "assume_role",
            {
                "Credentials": {
                    "AccessKeyId": "ASIATEMPABC12345",
                    "SecretAccessKey": "tempsecrettempsecret",
                    "SessionToken": "temptoken" * 10,
                    "Expiration": expiration,
                },
                "AssumedRoleUser": {
                    "AssumedRoleId": "AROATEMP:claude-test123",
                    "Arn": "arn:aws:sts::123456789012:assumed-role/ClaudeCodeAgent/claude-test123",
                },
            },
            expected_params={
                "RoleArn": "arn:aws:iam::123456789012:role/ClaudeCodeAgent",
                "RoleSessionName": "claude-test123",
                "DurationSeconds": 3600,
                "SourceIdentity": "user@example.com",
                "Tags": [{"Key": "claude-session", "Value": "claude-test123"}],
                "PolicyArns": [{"arn": "arn:aws:iam::aws:policy/ReadOnlyAccess"}],
            },
        )
        
        params = AssumeRoleParams(
            role_arn="arn:aws:iam::123456789012:role/ClaudeCodeAgent",
            session_name="claude-test123",
            source_identity="user@example.com",
            policy_arns=["arn:aws:iam::aws:policy/ReadOnlyAccess"],
        )
        
        with stubber:
            creds = assume_role(sts, params)
        
        assert creds.access_key_id == "ASIATEMPABC12345"
        assert creds.secret_access_key == "tempsecrettempsecret"
        assert creds.session_token == "temptoken" * 10
        assert creds.expiration == expiration

    def test_assume_role_with_inline_policy(self):
        """Should include inline policy when provided."""
        import boto3
        
        sts = boto3.client("sts", region_name="us-east-1")
        stubber = Stubber(sts)
        
        inline_policy = json.dumps({
            "Version": "2012-10-17",
            "Statement": [{"Effect": "Deny", "Action": "s3:*", "Resource": "*"}],
        })
        
        expiration = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        # AccessKeyId must be at least 16 chars for botocore validation
        stubber.add_response(
            "assume_role",
            {
                "Credentials": {
                    "AccessKeyId": "ASIATEMPABC12345",
                    "SecretAccessKey": "tempsecrettempsecret",
                    "SessionToken": "temptoken" * 10,
                    "Expiration": expiration,
                },
                "AssumedRoleUser": {
                    "AssumedRoleId": "AROATEMP:claude-test123",
                    "Arn": "arn:aws:sts::123456789012:assumed-role/ClaudeCodeAgent/claude-test123",
                },
            },
            expected_params={
                "RoleArn": "arn:aws:iam::123456789012:role/ClaudeCodeAgent",
                "RoleSessionName": "claude-test123",
                "DurationSeconds": 3600,
                "SourceIdentity": "user@example.com",
                "Tags": [{"Key": "claude-session", "Value": "claude-test123"}],
                "Policy": inline_policy,
            },
        )
        
        params = AssumeRoleParams(
            role_arn="arn:aws:iam::123456789012:role/ClaudeCodeAgent",
            session_name="claude-test123",
            source_identity="user@example.com",
            inline_policy=inline_policy,
        )
        
        with stubber:
            creds = assume_role(sts, params)
        
        assert creds.access_key_id == "ASIATEMPABC12345"


class TestWriteCredentialFile:
    """Test credential file writing."""

    def test_writes_valid_json(self, tmp_path):
        """Should write valid credential_process JSON."""
        expiration = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        creds = SessionCredentials(
            access_key_id="AKIATEST",
            secret_access_key="testsecret",
            session_token="testtoken",
            expiration=expiration,
        )
        
        cred_file = tmp_path / "creds.json"
        write_credential_file(creds, cred_file)
        
        # Verify file contents
        data = json.loads(cred_file.read_text())
        assert data["Version"] == 1
        assert data["AccessKeyId"] == "AKIATEST"
        assert data["SecretAccessKey"] == "testsecret"
        assert data["SessionToken"] == "testtoken"

    def test_file_permissions(self, tmp_path):
        """Should set 0600 permissions."""
        expiration = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        creds = SessionCredentials(
            access_key_id="AKIATEST",
            secret_access_key="testsecret",
            session_token="testtoken",
            expiration=expiration,
        )
        
        cred_file = tmp_path / "creds.json"
        write_credential_file(creds, cred_file)
        
        # Check permissions (Unix only)
        if hasattr(os, "chmod"):
            mode = os.stat(cred_file).st_mode & 0o777
            assert mode == 0o600

    def test_atomic_write(self, tmp_path):
        """Should use atomic write (temp file + rename)."""
        expiration = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        creds = SessionCredentials(
            access_key_id="AKIATEST",
            secret_access_key="testsecret",
            session_token="testtoken",
            expiration=expiration,
        )
        
        # Write existing content
        cred_file = tmp_path / "creds.json"
        cred_file.write_text('{"old": "content"}')
        
        # Write new content
        write_credential_file(creds, cred_file)
        
        # Verify new content
        data = json.loads(cred_file.read_text())
        assert data["AccessKeyId"] == "AKIATEST"
        
        # Verify no temp files left behind
        temp_files = list(tmp_path.glob(".cred-*.tmp"))
        assert len(temp_files) == 0


class TestWriteAwsConfig:
    """Test AWS config file generation."""

    def test_single_profile(self, tmp_path):
        """Should generate config for single profile."""
        write_aws_config(["default"], tmp_path)
        
        config_file = tmp_path / "config"
        content = config_file.read_text()
        
        assert "[default]" in content
        assert "credential_process = cat /run/claude-session/aws/default.json" in content

    def test_multiple_profiles(self, tmp_path):
        """Should generate config for multiple profiles."""
        write_aws_config(["dev", "prod"], tmp_path)
        
        config_file = tmp_path / "config"
        content = config_file.read_text()
        
        # First profile is [default]
        assert "[default]" in content
        assert "credential_process = cat /run/claude-session/aws/dev.json" in content
        
        # Second profile is [profile name]
        assert "[profile prod]" in content
        assert "credential_process = cat /run/claude-session/aws/prod.json" in content


class TestDeleteCredentialFiles:
    """Test credential file cleanup."""

    def test_deletes_credential_files(self, tmp_path):
        """Should delete credential files for given profiles."""
        # Create files
        (tmp_path / "dev.json").write_text("{}")
        (tmp_path / "prod.json").write_text("{}")
        (tmp_path / "config").write_text("")
        
        delete_credential_files(tmp_path, ["dev", "prod"])
        
        assert not (tmp_path / "dev.json").exists()
        assert not (tmp_path / "prod.json").exists()
        assert not (tmp_path / "config").exists()

    def test_handles_missing_files(self, tmp_path):
        """Should not error on missing files."""
        # No files exist
        delete_credential_files(tmp_path, ["dev", "prod"])
        # Should complete without error


class TestCredentialRotator:
    """Test credential rotation manager."""

    def test_calls_renew_when_needed(self):
        """Should call renew callback when credentials need renewal."""
        renew_called = []
        
        def renew_callback():
            renew_called.append(True)
            return True
        
        rotator = CredentialRotator(
            renew_callback=renew_callback,
            renewal_threshold=10,  # 10 seconds
        )
        
        # Set expiration to 5 seconds from now (within 10 second threshold)
        expiration = datetime.now(timezone.utc) + timedelta(seconds=5)
        
        rotator.start(expiration)
        
        # Give it time to run one cycle
        import time
        time.sleep(0.5)
        
        rotator.stop()
        
        # Should have called renew at least once
        assert len(renew_called) >= 1

    def test_handles_renew_failure(self):
        """Should call error handler on renewal failure."""
        errors = []
        
        def renew_callback():
            return False  # Failure
        
        def on_error(e):
            errors.append(e)
        
        rotator = CredentialRotator(
            renew_callback=renew_callback,
            renewal_threshold=10,
            on_error=on_error,
        )
        
        expiration = datetime.now(timezone.utc) + timedelta(seconds=5)
        rotator.start(expiration)
        
        import time
        time.sleep(0.5)
        
        rotator.stop()
        
        # Should have called error handler
        assert len(errors) >= 1

    def test_stop_interrupts_loop(self):
        """Should stop cleanly when stop() is called."""
        call_count = [0]
        
        def renew_callback():
            call_count[0] += 1
            return True
        
        rotator = CredentialRotator(
            renew_callback=renew_callback,
            renewal_threshold=1,  # Very low threshold, but expiration is far away
        )
        
        # Set expiration very far in the future so it won't trigger renewal
        expiration = datetime.now(timezone.utc) + timedelta(days=365)
        rotator.start(expiration)
        # Stop immediately before the loop can check
        rotator.stop()
        
        # Should have stopped without calling renew (or at most once due to race)
        # The key is that we don't hang and the thread terminates
        assert call_count[0] <= 1
