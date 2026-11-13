"""Scheduled continuations of remote sessions (schedule.py) and the cactus chat's commands (phone.py)."""

import json
import threading
from datetime import datetime, timedelta, timezone

import pytest

from cactus import totp
from cactus.channel import ChannelStore, Event, Messenger, Pairing
from cactus.config import Config
from cactus.notify import read_notifications
from cactus.phone import MAX_CODE_FAILURES, PhoneCommands
from cactus.remote import RemoteState
from cactus.schedule import MAX_LATE, Runner, add_job, cancel_job, load_jobs, waiting_for

NOW = datetime(2026, 10, 19, 12, 0, tzinfo=timezone.utc)
REMOTE_ID = "r20261019-100000-abcdef"


def open_remote(layout, remote_id=REMOTE_ID, workspace="/home/u/proj", status="launched"):
    RemoteState(id=remote_id, workspace=workspace, ws_hash="h", profile="sandbox", region="eu-west-1",
                status=status, instance_id="i-0123456789abcdef0").save(layout)


# --- the jobs ---------------------------------------------------------------------------------


def test_one_waiting_job_per_session(layout):
    open_remote(layout)
    first = add_job(layout, REMOTE_ID, NOW + timedelta(hours=1), now=NOW)
    second = add_job(layout, REMOTE_ID, NOW + timedelta(hours=2), "go on", by="web", now=NOW)
    waiting = [j for j in load_jobs(layout) if j.status == "scheduled"]
    assert [j.id for j in waiting] == [second.id] and first.id != second.id
    assert waiting_for(layout, REMOTE_ID).task == "go on"
    assert cancel_job(layout, REMOTE_ID).status == "cancelled"
    assert waiting_for(layout, REMOTE_ID) is None
    assert cancel_job(layout, REMOTE_ID) is None


def test_jobs_only_for_work_on_an_instance(layout):
    with pytest.raises(ValueError):
        add_job(layout, REMOTE_ID, NOW + timedelta(hours=1), now=NOW)  # no such session
    open_remote(layout, status="fetched")
    with pytest.raises(ValueError, match="no work"):
        add_job(layout, REMOTE_ID, NOW + timedelta(hours=1), now=NOW)
    open_remote(layout)
    with pytest.raises(ValueError, match="days away"):
        add_job(layout, REMOTE_ID, NOW + timedelta(days=30), now=NOW)


def test_the_jobs_file_is_private_and_tolerant(layout):
    open_remote(layout)
    add_job(layout, REMOTE_ID, NOW + timedelta(hours=1), now=NOW)
    path = layout.base / "schedule.json"
    assert path.stat().st_mode & 0o777 == 0o600
    data = json.loads(path.read_text())
    data.append({"id": "jnope", "kind": "rm", "target": "x", "at": "x"})
    data.append({"id": "j00000000", "kind": "continue", "target": "x", "at": "not a time"})
    path.write_text(json.dumps(data))
    assert len(load_jobs(layout)) == 1


# --- the runner -------------------------------------------------------------------------------


def runner_for(layout, outcomes=None):
    calls = []

    def fake_continue(config, layout_, target, task, confirm_send, say):
        calls.append((target, task, confirm_send(None)))
        say("started")
        if outcomes:
            raise outcomes.pop(0)
    runner = Runner(layout, lambda: Config._from_dict({"remote": {"profile": "sandbox"}}), say=lambda _: None,
                    continue_session=fake_continue)
    return runner, calls


def test_a_due_job_runs_once_and_says_so(layout):
    open_remote(layout)
    job = add_job(layout, REMOTE_ID, NOW + timedelta(minutes=30), "carry on", now=NOW)
    runner, calls = runner_for(layout)
    assert runner.run_once(NOW) == []
    runner.run_once(NOW + timedelta(minutes=31))
    runner.run_once(NOW + timedelta(minutes=32))
    assert calls == [(REMOTE_ID, "carry on", True)]
    assert load_jobs(layout)[0].status == "done"
    notes = read_notifications(layout.notifications)
    assert notes[-1]["kind"] == "schedule" and "continued as scheduled" in notes[-1]["title"]
    assert "started" in (layout.base / "schedule-logs" / f"{job.id}.log").read_text()


def test_a_failure_is_the_jobs_not_the_runners(layout):
    open_remote(layout)
    add_job(layout, REMOTE_ID, NOW, now=NOW)
    runner, calls = runner_for(layout, outcomes=[RuntimeError("SSH broke")])
    runner.run_once(NOW + timedelta(minutes=1))
    job = load_jobs(layout)[0]
    assert job.status == "failed" and "SSH broke" in job.detail
    assert "failed" in read_notifications(layout.notifications)[-1]["title"]


def test_a_job_long_past_is_missed_not_run(layout):
    open_remote(layout)
    add_job(layout, REMOTE_ID, NOW, now=NOW)
    runner, calls = runner_for(layout)
    runner.run_once(NOW + MAX_LATE + timedelta(minutes=1))
    assert calls == [] and load_jobs(layout)[0].status == "missed"


def test_late_but_within_a_day_runs_and_says_late(layout):
    open_remote(layout)
    add_job(layout, REMOTE_ID, NOW, now=NOW)
    runner, calls = runner_for(layout)
    runner.run_once(NOW + timedelta(hours=3))
    assert calls and "late" in load_jobs(layout)[0].detail


def test_one_runner_per_computer(layout):
    open_remote(layout)
    job = add_job(layout, REMOTE_ID, NOW + timedelta(days=1), now=NOW)
    from cactus.schedule import _update
    _update(layout, job.id, status="running")  # a runner that died while it ran
    first, _ = runner_for(layout)
    second, _ = runner_for(layout)
    assert first.acquire()
    assert load_jobs(layout)[0].status == "failed"  # interrupted
    assert not second.acquire()
    first.release()
    assert second.acquire()
    second.release()


# --- the phone --------------------------------------------------------------------------------


class FakeChat(Messenger):
    title = "FakeChat"
    supports_buttons = True

    def __init__(self):
        super().__init__(Pairing(chat="42", user="42"))
        self.sent, self.deleted, self.inbox = [], [], []

    def send(self, text, buttons=None):
        self.sent.append((text, buttons or []))
        return str(100 + len(self.sent))

    def receive(self, timeout):
        events, self.inbox = self.inbox, []
        return events

    def delete(self, message_id):
        self.deleted.append(message_id)


SEED = totp.new_seed()


def code_now(steps_ago=0):
    import time
    return totp.code_at(SEED, int(time.time() // 30) - steps_ago)


@pytest.fixture
def phone(layout):
    def make(totp_seed=True, config=None):
        chat = FakeChat()
        if totp_seed:  # the starts' entry: the sessions' seed, which every instance holds, starts nothing
            ChannelStore(layout.channel).save_totp_seed(totp.new_seed())
            ChannelStore(layout.channel).save_totp_seed(SEED, starts=True)
        started = []
        cfg = Config._from_dict(config or {"remote": {"profile": "sandbox", "templates": {
            "api": {"repos": ["https://github.com/acme/api.git"], "task": "fix the build"}}},
            "channel": {"type": "telegram", "commands": True}, "profiles": ["dev"]})
        commands = PhoneCommands(layout, lambda: cfg, say=lambda _: None, messenger=chat,
                                 starter=lambda pending, config: started.append(pending))
        commands._identity = None
        commands.messenger = lambda: chat  # no reconnecting in tests
        commands._messenger = chat
        return commands, chat, started
    return make


def text(t, reply_to=None, mid="7"):
    return Event(kind="text", text=t, message_id=mid, reply_to=reply_to)


def wait_for_threads():
    for thread in threading.enumerate():
        if thread.name == "cactus-phone-start":
            thread.join(timeout=5)


def test_continue_needs_a_code_in_reply_to_its_plan(phone, layout):
    open_remote(layout)
    commands, chat, started = phone()
    commands.on_event(text("/sessions"))
    assert "R1 · proj" in chat.sent[-1][0]
    commands.on_event(text("/continue R1"))
    plan, buttons = chat.sent[-1]
    assert "continue proj" in plan and "authenticator" in plan
    plan_id = str(100 + len(chat.sent))
    # A code sent loose approves nothing, is deleted and spent (the step before: the current one still counts).
    commands.on_event(text(code_now(steps_ago=1), mid="8"))
    assert started == [] and "8" in chat.deleted
    commands.on_event(text(code_now(steps_ago=1), reply_to=plan_id, mid="8b"))
    assert started == [] and "already used" in chat.sent[-1][0]
    commands.on_event(text("000000", reply_to=plan_id, mid="9"))
    assert started == [] and "wrong" in chat.sent[-1][0] and "9" in chat.deleted
    commands.on_event(text(code_now(), reply_to=plan_id, mid="10"))
    wait_for_threads()
    assert [(p.kind, p.target) for p in started] == [("continue", REMOTE_ID)]
    # The same code twice approves nothing more.
    commands.on_event(text("/continue R1"))
    commands.on_event(text(code_now(), reply_to=str(100 + len(chat.sent)), mid="11"))
    wait_for_threads()
    assert len(started) == 1 and "already used" in chat.sent[-1][0]


def test_continue_at_a_time_is_a_job(phone, layout):
    open_remote(layout)
    commands, chat, started = phone()
    commands.on_event(text(f"/continue {REMOTE_ID} +2h carry on please"))
    plan_id = str(100 + len(chat.sent))
    commands.on_event(text(code_now(), reply_to=plan_id, mid="12"))
    job = waiting_for(layout, REMOTE_ID)
    assert job is not None and job.by == "phone" and job.task == "carry on please" and started == []


def test_no_authenticator_no_start(phone, layout):
    open_remote(layout)
    commands, chat, started = phone(totp_seed=False)
    commands.on_event(text(f"/continue {REMOTE_ID}"))
    commands.on_event(text("/new api"))
    assert all("needs your authenticator" in t for t, _ in chat.sent[-2:]) and started == []


def test_five_wrong_codes_and_no_more(phone, layout):
    open_remote(layout)
    commands, chat, started = phone()
    commands.on_event(text(f"/continue {REMOTE_ID}"))
    plan_id = str(100 + len(chat.sent))
    for n in range(MAX_CODE_FAILURES):
        commands.on_event(text("000000", reply_to=plan_id, mid=f"w{n}"))
    commands.on_event(text(code_now(), reply_to=plan_id, mid="good"))
    assert started == [] and "No more codes" in chat.sent[-1][0]


def test_new_folder_from_a_template(phone, layout):
    commands, chat, started = phone()
    commands.on_event(text("/new api"))
    plan = chat.sent[-1][0]
    assert "template api" in plan and "github.com/acme/api" in plan and "fix the build" in plan
    commands.on_event(text(code_now(), reply_to=str(100 + len(chat.sent)), mid="13"))
    wait_for_threads()
    assert [(p.kind, p.target, p.task) for p in started] == [("new", "api", "fix the build")]


def test_new_needs_a_task(phone, layout):
    commands, chat, started = phone(config={"remote": {"profile": "sandbox"},
                                            "channel": {"type": "telegram", "commands": True}})
    commands.on_event(text("/new"))
    assert "first instruction" in chat.sent[-1][0]


def test_local_resume_by_button(phone, layout, monkeypatch):
    commands, chat, started = phone()
    session_id = "cactus-0123456789abcdef"
    session_dir = layout.session_dir(session_id)
    session_dir.mkdir(parents=True)
    (session_dir / "resume.json").write_text(json.dumps({"status": "waiting", "limit": {
        "agent": "claude-code", "resets_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}}))
    monkeypatch.setattr("cactus.session.live_sessions", lambda layout_: [(
        {"session_id": session_id, "workspace": "/home/u/demo"}, None)])
    commands.on_event(text("/sessions"))
    listing, buttons = chat.sent[-1]
    assert "L1 · demo" in listing and "usage limit" in listing
    resume_then = next(data for label, data in buttons if label == "L1: resume then")
    commands.on_event(Event(kind="button", data=resume_then, message_id="20"))
    request = json.loads((session_dir / "resume-request.json").read_text())
    assert request["action"] == "schedule" and request["by"] == "phone"
    # A button works once.
    commands.on_event(Event(kind="button", data=resume_then, message_id="20"))
    assert len([t for t, _ in chat.sent if "resumes at" in t]) == 1


def test_what_the_chat_is_shown_of_a_session_is_untrusted(phone, layout):
    open_remote(layout, workspace="/home/u/evil.example.com")
    commands, chat, started = phone()
    commands.on_event(text("/sessions"))
    assert "evil[.]example[.]com" in chat.sent[-1][0]


def test_a_job_cancelled_while_others_run_does_not_run(layout):
    """Several jobs due at once (a computer that woke up): one cancelled while the first runs stays cancelled."""
    open_remote(layout, REMOTE_ID)
    other = "r20261019-100000-bbbbbb"
    open_remote(layout, other, workspace="/home/u/other")
    add_job(layout, REMOTE_ID, NOW, now=NOW)
    second = add_job(layout, other, NOW + timedelta(minutes=1), now=NOW)
    ran = []

    def fake_continue(config, layout_, target, task, confirm_send, say):
        ran.append(target)
        if target == REMOTE_ID:
            cancel_job(layout, other)  # the user cancels the next one meanwhile, from another process
    runner = Runner(layout, lambda: Config(), say=lambda _: None, continue_session=fake_continue)
    runner.run_once(NOW + timedelta(minutes=5))
    assert ran == [REMOTE_ID]
    assert {j.id: j.status for j in load_jobs(layout)}[second.id] == "cancelled"


def test_the_job_runs_with_the_config_it_was_scheduled_with(layout, tmp_path):
    open_remote(layout)
    config_file = tmp_path / "other.yaml"
    config_file.write_text("remote:\n  profile: elsewhere\n")
    add_job(layout, REMOTE_ID, NOW, now=NOW, config=str(config_file))
    seen = []
    runner = Runner(layout, lambda: Config(), say=lambda _: None,
                    continue_session=lambda config, *a, **k: seen.append(config.remote.profile))
    runner.run_once(NOW + timedelta(minutes=1))
    assert seen == ["elsewhere"]


def test_resume_a_local_session_from_the_chat(phone, layout, monkeypatch):
    commands, chat, started = phone()
    session_id = "cactus-0123456789abcdef"
    layout.session_dir(session_id).mkdir(parents=True)
    monkeypatch.setattr("cactus.session.live_sessions", lambda layout_: [(
        {"session_id": session_id, "workspace": "/home/u/demo"}, None)])
    commands.on_event(text("/sessions"))
    commands.on_event(text("/resume L1 +1h"))
    request = json.loads((layout.session_dir(session_id) / "resume-request.json").read_text())
    assert request["action"] == "schedule" and request["by"] == "phone" and "resumes at" in chat.sent[-1][0]
    commands.on_event(text("/resume L9"))
    assert "/sessions lists them" in chat.sent[-1][0]


# --- new sessions started at a time (Schedule › New) ------------------------------------------


def test_a_new_session_starts_at_its_time_with_its_options(layout):
    from cactus.schedule import add_start_job

    job = add_start_job(layout, NOW + timedelta(hours=1), "local", {"workspace": "/home/u/proj", "agent": "codex"},
                        "/home/u/proj", "Fix the build", now=NOW)
    assert (job.kind, job.where, job.task) == ("start", "local", "Fix the build")
    started = []

    def fake_start(job_, say):
        started.append((job_.options["agent"], job_.task))
        return "cactus-0123456789abcdef"
    runner = Runner(layout, lambda: Config(), say=lambda _: None, start_session=fake_start)
    runner.run_once(NOW + timedelta(minutes=30))
    assert started == []
    runner.run_once(NOW + timedelta(minutes=61))
    assert started == [("codex", "Fix the build")]
    done, = load_jobs(layout)
    assert done.status == "done" and done.started == "cactus-0123456789abcdef"
    note = read_notifications(layout.notifications)[-1]
    assert note["title"] == "The local session on proj started as scheduled"
    assert note["session_id"] == "cactus-0123456789abcdef"


def test_without_a_starter_a_scheduled_start_says_where_it_runs(layout):
    from cactus.schedule import add_start_job

    add_start_job(layout, NOW, "local", {"workspace": "/home/u/proj"}, "/home/u/proj", now=NOW)
    Runner(layout, lambda: Config(), say=lambda _: None).run_once(NOW + timedelta(minutes=1))
    failed, = load_jobs(layout)
    assert failed.status == "failed" and "cactus-ui" in failed.detail


def test_start_jobs_are_checked(layout):
    from cactus.schedule import add_start_job

    with pytest.raises(ValueError, match="days away"):
        add_start_job(layout, NOW + timedelta(days=30), "local", {}, "/x", now=NOW)
    with pytest.raises(ValueError, match="local or remote"):
        add_start_job(layout, NOW, "moon", {}, "/x", now=NOW)
    with pytest.raises(ValueError, match="too long"):
        add_start_job(layout, NOW, "local", {"settings": ["x" * 70_000]}, "/x", now=NOW)
    # Two starts wait side by side, even on one workspace: they do not replace each other.
    add_start_job(layout, NOW, "local", {}, "/x", now=NOW)
    add_start_job(layout, NOW, "remote", {}, "/x", now=NOW)
    assert len([j for j in load_jobs(layout) if j.status == "scheduled"]) == 2
