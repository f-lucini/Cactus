"""The agents' usage limits: seen in the journal, told, and resumed when they reset (limits.py)."""

import json
import subprocess
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from cactus.agents import CLAUDE_CODE, CODEX
from cactus.config import Config, Layout, parse_resume
from cactus.limits import (RESUME_MARGIN, UNKNOWN_RESET_WAIT, LimitHit, LimitScanner, LimitWatch, claude_hit,
                           codex_hit, codex_window_reset, load_state, looks_like_limit, parse_when, reset_from_text,
                           take_request, text_hit, write_request, Request)
from cactus.notify import read_notifications

NOW = datetime(2026, 10, 19, 12, 0, tzinfo=timezone.utc)  # 14:00 in Rome
ROME = ZoneInfo("Europe/Rome")
THREAD = "0f9e8d7c-6b5a-4321-8765-0123456789ab"


def claude_limit(text="You've hit your session limit · resets 4:50pm (Europe/Rome)", resets=None, kind="five_hour",
                 when="2026-10-19T12:00:00.000Z"):
    record = {"type": "assistant", "isApiErrorMessage": True, "error": "rate_limit", "apiErrorStatus": 429,
              "sessionId": THREAD, "timestamp": when,
              "message": {"model": "<synthetic>", "role": "assistant", "content": [{"type": "text", "text": text}]}}
    if resets is not None:
        record["quotaLimits"] = {"status": "rejected", "resetsAt": resets, "rateLimitType": kind}
    return record


def codex_tokens(used=100.0, resets=None, when="2026-10-19T11:59:00Z"):
    return {"type": "event_msg", "timestamp": when, "payload": {"type": "token_count", "rate_limits": {
        "primary": {"used_percent": used, "window_minutes": 300, "resets_at": resets},
        "secondary": {"used_percent": 20.0, "window_minutes": 10080, "resets_at": resets}}}}


def codex_error(text="You’ve hit your usage limit. Try again at 3:05 PM.", info="usage_limit_exceeded"):
    return {"type": "event_msg", "timestamp": "2026-10-19T12:00:00Z",
            "payload": {"type": "error", "message": text, "codex_error_info": info}}


def append(path, *records):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write("".join(json.dumps(r) + "\n" for r in records))


# --- reading the agents' words ---------------------------------------------------------------


def test_claude_time_of_day_in_its_own_zone():
    at = reset_from_text("You've hit your session limit · resets 4:50pm (Europe/Rome)", NOW)
    assert at == datetime(2026, 10, 19, 14, 50, tzinfo=timezone.utc)


def test_claude_date_and_hour():
    at = reset_from_text("You've hit your weekly limit · resets Oct 21, 9pm (Europe/Rome)", NOW)
    assert at == datetime(2026, 10, 21, 19, 0, tzinfo=timezone.utc)


def test_a_time_already_past_today_is_tomorrow():
    at = reset_from_text("resets 1:50am (Europe/Rome)", NOW)
    assert at == datetime(2026, 10, 19, 23, 50, tzinfo=timezone.utc)


def test_no_zone_named_takes_the_given_one():
    assert reset_from_text("5-hour limit reached ∙ resets 3pm", NOW, ROME) == datetime(2026, 10, 19, 13, 0,
                                                                                        tzinfo=timezone.utc)


def test_the_older_epoch_form():
    assert reset_from_text("Claude AI usage limit reached|1790946000", NOW) is None  # far past: not believed
    epoch = int((NOW + timedelta(hours=2)).timestamp())
    assert reset_from_text(f"Claude AI usage limit reached|{epoch}", NOW) == NOW + timedelta(hours=2)


def test_codex_try_again_at():
    assert reset_from_text("You’ve hit your usage limit. Try again at 3:05 PM.", NOW, ROME) == \
        datetime(2026, 10, 19, 13, 5, tzinfo=timezone.utc)
    assert reset_from_text("You’ve hit your usage limit. Try again at Oct 22nd, 2026 3:05 PM.", NOW, ROME) == \
        datetime(2026, 10, 22, 13, 5, tzinfo=timezone.utc)


def test_a_reset_too_far_away_is_not_believed():
    assert reset_from_text("resets Dec 25, 9pm (Europe/Rome)", NOW) is None
    with pytest.raises(ValueError):
        parse_when("2027-01-01T00:00", NOW, ROME)


def test_other_errors_are_not_limits():
    assert not looks_like_limit("API Error: Can't reach the API server")
    assert not looks_like_limit("Failed to authenticate. API Error: 401")
    assert looks_like_limit("You've hit your weekly limit · resets Oct 19, 9pm (Europe/Rome)")
    assert looks_like_limit("You’ve hit your usage limit. Upgrade to Plus")


def test_claude_record_prefers_its_epoch():
    resets = int((NOW + timedelta(hours=3)).timestamp())
    hit = claude_hit(claude_limit(resets=resets), NOW)
    assert hit.resets_at == NOW + timedelta(hours=3)
    assert hit.kind == "session" and hit.thread_id == THREAD and hit.agent == "claude-code"
    assert hit.resume_at(NOW) == NOW + timedelta(hours=3) + RESUME_MARGIN


def test_claude_throttling_without_a_quota_is_not_a_limit():
    record = claude_limit(text="API Error: 429 rate limited, retrying")
    assert claude_hit(record, NOW) is None
    assert claude_hit({**record, "isApiErrorMessage": False}, NOW) is None


def test_codex_error_with_its_rate_limits():
    resets = int((NOW + timedelta(hours=1)).timestamp())
    reset = codex_window_reset(codex_tokens(resets=resets), NOW)
    assert reset == NOW + timedelta(hours=1)
    hit = codex_hit(codex_error(text="You’ve hit your usage limit."), reset, THREAD, NOW)
    assert hit.resets_at == reset and hit.thread_id == THREAD
    assert codex_hit(codex_error(text="stream disconnected", info="other"), reset, THREAD, NOW) is None
    assert codex_window_reset(codex_tokens(used=50.0, resets=resets), NOW) is None


def test_unknown_reset_waits_a_while():
    hit = text_hit("codex", "You’ve hit your usage limit. Try again later.", now=NOW)
    assert hit.resets_at is None
    assert hit.resume_at(NOW) == NOW + UNKNOWN_RESET_WAIT
    assert text_hit("codex", "some other failure", now=NOW) is None


def test_agent_text_is_cleaned():
    hit = text_hit("claude-code", "You've hit your session limit\x1b[31m · resets 4:50pm (Europe/Rome)\n" + "x" * 900,
                   now=NOW)
    assert "\x1b" not in hit.text and "\n" not in hit.text and len(hit.text) <= 300


# --- the scanner ------------------------------------------------------------------------------


def test_scanner_reads_incrementally_and_says_each_limit_once(tmp_path):
    transcript = tmp_path / "projects" / "-workspaces-demo" / f"{THREAD}.jsonl"
    resets = int((NOW + timedelta(hours=2)).timestamp())
    append(transcript, {"type": "user", "message": {"role": "user", "content": "fix it"},
                        "timestamp": "2026-10-19T11:50:00Z"}, claude_limit(resets=resets))
    scanner = LimitScanner([(tmp_path, CLAUDE_CODE)])
    hits = scanner.update(NOW)
    assert len(hits) == 1 and hits[0].resets_at == NOW + timedelta(hours=2)
    append(transcript, claude_limit(resets=resets, when="2026-10-19T12:01:00Z"))  # the same limit, retried
    assert scanner.update(NOW) == []
    assert not scanner.went_on_since("claude-code", hits[0].seen_at)
    append(transcript, {"type": "user", "message": {"role": "user", "content": "go on"},
                        "timestamp": "2026-10-19T12:30:00Z"})
    scanner.update(NOW)
    assert scanner.went_on_since("claude-code", hits[0].seen_at)


def test_scanner_codex_thread_from_the_file_name(tmp_path):
    rollout = tmp_path / "sessions" / "2026" / "10" / "19" / f"rollout-2026-10-19T11-00-00-{THREAD}.jsonl"
    resets = int((NOW + timedelta(minutes=40)).timestamp())
    append(rollout, codex_tokens(resets=resets), codex_error(text="You’ve hit your usage limit."))
    hits = LimitScanner([(tmp_path, CODEX)]).update(NOW)
    assert [(h.agent, h.thread_id, h.resets_at) for h in hits] == [("codex", THREAD, NOW + timedelta(minutes=40))]


def test_scanner_follows_no_symlink(tmp_path):
    outside = tmp_path / "outside.jsonl"
    append(outside, claude_limit(resets=int((NOW + timedelta(hours=1)).timestamp())))
    project = tmp_path / "home" / "projects" / "p"
    project.mkdir(parents=True)
    (project / "x.jsonl").symlink_to(outside)
    assert LimitScanner([(tmp_path / "home", CLAUDE_CODE)]).update(NOW) == []


# --- what the user says -----------------------------------------------------------------------


def test_parse_when():
    assert parse_when("now", NOW, ROME) == NOW
    assert parse_when("+30m", NOW, ROME) == NOW + timedelta(minutes=30)
    assert parse_when("+2h", NOW, ROME) == NOW + timedelta(hours=2)
    assert parse_when("18:30", NOW, ROME) == datetime(2026, 10, 19, 16, 30, tzinfo=timezone.utc)
    assert parse_when("09:00", NOW, ROME) == datetime(2026, 10, 20, 7, 0, tzinfo=timezone.utc)  # tomorrow
    assert parse_when("2026-10-20T07:30", NOW, ROME) == datetime(2026, 10, 20, 5, 30, tzinfo=timezone.utc)
    for bad in ("25:00", "soon", "+99999h", ""):
        with pytest.raises(ValueError):
            parse_when(bad, NOW, ROME)


def test_requests_are_taken_once_and_checked(tmp_path):
    write_request(tmp_path, "schedule", NOW + timedelta(hours=1), by="web")
    assert take_request(tmp_path, NOW) == Request("schedule", NOW + timedelta(hours=1), "web")
    assert take_request(tmp_path, NOW) is None
    write_request(tmp_path, "now", by="web", message="  Run the tests  ", fresh=True)
    assert take_request(tmp_path, NOW) == Request("now", None, "web", "Run the tests", True)
    with pytest.raises(ValueError):
        write_request(tmp_path, "now", message="x" * 5000)
    (tmp_path / "resume-request.json").write_text(json.dumps({"action": "rm -rf", "at": None}))
    assert take_request(tmp_path, NOW) is None
    (tmp_path / "resume-request.json").write_text(json.dumps({"action": "schedule", "at": "2030-01-01T00:00:00+00:00"}))
    assert take_request(tmp_path, NOW) is None  # beyond the horizon
    with pytest.raises(ValueError):
        write_request(tmp_path, "explode")


def test_resume_config():
    assert parse_resume(None).remote and not parse_resume(None).local
    resume = parse_resume({"local": True, "message": "go on", "permissions": "all"})
    assert (resume.local, resume.message, resume.permissions) == (True, "go on", "all")
    for bad in ({"local": "yes"}, {"permissions": "root"}, {"nope": 1}, {"message": ""}):
        with pytest.raises(ValueError):
            parse_resume(bad)
    assert Config._from_dict({"resume": {"local": True}}).resume.local


# --- a local session's watch ------------------------------------------------------------------


class FakeSession:
    def __init__(self, tmp_path, resume=None):
        self.config = Config._from_dict({"resume": resume or {}})
        self.layout = Layout(tmp_path / ".cactus")
        self.session_id = "cactus-0123456789abcdef"
        self.workspace_path = self.folder = str(tmp_path / "demo")
        self.session_dir = self.layout.session_dir(self.session_id)
        self.session_dir.mkdir(parents=True)
        self.home = tmp_path / "journal"
        self.agents = (CLAUDE_CODE,)

    def chat_sources(self):
        return [(self.home, CLAUDE_CODE)]


@pytest.fixture
def watch(tmp_path, monkeypatch):
    def make(resume=None, turn_stdout=None, cli="/usr/local/bin/claude"):
        session = FakeSession(tmp_path, resume)
        alerts, calls = [], []

        def run(command, **kwargs):
            if command[-3:-1] == ["sh", "-c"]:  # where the agent's CLI is in the container
                return subprocess.CompletedProcess(command, 0 if cli else 1, (cli or "").encode() + b"\n", b"")
            calls.append((command, kwargs.get("input")))
            out = turn_stdout or json.dumps({"type": "result", "subtype": "success", "is_error": False,
                                             "result": "Done.", "session_id": THREAD})
            return subprocess.CompletedProcess(command, 0, out.encode(), b"")

        monkeypatch.setattr("cactus.devcontainer.find_container_by_workspace", lambda folder: "c0ffee")
        w = LimitWatch(session, alerts.append, run=run)
        return session, w, alerts, calls
    return make


def hit_in(session, minutes=60):
    resets = int((NOW + timedelta(minutes=minutes)).timestamp())
    append(session.home / "projects" / "-workspaces-demo" / f"{THREAD}.jsonl", claude_limit(resets=resets))


def test_without_resume_local_the_user_is_asked(watch):
    session, w, alerts, calls = watch()
    hit_in(session)
    w.tick(NOW, scan=True)
    assert [a.kind for a in alerts] == ["limit"] and "resume" in alerts[0].actions
    assert alerts[0].details["resume_at"] == (NOW + timedelta(minutes=60) + RESUME_MARGIN).isoformat()
    assert load_state(session.session_dir)["status"] == "waiting"
    assert w.resume_at is None
    # Published too: the Web UI, VS Code and the phone read the file.
    assert [n["kind"] for n in read_notifications(session.layout.notifications)] == ["limit"]
    w.tick(NOW + timedelta(hours=3), scan=True)
    assert calls == []  # nothing without the user's leave


def test_the_user_schedules_from_another_process(watch):
    session, w, alerts, calls = watch()
    hit_in(session)
    w.tick(NOW, scan=True)
    write_request(session.session_dir, "schedule", NOW + timedelta(minutes=90), by="web")
    w.tick(NOW, scan=False)
    state = load_state(session.session_dir)
    assert state["status"] == "scheduled" and state["by"] == "web"
    w.tick(NOW + timedelta(minutes=89), scan=False)
    assert calls == []
    w.tick(NOW + timedelta(minutes=91), scan=False)
    (command, stdin), = calls
    assert command[:7] == ["docker", "exec", "-i", "-u", "vscode", "-w", "/workspaces/demo"]
    assert command[command.index("c0ffee") + 1] == "/usr/local/bin/claude" and command[command.index("--resume") + 1] == THREAD
    assert "acceptEdits" in command  # resume.permissions: edits
    assert b"usage limit has reset" in stdin
    assert load_state(session.session_dir)["status"] == "resumed"
    assert alerts[-1].kind == "resume"


def test_a_scheduled_instruction_goes_to_the_latest_conversation(watch):
    session, w, alerts, calls = watch()
    write_request(session.session_dir, "schedule", NOW + timedelta(minutes=30), by="web", message="Update the docs")
    w.tick(NOW, scan=False)
    state = load_state(session.session_dir)
    assert state["status"] == "scheduled" and state["message"] == "Update the docs"
    w.tick(NOW + timedelta(minutes=31), scan=False)
    (command, stdin), = calls
    assert stdin == b"Update the docs" and "--continue" in command
    assert alerts[-1].title == "Claude Code ran the scheduled instruction"
    assert load_state(session.session_dir)["status"] == "resumed"


def test_a_scheduled_instruction_outlives_activity_in_the_editor(watch):
    session, w, alerts, calls = watch()
    hit_in(session)
    w.tick(NOW, scan=True)
    write_request(session.session_dir, "schedule", NOW + timedelta(minutes=90), by="web", message="Go on with step 2")
    w.tick(NOW, scan=False)
    append(session.home / "projects" / "-workspaces-demo" / f"{THREAD}.jsonl",
           {"type": "assistant", "timestamp": (NOW + timedelta(minutes=5)).isoformat(),
            "message": {"role": "assistant", "content": [{"type": "text", "text": "ok"}]}})
    w.tick(NOW + timedelta(minutes=10), scan=True)
    assert w.resume_at is not None


def test_a_new_sessions_first_instruction_starts_a_new_conversation(watch):
    session, w, alerts, calls = watch()
    write_request(session.session_dir, "now", by="schedule", message="Fix the build", fresh=True)
    w.tick(NOW, scan=False)
    (command, stdin), = calls
    assert stdin == b"Fix the build" and "--continue" not in command and "--resume" not in command


def test_resume_local_schedules_by_itself_and_can_be_cancelled(watch):
    session, w, alerts, calls = watch(resume={"local": True, "permissions": "all"})
    hit_in(session, minutes=30)
    w.tick(NOW, scan=True)
    assert w.resume_at == NOW + timedelta(minutes=30) + RESUME_MARGIN
    assert "resume-cancel" in alerts[0].actions
    write_request(session.session_dir, "cancel", by="phone")
    w.tick(NOW, scan=False)
    assert w.resume_at is None and load_state(session.session_dir)["status"] == "cancelled"
    w.tick(NOW + timedelta(hours=2), scan=False)
    assert calls == []


def test_going_on_in_the_editor_cancels_the_resume(watch):
    session, w, alerts, calls = watch(resume={"local": True})
    hit_in(session)
    w.tick(NOW, scan=True)
    append(session.home / "projects" / "-workspaces-demo" / f"{THREAD}.jsonl",
           {"type": "user", "message": {"role": "user", "content": "carry on"}, "timestamp": "2026-10-19T12:20:00Z"})
    w.tick(NOW + timedelta(minutes=20), scan=True)
    assert w.resume_at is None and "editor" in load_state(session.session_dir)["detail"]
    w.tick(NOW + timedelta(hours=2), scan=True)
    assert calls == []


def test_a_resume_that_meets_the_limit_again_says_so(watch):
    out = json.dumps({"type": "result", "subtype": "success", "is_error": True, "session_id": THREAD,
                      "result": "You've hit your session limit · resets 4:50pm (Europe/Rome)"})
    session, w, alerts, calls = watch(turn_stdout=out)
    hit_in(session)
    w.tick(NOW, scan=True)
    w.schedule(NOW, "user")
    w.tick(NOW, scan=False)
    assert len(calls) == 1
    assert [a.kind for a in alerts] == ["limit", "limit"]


def test_the_alert_names_no_more_than_the_agent_said(watch):
    session, w, alerts, calls = watch()
    resets = int((NOW + timedelta(minutes=60)).timestamp())
    append(session.home / "projects" / "-workspaces-demo" / f"{THREAD}.jsonl",
           claude_limit(text="You've hit your session limit‮" + "A" * 2000, resets=resets))  # an RTL override on purpose: it must not fool the parser  # nosec B613
    w.tick(NOW, scan=True)
    assert all(len(r) < 400 and "‮" not in r for r in alerts[0].reasons)


def test_the_hit_key_dedups_the_turn_and_its_transcript():
    a = LimitHit("claude-code", NOW + timedelta(hours=1), "session", seen_at=NOW)
    b = LimitHit("claude-code", NOW + timedelta(hours=1, seconds=20), "session", seen_at=NOW + timedelta(seconds=5))
    assert a.key == b.key


def test_the_cli_comes_from_the_extension_when_there_is_none_on_the_path(watch):
    session, w, alerts, calls = watch(cli="/home/vscode/.vscode-server/extensions/anthropic.claude-code-2.1.0/resources/native-binary/claude")
    hit_in(session)
    w.tick(NOW, scan=True)
    w.schedule(NOW, "user")
    w.tick(NOW, scan=False)
    (command, _stdin), = calls
    assert command[command.index("c0ffee") + 1].endswith("/native-binary/claude")


def test_no_cli_in_the_container_says_what_to_do(watch):
    session, w, alerts, calls = watch(cli="")
    hit_in(session)
    w.tick(NOW, scan=True)
    w.schedule(NOW, "user")
    w.tick(NOW, scan=False)
    state = load_state(session.session_dir)
    assert calls == [] and state["status"] == "failed" and "agent_cli: true" in state["detail"]


def test_a_cli_path_the_container_names_is_checked():
    from cactus.limits import agent_binary

    def answer(text):
        return lambda command, **kw: subprocess.CompletedProcess(command, 0, text.encode(), b"")
    assert agent_binary("c", "claude-code", answer("/usr/bin/claude\n")) == "/usr/bin/claude"
    for bad in ("claude", "/usr/bin/../../etc/x", "/bin/sh; rm -rf /", "-rf", ""):
        assert agent_binary("c", "claude-code", answer(bad)) is None
    assert agent_binary("c", "aider", answer("/x")) is None


def test_a_retry_that_meets_the_limit_again_keeps_the_resume(watch):
    """A prompt in the editor, refused by the same limit, is not the conversation going on."""
    session, w, alerts, calls = watch(resume={"local": True})
    hit_in(session)
    w.tick(NOW, scan=True)
    transcript = session.home / "projects" / "-workspaces-demo" / f"{THREAD}.jsonl"
    resets = int((NOW + timedelta(minutes=60)).timestamp())
    append(transcript, {"type": "user", "message": {"role": "user", "content": "go on"},
                        "timestamp": "2026-10-19T12:10:00Z"},
           claude_limit(resets=resets, when="2026-10-19T12:10:01Z"))
    w.tick(NOW + timedelta(minutes=10), scan=True)
    assert w.resume_at is not None and [a.kind for a in alerts] == ["limit"]


@pytest.mark.parametrize("value", [1e20, -1e20, float("nan"), "soon", True])
def test_numbers_that_are_no_times_are_no_resets(value):
    """The transcript is the container's writing: nothing in it ends the host's watch."""
    record = claude_limit(text="You've hit your session limit")
    record["quotaLimits"] = {"resetsAt": value, "rateLimitType": "five_hour"}
    assert claude_hit(record, NOW).resets_at is None
    window = codex_tokens(resets=value)
    window["payload"]["rate_limits"]["primary"]["resets_in_seconds"] = value
    assert codex_window_reset(window, NOW) is None


def test_a_time_across_the_change_of_summer_time_keeps_its_zone():
    """Saturday before the change, 07:30 on Monday is CET (+01:00), not today's CEST offset."""
    saturday = datetime(2026, 10, 24, 10, 0, tzinfo=timezone.utc)
    assert parse_when("2026-10-26T07:30", saturday, ROME) == datetime(2026, 10, 26, 6, 30, tzinfo=timezone.utc)


# --- the editors' own CLIs (remote sessions) -----------------------------------------------------


def test_kiro_monthly_limit_with_its_reset_day():
    text = ("Kiro rate limit reached: Monthly request limit reached\nThe monthly usage limit has been reached. "
            "The limits reset on Oct 23, 2026")
    hit = text_hit("kiro", text, "last", now=NOW)
    assert (hit.agent, hit.kind, hit.retry_later) == ("kiro", "monthly", False)
    assert hit.resets_at == datetime(2026, 10, 23, tzinfo=timezone.utc)
    far = text_hit("kiro", "The monthly usage limit has been reached. The limits reset on Nov 01, 2026", now=NOW)
    assert far.resets_at is None and not far.retry_later  # beyond the horizon: told, not waited for


def test_cursor_usage_limit():
    hit = text_hit("cursor", '{"type":"result","is_error":true,"result":"You\'ve hit your usage limit. Get Cursor Pro '
                             'for more."}', "t-9", now=NOW)
    assert (hit.agent, hit.thread_id, hit.retry_later, hit.resets_at) == ("cursor", "t-9", False, None)
    assert text_hit("cursor", "ERROR PRO_USER_USAGE_LIMIT", now=NOW) is not None


def test_the_editors_throttling_is_not_a_limit():
    for agent, text in (("kiro", "Too many requests have been sent recently, please wait and try again later"),
                        ("kiro", "Request quota exceeded. Please wait a moment and try again."),
                        ("cursor", "We're experiencing high demand, try again"), ("kiro", "the rate limit of my API")):
        assert text_hit(agent, text, now=NOW) is None, text


# --- the editors' own CLIs, used in a local session's container -------------------------------


class EditorSession(FakeSession):
    def __init__(self, tmp_path, editor):
        super().__init__(tmp_path)
        self.agents = ()
        self.editor = type("E", (), {"key": editor, "name": editor.title()})()

    def chat_sources(self):
        return []


@pytest.mark.parametrize("editor, cli, expect", [
    ("kiro", "/home/vscode/.local/bin/kiro-cli", ["--resume"]),
    ("cursor", "/home/vscode/.local/bin/cursor-agent", ["--continue"]),
])
def test_the_editors_cli_is_resumed_at_the_time_set(tmp_path, monkeypatch, editor, cli, expect):
    session = EditorSession(tmp_path, editor)
    calls, alerts = [], []

    def run(command, **kwargs):
        if command[-3:-1] == ["sh", "-c"]:
            return subprocess.CompletedProcess(command, 0, cli.encode() + b"\n", b"")
        calls.append((command, kwargs.get("input")))
        out = "Done." if editor == "kiro" else json.dumps({"type": "result", "subtype": "success", "is_error": False,
                                                            "result": "Done.", "session_id": "c-1"})
        return subprocess.CompletedProcess(command, 0, out.encode(), b"")

    monkeypatch.setattr("cactus.devcontainer.find_container_by_workspace", lambda folder: "c0ffee")
    w = LimitWatch(session, alerts.append, run=run)
    write_request(session.session_dir, "schedule", NOW + timedelta(minutes=30), by="cli")
    w.tick(NOW, scan=False)
    w.tick(NOW + timedelta(minutes=31), scan=False)
    (command, stdin), = calls
    assert command[command.index("c0ffee") + 1] == cli and all(flag in command for flag in expect)
    assert "--force" not in command and "--trust-all-tools" not in command  # resume.permissions: edits
    assert load_state(session.session_dir)["status"] == "resumed" and alerts[-1].title.endswith("resumed")


def test_the_editors_cli_still_at_its_limit_says_so(tmp_path, monkeypatch):
    session = EditorSession(tmp_path, "kiro")
    alerts = []

    def run(command, **kwargs):
        if command[-3:-1] == ["sh", "-c"]:
            return subprocess.CompletedProcess(command, 0, b"/home/vscode/.local/bin/kiro-cli\n", b"")
        return subprocess.CompletedProcess(command, 0, b"The monthly usage limit has been reached. The limits reset on "
                                                       b"Oct 23, 2026", b"")

    monkeypatch.setattr("cactus.devcontainer.find_container_by_workspace", lambda folder: "c0ffee")
    w = LimitWatch(session, alerts.append, run=run)
    w.schedule(NOW, "user")
    w.tick(NOW, scan=False)
    assert alerts and alerts[-1].kind == "limit" and "Kiro's CLI reached its usage limit" == alerts[-1].title


def test_no_cli_in_the_container_for_the_editors_ai(tmp_path, monkeypatch):
    session = EditorSession(tmp_path, "cursor")
    monkeypatch.setattr("cactus.devcontainer.find_container_by_workspace", lambda folder: "c0ffee")
    w = LimitWatch(session, lambda a: None,
                   run=lambda command, **kw: subprocess.CompletedProcess(command, 1, b"", b""))
    w.schedule(NOW, "user")
    w.tick(NOW, scan=False)
    assert "install it there and sign in" in load_state(session.session_dir)["detail"]


def test_with_git_clone_the_container_is_found_by_the_workspace(watch, monkeypatch, tmp_path):
    session, w, alerts, calls = watch()
    session.folder = str(tmp_path / "clones" / "demo")  # git.clone: the editor opens the session's clone
    looked = []
    monkeypatch.setattr("cactus.devcontainer.find_container_by_workspace", lambda path: looked.append(path) or "c0ffee")
    hit_in(session)
    w.tick(NOW, scan=True)
    w.schedule(NOW, "user")
    w.tick(NOW, scan=False)
    assert looked == [session.workspace_path]
    (command, _stdin), = calls
    assert command[command.index("-w") + 1] == "/workspaces/demo"
