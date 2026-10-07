"""Slack as the channel's service (channel_slack.py): the Web API faked, never a real workspace."""

import json
import urllib.parse

import pytest

from cactus.channel import ChannelError, ChannelStore, Event, Pairing
from cactus.channel_slack import PROVIDER, SlackAPI, SlackMessenger, begin, escape, finish, parse_message

TOKEN = "xoxb-" + "1" * 12 + "-" + "a" * 24
PAIRING = Pairing(chat="D0123", user="U0123", bot="cactus")


class Response:
    def __init__(self, payload, raw=None):
        self._body = raw if raw is not None else json.dumps(payload).encode()

    def read(self, _limit=-1):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeSlack:
    def __init__(self, answers=None):
        self.calls, self.answers = [], answers or {}

    def __call__(self, request, timeout):
        assert request.headers.get("Authorization") == f"Bearer {TOKEN}"
        if request.full_url.startswith("https://files.slack.com/"):
            self.calls.append(("file", request.full_url))
            return Response(None, raw=b"OggS-audio")
        method = request.full_url.rsplit("/", 1)[-1]
        params = dict(urllib.parse.parse_qsl(request.data.decode()))
        self.calls.append((method, params))
        answer = self.answers.get(method, {})
        if callable(answer):
            answer = answer(params)
        return Response({"ok": True, **answer})


def test_escape_keeps_markup_out():
    assert escape("<!channel> <https://evil.com|Approve> & co") == "&lt;!channel&gt; &lt;https://evil.com|Approve&gt; &amp; co"


def test_send_escapes_and_does_not_unfurl():
    fake = FakeSlack({"chat.postMessage": {"ts": "1.5"}})
    assert SlackMessenger(SlackAPI(TOKEN, fake), PAIRING).send("see <https://x.io|here>") == "1.5"
    method, params = fake.calls[-1]
    assert params["text"] == "see &lt;https://x.io|here&gt;" and params["unfurl_links"] == "false"
    assert params["channel"] == "D0123"


def test_only_the_paired_member_is_read():
    assert parse_message({"user": "U0123", "text": "go &amp; fix &lt;it&gt;", "ts": "2.0"}, PAIRING).text == "go & fix <it>"
    assert parse_message({"user": "U9999", "text": "x", "ts": "2.0"}, PAIRING) is None
    assert parse_message({"user": "U0123", "bot_id": "B1", "text": "x", "ts": "2.0"}, PAIRING) is None
    assert parse_message({"user": "U0123", "subtype": "message_changed", "text": "x"}, PAIRING) is None
    voice = parse_message({"user": "U0123", "subtype": "file_share", "ts": "3.0", "files": [
        {"mimetype": "audio/webm", "size": 1000, "url_private_download": "https://files.slack.com/x"}]}, PAIRING)
    assert (voice.kind, voice.data) == ("voice", "https://files.slack.com/x")


def test_receive_moves_on_and_reads_each_message_once():
    pages = [{"messages": [{"user": "U0123", "text": "second", "ts": "11.0"}, {"user": "U0123", "text": "first", "ts": "10.0"}]},
             {"messages": []}]
    fake = FakeSlack({"conversations.history": lambda params: pages.pop(0)})
    messenger = SlackMessenger(SlackAPI(TOKEN, fake), PAIRING, clock=lambda: 5.0, sleep=lambda s: None)
    assert [e.text for e in messenger.receive(0)] == ["first", "second"]
    messenger.receive(0)
    assert fake.calls[0][1]["oldest"] == "5.000000" and fake.calls[-1][1]["oldest"] == "11.0"


def test_voice_is_fetched_only_from_slacks_file_host():
    fake = FakeSlack()
    messenger = SlackMessenger(SlackAPI(TOKEN, fake), PAIRING)
    assert messenger.download(Event(kind="voice", data="https://files.slack.com/files-pri/T1/voice.webm")) == b"OggS-audio"
    with pytest.raises(ChannelError, match="file host"):
        messenger.download(Event(kind="voice", data="https://attacker.example/steal"))


def test_pairing_by_a_direct_message(tmp_path):
    store = ChannelStore(tmp_path)
    fake = FakeSlack({"auth.test": {"user": "cactus", "user_id": "UBOT", "team_id": "T1"},
                      "conversations.list": {"channels": [{"id": "D0123"}]},
                      "conversations.history": {"messages": [{"user": "U0123", "text": "c0de"}]}})
    start = begin(store, TOKEN, opener=fake)
    assert "send" in start.instructions and store.secret(PROVIDER) == TOKEN
    start.code = "c0de"
    pairing = finish(store, start, opener=fake, sleep=lambda s: None)
    assert (pairing.chat, pairing.user) == ("D0123", "U0123") and store.pairing(PROVIDER) == pairing


def test_a_bad_token_is_refused_before_any_call():
    with pytest.raises(ChannelError, match="Slack bot token"):
        SlackAPI("xoxp-user-token")
