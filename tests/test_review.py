"""AI review of a permission request against the user's own request (src/cactus/review.py)."""

import json
import os

import pytest

from cactus.analyzer import AnalysisError
from cactus.permissions import parse_request
from cactus.review import build_evidence, describe_review, run_review, validate_review

GOOD = {"risk": "medium", "coherence": "partially_coherent", "user_request": "deploy the site",
        "summary": "Needed, but wider than the task.", "issues": ["s3:* instead of s3:PutObject"],
        "narrower_alternative": "s3:PutObject on the site bucket", "deep_review": "", "prompt_injection": []}

REQUEST = {"profile": "dev", "reason": "upload the site", "expected_calls": ["aws s3 sync . s3://site"],
           "statements": [{"Effect": "Allow", "Action": ["s3:*"], "Resource": "*"}]}


class TestEvidence:
    def test_the_user_messages_are_there_next_to_the_request(self):
        request = parse_request("7", REQUEST, ["dev"])
        chat = {"requests": ["deploy the site to the dev bucket"],
                "messages": [{"time": "t", "role": "user", "text": "deploy"},
                             {"time": "t", "role": "tool_use", "text": "Bash: aws s3 ls"},
                             {"time": "t", "role": "tool_result", "text": "secret output"}]}
        evidence = build_evidence(request, ["wildcard"], {"account": "1"}, chat)
        assert evidence["user_messages"] == ["deploy the site to the dev bucket"]
        assert evidence["request"]["statements"][0]["Action"] == ["s3:*"]
        # the agent's own calls, not what the tools returned
        assert [m["role"] for m in evidence["recent_agent_activity"]] == ["tool_use"]


class TestValidation:
    def test_good_review(self):
        validate_review(GOOD)

    @pytest.mark.parametrize("change", [{"risk": "none"}, {"coherence": "yes"}, {"issues": "x"}, {"extra": 1}])
    def test_bad_review(self, change):
        with pytest.raises(AnalysisError):
            validate_review({**GOOD, **change})

    def test_description_is_short_and_printable(self):
        lines = describe_review({**GOOD, "summary": "ok\x1b[2J"})
        assert lines[0] == "AI review: risk MEDIUM, partially coherent with the user's request"
        assert "\x1b" not in "".join(lines)
        assert not any(line.strip().startswith("in depth") for line in lines)  # empty deep review: not shown


class TestRun:
    def test_runs_the_review_prompt_in_the_sandbox_and_cleans_up(self, tmp_path):
        token = tmp_path / "tok"
        token.write_text("sk-ant-api03-k")
        os.chmod(token, 0o600)
        seen = {}

        def runner(command, env, timeout):
            import subprocess
            seen["command"], seen["timeout"] = command, timeout
            seen["prompt"] = (tmp_path / "work" / "prompt.txt").read_text()
            envelope = {"type": "result", "is_error": False, "result": "", "structured_output": GOOD}
            return subprocess.CompletedProcess(command, 0, json.dumps(envelope), "")

        review = run_review({"request": {"reason": "x"}}, tmp_path / "work", "img", token, runner=runner)
        assert review == GOOD
        assert "permission request" in seen["prompt"] and "<evidence-" in seen["prompt"]
        system = seen["command"][seen["command"].index("--system-prompt") + 1]
        assert "asking its user for an extra AWS permission" in system
        assert seen["timeout"] <= 300
        assert not (tmp_path / "work").exists()
