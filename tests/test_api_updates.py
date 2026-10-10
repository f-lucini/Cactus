"""The Web UI's update banner and page: /api/updates (GitHub stubbed, nothing installed)."""

import pytest

from api.routes import updates as route
from cactus import updates
from cactus.config import Config, Layout

from .test_api import client  # noqa: F401  (the fixture)
from .test_updates import RELEASES


@pytest.fixture
def stubbed(monkeypatch, tmp_path):
    calls = []
    home = Layout(tmp_path / "home")
    monkeypatch.setattr(updates, "Layout", lambda: home)
    monkeypatch.setattr(updates, "repository", lambda root=updates.CHECKOUT: "acme/cactus")
    monkeypatch.setattr(updates, "__version__", "0.1.0")
    monkeypatch.setattr(updates, "fetch", lambda repo: calls.append(repo) or RELEASES)
    monkeypatch.setattr(updates, "check_in_background", lambda config, layout=None: updates.check(config, layout))
    monkeypatch.setattr(route, "_config", lambda: Config())
    return calls


def test_the_banner_reads_the_last_check_and_can_be_dismissed(client, stubbed):  # noqa: F811
    info = client.get("/api/updates").json()
    assert stubbed == ["acme/cactus"]  # due: checked once
    assert (info["latest"], info["security"], info["dismissed"]) == ("0.3.0", True, False)
    assert info["newer"][0]["url"] == "https://github.com/acme/cactus/releases/tag/v0.3.0"
    assert client.get("/api/updates").json()["latest"] == "0.3.0" and len(stubbed) == 1  # not again today
    assert client.post("/api/updates/dismiss", json={"version": "0.3.0"}).json()["dismissed"]
    assert client.post("/api/updates/check").json()["latest"] == "0.3.0" and len(stubbed) == 2


def test_off_in_settings_means_no_request_unless_asked(client, stubbed, monkeypatch):  # noqa: F811
    monkeypatch.setattr(route, "_config", lambda: Config(update_check=False))
    info = client.get("/api/updates").json()
    assert not info["enabled"] and info["newer"] == [] and stubbed == []
    assert client.post("/api/updates/check").json()["latest"] == "0.3.0"  # the user's "Check now"
