"""The phone channel's routes (api/routes/channel.py): pairing and the authenticator, the service faked."""

import time

import pytest
from fastapi.testclient import TestClient

from api import session_manager as sm_module
from api.routes import channel as routes
from api.routes import config as config_routes
from api.session_manager import SessionManager
from cactus import totp
from cactus.channel import ChannelError, ChannelStore, Pairing, PairingStart, Provider

from .conftest import api_headers


@pytest.fixture
def store(layout, monkeypatch):
    monkeypatch.setattr(routes, "Layout", lambda: layout)
    return ChannelStore(layout.channel)


@pytest.fixture
def fake_service(monkeypatch):
    calls = []

    def begin(store, secret=None, opener=None):
        if secret == "bad":  # pragma: allowlist secret
            raise ChannelError("this is not a bot token")
        calls.append(("begin", secret))
        return PairingStart(code="c0de", link="https://example.invalid/bot?start=c0de", bot="cactus_bot",
                            instructions="send c0de to the bot")

    def finish(store, start, seconds=180, opener=None):
        calls.append(("finish", start.code))
        return Pairing(chat="42", user="42", username="jane", bot="cactus_bot")

    service = Provider(type="telegram", title="Telegram", secret_file="telegram-token", secret_label="Bot token",  # labels  # pragma: allowlist secret
                       secret_help="from the bot father", open=lambda store, opener: None, begin=begin, finish=finish)  # pragma: allowlist secret
    monkeypatch.setattr(routes, "provider", lambda kind: service)
    return calls


@pytest.fixture
def client(monkeypatch, layout):
    monkeypatch.setattr(sm_module, "_manager", SessionManager(layout=layout))
    from api.main import app

    with TestClient(app, base_url="http://127.0.0.1:8420") as client:
        client.headers.update(api_headers())
        yield client


def test_pairing_in_two_steps(client, store, fake_service):
    started = client.post("/api/channel/pairing", json={"secret": "123:abc"}).json()
    assert (started["bot"], started["code"]) == ("cactus_bot", "c0de") and "secret" not in started
    paired = client.post("/api/channel/pairing/wait", json={}).json()
    assert paired["username"] == "jane"
    assert fake_service == [("begin", "123:abc"), ("finish", "c0de")]
    assert client.post("/api/channel/pairing/wait", json={}).status_code == 409  # once


def test_a_bad_secret_is_a_400(client, store, fake_service):
    response = client.post("/api/channel/pairing", json={"secret": "bad"})
    assert response.status_code == 400 and "not a bot token" in response.json()["detail"]


def test_authenticator_kept_only_after_a_matching_code(client, store, monkeypatch):
    monkeypatch.setattr(routes, "_qr_svg", lambda uri: None)
    started = client.post("/api/channel/authenticator").json()
    seed = started["key"].replace(" ", "")
    assert started["uri"].startswith("otpauth://totp/") and seed in started["uri"]
    assert client.post("/api/channel/authenticator/verify", json={"code": "000000"}).status_code == 400
    assert store.totp_seed() is None
    code = totp.code_at(seed, int(time.time() // 30))
    assert client.post("/api/channel/authenticator/verify", json={"code": code}).json() == {"saved": True}
    assert store.totp_seed() == seed
    assert client.post("/api/channel/authenticator/verify", json={"code": code}).status_code == 409


def test_the_starts_entry_is_a_seed_of_its_own(client, store, monkeypatch):
    monkeypatch.setattr(routes, "_qr_svg", lambda uri: None)
    started = client.post("/api/channel/authenticator?starts=true").json()
    seed = started["key"].replace(" ", "")
    assert "starts" in started["uri"]
    code = totp.code_at(seed, int(time.time() // 30))
    assert client.post("/api/channel/authenticator/verify", json={"code": code}).status_code == 409  # not the sessions'
    assert client.post("/api/channel/authenticator/verify", json={"code": code, "starts": True}).json() == {"saved": True}
    assert store.totp_seed(starts=True) == seed and store.totp_seed() is None


def test_the_companions_code(client, store, fake_service, monkeypatch, layout):
    import botocore.session

    from api.routes import config as config_routes
    monkeypatch.setattr(config_routes, "Layout", lambda: layout)

    assert client.post("/api/channel/companion", json={}).status_code == 409  # Telegram first
    store.save_pairing(routes._service(None), Pairing(chat="42", user="42", username="jane", bot="cactus_bot"))
    start = "https://d-1234567890.awsapps.com/start"
    monkeypatch.setattr(botocore.session, "get_session", lambda: type("S", (), {"full_config": {"profiles": {"dev": {
        "sso_start_url": start, "sso_region": "eu-west-1", "sso_account_id": "111122223333",
        "sso_role_name": "Dev"}}}})())
    monkeypatch.setattr(routes.shutil, "which", lambda name: "/usr/bin/qrencode")
    shown, opened = [], []
    monkeypatch.setattr(routes, "_qr_svg", lambda text: shown.append(text) or "<svg/>")
    from cactus import companion, sessionbots
    monkeypatch.setattr(sessionbots, "cactus_bot", lambda store: ("api", Pairing(chat="42", user="42")))
    monkeypatch.setattr(companion, "open_from_chat", lambda api, chat, url: opened.append((chat, url)))
    from cactus import remotesetup

    def not_hosted(layout, config, say=print, make=False, session=None, restore=False, pairing=False):
        raise remotesetup.SetupError("the companion's page is not hosted yet: Set up")
    monkeypatch.setattr(remotesetup, "prepare_page", not_hosted)
    refused = client.post("/api/channel/companion", json={})
    assert refused.status_code == 409 and "Set up" in refused.json()["detail"]  # Set up hosts it, not this call
    page, asked, recorded = "https://d111111abcdef8.cloudfront.net/", [], []

    def prepared(layout, config, say=print, make=False, session=None, restore=False, pairing=False):
        asked.append((make, restore, pairing))
        return page, {"url": page, "restore": restore}
    monkeypatch.setattr(remotesetup, "prepare_page", prepared)
    monkeypatch.setattr(remotesetup, "record_page", lambda layout, record: recorded.append(record))
    first = client.post("/api/channel/companion", json={}).json()
    assert opened == [("42", page)]  # the cactus chat's button opens it
    assert first["created"] and first["portals"] == [start] and first["bot"] == "cactus_bot"
    assert shown[0].startswith("cactus-pair:") and not {"key", "text"} & set(first)  # the key only in the picture
    again = client.post("/api/channel/companion", json={}).json()
    assert not again["created"] and again["fingerprint"] == first["fingerprint"]
    renewed = client.post("/api/channel/companion", json={"new_key": True}).json()
    assert renewed["created"] and renewed["fingerprint"] != first["fingerprint"]
    # R6: never made here (Set up does), and a computer with no record of the page can pair: this is the screen.
    assert asked[0] == (False, False, True) and recorded[-1] == {"url": page, "restore": True}


def test_a_new_key_that_fails_records_no_page(client, store, fake_service, monkeypatch, layout):
    """S4: the page is recorded only once the new key is there, so a failure in between leaves the old one untrusted."""
    import botocore.session

    from cactus import companion, remotesetup, sessionbots

    store.save_pairing(routes._service(None), Pairing(chat="42", user="42", username="jane", bot="cactus_bot"))
    companion.Pairing.create(store.dir, [("https://d-1234567890.awsapps.com/start", "eu-west-1")])  # the one in use
    monkeypatch.setattr(botocore.session, "get_session", lambda: type("S", (), {"full_config": {"profiles": {"dev": {
        "sso_start_url": "https://d-1234567890.awsapps.com/start", "sso_region": "eu-west-1",
        "sso_account_id": "111122223333", "sso_role_name": "Dev"}}}})())
    monkeypatch.setattr(routes, "_qr_svg", lambda text: "<svg/>")
    monkeypatch.setattr(sessionbots, "cactus_bot", lambda store: ("api", Pairing(chat="42", user="42")))
    prepared, recorded = [], []
    monkeypatch.setattr(remotesetup, "prepare_page", lambda *a, **k: prepared.append(k) or ("https://d1.cloudfront.net/", {}))
    monkeypatch.setattr(remotesetup, "record_page", lambda layout, record: recorded.append(record))
    monkeypatch.setattr(routes.shutil, "which", lambda name: None)
    missing = client.post("/api/channel/companion", json={"new_key": True})
    assert missing.status_code == 400 and "apt install qrencode" in missing.json()["detail"]  # says how to fix it
    assert prepared == []  # checked before anything is sent
    monkeypatch.setattr(config_routes, "Layout", lambda: layout)  # the status reads this layout, not the real home's
    assert client.get("/api/config").json()["channel"]["qrencode"] is False  # the Mobile page says so up front

    def fails(api, chat, url):
        raise ChannelError("the cactus bot is down")
    monkeypatch.setattr(routes.shutil, "which", lambda name: "/usr/bin/qrencode")
    monkeypatch.setattr(companion, "open_from_chat", fails)
    assert client.post("/api/channel/companion", json={"new_key": True}).status_code == 400
    assert len(prepared) == 1 and recorded == []
    status = client.get("/api/config").json()["channel"]
    assert status["companion_paired"] is True and status["qrencode"] is True




def test_session_bots_are_listed_and_given_up(client, store, monkeypatch):
    from cactus import remote, sessionbots
    from cactus.sessionbots import SessionBot

    monkeypatch.setattr(sessionbots, "bots", lambda store: [SessionBot(1, "a_bot", "r1"), SessionBot(2, "b_bot")])
    assert client.get("/api/channel/bots").json() == [{"username": "a_bot", "session": "r1"},
                                                       {"username": "b_bot", "session": None}]
    monkeypatch.setattr(remote, "open_ids", lambda layout: {"r1"})
    asked = []
    monkeypatch.setattr(sessionbots, "retire", lambda store, busy: asked.append((busy("r1"), busy("r2"))) or (
        [SessionBot(2, "b_bot")], [SessionBot(1, "a_bot", "r1")]))
    given_up = client.post("/api/channel/bots/remove").json()
    assert asked == [(True, False)] and given_up["retired"] == ["b_bot"] and given_up["kept"] == ["a_bot"]
    assert "@BotFather" in given_up["help"]
