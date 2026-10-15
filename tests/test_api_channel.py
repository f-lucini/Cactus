"""The phone channel's routes (api/routes/channel.py): pairing and the authenticator, the service faked."""

import time

import pytest
from fastapi.testclient import TestClient

from api import session_manager as sm_module
from api.routes import channel as routes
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
        if secret == "bad":
            raise ChannelError("this is not a bot token")
        calls.append(("begin", secret))
        return PairingStart(code="c0de", link="https://example.invalid/bot?start=c0de", bot="cactus_bot",
                            instructions="send c0de to the bot")

    def finish(store, start, seconds=180, opener=None):
        calls.append(("finish", start.code))
        return Pairing(chat="42", user="42", username="jane", bot="cactus_bot")

    service = Provider(type="telegram", title="Telegram", secret_file="telegram-token", secret_label="Bot token",
                       secret_help="from the bot father", open=lambda store, opener: None, begin=begin, finish=finish)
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
    monkeypatch.setattr(companion, "check_page", lambda url: None)
    assert client.post("/api/channel/companion", json={}).status_code == 409  # no page yet (channel.companion)
    monkeypatch.setattr(routes, "Config", type("Config", (), {"load": staticmethod(lambda: type("C", (), {
        "channel": type("Ch", (), {"companion": "https://app1.tgcloud.ai/", "type": "telegram"})()})())}))
    first = client.post("/api/channel/companion", json={}).json()
    assert opened == [("42", "https://app1.tgcloud.ai/")]  # the cactus chat's button opens it
    assert first["created"] and first["portals"] == [start] and first["bot"] == "cactus_bot"
    assert shown[0].startswith("cactus-pair:") and not {"key", "text"} & set(first)  # the key only in the picture
    again = client.post("/api/channel/companion", json={}).json()
    assert not again["created"] and again["fingerprint"] == first["fingerprint"]
    renewed = client.post("/api/channel/companion", json={"new_key": True}).json()
    assert renewed["created"] and renewed["fingerprint"] != first["fingerprint"]
    status = client.get("/api/config").json()["channel"]
    assert status["companion_paired"] is True


def test_the_companions_page_to_host(client, store, monkeypatch):
    from cactus import companion, sessionbots

    sent = []

    class Api:
        def send_document(self, chat, name, data, caption):
            sent.append((chat, name, data))

    monkeypatch.setattr(sessionbots, "cactus_bot", lambda store: (Api(), Pairing(chat="42", user="42")))
    page = client.post("/api/channel/companion/page").json()
    assert page["sent"] and page["html"].encode() == companion.page()
    assert sent == [("42", "index.html", companion.page())]
