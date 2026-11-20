"""GetScopedCredentials, credential files and rotation."""

import json
import os
import time
from datetime import datetime, timedelta, timezone

import boto3
import pytest
from botocore.stub import Stubber

from cactus.credentials import (
    AWS_MOUNT,
    MAX_SCOPE_LAYERS,
    CredentialRotator,
    ScopeError,
    SessionCredentials,
    atomic_write,
    delete_credential_files,
    scoped_credentials,
    scoped_duration,
    write_aws_config,
    write_credential_file,
    write_in_place,
)

from .conftest import scoped_response

EXPIRATION = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
CREDS = SessionCredentials("AKIATEST", "testsecret", "testtoken", EXPIRATION)


class TestScopedCredentials:
    GUARD = json.dumps({"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "*", "Resource": "*"}]})
    SESSION = json.dumps({"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "s3:Get*",
                                                                  "Resource": "*"}]})

    def test_one_call_per_layer_each_on_the_credentials_before(self):
        host = boto3.client("sts", region_name="eu-west-1")
        layer = boto3.client("sts", region_name="eu-west-1")
        host_stub, layer_stub = Stubber(host), Stubber(layer)
        host_stub.add_response("get_scoped_credentials", scoped_response("ASIALAYER0000001"),
                               {"Policy": self.GUARD, "DurationSeconds": 900, "ScopedSessionDescription": "cactus x"})
        # The session layer inherits the guard layer's end: no DurationSeconds.
        layer_stub.add_response("get_scoped_credentials", {**scoped_response("ASIASESSION00001"),
                                                           "SessionTokenUtilization": 61},
                                {"Policy": self.SESSION, "ScopedSessionDescription": "cactus x"})
        given = []
        with host_stub, layer_stub:
            creds = scoped_credentials(host, [self.GUARD, self.SESSION], 900, "cactus x",
                                       lambda c: given.append(c.access_key_id) or layer)
        assert creds.access_key_id == "ASIASESSION00001" and creds.token_utilization == 61
        assert creds.layer_keys == ("ASIALAYER0000001",) and given == ["ASIALAYER0000001"]
        assert creds.expiration.tzinfo is not None

    @pytest.mark.parametrize("layers", [0, MAX_SCOPE_LAYERS + 1])
    def test_one_to_three_layers(self, layers):
        with pytest.raises(ValueError, match="1 to 3"):
            scoped_credentials(None, [self.GUARD] * layers, 900, "cactus x", lambda c: None)

    def test_the_lifetime_is_cut_to_the_callers(self):
        now = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
        parent = SessionCredentials("ASIA", "s", "t", now + timedelta(hours=12))
        assert scoped_duration(parent, 1800, now) == 1800
        parent.expiration = now + timedelta(minutes=20)
        assert scoped_duration(parent, 1800, now) == 20 * 60 - 60  # never past the caller's end
        parent.expiration = now + timedelta(minutes=3)
        with pytest.raises(ScopeError, match="sign-in"):
            scoped_duration(parent, 1800, now)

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
