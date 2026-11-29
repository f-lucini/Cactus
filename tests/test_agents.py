"""The agent in the container and how it signs in (src/agents.py): login by default, or Bedrock."""

import json
from datetime import datetime, timedelta, timezone

from unittest.mock import ANY

import boto3
import pytest
from botocore.credentials import Credentials, RefreshableCredentials

from cactus import session as session_module
from cactus.agents import (
    CLAUDE_CODE, CLAUDE_SESSION_SETTINGS, CLAUDE_SHIM, CLAUDE_WRAPPER, CODEX, managed_files, managed_settings,
)
from cactus.credentials import AWS_MOUNT, MODEL_ACCESS_POLICY, SessionCredentials
from cactus.config import Config
from cactus.devcontainer import generate_devcontainer_json
from cactus.session import load_metadata

from .conftest import scoped_response, stubbed_sts
from .test_session import make_session, use_aws


BEDROCK = {"mode": "bedrock", "agent_profile": "claude"}
# What the agent's Bedrock profile is scoped down to (credentials.model_credentials).
SCOPED_KEY = "ASIACLAUDESCOPED1"
# The analyses on Nova, on a profile of their own (naming it chooses Nova).
NOVA = {"profile": "ai"}


def refreshable(access_key="ASIACLAUDE0000001", minutes=60, refreshed=None):
    """Credentials as botocore resolves an SSO or role profile: temporary, with an expiration, refreshable."""
    expiry = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()
    return RefreshableCredentials.create_from_metadata(
        {"access_key": access_key, "secret_key": "s" * 40, "token": "t" * 40, "expiry_time": expiry},
        refresh_using=refreshed or (lambda: None), method="sso")


class TestConfig:
    def test_login_is_the_default(self):
        assert Config().auth.mode == "login" and not Config().auth.bedrock
        assert Config._from_dict({"auth": "login"}).auth.mode == "login"

    def test_bedrock_needs_the_agent_profile(self):
        config = Config._from_dict({"auth": {**BEDROCK, "region": "eu-west-1",
                                             "model": "eu.anthropic.claude-sonnet-4-6"}, "analysis": NOVA})
        auth = config.auth
        assert auth.bedrock and auth.agent_profile == "claude"
        assert auth.model == "eu.anthropic.claude-sonnet-4-6"
        assert config.analysis.bedrock and config.analysis.profile == "ai"  # Nova, because its profile is named
        with pytest.raises(ValueError, match="needs auth.agent_profile"):
            Config._from_dict({"auth": "bedrock"})
        # The sign-in does not choose the engine: the analyses run on the agent, signed in the same way.
        assert Config._from_dict({"auth": BEDROCK}).analysis.engine == "claude"

    @pytest.mark.parametrize("value, match", [
        ({"mode": "vertex"}, "auth.mode"),
        ({"mode": "login", "agent_profile": "x"}, "bedrock only"),
        ({"mode": "bedrock", "agent_profile": "c d"}, "auth.agent_profile"),
        ({**BEDROCK, "profile": "ai"}, "unknown keys profile"),
        ({**BEDROCK, "claude_profile": "claude"}, "unknown keys claude_profile"),
        ({**BEDROCK, "token": "t"}, "unknown keys"),
    ])
    def test_invalid(self, value, match):
        with pytest.raises(ValueError, match=match):
            Config._from_dict({"auth": value, "analysis": NOVA})


class TestAnalysisEngine:
    """Where the analyses run: Claude in the sandbox, or Nova on Bedrock instead (no Claude tokens)."""

    def test_claude_by_default_with_the_login(self):
        config = Config._from_dict({})
        assert config.analysis.engine == "claude" and not config.analysis.bedrock

    def test_nova_with_the_login(self):
        config = Config._from_dict({"analysis": {"engine": "bedrock", "profile": "ai", "region": "eu-west-1"}})
        assert config.analysis.bedrock and config.analysis.profile == "ai" and config.analysis.region == "eu-west-1"

    def test_codex_when_codex_is_the_only_agent(self):
        """The sessions share a Codex login and none of Claude's: the analyses run on the one they have."""
        assert Config._from_dict({"agent": "codex"}).analysis.codex
        assert Config._from_dict({"agent": ["codex", "claude-code"]}).analysis.engine == "claude"
        # The file's claude or codex is a preference among the session's agents; bedrock is kept.
        assert Config._from_dict({"agent": "codex", "analysis": {"engine": "claude"}}).analysis.engine == "codex"
        assert Config._from_dict({"agent": ["claude-code", "codex"], "analysis": {"engine": "codex"}}).analysis.codex
        assert Config._from_dict({"agent": "codex", "analysis": {"engine": "bedrock", "profile": "ai"}}).analysis.bedrock
        # No agent (the editor's own AI): the config's agent, Claude Code when it names none.
        assert Config._from_dict({"ide": "kiro"}).analysis.engine == "claude"
        assert Config._from_dict({"ide": "kiro", "agent": "none"}).analysis.engine == "claude"
        # ... unless the file names the engine: with no agent it is the choice, not a preference.
        assert Config._from_dict({"ide": "kiro", "analysis": {"engine": "codex"}}).analysis.codex
        assert Config._from_dict({"ide": "cursor", "agent": "none", "analysis": {"engine": "codex"}}).analysis.codex

    def test_no_agent_analyses_on_the_configs_agent(self, tmp_path, monkeypatch):
        """`--agent none` for one session of a config whose agent is Codex: its analyses run on Codex."""
        cfg = tmp_path / "c.yaml"
        cfg.write_text("agent: codex\nide: kiro\n")
        config = Config.load(config_path=cfg, cli_overrides={"agent": ["none"]})
        assert config.agents == [] and config.config_agents == ["codex"] and config.analysis.codex
        cfg.write_text("ide: kiro\n")
        assert Config.load(config_path=cfg).analysis.engine == "claude"
        assert Config._from_dict({"agent": "codex", "auth": BEDROCK, "analysis": NOVA}).analysis.bedrock
        assert Config._from_dict({"analysis": {"engine": "codex"}}).analysis.engine == "claude"  # no Codex here

    def test_monitor_on_codex_asks_for_little_reasoning(self, monkeypatch, tmp_path):
        from cactus import monitor
        from cactus.agents import CODEX
        from cactus.config import Layout
        seen = {}
        monkeypatch.setattr(monitor, "ensure_image", lambda image, context=None, ca="": seen.update(image=image))
        monkeypatch.setattr(monitor, "run_analysis", lambda *a, **k: seen.update(args=a, kwargs=k) or {"ok": True})

        class Session:
            pass
        session = Session()
        session.config = Config._from_dict({"agent": "codex"})
        session.layout, session.session_dir = Layout(tmp_path), tmp_path
        review = monitor.Monitor.__new__(monitor.Monitor)
        review.session = session
        assert review._review("P", 1) == ({"ok": True}, "codex (low effort)")
        assert seen["image"] == "cactus-analyzer-codex" and seen["args"][2] == "cactus-analyzer-codex"
        assert seen["kwargs"]["agent"] is CODEX and seen["kwargs"]["effort"] == "low" and "model" not in seen["kwargs"]

    def test_claude_in_the_sandbox_with_auth_bedrock_when_asked(self):
        config = Config._from_dict({"auth": BEDROCK, "analysis": {"engine": "claude"}})
        assert not config.analysis.bedrock

    @pytest.mark.parametrize("data, match", [
        ({"analysis": {"engine": "bedrock"}}, "needs analysis.profile"),
        ({"analysis": {"engine": "gpt"}}, "analysis.engine must be"),
        ({"analysis": {"engine": "claude", "profile": "ai"}}, "engine bedrock only"),
        ({"analysis": {"engine": "bedrock", "profile": "../x"}}, "analysis.profile must be"),
        ({"auth": BEDROCK, "analysis": {"profile": "claude"}}, "dedicated to the agent"),
        ({"logging_account": {"profile": "log", "bedrock": {"enabled": True}}}, "no longer a setting"),
    ])
    def test_invalid(self, data, match):
        with pytest.raises(ValueError, match=match):
            Config._from_dict(data)

    def test_every_analysis_takes_the_nova_path(self, monkeypatch):
        """With the engine on Bedrock no call goes to the Claude sandbox: report, request review, monitor."""
        from cactus import bedrock, monitor, report
        calls = []
        monkeypatch.setattr(bedrock, "analysis_client", lambda config: (object(), "eu-west-1"))
        monkeypatch.setattr(bedrock, "analyse_with_schema",
                            lambda client, model, *a, **k: calls.append(model) or {"ok": True})
        monkeypatch.setattr(monitor, "run_analysis", lambda *a, **k: pytest.fail("the Claude sandbox ran"))
        config = Config._from_dict({"analysis": {"engine": "bedrock", "profile": "ai"}})

        assert report._analyse_on_bedrock("<evidence-1>{}</evidence-1>", config) == ({"ok": True},
                                                                                    "eu.amazon.nova-2-lite-v1:0")

        class Session:
            pass
        session = Session()
        session.config = config
        review = monitor.Monitor.__new__(monitor.Monitor)
        review.session = session
        assert review._review("<evidence-1>{}</evidence-1>", 1) == ({"ok": True}, "eu.amazon.nova-micro-v1:0")
        assert calls == ["eu.amazon.nova-2-lite-v1:0", "eu.amazon.nova-micro-v1:0"]


class TestContainer:
    def test_managed_settings_point_claude_code_at_the_profile(self):
        settings = json.loads(managed_settings("claude", "eu-west-1", "eu.anthropic.claude-sonnet-4-6"))
        assert settings == {"disableClaudeAiConnectors": True,
                            "env": {"CLAUDE_CODE_USE_BEDROCK": "1", "AWS_PROFILE": "claude",
                                    "AWS_REGION": "eu-west-1", "ANTHROPIC_MODEL": "eu.anthropic.claude-sonnet-4-6"}}

    def test_bedrock_mounts_settings_and_aws_read_only_and_skips_the_login_prompt(self, tmp_path):
        config = generate_devcontainer_json(tmp_path, "h", "s", ask_access=False, aws_credentials=False, bedrock=True)
        mounts = config["mounts"]
        assert any(m.endswith(f"target={CLAUDE_CODE.managed_dir},type=bind,readonly") for m in mounts)
        assert any(m.endswith(f"target={AWS_MOUNT},type=bind,readonly") for m in mounts)  # even with -p none
        assert not any("cactus-perm" in m for m in mounts)  # ask_access is off: no request channel
        assert config["customizations"]["vscode"]["settings"]["claudeCode.disableLoginPrompt"] is True

    def test_login_mode_mounts_no_aws_config(self, tmp_path):
        config = generate_devcontainer_json(tmp_path, "h", "s", ask_access=False, aws_credentials=False)
        assert not any(AWS_MOUNT in m for m in config["mounts"])
        # The managed directory is there anyway: it carries the journal's hooks.
        assert any(m.endswith(f"target={CLAUDE_CODE.managed_dir},type=bind,readonly") for m in config["mounts"])
        settings = config["customizations"]["vscode"]["settings"]
        assert "claudeCode.disableLoginPrompt" not in settings  # the login prompt belongs in this mode
        # VS Code never answers git in the container with the host's account (gitaccess.py); the extension
        # starts Claude Code through cactus-claude, which adds the journal's hooks.
        assert settings == {"git.terminalAuthentication": False, "github.gitAuthentication": False,
                            "claudeCode.claudeProcessWrapper": CLAUDE_WRAPPER}

    def test_claude_code_gets_the_hooks_as_its_own_settings_too(self, tmp_path):
        """A claude.ai organization's settings replace the managed file: the hooks also come as --settings."""
        files = managed_files(CLAUDE_CODE)
        managed = json.loads(files[CLAUDE_CODE.managed_settings_file])
        session = json.loads(files[CLAUDE_SESSION_SETTINGS])
        assert session == {"disableAllHooks": False, "disableClaudeAiConnectors": True, "hooks": managed["hooks"]}
        assert CLAUDE_SESSION_SETTINGS not in managed_files(CLAUDE_CODE, record=False)
        assert CLAUDE_SESSION_SETTINGS not in managed_files(CODEX)
        mounts = generate_devcontainer_json(tmp_path, "h", "s", ask_access=False)["mounts"]
        for target in (CLAUDE_WRAPPER, CLAUDE_SHIM):
            assert any(m.endswith(f"/sessions/s/bin/cactus-claude,target={target},type=bind,readonly") for m in mounts)

    def test_claude_ai_connectors_never_reach_a_container(self):
        """They run with the access given on claude.ai: out of the session's policy, CloudTrail record and reports."""
        settings = json.loads(managed_files(CLAUDE_CODE, record=False)[CLAUDE_CODE.managed_settings_file])
        assert settings["disableClaudeAiConnectors"] is True
        # In --settings too (above): a claude.ai organization's settings replace the managed file whole.
        assert json.loads(managed_files(CLAUDE_CODE)[CLAUDE_SESSION_SETTINGS])["disableClaudeAiConnectors"] is True

    def test_no_wrapper_without_claude_code_or_the_journal(self, tmp_path):
        for kwargs in ({"agents": [CODEX]}, {"record": False}):
            config = generate_devcontainer_json(tmp_path, "h", "s", ask_access=False, **kwargs)
            assert "claudeCode.claudeProcessWrapper" not in config["customizations"]["vscode"]["settings"]
            assert not any("cactus-claude" in m for m in config["mounts"])


class TestNovaAnalyses:
    """analysis.engine bedrock: the report and the review run on the cheapest Nova model that does the job."""

    class Client:
        def __init__(self, answer):
            self.answer, self.calls = answer, []

        def converse(self, **kwargs):
            self.calls.append(kwargs)
            text = self.answer if isinstance(self.answer, str) else json.dumps(self.answer)
            return {"output": {"message": {"content": [{"text": "Here it is: " + text}]}}, "usage": {}}

    REVIEW = {"risk": "low", "coherence": "coherent", "user_request": "list buckets", "summary": "fine",
              "issues": [], "narrower_alternative": "", "deep_review": "", "prompt_injection": []}

    def test_inference_profile_by_region(self):
        from cactus.bedrock import REPORT_MODEL, REVIEW_MODEL, inference_profile
        assert inference_profile(REVIEW_MODEL, "eu-west-1") == "eu.amazon.nova-micro-v1:0"
        assert inference_profile(REPORT_MODEL, "us-east-1") == "us.amazon.nova-2-lite-v1:0"
        assert inference_profile(REVIEW_MODEL, "ap-southeast-2").startswith("apac.")
        assert inference_profile(REPORT_MODEL, "ap-southeast-2") == "global.amazon.nova-2-lite-v1:0"  # Nova 2 has no apac.

    def test_review_on_nova_micro_with_the_sandbox_prompt_and_schema(self):
        from cactus.review import run_review_on_bedrock
        client = self.Client(self.REVIEW)
        assert run_review_on_bedrock({"request": {"reason": "x"}}, client, "eu-central-1") == self.REVIEW
        [call] = client.calls
        assert call["modelId"] == "eu.amazon.nova-micro-v1:0"
        assert "toolConfig" not in call  # tool-less: it can only answer
        assert call["inferenceConfig"]["temperature"] == 0.0 and "additionalModelRequestFields" not in call
        system = call["system"][0]["text"]
        assert "asking its user for an extra AWS permission" in system and '"coherence"' in system
        assert "<evidence-" in call["messages"][0]["content"][0]["text"]

    def test_an_answer_off_the_schema_is_refused(self):
        from cactus.bedrock import BedrockError
        from cactus.review import run_review_on_bedrock
        with pytest.raises(BedrockError, match="not as asked"):
            run_review_on_bedrock({}, self.Client({**self.REVIEW, "risk": "fine"}), "us-east-1")

    def test_report_on_nova_2_lite_with_reasoning(self, monkeypatch):
        from cactus import bedrock, report
        client = self.Client("{}")
        monkeypatch.setattr(bedrock, "analysis_client", lambda config: (client, "us-west-2"))
        config = Config._from_dict({"auth": BEDROCK, "analysis": NOVA})
        from cactus.analyzer import AnalysisError
        with pytest.raises(AnalysisError, match="not as asked"):  # "{}" is not a report
            report._analyse_on_bedrock("<evidence-1>{}</evidence-1>", config)
        [call] = client.calls
        assert call["modelId"] == "us.amazon.nova-2-lite-v1:0"
        # Extended thinking at the model's default temperature, as evaluated; the review keeps temperature 0.
        assert call["additionalModelRequestFields"] == {"reasoningConfig": {"type": "enabled", "maxReasoningEffort": "low"}}
        assert "temperature" not in call["inferenceConfig"]


class TestModelCredentials:
    """credentials.model_credentials: the agent's Bedrock profile scoped down to calling models."""

    def test_one_layer_that_allows_calling_models_only(self):
        from botocore.stub import Stubber

        from cactus.credentials import MODEL_ACCESS_POLICY, SessionCredentials, model_credentials

        sts = boto3.client("sts", region_name="eu-west-1")
        stubber = Stubber(sts)
        stubber.add_response("get_scoped_credentials", scoped_response("ASIAMODEL00000001"),
                             {"Policy": MODEL_ACCESS_POLICY, "DurationSeconds": 1800, "ScopedSessionDescription": "abc-model"})
        stubber.activate()
        parent = SessionCredentials("ASIAPARENT", "s", "t", datetime.now(timezone.utc) + timedelta(hours=2))
        assert model_credentials(sts, parent, "abc-model").access_key_id == "ASIAMODEL00000001"
        stubber.assert_no_pending_responses()

        policy = json.loads(MODEL_ACCESS_POLICY)
        actions = [a for s in policy["Statement"] for a in s["Action"]]
        assert all(s["Effect"] == "Allow" for s in policy["Statement"])
        assert all(a.split(":")[0] in ("bedrock", "bedrock-mantle", "aws-marketplace") for a in actions)
        assert not any("*" in a or a.startswith("sts:") for a in actions)  # no wildcard, no STS: no unrecorded key
        marketplace = next(s for s in policy["Statement"] if s["Action"][0].startswith("aws-marketplace:"))
        assert marketplace["Condition"] == {"StringEquals": {"aws:CalledViaLast": "bedrock.amazonaws.com"}}
        assert len(MODEL_ACCESS_POLICY) <= 2048

    def test_a_parent_about_to_expire_is_not_scoped(self):
        from cactus.credentials import ScopeError, SessionCredentials, model_credentials

        parent = SessionCredentials("ASIAPARENT", "s", "t", datetime.now(timezone.utc) + timedelta(minutes=3))
        with pytest.raises(ScopeError):
            model_credentials(None, parent, "abc-model")  # refused before any STS call

    @pytest.mark.parametrize("code,refused", [("AccessDenied", True), ("AccessDeniedException", True),
                                              ("RegionDisabledException", False), ("Throttling", False)])
    def test_only_a_refusal_lets_the_profile_through_as_it_is(self, code, refused):
        from botocore.exceptions import ClientError

        from cactus.credentials import is_scope_refused

        error = ClientError({"Error": {"Code": code, "Message": "m"}}, "GetScopedCredentials")
        assert is_scope_refused(error) is refused
        assert not is_scope_refused(ValueError("x"))


class TestSession:
    def test_bedrock_session(self, monkeypatch, quiet_host, layout, workspace):
        """The Claude profile is scoped down to calling models in the container's config, apart from the session's AWS access; no claude.ai login."""
        aws, _ = stubbed_sts()
        claude_sts, claude_stubber = stubbed_sts(account="999999999999", issues=0)
        claude_stubber.add_response("get_scoped_credentials", scoped_response(SCOPED_KEY),
                                    {"Policy": MODEL_ACCESS_POLICY, "DurationSeconds": ANY,
                                     "ScopedSessionDescription": ANY})
        use_aws(monkeypatch, lambda profile: {"sts": claude_sts, "credentials": refreshable()} if profile == "claude"
                else {"sts": aws})
        (layout.claude_auth).mkdir(parents=True, exist_ok=True)
        (layout.claude_auth / ".credentials.json").write_text('{"claudeAiOauth": {"accessToken": "t", "expiresAt": 1}}')

        session = make_session(Config._from_dict({"auth": {**BEDROCK, "region": "us-west-2"}, "analysis": NOVA}), workspace, layout)
        session.start()
        try:
            claude_stubber.assert_no_pending_responses()
            auth_file = session.aws_dir / "claude.json"
            assert json.loads(auth_file.read_text())["AccessKeyId"] == SCOPED_KEY  # never the profile's own
            aws_config = (session.aws_dir / "config").read_text()
            assert f"[profile claude]\ncredential_process = cat {AWS_MOUNT}/claude.json\nregion = us-west-2" in aws_config
            assert "[profile default]" in aws_config  # the session's own profile, unchanged
            settings = json.loads((layout.context_dir(session.session_id) / "managed-settings.json").read_text())
            assert settings["env"]["AWS_PROFILE"] == "claude" and settings["env"]["AWS_REGION"] == "us-west-2"
            assert "`claude`, also in `~/.aws/config`" in (layout.context_dir(session.session_id) / "CLAUDE.md").read_text()
            meta = load_metadata(session.session_dir)
            assert meta.agent_auth["mode"] == "bedrock" and meta.agent_auth["account_id"] == "999999999999"
            assert meta.agent_auth["access_keys"] == [SCOPED_KEY] and meta.agent_auth["scoped"] is True
            assert list(meta.access_keys) == ["default"] and len(meta.access_key_ids) == 1  # the session's own only
            assert not (layout.claude_data_dir(session.ws_hash) / ".credentials.json").exists()

            session.revoke_credentials()
            assert auth_file.exists() and not (session.aws_dir / "default.json").exists()  # Claude keeps its model
        finally:
            session.stop()
        assert not auth_file.exists()

    def test_no_aws_access_keeps_the_agent_profile(self, monkeypatch, quiet_host, layout, workspace):
        """`-p none` (the UI's "No AWS access"): no session profile, but the agent still reaches its model on Bedrock."""
        claude_sts, claude_stubber = stubbed_sts(account="999999999999", issues=0)
        claude_stubber.add_response("get_scoped_credentials", scoped_response(SCOPED_KEY))
        use_aws(monkeypatch, lambda profile: {"sts": claude_sts, "credentials": refreshable()} if profile == "claude"
                else pytest.fail(f"profile {profile} was used"))
        session = make_session(Config._from_dict({"auth": BEDROCK, "analysis": NOVA, "profiles": "none"}), workspace, layout)
        session.start()
        try:
            assert session.config.no_aws and session._states == []
            aws_config = (session.aws_dir / "config").read_text()
            assert "[profile claude]" in aws_config and "[profile default]" not in aws_config
            assert json.loads((session.aws_dir / "claude.json").read_text())["AccessKeyId"] == SCOPED_KEY
            devcontainer = json.loads(session._devcontainer_file().read_text())
            assert any(m.endswith(f"target={AWS_MOUNT},type=bind,readonly") for m in devcontainer["mounts"])
            assert not any("/run/cactus/requests" in m for m in devcontainer["mounts"])  # nothing to ask for
            assert session._rotator is not None  # the agent's credentials are renewed
        finally:
            session.stop()
        assert not (session.aws_dir / "claude.json").exists()
        assert load_metadata(session.session_dir).agent_auth["access_keys"] == [SCOPED_KEY]

    def test_scoped_renewal(self, monkeypatch, quiet_host, layout, workspace):
        """Scoped again every renewal, from the profile's own credentials, unless those end first."""
        claude_sts, claude_stubber = stubbed_sts(account="999999999999", issues=0)
        for key in (SCOPED_KEY, "ASIACLAUDESCOPED2"):
            claude_stubber.add_response("get_scoped_credentials", scoped_response(key))
        parent = refreshable(minutes=120)
        use_aws(monkeypatch, lambda profile: {"sts": claude_sts, "credentials": parent} if profile == "claude"
                else pytest.fail(f"profile {profile} was used"))
        session = make_session(Config._from_dict({"auth": BEDROCK, "analysis": NOVA, "profiles": []}), workspace, layout)
        session.start()
        try:
            assert session._renew_credentials() is None  # not due yet
            session._agent_profile.credentials.expiration = datetime.now(timezone.utc) + timedelta(minutes=10)
            assert session._renew_credentials() is not None
            assert json.loads((session.aws_dir / "claude.json").read_text())["AccessKeyId"] == "ASIACLAUDESCOPED2"
            assert load_metadata(session.session_dir).agent_auth["access_keys"] == [SCOPED_KEY, "ASIACLAUDESCOPED2"]
            # The profile's own credentials end about when the current ones do (their refresh needs the
            # sign-in): no new scoping, which would only give shorter ones (no stub left).
            ending = datetime.now(timezone.utc) + timedelta(minutes=10)
            session._agent_profile.credentials.expiration = ending
            monkeypatch.setattr(session_module, "profile_credentials", lambda boto_session: SessionCredentials(
                "ASIACLAUDE0000001", "s", "t", ending + timedelta(seconds=30)))
            assert session._agent_profile.scoped and not session._renew_agent_profile()
            claude_stubber.assert_no_pending_responses()
        finally:
            session.stop()

    def test_a_refused_scope_copies_the_profile_and_follows_botocore_refresh(self, monkeypatch, quiet_host, layout,
                                                                             workspace, capsys):
        """STS refuses to scope the profile (its permissions, an SCP): copied as before, with a warning."""
        aws, _ = stubbed_sts()
        claude_sts, claude_stubber = stubbed_sts(account="999999999999", issues=0)
        claude_stubber.add_client_error("get_scoped_credentials", "AccessDenied", "not authorized", 403)
        later = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        refreshed = lambda: {"access_key": "ASIACLAUDE0000002", "secret_key": "s" * 40, "token": "t" * 40,  # noqa: E731
                             "expiry_time": later}
        credentials = refreshable(minutes=20, refreshed=refreshed)
        use_aws(monkeypatch, lambda profile: {"sts": claude_sts, "credentials": credentials} if profile == "claude"
                else {"sts": aws})
        session = make_session(Config._from_dict({"auth": BEDROCK, "analysis": NOVA, "profiles": []}), workspace, layout)
        session.start()
        try:
            assert "sts:GetScopedCredentials was refused for profile claude" in capsys.readouterr().out
            assert not session._agent_profile.scoped and load_metadata(session.session_dir).agent_auth["scoped"] is False
            assert json.loads((session.aws_dir / "claude.json").read_text())["AccessKeyId"] == "ASIACLAUDE0000001"
            assert session._renew_credentials() is None  # not due yet
            # Fifteen minutes later: inside both the rotator's and botocore's refresh windows.
            soon = datetime.now(timezone.utc) + timedelta(minutes=5)
            credentials._expiry_time = session._agent_profile.credentials.expiration = soon
            assert session._renew_credentials() is not None
            assert json.loads((session.aws_dir / "claude.json").read_text())["AccessKeyId"] == "ASIACLAUDE0000002"
            assert load_metadata(session.session_dir).agent_auth["access_keys"][-1] == "ASIACLAUDE0000002"
            claude_stubber.assert_no_pending_responses()  # never asked to scope again
        finally:
            session.stop()

    def test_a_failed_scope_stops_the_start(self, monkeypatch, quiet_host, layout, workspace):
        """Only a refusal lets the profile through as it is: any other failure gives the container nothing."""
        from cactus.session import SessionError
        claude_sts, claude_stubber = stubbed_sts(account="999999999999", issues=0)
        claude_stubber.add_client_error("get_scoped_credentials", "RegionDisabledException", "STS is not activated", 403)
        use_aws(monkeypatch, lambda profile: {"sts": claude_sts, "credentials": refreshable()})
        session = make_session(Config._from_dict({"auth": BEDROCK, "analysis": NOVA, "profiles": []}), workspace, layout)
        with pytest.raises(SessionError, match="auth.agent_profile 'claude'.*not activated"):
            session.start()
        session.stop()
        assert not (session.aws_dir / "claude.json").exists()

    @pytest.mark.parametrize("credentials", [None, Credentials("AKIAEXAMPLE", "s" * 40)])
    def test_long_term_or_missing_credentials_are_refused(self, monkeypatch, quiet_host, layout, workspace,
                                                          credentials):
        from cactus.session import SessionError
        use_aws(monkeypatch, lambda profile: {"sts": None, "credentials": credentials})
        session = make_session(Config._from_dict({"auth": BEDROCK, "analysis": NOVA, "profiles": []}), workspace, layout)
        with pytest.raises(SessionError, match="auth.agent_profile 'claude'"):
            session.start()
        session.stop()

    def test_the_claude_profile_cannot_be_a_session_profile(self, monkeypatch, quiet_host, layout, workspace):
        from cactus.session import SessionError
        from cactus.session import Session
        monkeypatch.setattr(Session, "_available_profiles", staticmethod(lambda: ["claude", "dev"]))
        session = make_session(Config._from_dict({"auth": BEDROCK, "analysis": NOVA, "profiles": ["claude"]}), workspace, layout)
        with pytest.raises(SessionError, match="cannot also be a session profile"):
            session.start()
        session.stop()


class TestManagedFiles:
    """What each agent finds in its managed directory (agents.managed_files), which it cannot override."""

    def test_claude_code_gets_hooks_and_instructions(self):
        from cactus.agents import RECORD_COMMAND, managed_files
        files = managed_files(CLAUDE_CODE, "# rules\n")
        assert files["CLAUDE.md"] == "# rules\n"
        hooks = json.loads(files["managed-settings.json"])["hooks"]
        assert set(hooks) == {"UserPromptSubmit", "PreToolUse"}
        assert hooks["PreToolUse"][0]["matcher"] == "*"
        assert hooks["PreToolUse"][0]["hooks"][0]["command"] == RECORD_COMMAND

    def test_claude_code_on_bedrock_keeps_the_hooks(self):
        from cactus.agents import BedrockAccess, managed_files
        settings = json.loads(managed_files(CLAUDE_CODE, None, BedrockAccess("claude", "eu-west-1"))["managed-settings.json"])
        assert settings["env"]["AWS_PROFILE"] == "claude" and "hooks" in settings
        assert "CLAUDE.md" not in managed_files(CLAUDE_CODE, None)

    def test_codex_gets_requirements_it_cannot_override(self):
        import tomllib
        from cactus.agents import CODEX, RECORD_COMMAND, managed_files
        files = managed_files(CODEX, "# rules \U0001F335 \"quoted\"\n\ttab \\ back\n")
        requirements = tomllib.loads(files["requirements.toml"])
        assert requirements["additional_developer_instructions"] == "# rules \U0001F335 \"quoted\"\n\ttab \\ back\n"
        # Codex's own sandbox cannot run in the confined container: the container is the sandbox.
        assert requirements["allowed_sandbox_modes"] == ["read-only", "danger-full-access"]
        assert requirements["cli_auth_credentials_store"] == "file"
        assert requirements["features"]["hooks"] is True
        pre = requirements["hooks"]["PreToolUse"][0]
        assert pre["matcher"] == "*" and pre["hooks"][0]["command"] == RECORD_COMMAND
        assert requirements["hooks"]["UserPromptSubmit"][0]["hooks"][0]["type"] == "command"
        assert "model_provider" not in requirements
        assert tomllib.loads(files["config.toml"]) == {"sandbox_mode": "danger-full-access"}
        assert files["AGENTS.md"].startswith("# rules")

    def test_codex_on_bedrock_is_pinned_to_its_profile(self):
        import tomllib
        from cactus.agents import CODEX, BedrockAccess, managed_files
        files = managed_files(CODEX, None, BedrockAccess("agent-model", "us-east-1", "openai.gpt-oss-120b-1:0"))
        requirements = tomllib.loads(files["requirements.toml"])
        assert requirements["model_provider"] == "amazon-bedrock"
        assert requirements["model_providers"]["amazon-bedrock"]["aws"] == {"profile": "agent-model",
                                                                           "region": "us-east-1"}
        assert "additional_developer_instructions" not in requirements and "AGENTS.md" not in files
        assert tomllib.loads(files["config.toml"])["model"] == "openai.gpt-oss-120b-1:0"

    def test_toml_strings_survive_anything(self):
        import tomllib
        from cactus.agents import toml_string
        for text in ["", "a\"b", "back\\slash", "\x00\x1f\x7f", "\ud800 lone", "\U0001F600 émoji", "line\r\nend"]:
            parsed = tomllib.loads(f"v = {toml_string(text)}")["v"]
            assert parsed == text.replace("\ud800", "�")

    def test_agent_named(self):
        from cactus.agents import CODEX, agent_named
        assert agent_named(None) is CLAUDE_CODE and agent_named("codex") is CODEX
        with pytest.raises(ValueError, match="agent must be one of"):
            agent_named("gemini")


class TestAgentConfig:
    def test_agent_ide_and_cli(self):
        config = Config._from_dict({"agent": "codex", "ide": "cursor", "agent_cli": True,
                                    "auth": {**BEDROCK}, "analysis": NOVA})
        assert (config.agent, config.ide, config.agent_cli, config.auth.agent_profile) == ("codex", "cursor", True, "claude")
        assert [a.title for a in config.agent_records] == ["Codex"] and config.editor_record.name == "Cursor"
        assert Config().agent == "claude-code" and Config().ide == "vscode"
        assert Config._from_dict({"agent": None, "ide": None}).agent == "claude-code"

    @pytest.mark.parametrize("value, names", [
        (["claude-code", "codex"], ["claude-code", "codex"]),
        (["codex", "claude-code"], ["codex", "claude-code"]),  # the first is the primary
        ("codex, claude-code", ["codex", "claude-code"]),
        (["codex", "codex"], ["codex"]),
        ([], []),  # none: the editor's own AI only
        ("none", []),
        ("", ["claude-code"]),
    ])
    def test_several_agents(self, value, names):
        config = Config._from_dict({"agent": value})
        assert config.agents == names and config.agent == (names[0] if names else "none")
        assert [a.name for a in config.agent_records] == names

    @pytest.mark.parametrize("data, match", [
        ({"agent": "gemini"}, "agent must be one of"),
        ({"agent": ["codex", "gemini"]}, "agent must be one of"),
        ({"agent": {"name": "codex"}}, "agent must be one of"),
        ({"agent": ["codex", 3]}, "agent must be one of"),
        ({"ide": "emacs"}, "ide must be one of"),
        ({"agent_cli": "yes"}, "agent_cli must be true or false"),
        ({"auth": {"mode": "bedrock", "agent_profile": "a", "claude_profile": "b"}, "analysis": NOVA},
         "unknown keys claude_profile"),
    ])
    def test_invalid(self, data, match):
        with pytest.raises(ValueError, match=match):
            Config._from_dict(data)


class TestEditorOwnAi:
    """Cursor and Kiro bring their own AI: no agent unless chosen, and the session's rules and hooks natively."""

    def test_no_agent_by_default_with_cursor_and_kiro(self):
        from cactus.config import builtin_extensions
        from cactus.launcher import CURSOR, KIRO, VSCODE
        assert Config._from_dict({"ide": "kiro"}).agents == [] and Config._from_dict({"ide": "cursor"}).agent == "none"
        assert Config._from_dict({"ide": "kiro", "agent": "claude-code"}).agents == ["claude-code"]
        assert Config._from_dict({"agent": "none"}).agent_records == ()
        assert Config._from_dict({}).agents == ["claude-code"]
        assert builtin_extensions(editor=KIRO) == () and builtin_extensions(editor=CURSOR) == ()
        assert builtin_extensions(CLAUDE_CODE, editor=KIRO) == ("anthropic.claude-code",)
        assert builtin_extensions(CLAUDE_CODE, editor=VSCODE) == ("anthropic.claude-code", "ms-vscode.live-server")

    def test_kiro_gets_global_steering_and_hooks(self):
        from cactus.agents import KIRO_HOOKS, KIRO_STEERING, RECORD_COMMAND, editor_ai_files
        files = editor_ai_files("kiro", "RULES")
        name, steering = files[KIRO_STEERING]
        assert name == "kiro-steering.md" and steering.startswith("---\ninclusion: always\n---") and "RULES" in steering
        hooks = json.loads(files[KIRO_HOOKS][1])
        assert hooks["version"] == "v1"
        assert [(h["trigger"], h["action"]) for h in hooks["hooks"]] == [
            ("UserPromptSubmit", {"type": "command", "command": f"{RECORD_COMMAND} kiro"}),
            ("PreToolUse", {"type": "command", "command": f"{RECORD_COMMAND} kiro"})]
        assert list(editor_ai_files("kiro", None)) == [KIRO_HOOKS]  # without ask_access: the hooks only
        assert editor_ai_files("vscode", "RULES") == {}

    def test_cursor_gets_the_administrators_hooks(self):
        from cactus.agents import CURSOR_HOOKS, CURSOR_SESSION_CONTEXT, RECORD_COMMAND, editor_ai_files
        files = editor_ai_files("cursor", "RULES")
        hooks = json.loads(files[CURSOR_HOOKS][1])["hooks"]
        assert hooks["preToolUse"][0]["command"] == hooks["beforeSubmitPrompt"][0]["command"] == f"{RECORD_COMMAND} cursor"
        assert hooks["sessionStart"][0]["command"] == f"cat {CURSOR_SESSION_CONTEXT}"
        assert json.loads(files[CURSOR_SESSION_CONTEXT][1]) == {"additional_context": "RULES"}

    def test_the_container_mounts_them_read_only(self, tmp_path):
        from cactus.launcher import KIRO
        config = generate_devcontainer_json(tmp_path, "h", "s1", ask_access=True, agents=(), editor=KIRO)
        assert config["customizations"]["vscode"]["extensions"] == []
        assert config["name"] == "Kiro Session h"
        targets = {m.split("target=")[1].split(",")[0]: m for m in config["mounts"]}
        assert targets["/home/vscode/.kiro/steering/cactus.md"].endswith("/context/kiro-steering.md,"
                                                                          "target=/home/vscode/.kiro/steering/cactus.md,"
                                                                          "type=bind,readonly")
        assert "/home/vscode/.kiro/hooks/cactus.json" in targets and "/etc/claude-code" not in targets

    def test_a_kiro_session_with_no_agent(self, monkeypatch, quiet_host, layout, workspace, tmp_path):
        from cactus import sshremote
        use_aws(monkeypatch, lambda profile: pytest.fail("no AWS in this session"))
        key = tmp_path / "key"
        key.write_text("private")
        key.with_suffix(".pub").write_text("ssh-ed25519 AAAA cactus\n")
        monkeypatch.setattr(sshremote, "client_key", lambda base: key)
        session = make_session(Config._from_dict({"ide": "kiro", "profiles": "none"}), workspace, layout)
        monkeypatch.setattr(session, "_start_ssh_container", lambda: None)
        session.start()
        try:
            context = layout.context_dir(session.session_id)
            assert sorted(p.name for p in context.iterdir()) == ["kiro-hooks.json"]  # no AWS: nothing to ask for
            meta = load_metadata(session.session_dir)
            assert meta.agents == []
            assert not (layout.workspace_dir(session.ws_hash) / "claude-data").exists()
        finally:
            session.stop()

    @pytest.mark.parametrize("ide, name", [("kiro", "kiro-steering.md"), ("cursor", "cursor-session-start.json")])
    def test_the_rules_follow_a_grant_into_the_same_file(self, monkeypatch, quiet_host, layout, workspace, tmp_path,
                                                         ide, name):
        """
        The editor's AI reads one file mounted on its own, which keeps the file
        it was given: a grant rewrites it in place, or the AI would keep the
        rules (and the grant ids to give back) of the session's start.
        """
        from cactus import sshremote
        from .test_session import REQUEST, drop_request, use_sts
        sts, _ = stubbed_sts(issues=2)
        use_sts(monkeypatch, sts)
        key = tmp_path / "key"
        key.write_text("private")
        key.with_suffix(".pub").write_text("ssh-ed25519 AAAA cactus\n")
        monkeypatch.setattr(sshremote, "client_key", lambda base: key)
        session = make_session(Config._from_dict({"ide": ide}), workspace, layout)
        monkeypatch.setattr(session, "_start_ssh_container", lambda: None)
        session.start()
        try:
            rules = layout.context_dir(session.session_id) / name
            before = rules.stat().st_ino
            assert "cactus-perm request" in rules.read_text() and "`100`" not in rules.read_text()
            drop_request(session, "100", {**REQUEST, "profile": "default"})
            session.handle_requests(prompt_input=lambda _: "y")
            assert "`100`" in rules.read_text() and rules.stat().st_ino == before
            assert rules.stat().st_mode & 0o777 == 0o600
        finally:
            session.stop()


def test_an_editor_that_did_not_open_is_said_where_the_user_looks(monkeypatch, quiet_host, layout, workspace):
    """The Web UI's server has no terminal anyone watches: the failure and the manual command become a notification."""
    from cactus import session as session_module
    from cactus.notify import read_notifications
    use_aws(monkeypatch, lambda profile: pytest.fail("no AWS in this session"))
    monkeypatch.setattr(session_module, "open_in_devcontainer",
                        lambda *a: (False, "Could not open VS Code automatically (ECONNREFUSED).\n\nOpen it yourself with:\n  code --folder-uri x"))
    session = make_session(Config._from_dict({"profiles": "none"}), workspace, layout, launch_ide=True)
    session.start()
    try:
        [note] = [n for n in read_notifications(layout.notifications) if n.get("kind") == "editor"]
        assert note["title"] == "VS Code did not open on the session"
        assert "code --folder-uri x" in note["reasons"]
    finally:
        session.stop()


class TestAllowedToolsSettings:
    """allowed_tools: Claude Code starts only the MCP servers the list names; the host checks every call anyway."""

    def settings(self, allowed):
        from cactus.agents import CLAUDE_CODE, managed_files

        return json.loads(managed_files(CLAUDE_CODE, allowed_tools=allowed)[CLAUDE_CODE.managed_settings_file])

    def test_the_servers_named_exactly_are_the_only_ones_started(self):
        settings = self.settings(["Read", "mcp__github__*", "mcp__jira__get_issue"])
        assert settings["allowManagedMcpServersOnly"] is True
        assert settings["allowedMcpServers"] == [{"serverName": "github"}, {"serverName": "jira"}]
        assert self.settings(["Read", "Bash"])["allowedMcpServers"] == []  # no MCP tool: no server

    @pytest.mark.parametrize("allowed", [None, ["*"], ["mcp__*"], ["mcp__git*__*"]])
    def test_no_server_limit_when_a_pattern_could_name_any(self, allowed):
        assert "allowedMcpServers" not in self.settings(allowed)



class TestLockInstalls:
    """lock_installs: each agent's own managed policy keeps it from adding MCP servers, hooks and plugins."""

    SERVERS = [{"files": {"command": "npx", "args": ["-y", "@acme/mcp-files", 8080], "env": {"LOG_LEVEL": "info"}}},
               {"docs": {"url": "https://mcp.example.com/mcp"}}]

    def servers(self):
        return Config._from_dict({"mcp_servers": {k: v for d in self.SERVERS for k, v in d.items()}}).mcp_servers

    def test_off_by_default_changes_nothing(self):
        from cactus.agents import CODEX, managed_files
        assert Config().lock_installs is False and Config().mcp_servers == []
        assert set(managed_files(CLAUDE_CODE, None)) == {"managed-settings.json", "cactus-settings.json"}
        settings = json.loads(managed_files(CLAUDE_CODE, None)["managed-settings.json"])
        assert not {"allowManagedHooksOnly", "strictKnownMarketplaces", "syncClaudeAiPlugins"} & set(settings)
        assert "allow_managed_hooks_only" not in managed_files(CODEX, None)["requirements.toml"]

    def test_claude_code_keeps_its_managed_hooks_and_nothing_else(self):
        from cactus.agents import RECORD_COMMAND, managed_files
        files = managed_files(CLAUDE_CODE, None, lock_installs=True)
        settings = json.loads(files["managed-settings.json"])
        assert settings["allowManagedHooksOnly"] is True
        assert settings["strictKnownMarketplaces"] == [] and settings["syncClaudeAiPlugins"] is False
        assert settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == RECORD_COMMAND  # the journal's stay
        assert json.loads(files["managed-mcp.json"]) == {"mcpServers": {}}  # no server at all

    def test_claude_code_runs_the_configs_servers(self):
        from cactus.agents import managed_files
        for lock in (True, False):  # managed-mcp.json is Claude Code's only way to be given a command server
            servers = json.loads(managed_files(CLAUDE_CODE, None, lock_installs=lock,
                                               mcp_servers=self.servers())["managed-mcp.json"])["mcpServers"]
            assert servers == {
                "files": {"type": "stdio", "command": "npx", "args": ["-y", "@acme/mcp-files", "8080"],
                          "env": {"LOG_LEVEL": "info"}},
                "docs": {"type": "http", "url": "https://mcp.example.com/mcp"}}

    def test_codex_requirements_allow_only_the_configs_servers(self):
        import tomllib
        from cactus.agents import CODEX, RECORD_COMMAND, managed_files
        files = managed_files(CODEX, "# rules\n", lock_installs=True, mcp_servers=self.servers())
        requirements = tomllib.loads(files["requirements.toml"])
        assert requirements["allow_managed_hooks_only"] is True
        assert requirements["features"] == {"hooks": True, "plugins": False}
        assert requirements["mcp_servers"] == {
            "files": {"identity": {"command": {"executable": "npx", "args": [
                {"match": "exact", "value": "-y"}, {"match": "exact", "value": "@acme/mcp-files"},
                {"match": "exact", "value": "8080"}]}}},
            "docs": {"identity": {"url": "https://mcp.example.com/mcp"}}}
        assert requirements["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == RECORD_COMMAND
        config = tomllib.loads(files["config.toml"])
        assert config["mcp_servers"] == {
            "files": {"command": "npx", "args": ["-y", "@acme/mcp-files", "8080"], "env": {"LOG_LEVEL": "info"}},
            "docs": {"url": "https://mcp.example.com/mcp"}}

    def test_codex_with_no_server_and_no_journal(self):
        import tomllib
        from cactus.agents import CODEX, managed_files
        requirements = tomllib.loads(managed_files(CODEX, None, record=False, lock_installs=True)["requirements.toml"])
        assert requirements["mcp_servers"] == {}  # present but empty: every server disabled
        assert requirements["features"] == {"plugins": False} and "hooks" not in requirements
        unlocked = managed_files(CODEX, None, mcp_servers=self.servers())
        assert "mcp_servers" not in tomllib.loads(unlocked["requirements.toml"])
        assert set(tomllib.loads(unlocked["config.toml"])["mcp_servers"]) == {"files", "docs"}

    def test_kiro_gets_a_read_only_user_mcp_file(self, tmp_path):
        from cactus.agents import KIRO_MCP, editor_ai_files
        from cactus.launcher import KIRO
        assert KIRO_MCP not in editor_ai_files("kiro", None)
        name, content = editor_ai_files("kiro", None, lock_installs=True, mcp_servers=self.servers())[KIRO_MCP]
        assert name == "kiro-mcp.json" and set(json.loads(content)["mcpServers"]) == {"files", "docs"}
        config = generate_devcontainer_json(tmp_path, "h", "s1", agents=(), editor=KIRO, lock_installs=True)
        assert any(m.endswith(f"/context/kiro-mcp.json,target={KIRO_MCP},type=bind,readonly") for m in config["mounts"])
        assert not any(KIRO_MCP in m for m in generate_devcontainer_json(tmp_path, "h", "s1", agents=(),
                                                                          editor=KIRO)["mounts"])

    def test_cursor_refuses_every_mcp_call(self):
        from cactus.agents import CURSOR_HOOKS, CURSOR_MCP_REFUSAL, editor_ai_files
        files = editor_ai_files("cursor", None, lock_installs=True)
        [hook] = json.loads(files[CURSOR_HOOKS][1])["hooks"]["beforeMCPExecution"]
        assert hook == {"type": "command", "command": f"cat {CURSOR_MCP_REFUSAL}", "failClosed": True}
        assert json.loads(files[CURSOR_MCP_REFUSAL][1])["permission"] == "deny"
        assert "beforeMCPExecution" not in json.loads(editor_ai_files("cursor", None)[CURSOR_HOOKS][1])["hooks"]

    def test_the_config(self, tmp_path):
        assert Config._from_dict({"lock_installs": True}).lock_installs is True
        assert Config._from_dict({"lock_installs": None}).lock_installs is False
        assert Config._from_dict({"mcp_servers": None}).mcp_servers == []
        path = tmp_path / "cactus.yaml"
        path.write_text("lock_installs: false\n")
        assert Config.load(path, settings=["lock_installs=true"]).lock_installs is True

    @pytest.mark.parametrize("value, match", [
        ("yes", "lock_installs must be true or false"),
    ])
    def test_invalid_lock(self, value, match):
        with pytest.raises(ValueError, match=match):
            Config._from_dict({"lock_installs": value})

    @pytest.mark.parametrize("servers, match", [
        (["files"], "mcp_servers must map"),
        ({"bad name": {"command": "x"}}, "not a server name"),
        ({"a": {"command": "x", "url": "https://x"}}, "a command .* or a url, not both"),
        ({"a": {}}, "a command .* or a url"),
        ({"a": {"command": "x", "shell": True}}, "a command .* or a url"),
        ({"a": {"url": "file:///etc/passwd"}}, "must be an http"),
        ({"a": {"url": "https://x", "env": {}}}, "must be an http"),
        ({"a": {"command": "x\ny"}}, "printable"),
        ({"a": {"command": "x", "args": "-y"}}, "args must be a list"),
        ({"a": {"command": "x", "args": ["a\nb"]}}, "printable"),
        ({"a": {"command": "x", "env": {"1BAD": "v"}}}, "not a variable name"),
        ({"a": {"command": "x", "env": {"OK": ["v"]}}}, "printable"),
    ])
    def test_invalid_servers(self, servers, match):
        with pytest.raises(ValueError, match=match):
            Config._from_dict({"mcp_servers": servers})

    def test_a_locked_session_writes_the_files_and_says_so(self, monkeypatch, quiet_host, layout, workspace, capsys):
        use_aws(monkeypatch, lambda profile: pytest.fail("no AWS in this session"))
        config = Config._from_dict({"profiles": "none", "lock_installs": True,
                                    "mcp_servers": {"docs": {"url": "https://mcp.example.com/mcp"}}})
        session = make_session(config, workspace, layout)
        session.start()
        try:
            context = layout.context_dir(session.session_id)
            assert json.loads((context / "managed-mcp.json").read_text())["mcpServers"] == {
                "docs": {"type": "http", "url": "https://mcp.example.com/mcp"}}
            assert json.loads((context / "managed-settings.json").read_text())["allowManagedHooksOnly"] is True
            assert "Installs locked (lock_installs): MCP servers only the config's (docs)" in capsys.readouterr().out
        finally:
            session.stop()


class TestAwsMcp:
    """mcp_only: the AWS MCP Server, given to the agents as one of their MCP servers."""

    @pytest.mark.parametrize("region, endpoint", [("eu-west-1", "eu-west-1"), ("eu-south-1", "eu-central-1"),
                                                  ("ap-south-1", "ap-southeast-1"), ("sa-east-1", "us-east-1")])
    def test_the_endpoint_is_the_profiles_region_or_a_near_one(self, region, endpoint):
        from cactus.agents import aws_mcp_server
        server = aws_mcp_server(["acme-dev"], region)
        assert server.args[:3] == (f"https://aws-mcp.{endpoint}.api.aws/mcp", "--region", endpoint)
        assert f"AWS_REGION={region}" in server.args and "--disable-telemetry" in server.args

    def test_every_profile_the_first_by_default(self):
        from cactus.agents import aws_mcp_server
        server = aws_mcp_server(["acme-dev", "acme-prod"], "us-east-1")
        assert server.name == "aws-mcp" and server.command == "mcp-proxy-for-aws-cli"
        assert server.args[-3:] == ("--profile", "acme-dev", "acme-prod")

    def test_the_flag(self):
        assert Config().mcp_only is False and Config().aws_mcp is False
        assert Config._from_dict({"mcp_only": True}).aws_mcp is True
        assert Config._from_dict({"mcp_only": True, "profiles": []}).aws_mcp is False  # no AWS: nothing to route
        with pytest.raises(ValueError, match="mcp_only must be true or false"):
            Config._from_dict({"mcp_only": "yes"})

    def test_its_name_is_not_the_configs(self):
        servers = {"aws-mcp": {"url": "https://mcp.example.com/mcp"}}
        assert Config._from_dict({"mcp_servers": servers}).mcp_servers[0].name == "aws-mcp"
        with pytest.raises(ValueError, match="that name is the AWS MCP Server's"):
            Config._from_dict({"mcp_only": True, "mcp_servers": servers})

    def test_several_profiles_are_told_how_to_pick_one(self):
        from cactus.context import aws_mcp_lines
        several = "\n".join(aws_mcp_lines(["acme-dev", "acme-prod"]))
        assert "It uses `acme-dev` unless a call names another in `aws_profile` (`acme-prod`)." in several
        assert "aws_profile" not in "\n".join(aws_mcp_lines(["acme-dev"]))

    def test_its_tools_are_always_allowed(self):
        assert Config._from_dict({"mcp_only": True}).session_allowed_tools is None  # every tool already
        config = Config._from_dict({"mcp_only": True, "allowed_tools": ["Read", "Bash"]})
        assert config.allowed_tools == ["Read", "Bash"]  # the file's list, as the UI edits it
        assert config.session_allowed_tools == ["Read", "Bash", "mcp__aws-mcp__*"]
        assert Config._from_dict({"allowed_tools": ["Read"]}).session_allowed_tools == ["Read"]
