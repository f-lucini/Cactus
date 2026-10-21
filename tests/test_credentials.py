"""AssumeRole, credential files and rotation."""

import json
import os
import time
from datetime import datetime, timedelta, timezone

import boto3
import pytest
from botocore.stub import Stubber

from cactus.credentials import (
    AWS_MOUNT,
    AssumeRoleParams,
    CredentialRotator,
    SessionCredentials,
    assume_role,
    atomic_write,
    delete_credential_files,
    write_aws_config,
    write_credential_file,
    write_in_place,
)

from .conftest import assume_role_response

EXPIRATION = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
CREDS = SessionCredentials("AKIATEST", "testsecret", "testtoken", EXPIRATION)


class TestAssumeRole:
    def _stubbed(self, expected_params: dict):
        sts = boto3.client("sts", region_name="us-east-1")
        stubber = Stubber(sts)
        stubber.add_response("assume_role", assume_role_response("ASIATEMPABC12345"), expected_params)
        return sts, stubber

    def test_managed_policy_arns(self):
        sts, stubber = self._stubbed({
            "RoleArn": "arn:aws:iam::123456789012:role/CactusAgentRole",
            "RoleSessionName": "cactus-test123",
            "DurationSeconds": 3600,
            "PolicyArns": [{"arn": "arn:aws:iam::aws:policy/ReadOnlyAccess"}],
        })
        params = AssumeRoleParams(
            role_arn="arn:aws:iam::123456789012:role/CactusAgentRole",
            session_name="cactus-test123",
            policy_arns=["arn:aws:iam::aws:policy/ReadOnlyAccess"],
        )
        with stubber:
            creds = assume_role(sts, params)
        assert creds.access_key_id == "ASIATEMPABC12345"
        assert creds.expiration.tzinfo is not None

    def test_inline_policy(self):
        inline = json.dumps({"Version": "2012-10-17", "Statement": []})
        sts, stubber = self._stubbed({
            "RoleArn": "arn:aws:iam::123456789012:role/R",
            "RoleSessionName": "claude-x",
            "DurationSeconds": 3600,
            "Policy": inline,
        })
        with stubber:
            assume_role(sts, AssumeRoleParams("arn:aws:iam::123456789012:role/R", "claude-x", inline_policy=inline))


class TestAtomicWrite:
    def test_writes_content_and_mode(self, tmp_path):
        target = tmp_path / "f"
        atomic_write(target, "hello", 0o600)
        assert target.read_text() == "hello"
        assert os.stat(target).st_mode & 0o777 == 0o600

    def test_replaces_and_leaves_no_temp_file(self, tmp_path):
        target = tmp_path / "f"
        target.write_text("old")
        atomic_write(target, "new", 0o644)
        assert target.read_text() == "new"
        assert [p.name for p in tmp_path.iterdir()] == ["f"]

    def test_failure_cleans_temp_file(self, tmp_path, monkeypatch):
        monkeypatch.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(OSError("boom")))
        with pytest.raises(OSError):
            atomic_write(tmp_path / "f", "x", 0o600)
        assert list(tmp_path.iterdir()) == []


class TestWriteInPlace:
    """A file the container gets as a mount of its own (the editor's AI's rules): same inode, new content."""

    def test_keeps_the_inode_and_cuts_to_length(self, tmp_path):
        target = tmp_path / "f"
        write_in_place(target, "a longer first version", 0o600)
        inode = target.stat().st_ino
        write_in_place(target, "short", 0o600)
        assert target.read_text() == "short" and target.stat().st_ino == inode
        assert target.stat().st_mode & 0o777 == 0o600

    def test_follows_no_symlink(self, tmp_path):
        elsewhere = tmp_path / "elsewhere"
        elsewhere.write_text("untouched")
        (tmp_path / "f").symlink_to(elsewhere)
        with pytest.raises(OSError):
            write_in_place(tmp_path / "f", "x", 0o600)
        assert elsewhere.read_text() == "untouched"


class TestCredentialFiles:
    def test_credential_process_format(self, tmp_path):
        path = tmp_path / "default.json"
        write_credential_file(CREDS, path)
        data = json.loads(path.read_text())
        assert data == {
            "Version": 1,
            "AccessKeyId": "AKIATEST",
            "SecretAccessKey": "testsecret",
            "SessionToken": "testtoken",
            "Expiration": "2024-01-01T12:00:00+00:00",
        }

    def test_credential_file_is_owner_only(self, tmp_path):
        path = tmp_path / "default.json"
        write_credential_file(CREDS, path)
        assert os.stat(path).st_mode & 0o777 == 0o600

    def test_aws_config_has_no_default_profile_unless_asked(self, tmp_path):
        """Every profile keeps its own name; `[default]` is opt-in (`default_profile`)."""
        write_aws_config(["dev", "prod"], tmp_path)
        content = (tmp_path / "config").read_text()
        assert "[default]\n" not in content
        assert "[profile dev]\n" in content and f"credential_process = cat {AWS_MOUNT}/dev.json" in content
        assert "[profile prod]\n" in content and f"credential_process = cat {AWS_MOUNT}/prod.json" in content

    def test_aws_config_default_profile_is_an_alias(self, tmp_path):
        write_aws_config(["dev", "prod"], tmp_path, default_profile="prod")
        content = (tmp_path / "config").read_text()
        assert f"[default]\ncredential_process = cat {AWS_MOUNT}/prod.json" in content
        assert "[profile prod]\n" in content  # still reachable under its own name

    def test_aws_config_carries_each_profile_region(self, tmp_path):
        """A regional call in the container goes where the session (and its report) looks, not NoRegion."""
        write_aws_config(["dev", "prod"], tmp_path, default_profile="prod", regions={"dev": "eu-west-1", "prod": "us-east-2"})
        content = (tmp_path / "config").read_text()
        assert f"[profile dev]\ncredential_process = cat {AWS_MOUNT}/dev.json\nregion = eu-west-1\n" in content
        assert f"[default]\ncredential_process = cat {AWS_MOUNT}/prod.json\nregion = us-east-2\n" in content

    def test_aws_config_ignores_a_default_profile_not_in_the_list(self, tmp_path):
        write_aws_config(["dev"], tmp_path, default_profile="prod")
        assert "[default]" not in (tmp_path / "config").read_text()

    def test_delete_removes_json_and_config_only(self, tmp_path):
        for name in ("dev.json", "prod.json", "config", "keep.txt"):
            (tmp_path / name).write_text("")
        delete_credential_files(tmp_path)
        assert [p.name for p in tmp_path.iterdir()] == ["keep.txt"]

    def test_delete_tolerates_missing_dir(self, tmp_path):
        delete_credential_files(tmp_path / "missing")


class TestCredentialRotator:
    def _run(self, renew, expiration, threshold, seconds=0.3):
        rotator = CredentialRotator(renew, expiration, threshold)
        rotator.start()
        time.sleep(seconds)
        rotator.stop()

    def test_renews_when_inside_threshold(self):
        calls = []
        self._run(lambda: calls.append(1) or None, datetime.now(timezone.utc) + timedelta(seconds=5), 10)
        assert calls

    def test_does_not_renew_when_far_from_expiration(self):
        calls = []
        self._run(lambda: calls.append(1), datetime.now(timezone.utc) + timedelta(hours=1), 10)
        assert not calls

    def test_uses_new_expiration_after_success(self):
        calls = []

        def renew():
            calls.append(1)
            return datetime.now(timezone.utc) + timedelta(hours=1)

        rotator = CredentialRotator(renew, datetime.now(timezone.utc), 10)
        rotator.SLEEP_INTERVAL = 0.05
        rotator.start()
        time.sleep(0.3)
        rotator.stop()
        assert len(calls) == 1  # renewed once, then far from the new expiration

    def test_survives_exceptions(self, capsys):
        def renew():
            raise RuntimeError("network down")

        rotator = CredentialRotator(renew, datetime.now(timezone.utc), 10)
        rotator.SLEEP_INTERVAL = 0.05
        rotator.start()
        time.sleep(0.2)
        rotator.stop()
        assert "network down" in capsys.readouterr().out
        assert not rotator._thread.is_alive()

    def test_stop_before_start(self):
        CredentialRotator(lambda: None, datetime.now(timezone.utc), 10).stop()
