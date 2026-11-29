"""A running remote session from the computer (remotelive.py): the host's view and commands, the link, the logins."""

import json
import shutil
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

from cactus import remotelive
from cactus.agents import CLAUDE_CODE
from cactus.remote import STATUS_LAUNCHED, RemoteError, RemoteState
from cactus.remotelive import RemoteLink, envelope, relay, sync_due
from tests.test_remotehost import FakeSession, host, incoming, own_home, statement  # noqa: F401 (fixtures)


def login(expires_in_s: float, token: str = "a") -> str:
    return json.dumps({"claudeAiOauth": {"accessToken": f"sk-ant-oat01-{token}", "refreshToken": f"sk-ant-ort01-{token}",
                                         "expiresAt": int((time.time() + expires_in_s) * 1000), "scopes": ["user:inference"]}})


class Grant(SimpleNamespace):
    def to_dict(self):
        return {"id": self.id, "profile": "dev", "statements": [statement()], "scope": "session", "reason": "r",
                "granted_at": None}


@pytest.fixture
def live_host(host):  # noqa: F811 (the fixture imported above)
    h = host(channel={"totp": True})
    session = FakeSession([incoming("req-4"), incoming("req-5", statement("iam:PassRole", "*"))])
    session.grants = [Grant(id="9")]
    session.given_back = []
    session._states = [SimpleNamespace(name="dev")]
    session.removed = []
    session.remove_grants = lambda ids: session.removed.append(ids) or ["copies expire at 12:00"]
    h.session = session
    h.scan_requests()
    return h


class TestTheHostsView:
    def test_the_snapshot_holds_what_the_request_card_shows(self, live_host):
        snapshot = live_host.live_snapshot()
        first = next(p for p in snapshot["pending"] if p["id"] == "4")
        assert first["alias"] == "r1" and first["tier"] == "low" and len(first["digest"]) == 12
        assert first["statements"][0]["Action"] == ["s3:GetObject"] and first["profile"] == "dev"
        assert "received_at" in first and first["analysis"]["status"] == "done"
        assert next(p for p in snapshot["pending"] if p["id"] == "5")["tier"] == "high"
        assert snapshot["grants"][0]["id"] == "9" and snapshot["source_profiles"] == ["dev"]
        live_host.write_live(force=True)
        written = json.loads((live_host.root / remotelive.LIVE_FILE).read_text())
        assert written["status"] == "running" and written["time"]

    def test_an_answer_needs_the_version_shown_and_no_code(self, live_host):
        pending = live_host.sent["5"]  # high risk: the chat would want a code, the computer does not
        refused = live_host.control({"action": "answer", "request": "5", "digest": "0" * 12, "verdict": "approve"})
        assert not refused["ok"] and "changed" in refused["error"] and live_host.session.handled == []
        done = live_host.control({"action": "answer", "request": "5", "digest": pending.digest, "verdict": "approve"})
        assert done == {"ok": True} and live_host.session.handled == [("5", "y", live_host.session.checks)]
        assert "5" not in live_host.sent and "approved on your computer" in live_host.client.sent[-1][0]
        decision = json.loads((live_host.root / "decisions.jsonl").read_text().splitlines()[-1])
        assert decision["by"] == "computer" and decision["action"] == "approve"
        again = live_host.control({"action": "answer", "request": "5", "digest": pending.digest, "verdict": "deny"})
        assert not again["ok"] and "no longer waiting" in again["error"]

    def test_an_edited_approval_applies_the_edit(self, live_host, monkeypatch):
        pending = live_host.sent["4"]
        policy = SimpleNamespace(grants=[], with_grants=lambda statements: None)
        live_host.session._states = [SimpleNamespace(name="dev", policy=policy)]
        written = []
        original = live_host.session._handle_request

        def handle(item, prompt_input, open_editor=None, checks=None):
            if open_editor is not None:
                target = live_host.root / "edit.json"
                open_editor(target)
                written.append(json.loads(target.read_text()))
            return original(item, prompt_input, open_editor, checks)

        live_host.session._handle_request = handle
        edited = [statement("s3:ListBucket", "arn:aws:s3:::bucket")]
        bad = live_host.control({"action": "answer", "request": "4", "digest": pending.digest, "verdict": "approve",
                                 "edited": [{"Effect": "Allow"}]})
        assert not bad["ok"] and "Invalid edited statements" in bad["error"]
        assert live_host.control({"action": "answer", "request": "4", "digest": pending.digest, "verdict": "approve",
                                  "edited": edited})["ok"]
        assert live_host.session.handled[-1][:2] == ("4", "e") and written[0][0]["Action"] == ["s3:ListBucket"]
        assert "approved as edited on your computer" in live_host.client.sent[-1][0]

    def test_a_change_of_access_brings_a_new_profiles_credentials(self, live_host):
        from cactus.config import Config
        from cactus.remote import encode

        seen = []

        def reconfigure(config, options):
            seen.append((config, options))
            live_host.session._states = [SimpleNamespace(name="dev", credentials=None),
                                         SimpleNamespace(name="ops", credentials=None)]
            return ["copies of the earlier credentials expire at 12:00"]

        live_host.session.reconfigure = reconfigure
        live_host.session._states = [SimpleNamespace(name="dev", credentials=None)]
        live_host.session.changed_other = False
        live_host.session.config = live_host.config
        creds = {"Version": 1, "AccessKeyId": "A2", "SecretAccessKey": "S2", "SessionToken": "T2", "Expiration": "x"}
        config = Config._from_dict({"profiles": ["dev", "ops"], "git": {"identity": "none"}})
        result = live_host.control({"action": "reconfigure", "config": encode(config), "options": {"workspace": "/w"},
                                    "credentials": {"ops": creds}, "regions": {"ops": "eu-west-1"}})
        assert result["ok"] and result["changed"] and result["warnings"]
        assert json.loads((live_host.secrets / "aws" / "ops.json").read_text())["AccessKeyId"] == "A2"
        assert live_host.data["profiles"] == ["dev", "ops"] and "[profile ops]" in (live_host.secrets / "aws-config").read_text()
        applied, options = seen[0]
        assert applied.profiles == ["dev", "ops"] and applied.git == live_host.config.git  # git kept as it started
        refused = live_host.control({"action": "reconfigure", "config": encode(config), "options": {},
                                     "credentials": {"../x": creds}})
        assert not refused["ok"] and "not usable" in refused["error"]

    def test_grants_revoke_and_unknown_commands(self, live_host):
        assert live_host.control({"action": "remove_grants", "grants": ["9"]})["warnings"] == ["copies expire at 12:00"]
        assert live_host.session.removed == [["9"]]
        assert not live_host.control({"action": "remove_grants", "grants": "9"})["ok"]
        assert live_host.control({"action": "revoke"}) == {"ok": True, "warnings": ["revoked"]}
        assert live_host.session.revoked == 1
        assert not live_host.control({"action": "format-disk"})["ok"]

    def test_commands_go_through_the_control_directory(self, live_host):
        directory = live_host.secrets / remotelive.CONTROL_DIR  # memory only: credentials and tokens go through it
        directory.mkdir()
        nonce = "a" * 32
        (directory / f"cmd-{nonce}.json").write_text(json.dumps({"action": "revoke"}))
        (directory / "cmd-not-a-nonce.json").write_text("{}")
        live_host.process_controls()
        assert json.loads((directory / f"res-{nonce}.json").read_text())["ok"]
        assert not list(directory.glob("cmd-*"))

    def test_relay_waits_for_the_loop(self, live_host):
        def loop():
            for _ in range(40):
                live_host.process_controls()
                time.sleep(0.05)

        worker = threading.Thread(target=loop)
        worker.start()
        result = relay(live_host, json.dumps({"action": "revoke"}).encode(), timeout=5, sleep=lambda s: time.sleep(0.02))
        worker.join()
        assert result == {"ok": True, "warnings": ["revoked"]}
        assert relay(live_host, b"[1]")["error"] == "not a command"
        late = relay(live_host, json.dumps({"action": "revoke"}).encode(), timeout=0.05, sleep=lambda s: None)
        assert "did not take" in late["error"] and not list((live_host.secrets / remotelive.CONTROL_DIR).glob("cmd-*"))
        assert not (live_host.root / remotelive.CONTROL_DIR).exists()
        shutil.rmtree(live_host.secrets)  # the session ended
        assert relay(live_host, json.dumps({"action": "revoke"}).encode())["error"] == "the session has ended"

    def test_the_envelope_carries_the_view_and_the_login(self, live_host):
        live_host.write_live(force=True)
        shared = live_host.layout.agent_auth(CLAUDE_CODE) / CLAUDE_CODE.login_file
        shared.parent.mkdir(parents=True, exist_ok=True)
        shared.write_text(login(3600))
        found = envelope(live_host)
        assert found["live"]["pending"] and json.loads(found["logins"]["claude-code"])["claudeAiOauth"]

    def test_the_end_keeps_the_newest_login_for_the_computer(self, live_host):
        from cactus.devcontainer import workspace_hash

        shared = live_host.layout.agent_auth(CLAUDE_CODE) / CLAUDE_CODE.login_file
        copy = live_host.layout.agent_data_dir(workspace_hash(str(live_host.workspace)), CLAUDE_CODE) / CLAUDE_CODE.login_file
        for path, text in ((shared, login(60, "sent")), (copy, login(8 * 3600, "refreshed"))):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        live_host.wipe_secrets()
        assert not shared.exists() and not copy.exists()  # the session's own copies go, as before
        kept = live_host.root / remotelive.RETURN_DIR / CLAUDE_CODE.auth_dir / CLAUDE_CODE.login_file
        assert "refreshed" in kept.read_text() and oct(kept.stat().st_mode & 0o777) == "0o600"
        assert "refreshed" in envelope(live_host)["logins"]["claude-code"]  # what Bring back reads

    def test_a_better_login_from_the_computer_is_taken(self, live_host):
        shared = live_host.layout.agent_auth(CLAUDE_CODE) / CLAUDE_CODE.login_file
        shared.parent.mkdir(parents=True, exist_ok=True)
        shared.write_text(login(60, "old"))
        assert live_host.control({"action": "login", "files": {"claude-code": login(8 * 3600, "new")}})["taken"] == ["claude-code"]
        assert "new" in shared.read_text()
        assert live_host.control({"action": "login", "files": {"claude-code": login(30, "older")}})["taken"] == []
        assert "new" in shared.read_text()


class FakeConnection:
    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = []

    def ssh(self, script, stdin=None, timeout=0, check=True):
        self.calls.append((script, stdin))
        code, out, err = self.answers.pop(0)
        return subprocess.CompletedProcess(script, code, out.encode(), err.encode())


def a_link(layout, answers, remote_id="r20300101-000000-abcdef"):
    state = RemoteState(id=remote_id, workspace="/w", ws_hash="h", profile="p", region="eu-west-1",
                        status=STATUS_LAUNCHED, instance_id="i-0123456789abcdef0", endpoint="eice-0123456789abcdef0")
    state.save(layout)
    return RemoteLink(layout, remote_id, connection=FakeConnection(answers), state=state)


class TestTheLink:
    def test_another_way_in_stops_everything(self, layout):
        link = a_link(layout, [(4, "", "cactus-ways-in: other-keys checked")])
        with pytest.raises(RemoteError, match="another way in now \\(other-keys\\)"):
            link.snapshot()
        script = link.connection.calls[0][0]
        assert script.startswith("ways=$(") and "remotehost live" in script

    def test_the_logins_meet_both_ways(self, layout):
        shared = layout.agent_auth(CLAUDE_CODE) / CLAUDE_CODE.login_file
        layout.ensure_dirs(shared.parent)
        shared.write_text(login(60, "here"))
        # Refreshed on the instance: it comes here, nothing is sent back.
        link = a_link(layout, [(0, json.dumps({"live": {"status": "running"}, "logins": {"claude-code": login(8 * 3600, "there")}}), "")])
        assert link.snapshot() == {"status": "running"} and "there" in shared.read_text()
        assert len(link.connection.calls) == 1
        # Refreshed here since: it goes there.
        shared.write_text(login(9 * 3600, "here2"))
        link = a_link(layout, [(0, json.dumps({"live": {}, "logins": {"claude-code": login(60, "stale")}}), ""),
                               (0, json.dumps({"ok": True, "taken": ["claude-code"]}), "")])
        link.snapshot()
        script, stdin = link.connection.calls[1]
        assert "remotehost control" in script and "here2" in json.loads(stdin)["files"]["claude-code"]

    def test_bring_back_takes_the_kept_login_and_deletes_it(self, layout):
        shared = layout.agent_auth(CLAUDE_CODE) / CLAUDE_CODE.login_file
        layout.ensure_dirs(shared.parent)
        shared.write_text(login(60, "spent-here"))
        link = a_link(layout, [(0, json.dumps({"live": None, "logins": {"claude-code": login(8 * 3600, "there")}}), ""),
                               (0, "", "")])
        said = []
        remotelive.take_back_logins(layout, link.state.id, link.connection, link.state, say=said.append)
        assert "there" in shared.read_text() and not said
        scripts = [script for script, _ in link.connection.calls]
        assert "remotehost live" in scripts[0] and scripts[1].startswith("rm -rf ") and "login-return" in scripts[1]
        assert len(scripts) == 2  # nothing pushed to a session that ended
        # An older instance without the command: said, and its copy deleted all the same.
        link = a_link(layout, [(1, "", "No module named cactus.remotelive"), (0, "", "")])
        remotelive.take_back_logins(layout, link.state.id, link.connection, link.state, say=said.append)
        assert "not compared" in said[0] and link.connection.calls[1][0].startswith("rm -rf ")

    def test_when_the_logins_are_due(self, layout):
        remote_id = "r20300101-000000-abcdef"
        assert sync_due(layout, remote_id)  # never compared
        now = time.time()
        expires = int((now + 3600) * 1000)
        remotelive.record_sync(layout, remote_id, expires, now=now)
        assert not sync_due(layout, remote_id, now=now + 60)
        refresh = (expires - remotelive.REFRESH_MARGIN_MS) / 1000 + 60
        assert sync_due(layout, remote_id, now=refresh + 1)  # the instance's CLI has refreshed by now
        remotelive.record_sync(layout, remote_id, None, now=refresh + 1)  # looked: nothing newer yet
        assert not sync_due(layout, remote_id, now=refresh + 120)
        assert sync_due(layout, remote_id, now=refresh + 1 + remotelive.EXPIRED_POLL_SECONDS)
        remotelive.record_sync(layout, remote_id, int((now + 8 * 3600) * 1000), now=now)
        shared = layout.agent_auth(CLAUDE_CODE) / CLAUDE_CODE.login_file
        layout.ensure_dirs(shared.parent)
        shared.write_text(login(3600))  # refreshed on this computer
        assert sync_due(layout, remote_id, now=now + 61)

    def test_keep_logins_skips_what_is_not_due(self, layout, monkeypatch):
        state = RemoteState(id="r20300101-000000-abcdef", workspace="/w", ws_hash="h", profile="p", region="r",
                            status=STATUS_LAUNCHED, instance_id="i-0123456789abcdef0", endpoint="eice-0123456789abcdef0")
        state.save(layout)
        seen = []
        monkeypatch.setattr(remotelive.RemoteLink, "__init__", lambda self, *a, **k: seen.append(a) or None)
        monkeypatch.setattr(remotelive.RemoteLink, "snapshot", lambda self: (_ for _ in ()).throw(RemoteError("booting")))
        said = []
        assert remotelive.keep_logins(layout, say=said.append) == [state.id]
        assert "booting" in said[0] and not sync_due(layout, state.id)  # retried later, not every tick
        assert remotelive.keep_logins(layout, say=said.append) == []


class TestTheApi:
    @pytest.fixture
    def client(self, layout, monkeypatch):
        from fastapi.testclient import TestClient

        from api import session_manager as sm_module
        from api.routes import remote as routes
        from api.session_manager import SessionManager
        from tests.conftest import api_headers

        monkeypatch.setattr(sm_module, "_manager", SessionManager(layout=layout))
        monkeypatch.setattr(routes, "_layout", lambda: layout)
        monkeypatch.setattr(routes, "_jobs", {})
        monkeypatch.setattr(routes, "_views", {})
        from api.main import app

        with TestClient(app, base_url="http://127.0.0.1:8420") as client:
            client.headers.update(api_headers())
            yield client

    def test_live_and_answers(self, client, layout, monkeypatch):
        from api.routes import remote as routes

        a_link(layout, [])  # its state
        sent = []

        class Link:
            def __init__(self, *_a, **_k):
                self.state = SimpleNamespace(start_options={"workspace": "/w"}, workspace="/w")

            def snapshot(self):
                return {"status": "running", "pending": [{"id": "4", "profile": "dev", "reason": "r", "statements": [],
                                                          "received_at": "x", "digest": "ab" * 6, "alias": "r1"}],
                        "grants": [{"id": "9", "profile": "dev", "statements": [], "scope": "session"}]}

            def send(self, command):
                sent.append(command)
                return {"ok": command["action"] != "tool", "error": "t1 is no longer waiting", "warnings": ["w"]}

        monkeypatch.setattr("cactus.remotelive.RemoteLink", Link)
        remote_id = "r20300101-000000-abcdef"
        view = client.get(f"/api/remote/{remote_id}/live").json()
        assert view["pending"][0]["alias"] == "r1" and view["granted_permissions"][0]["id"] == "9"
        assert client.post(f"/api/remote/{remote_id}/permissions/4", json={"action": "approve", "digest": "ab" * 6}).status_code == 204
        assert sent[-1] == {"action": "answer", "request": "4", "digest": "ab" * 6, "verdict": "approve", "edited": None}
        assert client.post(f"/api/remote/{remote_id}/permissions/4", json={"action": "always", "digest": "ab" * 6}).status_code == 422
        refused = client.post(f"/api/remote/{remote_id}/tool-calls/1", json={"verdict": "allow"})
        assert refused.status_code == 400 and "no longer waiting" in refused.json()["detail"]
        assert client.delete(f"/api/remote/{remote_id}/grants/9").json() == {"warnings": ["w"]}
        assert client.post(f"/api/remote/{remote_id}/revoke-credentials").json() == {"warnings": ["w"]}
        assert routes._views == {}  # a command forgets the cached view

    def test_a_change_of_git_is_refused(self, client, layout, monkeypatch):
        state = a_link(layout, []).state
        state.start_options = {"workspace": str(layout.base), "remote": True, "task": "t"}
        state.workspace = str(layout.base)
        state.save(layout)

        class Link:
            def __init__(self, *_a, **_k):
                self.state = state

        monkeypatch.setattr("cactus.remotelive.RemoteLink", Link)
        called = []
        monkeypatch.setattr("cactus.remotelive.reconfigure_remote", lambda *a, **k: called.append(k) or {"ok": True})
        remote_id = state.id
        refused = client.post(f"/api/remote/{remote_id}/reconfigure",
                              json={"workspace": str(layout.base), "git_identity": "none"})
        assert refused.status_code == 400 and "git" in refused.json()["detail"] and not called
        fixed = client.post(f"/api/remote/{remote_id}/reconfigure", json={"workspace": str(layout.base), "agent": "codex"})
        assert fixed.status_code == 400 and "only when a session starts" in fixed.json()["detail"]
