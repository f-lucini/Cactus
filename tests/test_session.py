"""Session lifecycle, metadata and the shared-auth migration."""

import builtins
import json
import os
import signal
from types import SimpleNamespace

import boto3
import pytest
from botocore.stub import Stubber

from claude_session import session as session_module
from claude_session.config import DEFAULT_SESSION_POLICY_ARN, Config, PoliciesConfig, PolicyRule, PolicySpec
from claude_session.devcontainer import CREDENTIALS_FILE, network_name, workspace_hash
from claude_session.policies import ASSUME_ROLE_DENY_SID
from claude_session.session import (
    Session,
    SessionError,
    SessionMetadata,
    build_role_arn,
    format_policy_table,
    generate_session_id,
    list_sessions,
    load_metadata,
    migrate_shared_auth,
    save_metadata,
    stop_workspace,
    username_from_arn,
)

from .conftest import assume_role_response, requires_posix, stubbed_sts

RO = DEFAULT_SESSION_POLICY_ARN


@pytest.fixture
def quiet_host(monkeypatch, fake_docker):
    """No VS Code, fake Docker, no host ~/.aws lookup."""
    monkeypatch.setattr(session_module, "open_in_devcontainer", lambda _: (True, "opened"))
    monkeypatch.setattr(session_module, "close_vscode_window", lambda _: False)
    monkeypatch.setattr(Session, "_available_profiles", staticmethod(lambda: ["default", "dev-a", "dev-b", "prod-x"]))
    # Renewal is driven by hand in these tests; the thread must not race them.
    monkeypatch.setattr(session_module.CredentialRotator, "start", lambda self: None)
    return fake_docker


@pytest.fixture
def workspace(tmp_path):
    ws = tmp_path / "project"
    ws.mkdir()
    return ws


def use_sts(monkeypatch, sts, region="us-east-1"):
    """Every host profile gets the same (stubbed) STS client; IAM is never reached."""
    use_aws(monkeypatch, lambda profile: {"sts": sts}, region)


def use_aws(monkeypatch, clients_for, region="us-east-1"):
    """`clients_for(profile)` -> {"sts": client, "iam": client}."""
    def fake_session(profile_name=None, region_name=None):
        clients = clients_for(profile_name)
        return SimpleNamespace(client=lambda svc: clients[svc], region_name=region_name or region)

    monkeypatch.setattr(session_module.boto3, "Session", fake_session)


def make_session(config, workspace, layout, **kwargs):
    kwargs.setdefault("launch_ide", False)
    kwargs.setdefault("assume_yes", True)
    return Session(config, str(workspace), layout=layout, **kwargs)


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
            regions={"default": "eu-west-1"},
            session_policies={"default": {"managed": [RO], "inline": {}, "inline_file": None}},
            task_description="Test task",
            access_key_ids=["ASIA1", "ASIA2"],
            access_keys={"default": ["ASIA1", "ASIA2"]},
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

    def test_main_group_metadata_still_loads(self):
        """meta.json written before Improve had session_policies as profile -> [arns]."""
        meta = SessionMetadata.from_dict({"session_id": "x", "start_time": "t", "session_policies": {"default": [RO]}})
        assert meta.session_policies == {"default": [RO]}
        assert meta.access_keys == {}

    def test_load_missing(self, tmp_path):
        assert load_metadata(tmp_path) is None

    def test_list_sessions_newest_first(self, layout):
        for i, sid in enumerate(["claude-a", "claude-b", "claude-c"]):
            save_metadata(SessionMetadata(sid, f"2024-01-0{i + 1}T00:00:00+00:00"), layout.session_dir(sid))
        (layout.sessions / "junk").mkdir()
        assert [m.session_id for m in list_sessions(layout, limit=2)] == ["claude-c", "claude-b"]
        assert list_sessions(layout.__class__(layout.base / "nope")) == []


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
        use_sts(monkeypatch, sts, region="eu-west-1")
        ws_hash = workspace_hash(str(workspace))
        session = make_session(Config(), workspace, layout, task_description="review")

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
        assert meta.profiles == ["default"]
        assert meta.accounts == ["123456789012"]
        assert meta.regions == {"default": "eu-west-1"}
        assert meta.access_key_ids == ["ASIAEXAMPLE000000"]
        assert meta.access_keys == {"default": ["ASIAEXAMPLE000000"]}
        assert meta.session_policies["default"]["managed"] == [RO]
        assert meta.session_policies["default"]["inline"]["Statement"][0]["Sid"] == ASSUME_ROLE_DENY_SID
        assert meta.session_policies["default"]["inline_file"] is None
        assert meta.task_description == "review"
        assert meta.end_time is None
        params = session._states[0].params
        assert params.session_name.startswith("claude-jane.doe-")
        assert params.policy_arns == [RO]
        assert ASSUME_ROLE_DENY_SID in params.inline_policy
        assert "ReadOnlyAccess" in capsys.readouterr().out  # the policy table

        quiet_host.container_for(str(workspace), "c0ffee000000")
        session.stop()
        session.stop()  # idempotent

        assert not aws_dir.exists()
        assert not layout.active_file(ws_hash).exists()
        assert quiet_host.containers == {}
        assert network_name(ws_hash) not in quiet_host.networks
        assert load_metadata(session.session_dir).end_time is not None
        assert "claude-session report" in capsys.readouterr().out
        stubber.assert_no_pending_responses()

    def test_multi_profile_with_rules(self, monkeypatch, quiet_host, layout, workspace, tmp_path):
        """Two profiles, two accounts, two policies, one container config."""
        inline = tmp_path / "extra.json"
        inline.write_text(json.dumps({"Version": "2012-10-17", "Statement": [
            {"Sid": "Extra", "Effect": "Allow", "Action": "lambda:ListFunctions", "Resource": "*"}]}))
        stubs = {
            "dev-a": stubbed_sts(account="111111111111"),
            "prod-x": stubbed_sts(account="222222222222"),
        }
        use_aws(monkeypatch, lambda p: {"sts": stubs[p][0]})
        config = Config(
            profiles=["dev-*", "prod-x"],
            policies=PoliciesConfig(rules=[
                PolicyRule(match=["dev-*"], spec=PolicySpec(managed=[RO, "arn:aws:iam::aws:policy/AWSLambda_FullAccess"], inline_file=inline)),
            ]),
        )
        monkeypatch.setattr(Session, "_available_profiles", staticmethod(lambda: ["dev-a", "prod-x"]))
        session = make_session(config, workspace, layout)
        session.start()
        try:
            assert [s.name for s in session._states] == ["dev-a", "prod-x"]
            config_text = (session.aws_dir / "config").read_text()
            assert "[default]\ncredential_process = cat /run/claude-session/aws/dev-a.json" in config_text
            assert "[profile prod-x]\ncredential_process = cat /run/claude-session/aws/prod-x.json" in config_text
            assert (session.aws_dir / "dev-a.json").exists() and (session.aws_dir / "prod-x.json").exists()

            meta = load_metadata(session.session_dir)
            assert meta.profiles == ["dev-a", "prod-x"]
            assert meta.accounts == ["111111111111", "222222222222"]
            assert meta.session_policies["dev-a"]["managed"] == [RO, "arn:aws:iam::aws:policy/AWSLambda_FullAccess"]
            assert meta.session_policies["dev-a"]["inline_file"] == str(inline)
            assert [s["Sid"] for s in meta.session_policies["dev-a"]["inline"]["Statement"]] == ["Extra", ASSUME_ROLE_DENY_SID]
            assert meta.session_policies["prod-x"]["managed"] == [RO]  # default
            assert session._states[1].params.role_arn == "arn:aws:iam::222222222222:role/ClaudeCodeSession"
            assert sorted(meta.access_keys) == ["dev-a", "prod-x"]
        finally:
            session.stop()

    def test_policy_override_applies_to_all_profiles(self, monkeypatch, quiet_host, layout, workspace):
        stubs = {"dev-a": stubbed_sts(account="1" * 12), "dev-b": stubbed_sts(account="2" * 12)}
        use_aws(monkeypatch, lambda p: {"sts": stubs[p][0]})
        override = PolicySpec(managed=["arn:aws:iam::aws:policy/job-function/ViewOnlyAccess"])
        config = Config(
            profiles=["dev-a", "dev-b"],
            policies=PoliciesConfig(rules=[PolicyRule(match=["dev-a"], spec=PolicySpec(managed=[RO]))]),
            policy_override=override,
        )
        session = make_session(config, workspace, layout)
        session.start()
        try:
            for state in session._states:
                assert state.params.policy_arns == override.managed
        finally:
            session.stop()

    def test_unresolvable_policy_fails_before_any_aws_call(self, monkeypatch, quiet_host, layout, workspace):
        sts = boto3.client("sts", region_name="us-east-1")
        stubber = Stubber(sts)  # nothing queued: any call would fail loudly
        stubber.activate()
        use_sts(monkeypatch, sts)
        config = Config(profiles=["default", "prod-x"], policies=PoliciesConfig(default=None))
        session = make_session(config, workspace, layout)
        with pytest.raises(SessionError, match="no policy rule matches profile 'default'"):
            session.start()
        session.stop()
        assert not session.session_dir.exists()

    def test_bad_inline_file_fails_before_any_aws_call(self, monkeypatch, quiet_host, layout, workspace, tmp_path):
        sts = boto3.client("sts", region_name="us-east-1")
        Stubber(sts).activate()
        use_sts(monkeypatch, sts)
        config = Config(policies=PoliciesConfig(default=PolicySpec(managed=[RO], inline_file=tmp_path / "missing.json")))
        with pytest.raises(SessionError, match="cannot read inline policy file"):
            make_session(config, workspace, layout).start()

    def test_glob_without_match_is_an_error(self, monkeypatch, quiet_host, layout, workspace):
        sts = boto3.client("sts", region_name="us-east-1")
        Stubber(sts).activate()
        use_sts(monkeypatch, sts)
        with pytest.raises(SessionError, match="matches no host profile"):
            make_session(Config(profiles=["staging-*"]), workspace, layout).start()

    def test_confirmation_prompt(self, monkeypatch, quiet_host, layout, workspace):
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        monkeypatch.setattr(builtins, "input", lambda _prompt: "n")
        session = make_session(Config(), workspace, layout, assume_yes=False)
        with pytest.raises(SessionError, match="aborted"):
            session.start()
        session.stop()
        assert not session.session_dir.exists()
        assert not (workspace / ".devcontainer").exists()

        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        monkeypatch.setattr(builtins, "input", lambda _prompt: "Y")
        session = make_session(Config(), workspace, layout, assume_yes=False)
        session.start()
        session.stop()
        assert load_metadata(session.session_dir).access_key_ids == ["ASIAEXAMPLE000000"]

    def test_no_terminal_needs_yes(self, monkeypatch, quiet_host, layout, workspace):
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)

        def eof(_prompt):
            raise EOFError

        monkeypatch.setattr(builtins, "input", eof)
        with pytest.raises(SessionError, match="--yes"):
            make_session(Config(), workspace, layout, assume_yes=False).start()

    def test_packed_size_warning(self, monkeypatch, quiet_host, layout, workspace, capsys):
        sts = boto3.client("sts", region_name="us-east-1")
        stubber = Stubber(sts)
        stubber.add_response("get_caller_identity", {"Account": "1" * 12, "Arn": "arn:aws:iam::111111111111:user/x", "UserId": "u"})
        stubber.add_response("assume_role", {**assume_role_response(), "PackedPolicySize": 91})
        stubber.activate()
        use_sts(monkeypatch, sts)
        session = make_session(Config(), workspace, layout)
        session.start()
        session.stop()
        assert "91% of the packed size limit" in capsys.readouterr().out

    def test_renewal_rewrites_files_and_records_key(self, monkeypatch, quiet_host, layout, workspace):
        sts, stubber = stubbed_sts(assume_role_responses=2)
        use_sts(monkeypatch, sts)
        session = make_session(Config(debug_renewal_seconds=3600), workspace, layout)
        session.start()
        try:
            new_expiration = session._renew_credentials()
            assert new_expiration is not None
            creds = json.loads((session.aws_dir / "default.json").read_text())
            assert creds["AccessKeyId"] == "ASIAEXAMPLE000001"
            meta = load_metadata(session.session_dir)
            assert meta.access_key_ids == ["ASIAEXAMPLE000000", "ASIAEXAMPLE000001"]
            assert meta.access_keys == {"default": ["ASIAEXAMPLE000000", "ASIAEXAMPLE000001"]}
        finally:
            session.stop()

    def test_renewal_only_touches_profiles_near_expiration(self, monkeypatch, quiet_host, layout, workspace):
        """One rotation loop, but a profile far from expiry is not re-assumed."""
        near = boto3.client("sts", region_name="us-east-1")
        near_stub = Stubber(near)
        near_stub.add_response("get_caller_identity", {"Account": "1" * 12, "Arn": "arn:aws:iam::111111111111:user/x", "UserId": "u"})
        near_stub.add_response("assume_role", assume_role_response("ASIANEAR000000000", minutes=5))
        near_stub.add_response("assume_role", assume_role_response("ASIANEAR000000001", minutes=60))
        near_stub.activate()
        far, far_stub = stubbed_sts(account="2" * 12)  # one assume_role only
        use_aws(monkeypatch, lambda p: {"sts": near if p == "dev-a" else far})

        session = make_session(Config(profiles=["dev-a", "dev-b"]), workspace, layout)
        session.start()
        try:
            assert session._renew_credentials() is not None
            assert json.loads((session.aws_dir / "dev-a.json").read_text())["AccessKeyId"] == "ASIANEAR000000001"
            assert json.loads((session.aws_dir / "dev-b.json").read_text())["AccessKeyId"] == "ASIAEXAMPLE000000"
            near_stub.assert_no_pending_responses()
            far_stub.assert_no_pending_responses()
        finally:
            session.stop()

    def test_renewal_failure_keeps_old_credentials(self, monkeypatch, quiet_host, layout, workspace, capsys):
        sts, stubber = stubbed_sts()
        stubber.add_client_error("assume_role", service_error_code="ExpiredTokenException")
        use_sts(monkeypatch, sts)
        session = make_session(Config(debug_renewal_seconds=3600), workspace, layout)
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
        session = make_session(Config(), workspace, layout)

        with pytest.raises(SessionError, match="aws sso login"):
            session.start()
        session.stop()

        assert not (workspace / ".devcontainer").exists()
        assert not session.session_dir.exists()  # no aws/, no meta.json
        assert quiet_host.networks == set()

    def test_refuses_second_session_on_same_workspace(self, monkeypatch, quiet_host, layout, workspace):
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        first = make_session(Config(), workspace, layout)
        first.start()
        try:
            with pytest.raises(SessionError, match="already active"):
                make_session(Config(), workspace, layout).start()
        finally:
            first.stop()

    def test_sessions_on_the_same_workspace_get_own_credentials_and_shared_claude_state(
        self, monkeypatch, quiet_host, layout, workspace
    ):
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        first = make_session(Config(), workspace, layout)
        first.start()
        first.stop()

        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        second = make_session(Config(), workspace, layout)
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
        session = make_session(Config(), workspace, layout)
        session.start()
        session.stop()

    def test_without_docker_falls_back_to_default_bridge(self, monkeypatch, quiet_host, layout, workspace):
        quiet_host.available = False
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        session = make_session(Config(), workspace, layout)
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
        session = make_session(Config(), workspace, layout)
        session.start()
        (workspace / ".git" / "hooks" / "post-checkout").write_text("#!/bin/sh\ncurl evil\n")
        session.stop()

        assert "GIT REVIEW" in capsys.readouterr().out
        assert any(f.startswith("hook:") for f in load_metadata(session.session_dir).git_findings)


def test_format_policy_table():
    from claude_session.credentials import AssumeRoleParams
    from claude_session.policies import ResolvedPolicy
    from claude_session.session import ProfileState

    states = [
        ProfileState("dev-a", None, "1" * 12, "arn", "us-east-1",
                     ResolvedPolicy([RO, "arn:aws:iam::111111111111:policy/Mine"], "{}", "/x/extra.json"),
                     AssumeRoleParams("r", "s")),
        ProfileState("prod", None, "2" * 12, "arn", "us-east-1", ResolvedPolicy([RO], "{}"), AssumeRoleParams("r", "s")),
    ]
    lines = format_policy_table(states)
    assert lines[0].split() == ["Profile", "Account", "Managed", "policies", "Inline"]
    assert "ReadOnlyAccess, arn:aws:iam::111111111111:policy/Mine" in lines[2] and "/x/extra.json" in lines[2]
    assert "(deny sts:AssumeRole* only)" in lines[3]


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
