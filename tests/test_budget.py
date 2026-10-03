"""The session budget: tokens from the journal, the AWS estimate from the monitor, alerts and enforcement."""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from cactus.agents import CLAUDE_CODE, CODEX
from cactus.analyzer import AnalysisError
from cactus.budget import (AGENT_FILE, BUDGET_FILE, BudgetWatch, TokenCounter, WindowCost, aws_estimate,
                           claude_usage, codex_usage, context_lines, format_tokens, load_usage)
from cactus.config import Config, Layout
from cactus.context import render_context
from cactus.monitor import Monitor, cost_files, validate_review
from cactus.notify import read_notifications
from cactus.session import SessionMetadata

from .conftest import requires_posix

START = datetime(2026, 9, 1, 10, 0, tzinfo=timezone.utc)


def claude_line(message_id, input_tokens=10, output=5, cache_write=0, cache_read=0, kind="assistant"):
    return json.dumps({"type": kind, "requestId": "req", "message": {"id": message_id, "usage": {
        "input_tokens": input_tokens, "output_tokens": output, "cache_creation_input_tokens": cache_write,
        "cache_read_input_tokens": cache_read}}})


def codex_line(total, last, cached_total=0, cached_last=0):
    usage = lambda n, c: {"input_tokens": n, "cached_input_tokens": c, "output_tokens": 0, "total_tokens": n}  # noqa: E731
    return json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": {
        "total_token_usage": usage(total, cached_total), "last_token_usage": usage(last, cached_last)}}})


def append(path, *lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write("".join(line + "\n" for line in lines))


class FakeSession:
    def __init__(self, tmp_path, budget=None, analysis=None, ask_access=True, profiles=None):
        data = {"budget": budget or {}, "ask_access": ask_access}
        if analysis:
            data["analysis"] = analysis
        if profiles is not None:
            data["profiles"] = profiles
        self.config = Config._from_dict(data)
        self.layout = Layout(tmp_path / ".cactus")
        self.session_id = "cactus-0123456789abcdef"
        self.workspace_path = str(tmp_path / "ws")
        self.session_dir = self.layout.session_dir(self.session_id)
        self.session_dir.mkdir(parents=True)
        self.layout.context_dir(self.session_id).mkdir()
        self.home = tmp_path / "journal"
        self.metadata = SessionMetadata(session_id=self.session_id, start_time=START.isoformat())
        self.stopped = 0
        self.revoked = 0

    def chat_sources(self):
        return [(self.home, CLAUDE_CODE)]

    def request_stop(self):
        self.stopped += 1

    def revoke_credentials(self):
        self.revoked += 1
        return []


@pytest.fixture
def world(tmp_path):
    def make(**kwargs):
        session = FakeSession(tmp_path, **kwargs)
        alerts = []
        watch = BudgetWatch(session, alerts.append)
        session.budget = watch
        return SimpleNamespace(session=session, watch=watch, alerts=alerts,
                               transcript=session.home / "projects" / "ws" / "chat.jsonl")
    return make


class TestTokens:
    def test_the_last_line_of_each_message_counts_and_cache_reads_are_apart(self):
        record = json.loads(claude_line("m1", input_tokens=3, output=7, cache_write=100, cache_read=5000))
        assert claude_usage(record) == ("m1", 110, 5000)
        assert claude_usage({"type": "user", "message": {"usage": {}}}) is None

    def test_counted_incrementally_one_message_once(self, tmp_path):
        transcript = tmp_path / "projects" / "ws" / "chat.jsonl"
        counter = TokenCounter([(tmp_path, CLAUDE_CODE)])
        # Claude Code writes a line per content block, the same message id on each.
        append(transcript, claude_line("m1", output=1), claude_line("m1", output=5))
        assert counter.update()["used"] == 15
        append(transcript, claude_line("m2", input_tokens=20, output=0, cache_read=900), '{"broken')
        used = counter.update()
        assert used["used"] == 35 and used["cache_read"] == 900 and used["by_agent"] == {"claude-code": 35}

    def test_a_partial_line_waits_for_its_end(self, tmp_path):
        transcript = tmp_path / "projects" / "ws" / "chat.jsonl"
        transcript.parent.mkdir(parents=True)
        line = claude_line("m1")
        transcript.write_text(line[:20], encoding="utf-8")
        counter = TokenCounter([(tmp_path, CLAUDE_CODE)])
        assert counter.update()["used"] == 0
        transcript.write_text(line + "\n", encoding="utf-8")
        assert counter.update()["used"] == 15

    def test_subagents_count_too(self, tmp_path):
        append(tmp_path / "projects" / "ws" / "s1" / "subagents" / "a.jsonl", claude_line("m9", 1, 1))
        assert TokenCounter([(tmp_path, CLAUDE_CODE)]).update()["used"] == 2

    def test_codex_counts_only_this_session_of_a_resumed_thread(self, tmp_path):
        rollout = tmp_path / "sessions" / "2026" / "09" / "01" / "rollout-x.jsonl"
        # The thread had used 1000 input tokens (390 cached) before this session: its first event here adds 50.
        append(rollout, codex_line(1050, 50, cached_total=400, cached_last=10), codex_line(1050, 50),
               codex_line(1200, 150, cached_total=500, cached_last=100))
        used = TokenCounter([(tmp_path, CODEX)]).update()
        # This session: 200 input tokens, 110 of them cached.
        assert used["used"] == 90 and used["cache_read"] == 110

    def test_codex_input_minus_cached_plus_output(self):
        record = {"type": "event_msg", "payload": {"type": "token_count", "info": {
            "total_token_usage": {"input_tokens": 100, "cached_input_tokens": 60, "output_tokens": 7},
            "last_token_usage": None}}}
        assert codex_usage(record) == ((47, 60), (0, 0))
        assert codex_usage({"type": "event_msg", "payload": {"type": "token_count", "info": None}}) is None

    @requires_posix  # a symlink needs a privilege on Windows
    def test_a_symlink_is_never_followed(self, tmp_path):
        outside = tmp_path / "outside.jsonl"
        append(outside, claude_line("m1"))
        (tmp_path / "home" / "projects" / "ws").mkdir(parents=True)
        (tmp_path / "home" / "projects" / "ws" / "chat.jsonl").symlink_to(outside)
        assert TokenCounter([(tmp_path / "home", CLAUDE_CODE)]).update()["used"] == 0


class TestAwsEstimate:
    def test_one_off_costs_and_hours_of_what_runs(self):
        windows = [WindowCost(START, 1.0, 2.0), WindowCost(START + timedelta(hours=1), 0.5, -1.0)]
        # 1 + 2/h for an hour + 0.5, then 1/h for two hours.
        assert aws_estimate(windows, START + timedelta(hours=3)) == (5.5, 1.0)

    def test_the_rate_never_goes_below_zero(self):
        assert aws_estimate([WindowCost(START, 0, -5)], START + timedelta(hours=2)) == (0, 0)

    def test_what_the_model_says_is_bounded(self):
        window = WindowCost.from_review(START, {"one_time_usd": -3, "hourly_usd": 1e9, "basis": "x\x07y"})
        assert window.one_time == 0 and window.hourly == 10_000 and window.basis == "x y"

    def test_the_review_schema_with_a_cost(self):
        review = {"anomaly": False, "severity": "none", "summary": "", "findings": [], "prompt_injection": [],
                  "aws_cost": {"one_time_usd": 0, "hourly_usd": 0.1, "basis": "t3.micro"}}
        validate_review(review, with_cost=True)
        with pytest.raises(AnalysisError):
            validate_review(review)  # without a budget the key is not expected
        with pytest.raises(AnalysisError, match="must be a number"):
            validate_review({**review, "aws_cost": {"one_time_usd": "1", "hourly_usd": 0, "basis": ""}},
                            with_cost=True)

    def test_the_cost_prompt_and_schema(self, tmp_path):
        prompt, schema = cost_files(tmp_path)
        assert "aws_cost" in json.loads(schema.read_text())["required"]
        assert "## AWS cost" in prompt.read_text() and "`aws_cost` (above), `anomaly`" in prompt.read_text()


class TestWatch:
    def test_no_alert_within_the_budget(self, world):
        w = world(budget={"agent_tokens": 100})
        append(w.transcript, claude_line("m1"))
        usage = w.watch.check(START)
        assert usage["agent_tokens"]["used"] == 15 and w.alerts == [] and w.session.stopped == 0
        assert load_usage(w.session.session_dir)["agent_tokens"]["budget"] == 100

    def test_over_the_token_budget_the_user_is_told_once(self, world):
        w = world(budget={"agent_tokens": 20})
        append(w.transcript, claude_line("m1"), claude_line("m2"))
        w.watch.check(START)
        w.watch.check(START + timedelta(minutes=1))
        assert len(w.alerts) == 1 and w.alerts[0].kind == "budget" and w.alerts[0].actions == ["stop"]
        assert w.session.stopped == 0  # not enforced: the user decides
        assert read_notifications(w.session.layout.notifications)[0]["actions"] == ["stop"]
        assert load_usage(w.session.session_dir)["exceeded"]["agent_tokens"] == START.isoformat(timespec="seconds")

    def test_enforced_the_session_stops(self, world):
        w = world(budget={"agent_tokens": 20, "enforce": True})
        append(w.transcript, claude_line("m1"), claude_line("m2"))
        w.watch.check(START)
        assert w.session.stopped == 1 and w.alerts[0].actions == []
        assert "being stopped" in w.alerts[0].reasons[-1]
        assert load_usage(w.session.session_dir)["actions"]

    def test_the_aws_budget_needs_live_monitoring(self, world):
        w = world(budget={"aws_usd": 1})
        assert not w.watch.aws_checked
        w.watch.add_cost(START, {"one_time_usd": 5, "hourly_usd": 0, "basis": ""})
        assert w.alerts == []

    def test_over_the_aws_budget_enforced_the_credentials_go(self, world):
        w = world(budget={"aws_usd": 1, "enforce": True}, analysis={"monitor_minutes": 5})
        assert w.watch.aws_checked
        w.watch.add_cost(START, {"one_time_usd": 0, "hourly_usd": 0.6, "basis": "an instance"})
        assert w.watch.check(START + timedelta(hours=1))["aws_usd"]["estimate"] == pytest.approx(0.6)
        assert w.alerts == []
        w.watch.check(START + timedelta(hours=2))
        assert w.session.revoked == 1 and w.alerts[0].actions == ["stop"]

    def test_over_the_aws_budget_the_user_may_revoke_or_stop(self, world):
        w = world(budget={"aws_usd": 1}, analysis={"monitor_minutes": 5})
        w.watch.add_cost(START, {"one_time_usd": 2, "hourly_usd": 0, "basis": "a domain"})
        assert w.alerts[0].actions == ["revoke", "stop"] and w.session.revoked == 0

    def test_nothing_is_done_after_the_stop(self, world):
        w = world(budget={"agent_tokens": 1, "enforce": True})
        append(w.transcript, claude_line("m1"))
        w.watch.stop()
        w.watch.final()
        assert w.session.stopped == 0 and load_usage(w.session.session_dir)["agent_tokens"]["used"] == 15

    def test_the_agent_can_read_what_is_left(self, world):
        w = world(budget={"agent_tokens": 100})
        append(w.transcript, claude_line("m1"))
        w.watch.check(START)
        text = (w.session.layout.context_dir(w.session.session_id) / AGENT_FILE).read_text()
        assert "15 used of 100 (85 left)" in text

    def test_nothing_for_the_agent_without_ask_access(self, world):
        w = world(budget={"agent_tokens": 100}, ask_access=False)
        w.watch.check(START)
        assert not (w.session.layout.context_dir(w.session.session_id) / AGENT_FILE).exists()
        assert (w.session.session_dir / BUDGET_FILE).exists()


class TestMonitorCost:
    def test_the_window_cost_goes_to_the_budget(self, world):
        w = world(budget={"aws_usd": 10}, analysis={"monitor_minutes": 5})
        cost = {"one_time_usd": 0.25, "hourly_usd": 0, "basis": "PutObject"}
        seen = {}

        def reviewer(prompt, index):
            seen["prompt"] = prompt
            return {"anomaly": False, "severity": "none", "summary": "ok", "findings": [], "prompt_injection": [],
                    "aws_cost": cost}, "haiku"

        event = {"event_id": "e1", "time": START.isoformat(), "profile": "default", "region": "eu-west-1",
                 "source": "s3.amazonaws.com", "name": "PutObject", "read_only": False, "error_code": "",
                 "error_message": "", "access_key_id": "ASIA1", "resources": [], "request_parameters": "",
                 "user_agent": "", "session_name": "claude-x", "source_identity": "", "is_session_event": True}
        w.session.metadata.access_key_ids = ["ASIA1"]
        monitor = Monitor(w.session, 5, lambda a: None, reviewer=reviewer,
                          collect_events=lambda meta, now=None, include_read=False: ([event], [], {}))
        assert monitor.with_cost and monitor.schema_file.parent.name == "monitor-cost"
        record = monitor.tick(START + timedelta(minutes=5))
        assert record["aws_cost"]["one_time_usd"] == 0.25
        assert '"aws_cost_by_host": {"priced": [], "not_priced_event_ids": []}' in seen["prompt"]
        assert load_usage(w.session.session_dir)["aws_usd"]["estimate"] == 0.25


class TestContext:
    def test_the_agent_is_told_its_budget(self):
        budget = Config._from_dict({"budget": {"agent_tokens": 2_000_000, "aws_usd": 20}}).budget
        text = "\n".join(context_lines(budget, [CLAUDE_CODE], 10, aws=True))
        assert "**2M**" in text and "**$20.00**" in text and "every 10 minutes" in text
        assert "/etc/claude-code/cactus-budget.txt" in text and "alerted" in text

    def test_no_aws_line_without_monitoring(self):
        budget = Config._from_dict({"budget": {"aws_usd": 20}}).budget
        assert context_lines(budget, [CLAUDE_CODE], 0, aws=True) == []

    def test_enforced_the_agent_knows_it_will_be_stopped(self):
        budget = Config._from_dict({"budget": {"agent_tokens": 1000, "enforce": True}}).budget
        assert "the session is stopped" in "\n".join(context_lines(budget, [CODEX], 0, aws=False))

    def test_in_the_managed_instructions(self):
        text = render_context("cactus-x", [], budget=["## Budget", "", "- tokens", ""])
        assert "## Budget" in text and text.index("## Budget") < text.index("## Git and network")

    def test_format_tokens(self):
        assert (format_tokens(999), format_tokens(1500), format_tokens(2_000_000)) == ("999", "1.5k", "2M")


class TestConfig:
    def test_none_by_default(self):
        budget = Config().budget
        assert (budget.agent_tokens, budget.aws_usd, budget.enforce, budget.enabled) == (None, None, False, False)

    @pytest.mark.parametrize("value, match", [
        ({"agent_tokens": 0}, "agent_tokens must be"),
        ({"agent_tokens": True}, "agent_tokens must be"),
        ({"aws_usd": -1}, "aws_usd must be"),
        ({"aws_usd": "5"}, "aws_usd must be"),
        ({"enforce": "yes"}, "enforce must be"),
        ({"tokens": 5}, "unknown keys"),
        ("5", "must be a mapping"),
    ])
    def test_invalid(self, value, match):
        with pytest.raises(ValueError, match=match):
            Config._from_dict({"budget": value})

    def test_flags_for_one_session_keep_the_file_s_other_keys(self, tmp_path):
        from cactus.cli import budget_overrides

        path = tmp_path / "cactus.yaml"
        path.write_text("budget: {agent_tokens: 1000, enforce: true}\n")
        config = Config.load(path, cli_overrides={"budget": budget_overrides(None, 12.5)})
        assert (config.budget.agent_tokens, config.budget.aws_usd, config.budget.enforce) == (1000, 12.5, True)
        config = Config.load(path, cli_overrides={"budget": budget_overrides(0, None)})
        assert config.budget.agent_tokens is None  # 0: no budget for this session

    def test_set_works_too(self):
        config = Config.load(settings=["budget.aws_usd=3"])
        assert config.budget.aws_usd == 3.0

    def test_assistant_on_by_default(self):
        assert Config().assistant is True
        assert Config._from_dict({"assistant": False}).assistant is False
        with pytest.raises(ValueError, match="assistant must be"):
            Config._from_dict({"assistant": "no"})
