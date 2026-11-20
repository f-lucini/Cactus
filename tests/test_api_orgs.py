"""The settings window's organization switcher and the notification queue, over the API."""

import json

import pytest
import yaml
from fastapi.testclient import TestClient

from api.main import app

from .conftest import api_headers
from cactus.notify import Notification, publish


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A private ~/.cactus for the whole API: config, orgs and notifications."""
    base = tmp_path / ".cactus"
    orgs = base / "orgs"
    orgs.mkdir(parents=True)

    from api.routes import config as config_routes
    from cactus import config as config_module

    monkeypatch.setattr(config_module, "DEFAULT_CONFIG_PATH", base / "cactus.yaml")
    monkeypatch.setattr(config_module, "DEFAULT_ORGS_DIR", orgs)
    monkeypatch.setattr(config_routes, "DEFAULT_CONFIG_PATH", base / "cactus.yaml")
    monkeypatch.setattr(config_routes, "DEFAULT_ORGS_DIR", orgs)
    monkeypatch.setattr(config_module.Path, "home", classmethod(lambda cls: tmp_path))
    return base


@pytest.fixture
def client(home):
    # The default base URL sends `Host: testserver`, which the host guard refuses.
    with TestClient(app, base_url="http://127.0.0.1:8420") as test_client:
        test_client.headers.update(api_headers())  # after the lifespan, which makes a new token
        yield test_client


def write_org(home, name, data):
    path = home / "orgs" / f"{name}.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


class TestOrgs:
    def test_an_empty_directory_lists_nothing(self, client, home):
        body = client.get("/api/config/orgs").json()
        assert body["orgs"] == [] and body["active"] is None
        assert body["orgs_dir"].endswith("orgs")

    def test_each_org_is_summarised_for_the_switcher(self, client, home):
        write_org(home, "acme", {"region": "eu-west-1", "profiles": ["acme-dev"],
                                 "analysis": {"auto_minutes": 5}})
        write_org(home, "beta", {"region": "us-east-1"})
        orgs = {o["name"]: o for o in client.get("/api/config/orgs").json()["orgs"]}
        assert set(orgs) == {"acme", "beta"}
        assert "role_name" not in orgs["acme"]
        assert orgs["acme"]["profiles"] == ["acme-dev"]
        assert orgs["acme"]["analysis_auto"] is True
        assert orgs["acme"]["events_backend"] == "cloudtrail"
        assert orgs["acme"]["valid"] is True

    def test_athena_shows_as_the_events_backend(self, client, home):
        write_org(home, "acme", {"logging_account": {"profile": "org-logging", "athena": {"enabled": True}}})
        [org] = client.get("/api/config/orgs").json()["orgs"]
        assert org["events_backend"] == "athena" and org["logging_profile"] == "org-logging"

    def test_a_broken_file_is_listed_as_invalid_not_hidden(self, client, home):
        """The switcher must show it, or the user cannot find what to fix."""
        write_org(home, "broken", {"region": "not a region!"})
        [org] = client.get("/api/config/orgs").json()["orgs"]
        assert org["valid"] is False and "region" in org["error"]

    def test_selecting_an_org_is_remembered(self, client, home):
        write_org(home, "acme", {"region": "eu-west-1"})
        body = client.put("/api/config/orgs/active", json={"name": "acme"}).json()
        assert body["active"] == "acme"
        assert [o["active"] for o in body["orgs"]] == [True]
        assert (home / "active-org").read_text().strip() == "acme"
        assert client.get("/api/config").json()["active_org"] == "acme"

    def test_the_selection_can_be_cleared(self, client, home):
        write_org(home, "acme", {})
        client.put("/api/config/orgs/active", json={"name": "acme"})
        assert client.put("/api/config/orgs/active", json={"name": None}).json()["active"] is None

    def test_selecting_an_unknown_org_is_refused(self, client, home):
        response = client.put("/api/config/orgs/active", json={"name": "nope"})
        assert response.status_code == 400 and "no organization settings file" in response.json()["detail"]

    def test_an_org_name_can_never_escape_the_directory(self, client, home):
        """
        The name becomes a path, so anything that is not a plain identifier is
        refused before it is one. (`..` as a bare segment never reaches the
        server: the client normalises it out of the URL.)
        """
        for bad in ("a b", "../../etc/passwd", "..", "-" * 200):
            response = client.get("/api/config/file", params={"org": bad})
            assert response.status_code in (400, 404), f"{bad!r} was accepted"
        assert not list((home / "orgs").iterdir())

    def test_a_traversing_name_cannot_write_outside_the_directory(self, client, home):
        response = client.put("/api/config/file", params={"org": "../escaped"}, json={"content": "region: eu-west-1\n"})
        assert response.status_code in (400, 404, 405)
        assert not (home / "escaped.yaml").exists()
        assert not (home / "orgs" / "escaped.yaml").exists()

    def test_reading_and_writing_an_org_file(self, client, home):
        content = "ask_access: false\nregion: eu-west-1\n"
        body = client.put("/api/config/file?org=acme", json={"content": content}).json()
        assert body["exists"] is True and body["content"] == content
        assert yaml.safe_load((home / "orgs" / "acme.yaml").read_text())["region"] == "eu-west-1"
        assert client.get("/api/config/file?org=acme").json()["content"] == content
        assert not (home / "cactus.yaml").exists()  # the main config is untouched

    def test_the_form_edits_an_org_file_laid_over_the_main_config(self, client, home):
        """The same form edits either file; an org file may rely on the main config's values."""
        (home / "cactus.yaml").write_text("logging_account:\n  profile: org-logging\nanalysis:\n  level: low\n")
        body = client.put("/api/config?org=acme", json={"data": {"logging_account": {"athena": {"enabled": True}}}}).json()
        assert body["org"] == "acme" and body["config_path"].endswith("acme.yaml")
        assert body["file_data"] == {"logging_account": {"athena": {"enabled": True}}}
        assert body["logging_account"]["profile"] == "org-logging" and body["logging_account"]["athena"]["enabled"]
        assert body["analysis"]["level"] == "low"
        response = client.put("/api/config?org=acme", json={"data": {"orgs_dir": "/elsewhere"}})
        assert response.status_code == 400 and "main config" in response.json()["detail"]

    def test_a_file_that_does_not_exist_yet_reads_as_empty(self, client, home):
        body = client.get("/api/config/file?org=acme").json()
        assert body["exists"] is False and body["content"] == ""
        assert client.get("/api/config?org=acme").json()["config_exists"] is False

    def test_invalid_yaml_is_refused_before_it_is_written(self, client, home):
        response = client.put("/api/config/file?org=acme", json={"content": "region: [unclosed"})
        assert response.status_code == 400 and "not valid YAML" in response.json()["detail"]
        assert not (home / "orgs" / "acme.yaml").exists()

    def test_an_invalid_setting_is_refused_like_the_main_config(self, client, home):
        response = client.put("/api/config/file?org=acme",
                              json={"content": "logging_account:\n  athena:\n    enabled: true\n"})
        assert response.status_code == 400
        assert "needs logging_account.profile" in response.json()["detail"]

    def test_unknown_keys_are_refused(self, client, home):
        response = client.put("/api/config/file?org=acme", json={"content": "rolename: X\n"})
        assert response.status_code == 400 and "unknown keys" in response.json()["detail"]

    def test_deleting_an_org_also_clears_it_if_it_was_selected(self, client, home):
        write_org(home, "acme", {})
        client.put("/api/config/orgs/active", json={"name": "acme"})
        body = client.delete("/api/config/orgs/acme").json()
        assert body["orgs"] == [] and body["active"] is None
        assert not (home / "orgs" / "acme.yaml").exists()

    def test_the_config_route_reports_the_new_sections(self, client, home):
        body = client.get("/api/config").json()
        assert body["analysis"]["auto_minutes"] == 0  # off by default
        assert body["analysis"]["notify"] is True
        assert body["policy_validation"]["validate"] is True
        assert body["policy_validation"]["check_access_not_granted"] is False
        assert body["logging_account"]["profile"] is None
        assert body["analysis"]["engine"] == "claude" and body["defaults"]["analysis_engines"] == ["claude", "codex", "bedrock"]


class TestNotifications:
    def test_nothing_to_show_for_clean_sessions(self, client, home):
        body = client.get("/api/notifications").json()
        assert body["notifications"] == [] and body["unread"] == 0

    def test_a_notification_is_served_newest_first(self, client, home):
        path = home / "notifications.jsonl"
        publish(Notification("cactus-1", "high", "Dangerous actions", ["deleted a bucket"]), path)
        publish(Notification("cactus-2", "critical", "Security problem", ["prompt injection"]), path)
        body = client.get("/api/notifications").json()
        assert [n["session_id"] for n in body["notifications"]] == ["cactus-2", "cactus-1"]
        assert body["unread"] == 2
        assert body["notifications"][0]["reasons"] == ["prompt injection"]

    def test_marking_one_read_leaves_the_others(self, client, home):
        path = home / "notifications.jsonl"
        publish(Notification("cactus-1", "high", "One"), path)
        publish(Notification("cactus-2", "high", "Two"), path)
        first = client.get("/api/notifications").json()["notifications"][-1]["id"]

        body = client.post("/api/notifications/read", json={"ids": [first]}).json()
        assert body["unread"] == 1
        assert client.get("/api/notifications?unread_only=true").json()["notifications"][0]["session_id"] == "cactus-2"

    def test_marking_everything_read(self, client, home):
        path = home / "notifications.jsonl"
        publish(Notification("cactus-1", "high", "One"), path)
        assert client.post("/api/notifications/read", json={"ids": None}).json()["unread"] == 0

    def test_the_limit_is_bounded(self, client, home):
        path = home / "notifications.jsonl"
        for i in range(5):
            publish(Notification(f"cactus-{i}", "high", "x"), path)
        assert len(client.get("/api/notifications?limit=2").json()["notifications"]) == 2
        # An absurd limit does not become an absurd read.
        assert len(client.get("/api/notifications?limit=100000").json()["notifications"]) == 5

    def test_records_are_plain_json_for_the_extension(self, client, home):
        publish(Notification("cactus-1", "critical", "Security problem", ["x"], "/tmp/r.md", "/ws"),  # a path in a record  # nosec B108
                home / "notifications.jsonl")
        [record] = client.get("/api/notifications").json()["notifications"]
        assert json.loads(json.dumps(record))["report_path"] == "/tmp/r.md"  # nosec B108
        assert record["workspace"] == "/ws"
