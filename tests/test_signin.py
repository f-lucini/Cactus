"""Signing in to AWS again from the Web UI and the extension (ssologin.start_sso_login, api/routes/signin.py)."""

import io

import pytest

from cactus import ssologin

from .test_api import client  # noqa: F401  (the app with a throwaway session manager, signed in)

CONFIG = {
    "profiles": {"dev": {"sso_session": "corp", "sso_account_id": "123456789012"},
                 "chained": {"source_profile": "dev", "role_arn": "arn:aws:iam::123456789012:role/X"},
                 "keys": {}},
    "sso_sessions": {"corp": {"sso_start_url": "https://example.awsapps.com/start"}},
}


class FakeProcess:
    """`aws sso login --no-browser` as it prints: the address and the code, then it waits for the approval."""

    started: list = []

    def __init__(self, args, **kwargs):
        FakeProcess.started.append(args)
        self.stdout = io.StringIO(
            "Browser will not be automatically opened.\n"
            "Please visit the following URL:\n\nhttps://example.awsapps.com/start/#/device\n\n"
            "Then enter the code:\n\nABCD-EFGH\n")

    def poll(self):
        return None

    def wait(self):
        return 0

    def kill(self):
        pass


@pytest.fixture
def fake_cli(monkeypatch):
    FakeProcess.started = []
    monkeypatch.setattr(ssologin.subprocess, "Popen", FakeProcess)
    monkeypatch.setattr(ssologin, "_signins", {})
    return FakeProcess


def test_the_profile_with_the_sso_settings_is_signed_in(fake_cli):
    assert ssologin.sso_profile("chained", CONFIG) == "dev" and ssologin.sso_profile("keys", CONFIG) is None
    found = ssologin.start_sso_login("chained", CONFIG)
    assert found == {"profile": "dev", "url": "https://example.awsapps.com/start/#/device", "code": "ABCD-EFGH"}
    assert fake_cli.started == [["aws", "sso", "login", "--profile", "dev", "--no-browser"]]
    # Asked again while the first waits for its approval: the same address, no second login.
    assert ssologin.start_sso_login("dev", CONFIG)["code"] == "ABCD-EFGH" and len(fake_cli.started) == 1


def test_not_an_sso_profile(fake_cli):
    with pytest.raises(ValueError, match="does not sign in with IAM Identity Center"):
        ssologin.start_sso_login("keys", CONFIG)
    assert fake_cli.started == []


def test_the_route_takes_the_host_s_profiles_only(monkeypatch, fake_cli, client):  # noqa: F811 (the fixture)
    from api.routes import signin

    monkeypatch.setattr(signin.botocore.session, "get_session",
                        lambda: type("S", (), {"full_config": CONFIG})())
    r = client.post("/api/aws/signin", json={"profile": "dev"})
    assert r.status_code == 200 and r.json()["url"].startswith("https://")
    assert client.post("/api/aws/signin", json={"profile": "../x"}).status_code == 400
    assert client.post("/api/aws/signin", json={"profile": "nope"}).status_code == 404
    assert client.post("/api/aws/signin", json={"profile": "keys"}).status_code == 400
