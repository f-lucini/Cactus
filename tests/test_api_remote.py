"""Remote sessions from the Web UI (api/routes/remote.py): remote.py's steps faked, jobs run for real."""

import time

import pytest
from fastapi.testclient import TestClient

from api import session_manager as sm_module
from api.routes import remote as routes
from api.session_manager import SessionManager
from cactus.remote import STATUS_LAUNCHED, RemoteState, Retrieved, StillRunning

from .conftest import api_headers


@pytest.fixture
def client(monkeypatch, layout, tmp_path):
    monkeypatch.setattr(sm_module, "_manager", SessionManager(layout=layout))
    monkeypatch.setattr(routes, "_layout", lambda: layout)
    monkeypatch.setattr(routes, "_jobs", {})
    from api.main import app

    with TestClient(app, base_url="http://127.0.0.1:8420") as client:
        client.headers.update(api_headers())
        yield client


def wait(client, remote_id):
    for _ in range(100):
        rows = {r["id"]: r for r in client.get("/api/remote").json()}
        job = (rows.get(remote_id) or {}).get("job")
        if job and not job["running"]:
            return rows[remote_id]
        time.sleep(0.02)
    raise AssertionError("the job did not finish")


def saved_state(layout, remote_id="r20300101-000000-abcdef"):
    state = RemoteState(id=remote_id, workspace="/w/proj", ws_hash="h", profile="sandbox", region="eu-west-1",
                        status=STATUS_LAUNCHED, instance_id="i-0123456789abcdef0", launched_at="2030-01-01T10:00:00")
    state.save(layout)
    return remote_id


def test_a_remote_start_runs_as_a_job(client, monkeypatch, tmp_path):
    seen = {}

    def fake_launch(config, layout, workspace, task, options, confirm_send, say, handoff, remote_id):
        seen.update(task=task, remote_id=remote_id, confirmed=confirm_send(None), handoff=handoff)
        say("Starting the instance...")
        return RemoteState(id=remote_id, workspace=str(workspace), ws_hash="h", profile="sandbox", region="r",
                           instance_id="i-0123456789abcdef0")

    monkeypatch.setattr(routes, "launch", fake_launch)
    workspace = tmp_path / "proj"
    workspace.mkdir()
    started = client.post("/api/sessions", json={"workspace": str(workspace), "remote": True, "task": "fix it",
                                                 "permissions": ["dev"]}).json()
    row = wait(client, started["remote_id"])
    assert seen == {"task": "fix it", "remote_id": started["remote_id"], "confirmed": True, "handoff": None}
    assert row["job"]["lines"] == ["Starting the instance..."] and row["job"]["result"]["instance_id"]


def test_a_remote_start_needs_a_task(client, tmp_path):
    workspace = tmp_path / "proj"
    workspace.mkdir()
    response = client.post("/api/sessions", json={"workspace": str(workspace), "remote": True, "permissions": ["dev"]})
    assert response.status_code == 400 and "first instruction" in response.json()["detail"]


def test_plan(client, monkeypatch, tmp_path):
    from cactus.remote import Plan

    monkeypatch.setattr(routes, "plan", lambda config, layout, workspace: Plan(
        remote_id="r1", workspace=workspace, ws_hash="h", profiles=["dev"], lines=["Agent: claude-code"],
        folder=["3 files, 0.1 MB", "Left out, they look like secrets: .env"], git=False))
    workspace = tmp_path / "proj"
    workspace.mkdir()
    found = client.post("/api/remote/plan", json={"workspace": str(workspace), "permissions": ["dev"]}).json()
    assert found["folder"][1].endswith(".env") and found["git"] is False


def test_fetch_asks_before_stopping_then_applies(client, monkeypatch, layout):
    remote_id = saved_state(layout)
    calls = []

    def fake_retrieve(layout, remote_id, stop_running, say):
        calls.append(stop_running)
        if not stop_running:
            raise StillRunning("the session is still running on the instance")
        say("Session on the instance: ended")
        return Retrieved(status="ended", reason="stopped", ref="refs/cactus/result/x", changes=[("M", "a.py")],
                         stat=" a.py | 2 +-")

    monkeypatch.setattr(routes, "retrieve", fake_retrieve)
    client.post(f"/api/remote/{remote_id}/fetch", json={})
    assert wait(client, remote_id)["job"]["result"]["still_running"] is True
    client.post(f"/api/remote/{remote_id}/fetch", json={"stop_running": True})
    assert wait(client, remote_id)["job"]["result"]["changes"] == [["M", "a.py"]]
    assert calls == [False, True]

    from cactus.shadow import ApplyOutcome
    monkeypatch.setattr(routes, "apply_result", lambda layout, rid: ApplyOutcome(written=["a.py"]))
    assert client.post(f"/api/remote/{remote_id}/apply").json()["written"] == ["a.py"]


def test_ids_are_checked(client):
    assert client.post("/api/remote/not-an-id/apply").status_code == 400
    assert client.post("/api/remote/r20300101-000000-ffffff/destroy").status_code == 404
