"""Session lifecycle, metadata and the shared-auth migration."""

import json
import os
import signal
from types import SimpleNamespace

import boto3
import pytest
from botocore.stub import Stubber

from claude_session import session as session_module
from claude_session.config import Config
from claude_session.devcontainer import CREDENTIALS_FILE, network_name, workspace_hash
from claude_session.session import (
    SESSION_POLICY_ARN,
    Session,
    SessionError,
    SessionMetadata,
    build_role_arn,
    generate_session_id,
    load_metadata,
    migrate_shared_auth,
    save_metadata,
    stop_workspace,
    username_from_arn,
)

from .conftest import assume_role_response, requires_posix, stubbed_sts


@pytest.fixture
def quiet_host(monkeypatch, fake_docker):
    """No VS Code, fake Docker."""
    monkeypatch.setattr(session_module, "open_in_devcontainer", lambda _: (True, "opened"))
    monkeypatch.setattr(session_module, "close_vscode_window", lambda _: False)
    return fake_docker


@pytest.fixture
def workspace(tmp_path):
    ws = tmp_path / "project"
    ws.mkdir()
    return ws


def use_sts(monkeypatch, sts):
    """Make Session build its STS client from the given (stubbed) client."""
    monkeypatch.setattr(session_module.boto3, "Session", lambda **kw: SimpleNamespace(client=lambda _: sts))


class TestHelpers:
    def test_session_id_format_and_uniqueness(self):
        ids = {generate_session_id() for _ in range(50)}
        assert len(ids) == 50
        assert all(i.startswith("claude-") and len(i) == 23 for i in ids)

    @pytest.mark.parametrize(
        "arn,expected",
        [
            ("arn:aws:sts::123456789012:assumed-role/AWSReservedSSO_Admin_abc/jane.doe@example.com", "jane.doe@example.com"),
            ("arn:aws:iam::123456789012:user/john.doe", "john.doe"),
            ("arn:aws:iam::123456789012:root", "root"),
            ("arn:aws:sts::1:assumed-role/R/bad name!", "bad-name-"),
            ("arn:aws:sts::1:assumed-role/R/" + "x" * 80, "x" * 32),
        ],
    )
    def test_username_from_arn(self, arn, expected):
        assert username_from_arn(arn) == expected

    def test_build_role_arn(self):
        assert build_role_arn("123456789012", "ClaudeCodeSession") == "arn:aws:iam::123456789012:role/ClaudeCodeSession"


class TestMetadata:
    def test_roundtrip_through_file(self, tmp_path):
        original = SessionMetadata(
            session_id="claude-1",
            start_time="2024-01-01T00:00:00+00:00",
            profiles=["default"],
            accounts=["123456789012"],
            session_policies={"default": [SESSION_POLICY_ARN]},
            task_description="Test task",
            access_key_ids=["ASIA1", "ASIA2"],
            workspace_path="/home/user/project",
        )
        save_metadata(original, tmp_path / "s")
        loaded = load_metadata(tmp_path / "s")
        assert loaded == original
        if os.name == "posix":
            assert os.stat(tmp_path / "s" / "meta.json").st_mode & 0o777 == 0o600

    def test_unknown_keys_are_ignored_on_load(self):
        meta = SessionMetadata.from_dict({"session_id": "x", "start_time": "t", "git_dirs_at_start": []})
        assert meta.session_id == "x"
        assert meta.end_time is None

    def test_load_missing(self, tmp_path):
        assert load_metadata(tmp_path) is None


class TestMigrateSharedAuth:
    """Only the login token may stay in the shared directory."""

    def test_keeps_the_token(self, tmp_path):
        auth = tmp_path / "claude-auth"
        auth.mkdir()
        (auth / CREDENTIALS_FILE).write_text("{}")
        assert migrate_shared_auth(auth) == []
        assert (auth / CREDENTIALS_FILE).exists()

    def test_moves_everything_else_aside(self, tmp_path):
        """IDE lock files carry a usable websocket token for another session."""
        auth = tmp_path / "claude-auth"
        (auth / "ide").mkdir(parents=True)
        (auth / "ide" / "57608.lock").write_text('{"authToken": "secret"}')
        (auth / ".claude.json").write_text("{}")
        (auth / CREDENTIALS_FILE).write_text("{}")

        assert migrate_shared_auth(auth) == [".claude.json", "ide"]
        assert [p.name for p in auth.iterdir()] == [CREDENTIALS_FILE]
        assert (tmp_path / "claude-auth-legacy" / "ide" / "57608.lock").exists()
        assert migrate_shared_auth(auth) == []  # idempotent

    @requires_posix
    def test_does_not_follow_symlinks_out(self, tmp_path):
        outside = tmp_path / "keep-me"
        outside.mkdir()
        (outside / "data").write_text("important")
        auth = tmp_path / "claude-auth"
        auth.mkdir()
        (auth / "projects").symlink_to(outside)

        migrate_shared_auth(auth)

        assert (outside / "data").read_text() == "important"
        assert (tmp_path / "claude-auth-legacy" / "projects").is_symlink()

    def test_missing_dir(self, tmp_path):
        assert migrate_shared_auth(tmp_path / "nope") == []


class TestLifecycle:
    """start() delivers credentials, stop() removes every trace."""

    def test_start_and_stop(self, monkeypatch, quiet_host, layout, workspace, capsys):
        sts, stubber = stubbed_sts()
        use_sts(monkeypatch, sts)
        ws_hash = workspace_hash(str(workspace))
        session = Session(Config(), str(workspace), task_description="review", layout=layout, launch_ide=False)

        session.start()

        aws_dir = layout.aws_dir(session.session_id)
        assert aws_dir == session.aws_dir
        creds = json.loads((aws_dir / "default.json").read_text())
        assert creds["AccessKeyId"] == "ASIAEXAMPLE000000"
        assert "[default]" in (aws_dir / "config").read_text()
        assert json.loads(layout.active_file(ws_hash).read_text()) == {"session_id": session.session_id, "pid": os.getpid()}
        assert network_name(ws_hash) in quiet_host.networks
        devcontainer = json.loads((workspace / ".devcontainer" / "devcontainer.json").read_text())
        assert any(f"/sessions/{session.session_id}/aws," in m for m in devcontainer["mounts"])

        meta = load_metadata(session.session_dir)
        assert meta.accounts == ["123456789012"]
        assert meta.access_key_ids == ["ASIAEXAMPLE000000"]
        assert meta.session_policies == {"default": [SESSION_POLICY_ARN]}
        assert meta.task_description == "review"
        assert meta.end_time is None
        assert session._params.session_name.startswith("claude-jane.doe-")
        assert session._params.policy_arns == [SESSION_POLICY_ARN]

        quiet_host.container_for(str(workspace), "c0ffee000000")
        session.stop()
        session.stop()  # idempotent

        assert not aws_dir.exists()
        assert not layout.active_file(ws_hash).exists()
        assert quiet_host.containers == {}
        assert network_name(ws_hash) not in quiet_host.networks
        assert load_metadata(session.session_dir).end_time is not None
        stubber.assert_no_pending_responses()

    def test_renewal_rewrites_files_and_records_key(self, monkeypatch, quiet_host, layout, workspace):
        sts, stubber = stubbed_sts(assume_role_responses=2)
        use_sts(monkeypatch, sts)
        session = Session(Config(), str(workspace), layout=layout, launch_ide=False)
        session.start()
        try:
            new_expiration = session._renew_credentials()
            assert new_expiration is not None
            creds = json.loads((session.aws_dir / "default.json").read_text())
            assert creds["AccessKeyId"] == "ASIAEXAMPLE000001"
            assert load_metadata(session.session_dir).access_key_ids == ["ASIAEXAMPLE000000", "ASIAEXAMPLE000001"]
        finally:
            session.stop()

    def test_renewal_failure_keeps_old_credentials(self, monkeypatch, quiet_host, layout, workspace, capsys):
        sts, stubber = stubbed_sts()
        stubber.add_client_error("assume_role", service_error_code="ExpiredTokenException")
        use_sts(monkeypatch, sts)
        session = Session(Config(), str(workspace), layout=layout, launch_ide=False)
        session.start()
        try:
            assert session._renew_credentials() is None
            creds = json.loads((session.aws_dir / "default.json").read_text())
            assert creds["AccessKeyId"] == "ASIAEXAMPLE000000"
            assert "aws sso login" in capsys.readouterr().out
        finally:
            session.stop()

    def test_expired_sso_writes_nothing(self, monkeypatch, quiet_host, layout, workspace):
        sts = boto3.client("sts", region_name="us-east-1")
        stubber = Stubber(sts)
        stubber.add_client_error("get_caller_identity", service_error_code="ExpiredToken")
        stubber.activate()
        use_sts(monkeypatch, sts)
        session = Session(Config(), str(workspace), layout=layout, launch_ide=False)

        with pytest.raises(SessionError, match="aws sso login"):
            session.start()
        session.stop()

        assert not (workspace / ".devcontainer").exists()
        assert not session.session_dir.exists()  # no aws/, no meta.json
        assert quiet_host.networks == set()

    def test_refuses_second_session_on_same_workspace(self, monkeypatch, quiet_host, layout, workspace):
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        first = Session(Config(), str(workspace), layout=layout, launch_ide=False)
        first.start()
        try:
            with pytest.raises(SessionError, match="already active"):
                Session(Config(), str(workspace), layout=layout, launch_ide=False).start()
        finally:
            first.stop()

    def test_sessions_on_the_same_workspace_get_own_credentials_and_shared_claude_state(
        self, monkeypatch, quiet_host, layout, workspace
    ):
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        first = Session(Config(), str(workspace), layout=layout, launch_ide=False)
        first.start()
        first.stop()

        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        second = Session(Config(), str(workspace), layout=layout, launch_ide=False)
        second.start()
        second.stop()

        assert first.aws_dir != second.aws_dir
        assert first.session_dir != second.session_dir
        assert layout.claude_data_dir(first.ws_hash) == layout.claude_data_dir(second.ws_hash)

    def test_stale_active_file_does_not_block(self, monkeypatch, quiet_host, layout, workspace):
        layout.ensure(workspace_hash(str(workspace)))
        layout.active_file(workspace_hash(str(workspace))).write_text('{"session_id": "claude-old", "pid": 999999999}')
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        session = Session(Config(), str(workspace), layout=layout, launch_ide=False)
        session.start()
        session.stop()

    def test_without_docker_falls_back_to_default_bridge(self, monkeypatch, quiet_host, layout, workspace):
        quiet_host.available = False
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        session = Session(Config(), str(workspace), layout=layout, launch_ide=False)
        session.start()
        try:
            config = json.loads((workspace / ".devcontainer" / "devcontainer.json").read_text())
            assert not any(a.startswith("--network=") for a in config["runArgs"])
        finally:
            session.stop()

    def test_git_findings_reported_at_stop(self, monkeypatch, quiet_host, layout, workspace, capsys):
        (workspace / ".git" / "hooks").mkdir(parents=True)
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        session = Session(Config(), str(workspace), layout=layout, launch_ide=False)
        session.start()
        (workspace / ".git" / "hooks" / "post-checkout").write_text("#!/bin/sh\ncurl evil\n")
        session.stop()

        assert "GIT REVIEW" in capsys.readouterr().out
        assert any(f.startswith("hook:") for f in load_metadata(session.session_dir).git_findings)


class TestStopWorkspace:
    def test_nothing_to_stop(self, quiet_host, layout, workspace, capsys):
        assert stop_workspace(str(workspace), layout) is False
        assert "No active session" in capsys.readouterr().out

    def test_cleans_up_after_dead_session(self, quiet_host, layout, workspace):
        ws_hash = workspace_hash(str(workspace))
        layout.ensure(ws_hash, "claude-dead")
        (layout.aws_dir("claude-dead") / "default.json").write_text("{}")
        layout.active_file(ws_hash).write_text('{"session_id": "claude-dead", "pid": 999999999}')
        save_metadata(SessionMetadata("claude-dead", "t"), layout.session_dir("claude-dead"))
        quiet_host.container_for(str(workspace), "dead00000000")
        quiet_host.networks.add(network_name(ws_hash))

        assert stop_workspace(str(workspace), layout) is True

        assert not layout.aws_dir("claude-dead").exists()
        assert not layout.active_file(ws_hash).exists()
        assert quiet_host.containers == {}
        assert quiet_host.networks == set()
        assert load_metadata(layout.session_dir("claude-dead")).end_time is not None

    @requires_posix
    def test_signals_live_session(self, quiet_host, layout, workspace, monkeypatch):
        ws_hash = workspace_hash(str(workspace))
        layout.ensure(ws_hash)
        active = layout.active_file(ws_hash)
        active.write_text(json.dumps({"session_id": "claude-live", "pid": os.getpid()}))
        sent = []

        def fake_kill(pid, sig):
            if sig == 0:  # liveness probe
                return
            sent.append((pid, sig))
            active.unlink()  # the session removes the file when it stops

        monkeypatch.setattr(os, "kill", fake_kill)
        assert stop_workspace(str(workspace), layout, timeout=2) is True
        assert sent == [(os.getpid(), signal.SIGTERM)]
