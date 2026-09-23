"""The agent in the container and how it signs in (src/agents.py): login by default, or Bedrock."""

import json

import pytest

from cactus.agents import AGENT_AUTH_MOUNT, BEDROCK_POLICY, CLAUDE_CODE, managed_settings
from cactus.config import Config
from cactus.devcontainer import generate_devcontainer_json
from cactus.session import load_metadata

from .conftest import stubbed_sts
from .test_session import make_session, quiet_host, use_aws, workspace  # noqa: F401 (fixtures)


class TestConfig:
    def test_login_is_the_default(self):
        assert Config().auth.mode == "login" and not Config().auth.bedrock
        assert Config._from_dict({"auth": "login"}).auth.mode == "login"

    def test_bedrock_needs_a_profile(self):
        auth = Config._from_dict({"auth": {"mode": "bedrock", "profile": "ai", "region": "eu-west-1",
                                           "model": "eu.anthropic.claude-sonnet-4-6"}}).auth
        assert auth.bedrock and auth.profile == "ai" and auth.model == "eu.anthropic.claude-sonnet-4-6"
        with pytest.raises(ValueError, match="needs auth.profile"):
            Config._from_dict({"auth": "bedrock"})

    @pytest.mark.parametrize("value, match", [
        ({"mode": "vertex"}, "auth.mode"),
        ({"mode": "login", "profile": "x"}, "bedrock only"),
        ({"mode": "bedrock", "profile": "../x"}, "auth.profile"),
        ({"mode": "bedrock", "profile": "x", "token": "t"}, "unknown keys"),
    ])
    def test_invalid(self, value, match):
        with pytest.raises(ValueError, match=match):
            Config._from_dict({"auth": value})


class TestContainer:
    def test_managed_settings_point_claude_code_at_the_mounted_file(self):
        settings = json.loads(managed_settings("eu-west-1", "eu.anthropic.claude-sonnet-4-6"))
        assert settings["env"] == {"CLAUDE_CODE_USE_BEDROCK": "1", "AWS_REGION": "eu-west-1",
                                   "ANTHROPIC_MODEL": "eu.anthropic.claude-sonnet-4-6"}
        assert settings["awsCredentialExport"] == f"cat {AGENT_AUTH_MOUNT}/bedrock.json"

    def test_bedrock_mounts_settings_and_credentials_read_only_and_skips_the_login_prompt(self, tmp_path):
        config = generate_devcontainer_json(tmp_path, "h", "s", ask_access=False, bedrock=True)
        mounts = config["mounts"]
        assert any(m.endswith(f"target={CLAUDE_CODE.managed_dir},type=bind,readonly") for m in mounts)
        assert any(m.endswith(f"target={AGENT_AUTH_MOUNT},type=bind,readonly") for m in mounts)
        assert not any("cactus-perm" in m for m in mounts)  # ask_access is off: no request channel
        assert config["customizations"]["vscode"]["settings"] == {"claudeCode.disableLoginPrompt": True}

    def test_login_mode_mounts_neither(self, tmp_path):
        config = generate_devcontainer_json(tmp_path, "h", "s", ask_access=False)
        assert not any(AGENT_AUTH_MOUNT in m or CLAUDE_CODE.managed_dir in m for m in config["mounts"])
        assert "settings" not in config["customizations"]["vscode"]

    def test_the_bedrock_policy_only_invokes_claude_and_subscribes_through_bedrock(self):
        invoke, subscribe = BEDROCK_POLICY["Statement"]
        assert all(a.startswith("bedrock:") for a in invoke["Action"])
        assert not [a for a in invoke["Action"] if "*" in a]
        assert all("anthropic.claude" in r for r in invoke["Resource"] if "application-inference-profile" not in r)
        assert subscribe["Condition"] == {"StringEquals": {"aws:CalledViaLast": "bedrock.amazonaws.com"}}
        assert "aws-marketplace:Subscribe" in subscribe["Action"]


class TestNovaAnalyses:
    """auth bedrock: the report and the review run on the cheapest Nova model that does the job."""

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
        assert inference_profile(REPORT_MODEL, "us-east-1") == "us.amazon.nova-lite-v1:0"
        assert inference_profile(REVIEW_MODEL, "ap-southeast-2").startswith("apac.")

    def test_review_on_nova_micro_with_the_sandbox_prompt_and_schema(self):
        from cactus.review import run_review_on_bedrock
        client = self.Client(self.REVIEW)
        assert run_review_on_bedrock({"request": {"reason": "x"}}, client, "eu-central-1") == self.REVIEW
        [call] = client.calls
        assert call["modelId"] == "eu.amazon.nova-micro-v1:0"
        assert "toolConfig" not in call  # tool-less: it can only answer
        system = call["system"][0]["text"]
        assert "asking its user for an extra AWS permission" in system and '"coherence"' in system
        assert "<evidence-" in call["messages"][0]["content"][0]["text"]

    def test_an_answer_off_the_schema_is_refused(self):
        from cactus.bedrock import BedrockError
        from cactus.review import run_review_on_bedrock
        with pytest.raises(BedrockError, match="not as asked"):
            run_review_on_bedrock({}, self.Client({**self.REVIEW, "risk": "fine"}), "us-east-1")

    def test_report_on_nova_lite(self, monkeypatch):
        from cactus import bedrock, report
        client = self.Client("{}")
        monkeypatch.setattr(bedrock, "auth_client", lambda config: (client, "us-west-2"))
        config = Config._from_dict({"auth": {"mode": "bedrock", "profile": "ai"}})
        from cactus.analyzer import AnalysisError
        with pytest.raises(AnalysisError, match="not as asked"):  # "{}" is not a report
            report._analyse_on_bedrock("<evidence-1>{}</evidence-1>", config)
        assert client.calls[0]["modelId"] == "us.amazon.nova-lite-v1:0"


class TestSession:
    def test_bedrock_session(self, monkeypatch, quiet_host, layout, workspace):
        """Invoke-only credentials for Claude Code, apart from the session's AWS access; no claude.ai login copied."""
        aws, _ = stubbed_sts()
        bedrock, _ = stubbed_sts(account="999999999999")
        use_aws(monkeypatch, lambda profile: {"sts": bedrock if profile == "ai" else aws})
        (layout.claude_auth).mkdir(parents=True, exist_ok=True)
        (layout.claude_auth / ".credentials.json").write_text('{"claudeAiOauth": {"accessToken": "t", "expiresAt": 1}}')

        config = Config._from_dict({"auth": {"mode": "bedrock", "profile": "ai", "region": "us-west-2"}})
        session = make_session(config, workspace, layout)
        session.start()
        try:
            auth_file = layout.agent_auth_dir(session.session_id) / "bedrock.json"
            assert json.loads(auth_file.read_text())["AccessKeyId"] == "ASIAEXAMPLE000000"
            settings = json.loads((layout.context_dir(session.session_id) / "managed-settings.json").read_text())
            assert settings["env"]["AWS_REGION"] == "us-west-2"
            inline = json.loads(session._agent_state.params.inline_policy)
            assert inline["Statement"][0]["Action"][0] == "bedrock:InvokeModel"
            assert session._agent_state.params.role_arn == "arn:aws:iam::999999999999:role/CactusAgentRole"
            meta = load_metadata(session.session_dir)
            assert meta.agent_auth["mode"] == "bedrock" and len(meta.agent_auth["access_keys"]) == 1
            assert list(meta.access_keys) == ["default"] and len(meta.access_key_ids) == 1  # the session's own only
            assert not (layout.claude_data_dir(session.ws_hash) / ".credentials.json").exists()
        finally:
            session.stop()
        assert not auth_file.exists()
