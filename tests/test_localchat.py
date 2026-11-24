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

        def answered(request_id, approve, outcome):
            answers.append((request_id, approve, outcome))
            if answer:
                return answer
            (session.requests / f"req-{request_id}.json").unlink()  # as the server's answer does
            return None

        hooks = PhoneHooks(answer=answered, revoke=lambda: revoked.append(1) or ["keys revoked"],
                           stop=lambda: stopped.append(1))
        made = LocalChat(session, hooks)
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
        assert "HIGH RISK" in text and [label for label, _ in buttons] == ["Deny"]
        c.on_event(Event(kind="text", text="/approve r1"))
        assert c.answers == [] and "approve it with a code" in c.messenger.sent[-1][0]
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
