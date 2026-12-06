"""A local session's own chat (localchat.py): requests answered there or on the computer, alerts, commands."""

import json
from datetime import datetime
from types import SimpleNamespace

import pytest

from cactus import totp
from cactus.channel import ChannelStore, Event, Messenger, Pairing
from cactus.config import Config, Layout
from cactus.localchat import DECISIONS_FILE, LocalChat, PhoneHooks
from cactus.notify import Notification, publish
from cactus.permissions import Incoming, parse_request
from cactus.policycheck import CheckOutcome
from cactus.requestchat import request_digest

SEED = totp.new_seed()


class FakeMessenger(Messenger):
    title = "FakeChat"

    def __init__(self):
        super().__init__(Pairing(chat="42", user="42"))
        self.sent, self.deleted, self.cleared = [], [], []

    def send(self, text, buttons=None):
        self.sent.append((text, buttons or []))
        return str(len(self.sent))

    def receive(self, timeout):
        return []

    def clear_buttons(self, message_id):
        self.cleared.append(message_id)

    def delete(self, message_id):
        self.deleted.append(message_id)


class FakeSession:
    """What the chat reads of a local Session: its requests directory is real, the rest stubbed."""

    session_id = "cactus-0123456789abcdef"
    workspace_path = "/home/me/proj"
    credentials_revoked = False
    checks_enabled = True

    def __init__(self, layout, checks=None):
        self.layout = layout
        self.config = Config._from_dict({"channel": {"type": "telegram", "notify": True}})
        self.metadata = SimpleNamespace(start_time="2030-01-01T10:00:00+00:00")
        self.requests = layout.requests_dir(self.session_id)
        self.requests.mkdir(parents=True)
        layout.session_dir(self.session_id).mkdir(parents=True, exist_ok=True)
        self.checks = checks or CheckOutcome()
        self.checked = []
        self.handled = []
        self._channel = SimpleNamespace(pending=self.pending)

    def ask(self, number, data=None):
        data = data or {"profile": "dev", "reason": "read the report",
                        "statements": [{"Effect": "Allow", "Action": "s3:GetObject",
                                        "Resource": "arn:aws:s3:::bucket/report.json"}],
                        "expected_calls": ["aws s3 cp s3://bucket/report.json ."]}
        (self.requests / f"req-{number}.json").write_text(json.dumps(data))

    def pending(self):
        return [Incoming(id=p.stem.removeprefix("req-"), path=p, data=json.loads(p.read_text()))
                for p in sorted(self.requests.glob("req-*.json"))]

    def prepare_request(self, item):
        request = parse_request(item.id, item.data, ["dev"])
        return request, SimpleNamespace(account_id="123456789012"), [], None

    def checks_for(self, request_id, state, request, warnings):
        self.checked.append(request_id)
        return self.checks

    def _handle_request(self, item, prompt_input, open_editor=None, checks=None):
        self.handled.append(item.id)


@pytest.fixture
def chat(tmp_path):
    def make(checks=None, answer=None):
        layout = Layout(tmp_path / ".cactus")
        session = FakeSession(layout, checks)
        answers, revoked, stopped = [], [], []

        def answered(request_id, approve, outcome, shown):
            answers.append((request_id, approve, outcome))
            made.shown.append(shown)
            if answer:
                return answer
            (session.requests / f"req-{request_id}.json").unlink()  # as the server's answer does
            return None

        hooks = PhoneHooks(answer=answered, revoke=lambda: revoked.append(1) or ["keys revoked"],
                           stop=lambda: stopped.append(1))
        made = LocalChat(session, hooks)
        made.shown = []
        ChannelStore(layout.channel).save_totp_seed(SEED)
        made.messenger = FakeMessenger()
        made.answers, made.revoked, made.stopped = answers, revoked, stopped
        return made
    return make


def code_now():
    return totp.code_at(SEED, int(datetime.now().timestamp() // 30))


class TestRequests:
    def test_a_low_risk_request_is_approved_by_its_button_through_the_servers_path(self, chat):
        c = chat()
        c.session.ask(3)
        c.tick()
        text, buttons = c.messenger.sent[-1]
        assert "r1 · AWS access, low risk" in text and [label for label, _ in buttons] == ["Approve", "Deny"]
        c.on_event(Event(kind="button", data=buttons[0][1], message_id="1"))
        assert c.answers == [("3", True, c.session.checks)] and c.sent == {}
        assert "r1: approved for this session" in c.messenger.sent[-1][0]
        assert c.session.handled == []  # the server applied it, not the chat on its own
        log = (c.session.layout.session_dir(c.session.session_id) / DECISIONS_FILE).read_text()
        assert json.loads(log)["action"] == "approve"

    def test_answered_on_the_computer_the_chat_loses_its_buttons(self, chat):
        c = chat()
        c.session.ask(4)
        c.tick()
        (c.session.requests / "req-4.json").unlink()  # the Web UI answered it
        c.tick()
        assert c.sent == {} and "r1: answered on the computer." in c.messenger.sent[-1][0]
        assert c.messenger.cleared == ["1"]

    def test_the_computer_answering_first_wins(self, chat):
        c = chat(answer="answered on the computer")
        c.session.ask(5)
        c.tick()
        c.on_event(Event(kind="text", text="/deny r1"))
        assert c.sent == {} and "r1: answered on the computer." in c.messenger.sent[-1][0]

    def test_high_risk_needs_a_code_in_reply(self, chat):
        c = chat(checks=CheckOutcome(errors=["Access Analyzer unreachable"]))
        c.session.ask(6)
        c.tick()
        text, buttons = c.messenger.sent[-1]
        assert "HIGH RISK" in text and [label for label, _ in buttons] == ["Approve with code", "Deny"]
        c.on_event(Event(kind="text", text="/approve r1"))
        assert c.answers == [] and "r1: type the 6-digit code" in c.messenger.sent[-1][0]
        c.on_button(Event(kind="button", data=buttons[0][1], message_id="1", callback_id="cb"))  # asks again
        assert c.answers == [] and len(c.sent["6"].prompt_ids) == 2
        c.on_event(Event(kind="text", text=code_now(), message_id="9", reply_to=c.sent["6"].message_id))
        assert c.answers[0][:2] == ("6", True) and "9" in c.messenger.deleted

    def test_git_push_and_unreadable_requests_stay_with_the_computer(self, chat):
        c = chat()
        c.session.ask(7, {"type": "git-push", "branch": "main", "reason": "push"})
        c.session.ask(8, {"profile": "nope"})
        c.tick()
        assert c.messenger.sent == [] and c.session.handled == []  # the server returns the unreadable one

    def test_the_checks_run_once_for_the_ui_and_the_chat(self, chat):
        c = chat()
        c.session.ask(9)
        c.tick()
        c.tick()
        assert c.session.checked == ["9"]

    def test_an_answer_carries_the_fingerprint_of_what_was_shown(self, chat):
        c = chat()
        c.session.ask(3)
        c.tick()
        c.on_event(Event(kind="button", data=c.messenger.sent[-1][1][0][1], message_id="1"))
        assert c.shown == [request_digest(DEFAULT_ASK)]  # the server applies nothing else

    def test_the_servers_copy_is_shown_not_the_file_as_it_reads_now(self, chat):
        c = chat()
        c.session.ask(3)  # what the file says now: low risk
        server_copy = Incoming(id="3", path=c.session.requests / "req-3.json",
                               data={**DEFAULT_ASK, "statements": [{"Effect": "Allow", "Action": "iam:*",
                                                                    "Resource": "*"}]})
        c.hooks.listed = lambda request_id: server_copy if request_id == "3" else None
        c.tick()
        text, _ = c.messenger.sent[-1]
        assert "HIGH RISK" in text and "iam:*" in text
        assert c.sent["3"].digest == request_digest(server_copy.data)

    def test_a_request_the_server_does_not_ask_about_is_not_shown(self, chat):
        c = chat()
        c.session.ask(3)
        c.hooks.listed = lambda request_id: None  # being answered, or returned to the agent
        c.tick()
        assert c.messenger.sent == [] and c.sent == {}

    def test_a_give_back_is_left_to_the_server(self, chat):
        c = chat()
        c.session.ask(4, {"profile": "dev", "remove": ["g1"]})
        c.tick()
        assert c.session.handled == [] and c.messenger.sent == []

    def test_a_check_that_fails_makes_the_request_high_risk_and_the_chat_goes_on(self, chat):
        c = chat()

        def failing(*_args):
            raise RuntimeError("no credentials for Access Analyzer")
        c.session.checks_for = failing
        c.session.ask(5)
        c.tick()
        text, _ = c.messenger.sent[-1]
        assert "HIGH RISK" in text and "could not run" in text


DEFAULT_ASK = {"profile": "dev", "reason": "read the report",
               "statements": [{"Effect": "Allow", "Action": "s3:GetObject",
                               "Resource": "arn:aws:s3:::bucket/report.json"}],
               "expected_calls": ["aws s3 cp s3://bucket/report.json ."]}


class TestCodesInCommands:
    """A code typed in /approve or /deny is a code wherever it stands: deleted, spent, never repeated."""

    def test_a_code_with_no_request_is_spent_and_never_echoed(self, chat):
        c = chat()
        code = code_now()
        c.on_event(Event(kind="text", text=f"/approve {code}", message_id="7"))
        assert c.messenger.deleted == ["7"] and c.store.totp_last_step() is not None
        assert all(code not in text for text, _ in c.messenger.sent)
        assert "Which request?" in c.messenger.sent[-1][0]

    def test_a_code_before_the_requests_name_approves_it(self, chat):
        c = chat(checks=CheckOutcome(errors=["Access Analyzer unreachable"]))
        c.session.ask(6)
        c.tick()
        code = code_now()
        c.on_event(Event(kind="text", text=f"/approve {code} r1", message_id="8"))
        assert c.answers[0][:2] == ("6", True) and c.messenger.deleted == ["8"]
        assert all(code not in text for text, _ in c.messenger.sent)

    def test_a_code_with_an_unknown_request_is_spent_and_never_echoed(self, chat):
        c = chat()
        code = code_now()
        c.on_event(Event(kind="text", text=f"/deny {code} r9", message_id="9"))
        c.on_event(Event(kind="text", text="/approve 6108281", message_id="10"))  # a code mistyped
        assert c.messenger.deleted == ["9", "10"] and c.store.totp_last_step() is not None
        assert all(code not in text and "6108281" not in text for text, _ in c.messenger.sent)


class TestTheChatKeepsGoing:
    def run_briefly(self, c, monkeypatch, tick):
        import cactus.localchat as localchat

        monkeypatch.setattr(localchat, "TICK_SECONDS", 0.0)
        monkeypatch.setattr(c, "_open", lambda: setattr(c, "_lease", SimpleNamespace(bot=SimpleNamespace(username="b"))))
        monkeypatch.setattr(c, "_close", lambda: None)
        monkeypatch.setattr(c.messenger, "receive", lambda timeout: c._stop.wait(0.05) and [])
        monkeypatch.setattr(c, "tick", tick)
        c._run()

    def test_a_failing_tick_or_message_is_logged_and_the_next_one_runs(self, chat, monkeypatch):
        c = chat()
        ticks = []

        def tick():
            ticks.append(1)
            if len(ticks) == 1:
                raise RuntimeError("the checks' client could not be built")
            if len(ticks) == 3:
                c._stop.set()

        def on_event(event):
            raise RuntimeError("a message the chat could not handle")
        monkeypatch.setattr(c, "on_event", on_event)
        c.events.put(Event(kind="text", text="/status"))
        self.run_briefly(c, monkeypatch, tick)
        assert len(ticks) == 3 and "the session ended" in c.messenger.sent[-1][0]

    def test_a_chat_that_must_stop_says_so(self, chat, monkeypatch):
        c = chat()

        def tick():
            c._stop.set()

        def broken():
            raise RuntimeError("the feed could not be read")
        monkeypatch.setattr(c, "forward_notifications", broken)
        self.run_briefly(c, monkeypatch, tick)
        assert "this chat stopped" in c.messenger.sent[-1][0] and "on the computer" in c.messenger.sent[-1][0]


class TestTheBotsLease:
    """_open and _close, and the chat's own thread: the bot leased at start, released at stop with its token kept."""

    def provider(self, monkeypatch, c, messenger):
        import cactus.localchat as localchat

        calls = []
        bot = SimpleNamespace(id="bot-7", username="cactus_s7_bot")

        def lease(store, session_id, workspace, busy, say, local):
            calls.append(("lease", session_id, workspace, local, busy("someone-else")))
            return SimpleNamespace(bot=bot, files={"token": b"123:abc\n", "pairing.json": b"{}"})

        def release(store, bot_id, session_id, keep):
            calls.append(("release", bot_id, session_id, keep))
        service = SimpleNamespace(title="Telegram", lease=lease, release=release, secret_file="token",
                                  open_lease=lambda files, opener: calls.append(("open", sorted(files))) or messenger)
        monkeypatch.setattr(localchat, "provider", lambda kind: service)
        monkeypatch.setattr("cactus.remote.bot_holders", lambda layout: ["someone-else"])
        monkeypatch.setattr(c.store, "paired", lambda service: True)
        return calls

    def test_leased_opened_and_released_with_its_token_kept(self, chat, monkeypatch):
        c = chat()
        messenger = c.messenger
        c.messenger = None
        calls = self.provider(monkeypatch, c, messenger)
        c._open()
        assert c.messenger is messenger
        assert calls[:2] == [("lease", c.session.session_id, "proj", True, True), ("open", ["pairing.json", "token"])]
        c._close()
        assert calls[-1] == ("release", "bot-7", c.session.session_id, "123:abc") and c._lease is None
        c._close()  # once only
        assert len(calls) == 3

    def test_without_a_paired_channel_the_session_goes_on_and_says_so(self, chat, monkeypatch):
        c = chat()
        said = []
        c.say = said.append
        monkeypatch.setattr(c.store, "paired", lambda service: False)
        c._run()
        assert said and "not set up" in said[0] and "on the computer only" in said[0] and c._lease is None

    def test_start_and_stop_run_the_chat_s_own_thread(self, chat, monkeypatch):
        import cactus.localchat as localchat

        c = chat()
        messenger = c.messenger
        c.messenger = None
        monkeypatch.setattr(messenger, "receive", lambda timeout: (c._stop.wait(0.05), [])[1])
        calls = self.provider(monkeypatch, c, messenger)
        monkeypatch.setattr(localchat, "STOP_SECONDS", 1)
        said = []
        c.say = said.append
        c.start()
        deadline = datetime.now().timestamp() + 5
        while not said and datetime.now().timestamp() < deadline:
            c._stop.wait(0.02)
        c.stop()
        assert not c._thread.is_alive()
        assert "@cactus_s7_bot" in said[0] and "the session ended" in messenger.sent[-1][0]
        assert calls[-1][0] == "release"


class TestAlertsAndCommands:
    def test_alerts_with_their_actions_and_no_info(self, chat):
        c = chat()
        notifications = c.session.layout.notifications
        publish(Notification(session_id=c.session.session_id, severity="info", kind="login",
                             title="AWS SSO login renewed"), notifications)
        publish(Notification(session_id=c.session.session_id, severity="high", kind="monitor",
                             title="Anomaly in a running cactus session", reasons=["deleted a bucket"]), notifications)
        c.tick()
        [(text, buttons)] = c.messenger.sent
        assert "Anomaly" in text and [label for label, _ in buttons] == ["Revoke AWS credentials", "End the session"]
        c.on_event(Event(kind="button", data=buttons[0][1], message_id="1"))
        assert c.revoked == [1] and "credentials are revoked" in c.messenger.sent[-1][0]

    def test_text_never_reaches_the_agent_and_stop_ends_the_session(self, chat):
        c = chat()
        c.on_event(Event(kind="text", text="delete everything"))
        assert "typed in the editor" in c.messenger.sent[-1][0]
        c.on_event(Event(kind="text", text="/status"))
        assert "proj: running on your computer" in c.messenger.sent[-1][0]
        c.on_event(Event(kind="text", text="/stop"))
        assert c.stopped == [1]

    def test_a_code_on_its_own_is_spent_and_deleted(self, chat):
        c = chat()
        c.on_event(Event(kind="text", text=code_now(), message_id="5"))
        assert "5" in c.messenger.deleted and "reply to that request's message" in c.messenger.sent[-1][0]


def test_a_terminal_session_gets_no_chat(capsys):
    """channel.notify on a session no Web UI runs: said, and nothing leaves for the phone."""
    from cactus.session import Session

    session = Session.__new__(Session)
    session.config = Config._from_dict({"channel": {"type": "telegram", "notify": True}})
    session.phone_hooks = None
    session._phone = None
    session._start_phone()
    assert session._phone is None and "only to a session started from the Web UI" in capsys.readouterr().out
