"""Signing in from the phone (companion.py): pairing, requests, the sealed reply, the token on the instance."""

import hashlib
import hmac
import json
import os
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from cactus import companion
from cactus.companion import (REPLY_PREFIX, CompanionError, Pairing, Tokens, b64u, open_reply, portals,
                              request_payload, session_key, sso_of, unb64u)

START = "https://d-1234567890.awsapps.com/start"
OTHER = "https://acme.awsapps.com/start"
NOW = datetime(2030, 1, 1, 12, 0, tzinfo=timezone.utc)

FULL_CONFIG = {
    "profiles": {
        "dev": {"sso_session": "acme", "sso_account_id": "111122223333", "sso_role_name": "Developers"},
        "legacy": {"sso_start_url": START, "sso_region": "eu-west-1", "sso_account_id": "444455556666",
                   "sso_role_name": "ReadOnly"},
        "keys": {"aws_access_key_id": "AKIA..."},
        "broken": {"sso_session": "missing", "sso_account_id": "111122223333", "sso_role_name": "X"},
    },
    "sso_sessions": {"acme": {"sso_start_url": OTHER, "sso_region": "eu-south-1"}},
}


def cache(**overrides):
    data = {"startUrl": START, "region": "eu-west-1", "accessToken": "access-1", "expiresAt": "2030-01-01T13:00:00Z",
            "clientId": "client", "clientSecret": "secret", "registrationExpiresAt": "2030-03-01T00:00:00Z",  # fake  # pragma: allowlist secret
            "refreshToken": "refresh-1"}
    data.update(overrides)
    return data


def seal(key, nonce, content, flag=1, iv=b"\x01" * 12):
    """What companion.js sends: the cache, deflated (flag 1), sealed with the session's key."""
    plain = json.dumps(content).encode() if not isinstance(content, bytes) else content
    if flag == 1:
        packer = zlib.compressobj(wbits=-15)
        plain = packer.compress(plain) + packer.flush()
    sealed = AESGCM(session_key(key, nonce)).encrypt(iv, plain, nonce + bytes([flag]))
    return REPLY_PREFIX + b64u(bytes([flag]) + iv + sealed)


class TestTheComputersSide:
    def test_profiles_signing_in_with_identity_center(self):
        assert sso_of(FULL_CONFIG, "dev") == {"start_url": OTHER, "region": "eu-south-1", "account": "111122223333",
                                              "role": "Developers"}
        assert sso_of(FULL_CONFIG, "legacy")["start_url"] == START
        assert sso_of(FULL_CONFIG, "keys") is None and sso_of(FULL_CONFIG, "broken") is None
        assert portals(FULL_CONFIG) == [(OTHER, "eu-south-1"), (START, "eu-west-1")]

    def test_the_pairing_is_kept_while_it_matches(self, tmp_path):
        first, created = Pairing.ensure(tmp_path, [(START, "eu-west-1")])
        assert created and oct((tmp_path / companion.KEY_FILE).stat().st_mode & 0o777) == "0o600"
        again, created = Pairing.ensure(tmp_path, [(START, "eu-west-1")])
        assert not created and again.key == first.key
        moved, created = Pairing.ensure(tmp_path, [(START, "eu-west-1"), (OTHER, "eu-south-1")])
        assert created and moved.key != first.key  # a new portal: the companion scans again
        renewed, created = Pairing.ensure(tmp_path, moved.portals, new_key=True)
        assert created and renewed.key != moved.key

    def test_the_pairing_code(self, tmp_path):
        pairing = Pairing.create(tmp_path, [(START, "eu-west-1")])
        text = pairing.text()
        assert text.startswith(companion.PAIR_PREFIX)
        data = json.loads(text[len(companion.PAIR_PREFIX):])
        assert data == {"v": 2, "k": b64u(pairing.key), "p": [[START, "eu-west-1"]]}
        assert len(pairing.fingerprint()) == 19 and pairing.fingerprint().count(" ") == 3

    def test_a_request_names_the_sessions_bot_and_is_authenticated(self):
        key, nonce = os.urandom(32), os.urandom(16)
        payload = request_payload(key, nonce, NOW, 3, "acme_cactus_s1_bot")
        assert all(c.isalnum() or c in "-_" for c in payload)  # as is in an address
        raw = unb64u(payload)
        assert raw[0] == 2 and raw[1:17] == nonce and int.from_bytes(raw[17:21], "big") == int(NOW.timestamp())
        assert raw[21] == 3 and raw[23:23 + raw[22]] == b"acme_cactus_s1_bot"
        size = 23 + raw[22]
        assert raw[size:] == hmac.new(key, companion.REQUEST_LABEL + raw[:size], hashlib.sha256).digest()[:16]
        assert companion.request_url("https://app1.tgcloud.ai/", payload) == f"https://app1.tgcloud.ai/?r={payload}"
        for bot in ("", "x", "not a bot", "a" * 40):
            with pytest.raises(CompanionError):
                request_payload(key, nonce, NOW, 3, bot)

    def test_the_session_key_is_rfc_5869(self):
        key, nonce = os.urandom(32), os.urandom(16)
        expected = HKDF(algorithm=hashes.SHA256(), length=32, salt=nonce, info=companion.SEAL_INFO).derive(key)
        assert session_key(key, nonce) == expected


class TestTheReply:
    key, nonce = os.urandom(32), os.urandom(16)

    def test_opened_with_the_sessions_key(self):
        assert open_reply(session_key(self.key, self.nonce), self.nonce, seal(self.key, self.nonce, cache())) == cache()
        assert open_reply(session_key(self.key, self.nonce), self.nonce,
                          seal(self.key, self.nonce, cache(), flag=0)) == cache()

    def test_another_sessions_reply_is_refused(self):
        other = os.urandom(16)
        with pytest.raises(CompanionError, match="not for this session"):
            open_reply(session_key(self.key, self.nonce), self.nonce, seal(self.key, other, cache()))

    def test_tampering_and_other_text_are_refused(self):
        reply = seal(self.key, self.nonce, cache())
        tampered = reply[:-2] + ("A" if reply[-2] != "A" else "B") + reply[-1]
        for text in (tampered, "hello", REPLY_PREFIX + "!!", REPLY_PREFIX + b64u(b"\x07" + b"x" * 40)):
            with pytest.raises(CompanionError):
                open_reply(session_key(self.key, self.nonce), self.nonce, text)

    def test_fields_are_checked(self):
        for broken in (cache(accessToken=""), cache(expiresAt="soon"), cache(clientSecret="x" * 9000),
                       {"startUrl": START}, ["not", "a", "mapping"]):
            with pytest.raises(CompanionError):
                open_reply(session_key(self.key, self.nonce), self.nonce, seal(self.key, self.nonce, broken))
        without = {k: v for k, v in cache().items() if k != "refreshToken"}
        assert open_reply(session_key(self.key, self.nonce), self.nonce,
                          seal(self.key, self.nonce, without))["refreshToken"] == ""

    def test_a_compression_bomb_stops_at_the_cap(self):
        bomb = json.dumps({"x": "a" * (companion.MAX_CACHE_BYTES * 4)}).encode()
        reply = seal(self.key, self.nonce, bomb)
        assert len(reply) < companion.MAX_REPLY_CHARS
        with pytest.raises(CompanionError, match="too large"):
            open_reply(session_key(self.key, self.nonce), self.nonce, reply)


class FakeIdentityCenter:
    """sso-oidc's CreateToken and sso's GetRoleCredentials and Logout."""

    def __init__(self, refresh_fails=False):
        self.calls = []
        self.refresh_fails = refresh_fails

    def __call__(self, service, region):
        def create_token(**kwargs):
            self.calls.append(("create_token", kwargs["refreshToken"]))
            if self.refresh_fails:
                raise RuntimeError("InvalidGrantException")
            return {"accessToken": "access-2", "expiresIn": 3600, "refreshToken": "refresh-2"}

        def get_role_credentials(**kwargs):
            self.calls.append(("get_role_credentials", kwargs["accountId"], kwargs["roleName"], kwargs["accessToken"]))
            return {"roleCredentials": {"accessKeyId": "ASIA", "secretAccessKey": "S", "sessionToken": "T",
                                        "expiration": int((NOW + timedelta(hours=1)).timestamp() * 1000)}}

        def logout(**kwargs):
            self.calls.append(("logout", kwargs["accessToken"]))

        return SimpleNamespace(create_token=create_token, get_role_credentials=get_role_credentials, logout=logout)


class TestTokens:
    def test_the_token_is_used_then_refreshed_near_its_end(self, tmp_path):
        idc = FakeIdentityCenter()
        tokens = Tokens(tmp_path, client=idc)
        tokens.save(cache())
        assert tokens.access_token(NOW) == "access-1" and not idc.calls
        assert tokens.access_token(NOW + timedelta(minutes=55)) == "access-2"
        saved = tokens.read()
        assert saved["refreshToken"] == "refresh-2" and saved["expiresAt"] == "2030-01-01T13:55:00Z"
        assert oct(tokens.path.stat().st_mode & 0o777) == "0o600"

    def test_a_failed_refresh_keeps_what_is_left_then_asks_for_a_sign_in(self, tmp_path):
        tokens = Tokens(tmp_path, client=FakeIdentityCenter(refresh_fails=True))
        tokens.save(cache())
        assert tokens.access_token(NOW + timedelta(minutes=55)) == "access-1"
        assert not tokens.renewable(NOW + timedelta(minutes=61))
        with pytest.raises(CompanionError, match="sign in again"):
            tokens.access_token(NOW + timedelta(minutes=61))

    def test_without_a_refresh_token_it_lasts_its_hour(self, tmp_path):
        idc = FakeIdentityCenter()
        tokens = Tokens(tmp_path, client=idc)
        tokens.save(cache(refreshToken=""))
        assert tokens.access_token(NOW + timedelta(minutes=55)) == "access-1" and not idc.calls
        assert not tokens.renewable(NOW + timedelta(minutes=61))

    def test_role_credentials_are_reused_until_near_their_end(self, tmp_path):
        idc = FakeIdentityCenter()
        tokens = Tokens(tmp_path, client=idc)
        tokens.save(cache())
        first = tokens.role_credentials("111122223333", "Developers", NOW)
        assert first["Version"] == 1 and first["AccessKeyId"] == "ASIA" and first["Expiration"] == "2030-01-01T13:00:00Z"
        tokens.role_credentials("111122223333", "Developers", NOW + timedelta(minutes=30))
        assert [c[0] for c in idc.calls] == ["get_role_credentials"]
        tokens.save(cache(accessToken="access-new"))  # a new sign-in drops the role credentials of the old one
        tokens.role_credentials("111122223333", "Developers", NOW)
        assert idc.calls[-1][-1] == "access-new"

    def test_no_sign_in_yet(self, tmp_path):
        with pytest.raises(CompanionError, match="no sign-in"):
            Tokens(tmp_path, client=FakeIdentityCenter()).role_credentials("111122223333", "Developers", NOW)

    def test_logout_invalidates_then_forgets(self, tmp_path):
        idc = FakeIdentityCenter()
        tokens = Tokens(tmp_path, client=idc)
        tokens.save(cache())
        tokens.role_credentials("111122223333", "Developers", NOW)
        assert tokens.logout() and idc.calls[-1] == ("logout", "access-1")
        assert tokens.read() is None and not list(Path(tmp_path).glob("role-*.json"))
        assert not tokens.logout()  # nothing left

    def test_logout_and_save_wait_for_a_refresh_in_flight(self, tmp_path):
        import threading

        tokens = Tokens(tmp_path, client=FakeIdentityCenter())
        tokens.save(cache())
        held = tokens._locked()  # what a refresh in another process holds while it calls Identity Center
        try:
            calls = [threading.Thread(target=tokens.logout), threading.Thread(target=tokens.save, args=(cache(),))]
            for call in calls:
                call.start()
                call.join(timeout=0.3)
                assert call.is_alive()  # waits for the lock
            assert tokens.read()["accessToken"] == "access-1"
        finally:
            held.close()
        for call in calls:
            call.join(timeout=5)
            assert not call.is_alive()

    def test_role_credentials_issued_during_a_logout_are_not_kept(self, tmp_path):
        idc = FakeIdentityCenter()
        tokens = Tokens(tmp_path, client=idc)
        tokens.save(cache())
        issue = idc.__call__

        def logged_out_meanwhile(service, region):
            client = issue(service, region)
            if service == "sso":
                get = client.get_role_credentials
                client.get_role_credentials = lambda **kw: (Tokens(tmp_path, client=idc).logout(), get(**kw))[1]
            return client
        tokens._client = logged_out_meanwhile
        assert tokens.role_credentials("111122223333", "Developers", NOW)["AccessKeyId"] == "ASIA"
        assert tokens.read() is None and not list(Path(tmp_path).glob("role-*.json"))


def test_the_companion_page_and_this_module_agree():
    """The constants companion.js shares with companion.py, so a change on one side is seen."""
    script = (companion.PAGE_DIR / "companion.js").read_text()
    for name, value in (("REQUEST_LABEL", companion.REQUEST_LABEL.decode()), ("SEAL_INFO", companion.SEAL_INFO.decode()),
                        ("PAIR_PREFIX", companion.PAIR_PREFIX), ("REPLY_PREFIX", companion.REPLY_PREFIX),
                        ("REDIRECT_URI", companion.REDIRECT_URI)):
        assert f'const {name} = "{value}";' in script, name
    assert f"const VERSION = {companion.VERSION};" in script and f"const MAC_BYTES = {companion.MAC_BYTES};" in script
    assert "localStorage" not in script.split("*/", 1)[1].replace("never localStorage", "")  # only the bot's storage
    source = (companion.PAGE_DIR / "index.html").read_text()
    assert "script-src 'self' https://telegram.org;" in source and "connect-src https://*.amazonaws.com;" in source
    assert "<script>" not in source  # no inline script in the source: page() puts it in, allowed by its hash


class TestThePage:
    def test_one_file_its_script_allowed_by_its_hash_only(self):
        import base64
        import re

        built = companion.page().decode()
        assert built == companion.page().decode()  # the same every time: its hash is what the computer checks
        assert 'src="companion.js"' not in built and "'self'" not in built
        script = re.search(r"<script>(.*?)</script>", built, re.S).group(1)
        digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
        assert f"script-src 'sha256-{digest}' https://telegram.org;" in built
        assert script.strip() == (companion.PAGE_DIR / "companion.js").read_text().strip()

    def test_the_hosted_page_is_checked_byte_for_byte(self):
        class Response:
            def __init__(self, body):
                self.body = body

            def read(self, limit):
                return self.body[:limit]

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        seen = []

        def serving(body):
            def opener(request, timeout):
                seen.append(request.full_url)
                return Response(body)
            return opener

        companion.check_page("https://app1.tgcloud.ai/", opener=serving(companion.page()))
        assert seen == ["https://app1.tgcloud.ai/"]
        with pytest.raises(CompanionError, match="not this release's companion"):
            companion.check_page("https://app1.tgcloud.ai/", opener=serving(companion.page() + b"<!-- -->"))

        def unreachable(request, timeout):
            raise OSError("no route")

        with pytest.raises(CompanionError, match="could not be read"):
            companion.check_page("https://app1.tgcloud.ai/", opener=unreachable)

    def test_the_buttons_open_the_page_from_the_cactus_bot(self):
        sent = []

        class Api:
            def call(self, method, params):
                sent.append((method, params))

            def send(self, chat, text, buttons=None, markup=None):
                sent.append(("sendMessage", {"chat": chat, "markup": markup}))
                return "7"

        companion.open_from_chat(Api(), "42", "https://app1.tgcloud.ai/")
        assert sent[0] == ("setChatMenuButton", {"chat_id": 42, "menu_button": {
            "type": "web_app", "text": "Companion", "web_app": {"url": "https://app1.tgcloud.ai/"}}})
        assert sent[1][1]["markup"]["inline_keyboard"][0][0]["web_app"] == {"url": "https://app1.tgcloud.ai/"}
        assert companion.send_signin_button(Api(), "42", "https://app1.tgcloud.ai/", "abc", "r1", "app") == "7"
        assert sent[2][1]["markup"]["inline_keyboard"][0][0] == {"text": "Sign in",
                                                                  "web_app": {"url": "https://app1.tgcloud.ai/?r=abc"}}
