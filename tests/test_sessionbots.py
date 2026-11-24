"""Session bots (sessionbots.py): made by a tap, re-keyed for each session, the cactus bot's token kept here."""

import json
import re

import pytest

from cactus import sessionbots
from cactus.channel import ChannelError, ChannelStore, Pairing
from cactus.channel_telegram import PROVIDER

CACTUS_TOKEN = "123456789:" + "C" * 35
PAIRING = Pairing(chat="42", user="42", username="jane", bot="acme_cactus_bot")


class Response:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode()

    def read(self, _limit=-1):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeTelegram:
    """
    The Bot API for the cactus bot and the bots it manages: each token is a
    bot, replaceManagedBotToken gives a new one (the old one stops working).
    """

    def __init__(self, management=True, cactus_updates=None, started=True):
        self.calls = []  # (bot, method, params)
        self.tokens = {CACTUS_TOKEN: "cactus"}
        self.management = management
        self.updates = {"cactus": list(cactus_updates or [])}
        self.started = set() if not started else None  # None: every bot was started
        self.counter = 0
        self.fail = {}

    def __call__(self, request, timeout):
        match = re.match(r"^https://api\.telegram\.org/bot([^/]+)/(\w+)$", request.full_url)
        token, method = match.group(1), match.group(2)
        bot = self.tokens.get(token)
        if bot is None:
            return Response({"ok": False, "description": "Unauthorized"})
        params = json.loads(request.data or b"{}")
        self.calls.append((bot, method, params))
        if (bot, method) in self.fail:
            return Response({"ok": False, "description": self.fail[(bot, method)]})
        if method == "getMe":
            return Response({"ok": True, "result": {"id": {"cactus": 123456789, "other": 987654321}.get(bot, 3), "username": f"{bot}_bot",
                                                    "can_manage_bots": self.management}})
        if method == "getUpdates":
            batch, self.updates[bot] = self.updates.get(bot, []), []
            return Response({"ok": True, "result": batch})
        if method == "replaceManagedBotToken":
            assert bot == "cactus"
            for old, owner in list(self.tokens.items()):
                if owner == f"b{params['user_id']}":
                    del self.tokens[old]
            self.counter += 1
            fresh = f"{params['user_id']}:" + str(self.counter).rjust(35, "T")
            self.tokens[fresh] = f"b{params['user_id']}"
            return Response({"ok": True, "result": fresh})
        if method == "sendMessage":
            if bot != "cactus" and self.started is not None and bot not in self.started:
                return Response({"ok": False, "description": "Forbidden: bot can't initiate conversation with a user"})
            return Response({"ok": True, "result": {"message_id": len(self.calls)}})
        return Response({"ok": True, "result": True})

    def of(self, bot, method):
        return [p for b, m, p in self.calls if b == bot and m == method]


def made(update_id, bot_id, username, user=42):
    return {"update_id": update_id, "managed_bot": {"user": {"id": user}, "bot": {"id": bot_id, "username": username}}}


@pytest.fixture
def store(tmp_path):
    found = ChannelStore(tmp_path / "channel")
    found.save_secret(PROVIDER, CACTUS_TOKEN)
    found.save_pairing(PROVIDER, PAIRING)
    return found


def no_wait():
    ticks = iter(range(10_000))
    return lambda: next(ticks)


def test_the_first_session_makes_a_bot_with_a_tap_and_gets_its_new_token_only(store):
    telegram = FakeTelegram(cactus_updates=[made(1, 77777, "someone_else_bot", user=7), made(2, 50001, "acme_cactus_s1_bot")])
    said = []
    lease = sessionbots.lease(store, "r1", "app", busy=lambda _: True, say=said.append, opener=telegram, clock=no_wait())
    # The button asks Telegram to make a managed bot; another account's creation is ignored.
    keyboard = telegram.of("cactus", "sendMessage")[0]["reply_markup"]["keyboard"][0][0]
    assert keyboard["request_managed_bot"]["suggested_username"] == "cactus_s1_bot"
    assert lease.bot.id == 50001 and lease.bot.username == "acme_cactus_s1_bot" and lease.bot.session == "r1"
    token = lease.files["telegram-token"].decode().strip()
    assert telegram.tokens[token] == "b50001" and CACTUS_TOKEN not in lease.files["telegram-token"].decode()
    pairing = json.loads(lease.files["telegram.json"])
    assert pairing == {"chat": "42", "user": "42", "username": "jane", "bot": "acme_cactus_s1_bot"}
    # What an old token could have set is reset, and only the owner may use it.
    assert telegram.of("b50001", "deleteWebhook") == [{"drop_pending_updates": True}]
    assert {"chat_id": 42, "menu_button": {"type": "commands"}} in telegram.of("b50001", "setChatMenuButton")
    assert telegram.of("b50001", "setMyName") == [{"name": "cactus · app"}]
    assert telegram.of("cactus", "setManagedBotAccessSettings") == [{"user_id": 50001, "is_access_restricted": True}]
    assert telegram.of("b50001", "sendMessage")[0]["chat_id"] == 42
    assert [b.username for b in sessionbots.bots(store)] == ["acme_cactus_s1_bot"]
    assert oct((store.dir / sessionbots.POOL_FILE).stat().st_mode & 0o777) == "0o600"


def test_a_free_bot_is_used_again_with_a_new_token(store):
    telegram = FakeTelegram(cactus_updates=[made(1, 50001, "acme_cactus_s1_bot")])
    first = sessionbots.lease(store, "r1", "app", busy=lambda _: True, say=print, opener=telegram, clock=no_wait())
    old = first.files["telegram-token"].decode().strip()
    assert sessionbots.release(store, 50001, "r1", opener=telegram)
    assert old not in telegram.tokens  # the instance's copy stops working
    second = sessionbots.lease(store, "r2", "app", busy=lambda _: True, say=print, opener=telegram, clock=no_wait())
    assert second.bot.id == 50001 and second.files["telegram-token"] != first.files["telegram-token"]
    assert len(telegram.of("cactus", "sendMessage")) == 2  # the button and the bot ready: one tap in all


def test_a_bot_whose_session_no_longer_runs_is_free_and_a_running_ones_is_not(store):
    telegram = FakeTelegram(cactus_updates=[made(1, 50001, "acme_cactus_s1_bot")])
    sessionbots.lease(store, "r1", "app", busy=lambda _: True, say=print, opener=telegram, clock=no_wait())
    reused = sessionbots.lease(store, "r2", "app", busy=lambda sid: sid != "r1", say=print, opener=telegram,
                               clock=no_wait())
    assert reused.bot.id == 50001  # r1 ended without a release (the computer was off)
    telegram.updates["cactus"] = [made(5, 50002, "acme_cactus_s2_bot")]
    other = sessionbots.lease(store, "r3", "app", busy=lambda _: True, say=print, opener=telegram, clock=no_wait())
    assert other.bot.id == 50002  # r2 runs: a second bot, side by side
    assert {b.session for b in sessionbots.bots(store)} == {"r2", "r3"}


def test_a_release_keeps_the_new_token_for_the_next_lease(store):
    """One replacement per session, at its release: Telegram limits them (HTTP 429 for hours after a few in a row)."""
    telegram = FakeTelegram(cactus_updates=[made(1, 50001, "acme_cactus_s1_bot")])
    first = sessionbots.lease(store, "r1", "app", busy=lambda _: True, say=print, opener=telegram, clock=no_wait())
    assert sessionbots.bots(store)[0].token is None  # the instance has this one: not a token nobody has
    assert sessionbots.release(store, 50001, "r1", opener=telegram)
    kept = sessionbots.bots(store)[0].token
    assert kept and telegram.tokens[kept] == "b50001" and kept not in first.files["telegram-token"].decode()
    second = sessionbots.lease(store, "r2", "app", busy=lambda _: True, say=print, opener=telegram, clock=no_wait())
    assert second.files["telegram-token"].decode().strip() == kept and sessionbots.bots(store)[0].token is None
    assert len(telegram.of("cactus", "replaceManagedBotToken")) == 2  # the first lease and the release; not the second


def test_a_local_sessions_bot_keeps_its_token_and_has_no_signin(store):
    """A local session's token never left this computer: its release keeps it, sparing a replacement."""
    telegram = FakeTelegram(cactus_updates=[made(1, 50001, "acme_cactus_s1_bot")])
    first = sessionbots.lease(store, "cactus-1", "app", busy=lambda _: True, say=print, opener=telegram,
                              clock=no_wait(), local=True)
    token = first.files["telegram-token"].decode().strip()
    commands = [c["command"] for c in telegram.of("b50001", "setMyCommands")[0]["commands"]]
    assert "signin" not in commands and "revoke" in commands
    assert "local session cactus-1" in telegram.of("b50001", "sendMessage")[0]["text"]
    assert PROVIDER.open_lease(first.files, telegram).pairing.chat == "42"
    assert sessionbots.release(store, 50001, "cactus-1", opener=telegram, keep=token)
    assert sessionbots.bots(store)[0].token == token and token in telegram.tokens
    second = sessionbots.lease(store, "cactus-2", "app", busy=lambda _: True, say=print, opener=telegram,
                               clock=no_wait(), local=True)
    assert second.files["telegram-token"].decode().strip() == token
    assert len(telegram.of("cactus", "replaceManagedBotToken")) == 1  # the first lease only


def test_a_kept_token_telegram_no_longer_honours_is_replaced(store):
    telegram = FakeTelegram()
    store.write(sessionbots.POOL_FILE, json.dumps([{"id": 50001, "username": "acme_cactus_s1_bot",
                                                     "token": "50001:" + "S" * 35}]))
    lease = sessionbots.lease(store, "r1", "app", busy=lambda _: True, say=print, opener=telegram, clock=no_wait())
    assert telegram.tokens[lease.files["telegram-token"].decode().strip()] == "b50001"
    assert len(telegram.of("cactus", "replaceManagedBotToken")) == 1


def test_a_bot_made_ahead_spares_the_tap_at_the_second_start(store):
    telegram = FakeTelegram(cactus_updates=[made(1, 50001, "acme_cactus_s1_bot")])
    assert sessionbots.add(store, say=print, opener=telegram, clock=no_wait()).username == "acme_cactus_s1_bot"
    telegram.updates["cactus"] = [made(2, 50002, "acme_cactus_s2_bot")]
    assert sessionbots.add(store, say=print, opener=telegram, clock=no_wait()).id == 50002
    assert [b.session for b in sessionbots.bots(store)] == [None, None]
    first = sessionbots.lease(store, "r1", "app", busy=lambda _: True, say=print, opener=telegram, clock=no_wait())
    second = sessionbots.lease(store, "r2", "app", busy=lambda _: True, say=print, opener=telegram, clock=no_wait())
    assert {first.bot.id, second.bot.id} == {50001, 50002}
    assert len(telegram.of("cactus", "sendMessage")) == 4  # two buttons and two "ready": nothing asked at the starts


def test_without_bot_management_nothing_is_made(store):
    telegram = FakeTelegram(management=False)
    with pytest.raises(ChannelError, match="Bot Management Mode"):
        sessionbots.lease(store, "r1", "app", busy=lambda _: True, say=print, opener=telegram, clock=no_wait())
    assert not telegram.of("cactus", "sendMessage")


def test_no_tap_no_bot(store):
    telegram = FakeTelegram()
    with pytest.raises(ChannelError, match="no session bot was made"):
        sessionbots.lease(store, "r1", "app", busy=lambda _: True, say=print, opener=telegram, seconds=30,
                          clock=no_wait())
    assert telegram.of("cactus", "sendMessage")[-1]["reply_markup"] == {"remove_keyboard": True}
    assert sessionbots.bots(store) == []


def test_a_bot_never_started_is_linked_from_the_cactus_chat_until_it_is(store):
    telegram = FakeTelegram(cactus_updates=[made(1, 50001, "acme_cactus_s1_bot")], started=False)

    def start_it(request, timeout):
        if request.full_url.endswith("/getUpdates") and telegram.tokens.get(request.full_url.split("/bot")[1]
                                                                             .split("/")[0]) == "b50001":
            telegram.started.add("b50001")
            telegram.updates["b50001"] = [{"update_id": 3, "message": {"message_id": 3, "text": "/start abc",
                                                                       "from": {"id": 42}, "chat": {"id": 42,
                                                                                                    "type": "private"}}}]
        return telegram(request, timeout)

    lease = sessionbots.lease(store, "r1", "app", busy=lambda _: True, say=print, opener=start_it, clock=no_wait())
    link = telegram.of("cactus", "sendMessage")[-1]["reply_markup"]["inline_keyboard"][0][0]
    assert link["url"].startswith("https://t.me/acme_cactus_s1_bot?start=")
    assert lease.bot.session == "r1" and telegram.of("b50001", "sendMessage")


def test_a_failed_lease_frees_the_bot_and_rotates_its_token(store):
    telegram = FakeTelegram(cactus_updates=[made(1, 50001, "acme_cactus_s1_bot")])
    telegram.fail[("b50001", "deleteWebhook")] = "Too Many Requests"
    with pytest.raises(ChannelError):
        sessionbots.lease(store, "r1", "app", busy=lambda _: True, say=print, opener=telegram, clock=no_wait())
    assert [b.session for b in sessionbots.bots(store)] == [None]
    assert len(telegram.of("cactus", "replaceManagedBotToken")) == 2


def test_a_token_telegram_will_not_replace_yet_says_when_and_what_to_do(store):
    """Each session re-keys its bot once: a few sessions in a row reach Telegram's limit, said as a time and a way out."""
    telegram = FakeTelegram(cactus_updates=[made(1, 50001, "acme_cactus_s1_bot")])
    telegram.fail[("cactus", "replaceManagedBotToken")] = "Too Many Requests: retry after 3600"
    with pytest.raises(ChannelError, match=r"will not give @acme_cactus_s1_bot a new token before \d\d:\d\d.*"
                                           r"-s channel\.type="):
        sessionbots.lease(store, "r1", "app", busy=lambda _: True, say=print, opener=telegram, clock=no_wait())
    assert [b.session for b in sessionbots.bots(store)] == [None]
    assert sessionbots.rate_limited("Telegram refused x: HTTP 500 oops", "b") is None


def test_the_pool_reads_only_what_it_wrote(store):
    store.write(sessionbots.POOL_FILE, json.dumps([{"id": 5, "username": "ok_bot"}, {"id": True, "username": "x"},
                                                   {"id": 6, "username": "not a name"}, "junk"]))
    assert [(b.id, b.username, b.session) for b in sessionbots.bots(store)] == [(5, "ok_bot", None)]
    store.write(sessionbots.POOL_FILE, "not json")
    assert sessionbots.bots(store) == []


def test_a_release_without_telegram_still_frees_the_bot(store):
    store.write(sessionbots.POOL_FILE, json.dumps([{"id": 5, "username": "ok_bot", "session": "r1"}]))

    def offline(request, timeout):
        raise OSError("no network")

    assert not sessionbots.release(store, 5, "r1", opener=offline)
    assert sessionbots.bots(store)[0].session is None



def test_a_late_release_leaves_the_next_sessions_token_alone(store):
    """CHAN-5: once another session leased the bot, its token is that session's: not replaced."""
    telegram = FakeTelegram(cactus_updates=[made(1, 50001, "acme_cactus_s1_bot")])
    sessionbots.lease(store, "r1", "app", busy=lambda _: False, say=print, opener=telegram, clock=no_wait())
    second = sessionbots.lease(store, "r2", "app", busy=lambda _: False, say=print, opener=telegram, clock=no_wait())
    token = second.files["telegram-token"].decode().strip()
    assert sessionbots.release(store, 50001, "r1", opener=telegram)
    assert token in telegram.tokens and sessionbots.bots(store)[0].session == "r2"

def test_bots_no_session_uses_are_given_up_and_forgotten(store):
    telegram = FakeTelegram(cactus_updates=[made(1, 50001, "acme_cactus_s1_bot")])
    first = sessionbots.lease(store, "r1", "app", busy=lambda _: True, say=print, opener=telegram, clock=no_wait())
    telegram.updates["cactus"] = [made(2, 50002, "acme_cactus_s2_bot")]
    sessionbots.lease(store, "r2", "app", busy=lambda s: s == "r1", say=print, opener=telegram, clock=no_wait())
    old = first.files["telegram-token"].decode().strip()
    retired, kept = sessionbots.retire(store, busy=lambda s: s == "r2", opener=telegram)
    assert [b.username for b in retired] == ["acme_cactus_s1_bot"] and [b.username for b in kept] == ["acme_cactus_s2_bot"]
    assert old not in telegram.tokens  # nobody has a working token of it any more
    assert telegram.of("b50001", "setMyName")[-1] == {"name": sessionbots.RETIRED_NAME}
    assert telegram.of("b50001", "setMyCommands")[-1] == {"commands": []}
    assert "@BotFather" in telegram.of("b50001", "setMyDescription")[-1]["description"]
    assert {"user_id": 50001, "is_access_restricted": True} in telegram.of("cactus", "setManagedBotAccessSettings")
    assert [b.username for b in sessionbots.bots(store)] == ["acme_cactus_s2_bot"]  # the running one stays
    assert "/deletebot" in sessionbots.deletion_help(retired) and "@acme_cactus_s1_bot" in sessionbots.deletion_help(retired)


def test_a_bot_already_deleted_is_only_forgotten_and_telegram_down_keeps_them(store):
    telegram = FakeTelegram(cactus_updates=[made(1, 50001, "acme_cactus_s1_bot")])
    sessionbots.lease(store, "r1", "app", busy=lambda _: True, say=print, opener=telegram, clock=no_wait())
    telegram.fail[("cactus", "replaceManagedBotToken")] = "Bad Request: BOT_INVALID"
    retired, kept = sessionbots.retire(store, busy=lambda _: False, opener=telegram)
    assert [b.id for b in retired] == [50001] and sessionbots.bots(store) == []
    telegram.fail.clear()
    telegram.updates["cactus"] = [made(2, 50002, "acme_cactus_s2_bot")]
    sessionbots.lease(store, "r2", "app", busy=lambda _: False, say=print, opener=telegram, clock=no_wait())
    telegram.fail[("cactus", "replaceManagedBotToken")] = "Internal Server Error"
    with pytest.raises(ChannelError):
        sessionbots.retire(store, busy=lambda _: False, opener=telegram)
    assert [b.id for b in sessionbots.bots(store)] == [50002]  # kept, to give up again later


def test_another_cactus_bot_retires_the_old_ones_first(store, tmp_path, monkeypatch):
    from cactus import channel_telegram, remote

    telegram = FakeTelegram(cactus_updates=[made(1, 50001, "acme_cactus_s1_bot")])
    sessionbots.lease(store, "r1", "app", busy=lambda _: True, say=print, opener=telegram, clock=no_wait())
    new_token = "987654321:" + "N" * 35
    telegram.tokens[new_token] = "other"
    monkeypatch.setattr(remote, "open_ids", lambda layout: {"r1"})
    with pytest.raises(ChannelError, match="still talks through @acme_cactus_s1_bot"):
        channel_telegram.begin(store, new_token, opener=telegram)
    assert store.secret(PROVIDER) == CACTUS_TOKEN  # not replaced while a session uses one of its bots
    monkeypatch.setattr(remote, "open_ids", lambda layout: set())
    channel_telegram.begin(store, new_token, opener=telegram)
    assert store.secret(PROVIDER) == new_token and sessionbots.bots(store) == []
    assert telegram.of("b50001", "setMyName")[-1] == {"name": sessionbots.RETIRED_NAME}


def test_a_new_token_of_the_same_cactus_bot_keeps_its_session_bots(store, monkeypatch):
    """The old token, replaced in @BotFather, no longer works: the bot is the same by its token's id."""
    from cactus import channel_telegram, remote

    telegram = FakeTelegram(cactus_updates=[made(1, 50001, "acme_cactus_s1_bot")])
    sessionbots.lease(store, "r1", "app", busy=lambda _: True, say=print, opener=telegram, clock=no_wait())
    new_token = "123456789:" + "R" * 35
    del telegram.tokens[CACTUS_TOKEN]  # revoked
    telegram.tokens[new_token] = "cactus"
    monkeypatch.setattr(remote, "open_ids", lambda layout: {"r1"})
    channel_telegram.begin(store, new_token, opener=telegram)
    assert store.secret(PROVIDER) == new_token
    assert [b.username for b in sessionbots.bots(store)] == ["acme_cactus_s1_bot"]
