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
    monkeypatch.setattr(routes, "_live", {})
    monkeypatch.setattr(routes, "_instance_state", lambda state: None)  # never EC2 from a test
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


def test_a_terminated_session_leaves_the_list_and_on_request_analysis_and_the_disk(client, layout):
    from cactus.remote import STATUS_DESTROYED, load_state
    from cactus.session import SessionMetadata, save_metadata

    live = saved_state(layout)
    assert client.post(f"/api/remote/{live}/remove", json={}).status_code == 400  # its instance may still be there

    for remote_id, session_id in (("r20300101-000000-aaaaaa", "cactus-r1"), ("r20300101-000000-bbbbbb", "cactus-r2")):
        saved_state(layout, remote_id)
        state = load_state(layout, remote_id)
        state.status, state.session_id = STATUS_DESTROYED, session_id
        state.save(layout)
        save_metadata(SessionMetadata(session_id=session_id, start_time="2030-01-01T10:00", end_time="2030-01-01T11:00",
                                      workspace_path="/w/proj"), layout.session_dir(session_id))

    # Off the list alone: its directory and its records stay, still in Analysis.
    assert client.post("/api/remote/r20300101-000000-aaaaaa/remove", json={}).json()["deleted"] == []
    assert "r20300101-000000-aaaaaa" not in {r["id"] for r in client.get("/api/remote").json()}
    assert layout.remote_dir("r20300101-000000-aaaaaa").is_dir()
    assert "cactus-r1" in {r["session_id"] for r in client.get("/api/reports").json()}

    # Everything: Analysis no more, its records and its directory deleted.
    removed = client.post("/api/remote/r20300101-000000-bbbbbb/remove", json={"analysis": True, "delete": True}).json()
    assert removed["deleted"] == ["cactus-r2"] and not layout.session_dir("cactus-r2").exists()
    assert not layout.remote_dir("r20300101-000000-bbbbbb").exists()
    assert "cactus-r2" not in {r["session_id"] for r in client.get("/api/reports").json()}


def test_a_remote_start_runs_as_a_job(client, monkeypatch, tmp_path):
    seen = {}

    def fake_launch(config, layout, workspace, task, options, confirm_send, say, handoff, remote_id, template=None, new_folder=False):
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


def test_a_failed_start_keeps_its_options_to_edit(client, monkeypatch, tmp_path):
    def failing_launch(*args, **kwargs):
        raise routes.RemoteError("remote.mobile_signin needs the companion: pair it")

    monkeypatch.setattr(routes, "launch", failing_launch)
    workspace = tmp_path / "proj"
    workspace.mkdir()
    started = client.post("/api/sessions", json={"workspace": str(workspace), "remote": True, "task": "fix it",
                                                 "permissions": ["dev"], "settings": ["models={claude-code: {model: opus}}"]
                                                 }).json()
    row = wait(client, started["remote_id"])
    assert "needs the companion" in row["job"]["error"]
    options = row["job"]["options"]  # what the start panel opens again, to fix and start
    assert options["workspace"] == str(workspace) and options["task"] == "fix it" and options["remote"] is True
    assert options["permissions"] == ["dev"] and options["settings"] == ["models={claude-code: {model: opus}}"]


def test_a_remote_start_needs_a_task(client, tmp_path):
    workspace = tmp_path / "proj"
    workspace.mkdir()
    response = client.post("/api/sessions", json={"workspace": str(workspace), "remote": True, "permissions": ["dev"]})
    assert response.status_code == 400 and "first instruction" in response.json()["detail"]


def test_plan(client, monkeypatch, tmp_path):
    from cactus.remote import Plan

    monkeypatch.setattr(routes, "plan", lambda config, layout, workspace, *a: Plan(
        remote_id="r1", workspace=workspace, ws_hash="h", profiles=["dev"], lines=["Agent: claude-code"],
        folder=["3 files, 0.1 MB", "Left out, they look like secrets: .env"], git=False))
    workspace = tmp_path / "proj"
    workspace.mkdir()
    found = client.post("/api/remote/plan", json={"workspace": str(workspace), "permissions": ["dev"]}).json()
    assert found["folder"][1].endswith(".env") and found["git"] is False


def test_a_missing_path_is_a_new_folder(client, monkeypatch, tmp_path):
    """The Web UI offers a workspace that does not exist as a new folder: a path, as --new-folder takes it."""
    from cactus.remote import Plan

    seen = {}

    def fake_plan(config, layout, workspace, template, new_folder, options=None):
        seen.update(workspace=workspace, new_folder=new_folder)
        return Plan(remote_id="r1", workspace=workspace, ws_hash="h", profiles=[], lines=[], folder=[], git=False)
    monkeypatch.setattr(routes, "plan", fake_plan)
    missing = tmp_path / "later" / "proj"
    found = client.post("/api/remote/plan", json={"workspace": str(missing), "new_folder": str(missing), "remote": True,
                                                  "permissions": ["dev"]})
    assert found.status_code == 200 and seen == {"workspace": missing, "new_folder": True} and not missing.exists()
    (tmp_path / "there").mkdir()
    refused = client.post("/api/remote/plan", json={"workspace": str(tmp_path / "there"), "new_folder": str(tmp_path / "there"),
                                                    "remote": True})
    assert refused.status_code == 400 and "exists already" in refused.json()["detail"]
    relative = client.post("/api/remote/plan", json={"workspace": str(missing), "new_folder": "tmp/x", "remote": True})
    assert relative.status_code == 422  # never the server's working directory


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


def test_the_list_says_what_the_instance_is_doing(client, monkeypatch, layout):
    remote_id = saved_state(layout)
    monkeypatch.setattr(routes, "_instance_state", lambda state: "running")
    assert {r["id"]: r for r in client.get("/api/remote").json()}[remote_id]["instance_state"] == "running"


def test_the_instance_state_is_looked_up_once_a_minute(monkeypatch, layout):
    from types import SimpleNamespace

    from cactus.remote import load_state

    monkeypatch.setattr(routes, "_live", {})
    looked, profiles = [], []

    def session(profile, region):
        # The jobs' session (the AWS CLI's cache of an SSO profile's credentials), not a plain boto3 one.
        profiles.append(profile)
        return SimpleNamespace(client=lambda name, config=None: SimpleNamespace(
            describe_instances=lambda **kw: looked.append(kw) or {"Reservations": [{"Instances": [
                {"State": {"Name": "stopped"}}]}]}))
    monkeypatch.setattr(routes, "aws_session", session)
    state = load_state(layout, saved_state(layout))
    assert routes._instance_state(state) == "stopped" and routes._instance_state(state) == "stopped"
    assert len(looked) == 1 and profiles == [state.profile]


def test_an_unknown_instance_state_is_asked_again_sooner(monkeypatch, layout):
    from cactus.remote import load_state

    monkeypatch.setattr(routes, "_live", {})
    calls = []

    def signed_out(profile, region):
        calls.append(profile)
        raise routes.RemoteError("signed out")
    monkeypatch.setattr(routes, "aws_session", signed_out)
    state = load_state(layout, saved_state(layout))
    assert routes._instance_state(state) is None and routes._instance_state(state) is None
    assert len(calls) == 1
    routes._live[state.id] = (routes.time.monotonic() - routes.UNKNOWN_SECONDS - 1, None)
    assert routes._instance_state(state) is None and len(calls) == 2


def test_clean_up_lists_then_removes(client, monkeypatch):
    from cactus.remote import Leftover

    monkeypatch.setattr(routes.Config, "load", classmethod(lambda cls, **kw: cls._from_dict(
        {"remote": {"profile": "sandbox", "region": "eu-west-1"}})))
    monkeypatch.setattr(routes, "aws_session", lambda profile, region: type("S", (), {"region_name": region})())
    items = [Leftover("endpoint", "eice-0123456789abcdef0", "the endpoint"),
             Leftover("disk-key", "alias/cactus-remote/jane-doe", "a key", cost="about 1 USD a month",
                      removable=False, why_kept="1 disk(s) still use it")]
    monkeypatch.setattr(routes, "leftovers", lambda layout, session, profile: items)
    listed = client.get("/api/remote/leftovers").json()
    assert listed["region"] == "eu-west-1" and [i["removable"] for i in listed["items"]] == [True, False]

    def fake_clean_up(layout, session, say, profile):
        say("eice-0123456789abcdef0: deleting")
        return items[1:]
    monkeypatch.setattr(routes, "clean_up", fake_clean_up)
    done = client.post("/api/remote/cleanup").json()
    assert done["done"] == ["eice-0123456789abcdef0: deleting"] and done["kept"][0]["kind"] == "disk-key"


def test_set_up_runs_as_a_job_and_is_not_a_session(client, monkeypatch):
    from cactus import remotesetup

    monkeypatch.setattr(routes.Config, "load", classmethod(lambda cls, **kw: cls._from_dict(
        {"agent": "codex", "remote": {"profile": "sandbox", "region": "eu-west-1"}})))
    shown = client.get("/api/remote/setup").json()
    assert shown["defaults"]["agents"] == ["codex"] and shown["job"] is None
    chosen = []
    monkeypatch.setattr(remotesetup, "prepare",
                        lambda layout, config, choice, say, config_path: chosen.append(choice) or {})
    assert client.post("/api/remote/setup", json={"network": "nowhere"}).status_code == 400
    assert client.post("/api/remote/setup", json={"network": "public", "image": True,
                                                  "agents": ["codex"]}).status_code == 200
    for _ in range(100):
        job = client.get("/api/remote/setup").json()["job"]
        if job and not job["running"]:
            break
        time.sleep(0.02)
    assert chosen[0].network == "public" and chosen[0].image and job["error"] is None
    assert all(row["id"] != "setup" for row in client.get("/api/remote").json())


def test_continuing_remotely_checks_before_it_stops_anything(client, monkeypatch, layout, tmp_path):
    """CORE-3: the start's checks, and the latest session only, before the local session is stopped."""
    from cactus.config import Config
    from cactus.remote import RemoteError
    from cactus.session import SessionMetadata, save_metadata

    workspace = tmp_path / "proj"
    workspace.mkdir()
    stopped = []
    monkeypatch.setattr("cactus.session.stop_workspace", lambda *a, **kw: stopped.append(a) or True)
    monkeypatch.setattr(routes, "find_handoff", lambda *a: None)

    checked = []

    def refused(config, layout, workspace, options=None):
        checked.append(options)
        raise RemoteError("remote sessions need remote.profile")
    monkeypatch.setattr(routes, "plan", refused)
    with pytest.raises(ValueError, match="remote.profile"):
        routes.launch_job(Config(), workspace, {"permissions": ["dev"]}, "go on", continue_session="cactus-old")
    # With the start's options: what they name (a policy for a profile that takes none) is refused here too.
    assert stopped == [] and checked == [{"permissions": ["dev"]}]
    monkeypatch.setattr(routes, "plan", lambda config, layout, workspace, *a, **kw: None)
    for name, start in (("cactus-old", "2030-01-01T10:00:00+00:00"), ("cactus-new", "2030-01-02T10:00:00+00:00")):
        save_metadata(SessionMetadata(name, start, workspace_path=str(workspace)), layout.sessions / name)
    with pytest.raises(ValueError, match="not the latest session on this workspace"):
        routes.launch_job(Config(), workspace, {}, "go on", continue_session="cactus-old")
    assert stopped == []


def test_continue_now_runs_as_a_job_and_later_is_scheduled(client, monkeypatch, layout):
    remote_id = saved_state(layout)
    seen = []

    def fake_continue(config, layout_, target, task, say):
        seen.append((target, task))
        say("Starting it again...")
        return RemoteState(id=target, workspace="/w/proj", ws_hash="h", profile="sandbox", region="eu-west-1")
    monkeypatch.setattr("cactus.remote.continue_session", fake_continue)
    later = client.post(f"/api/remote/{remote_id}/continue", json={"at": "+2h", "task": "go on"}).json()
    assert later["status"] == "scheduled" and later["job"]["by"] == "web"
    rows = {r["id"]: r for r in client.get("/api/remote").json()}
    assert rows[remote_id]["scheduled"]["task"] == "go on"
    jobs = client.get("/api/remote/schedule").json()
    assert [j["target"] for j in jobs["jobs"]] == [remote_id] and "running" in jobs["runner"]
    # Now: the job's own thread, and the time set before is cancelled.
    assert client.post(f"/api/remote/{remote_id}/continue", json={}).json()["status"] == "continuing"
    row = wait(client, remote_id)
    assert seen == [(remote_id, "")] and row["job"]["lines"] == ["Starting it again..."] and row["scheduled"] is None
    assert client.post(f"/api/remote/{remote_id}/continue", json={"at": "someday"}).status_code == 400


def test_cancel_a_scheduled_continuation(client, layout):
    remote_id = saved_state(layout)
    job = client.post(f"/api/remote/{remote_id}/continue", json={"at": "+1h"}).json()["job"]
    assert client.delete(f"/api/remote/schedule/{job['id']}").json()["status"] == "cancelled"
    assert client.delete(f"/api/remote/schedule/{job['id']}").status_code == 404
    assert client.delete("/api/remote/schedule/jnotahexid").status_code == 400


def test_resume_a_local_session(client, layout):
    import json

    session_dir = layout.session_dir("cactus-0123456789abcdef")
    session_dir.mkdir(parents=True)
    (session_dir / "meta.json").write_text("{}")
    (session_dir / "resume.json").write_text(json.dumps({"status": "waiting", "limit": {
        "agent": "codex", "resets_at": "2030-01-01T10:00:00+00:00"}}))
    answer = client.post("/api/sessions/cactus-0123456789abcdef/resume", json={"action": "schedule", "at": "+30m"})
    assert answer.status_code == 200 and answer.json()["status"] == "scheduled"
    request = json.loads((session_dir / "resume-request.json").read_text())
    assert request["action"] == "schedule" and request["by"] == "web"
    assert client.post("/api/sessions/cactus-0123456789abcdef/resume", json={"action": "cancel"}).status_code == 200
    assert json.loads((session_dir / "resume-request.json").read_text())["action"] == "cancel"
    assert client.post("/api/sessions/cactus-0123456789abcdef/resume", json={"action": "explode"}).status_code == 422
    assert client.post("/api/sessions/nope-000/resume", json={"action": "now"}).status_code in (400, 404)


def test_an_instruction_is_scheduled_for_a_local_session(client, layout):
    import json

    session_dir = layout.session_dir("cactus-0123456789abcdef")
    session_dir.mkdir(parents=True)
    (session_dir / "meta.json").write_text("{}")
    answer = client.post("/api/sessions/cactus-0123456789abcdef/resume",
                         json={"action": "schedule", "at": "+2h", "message": "Run the tests"})
    assert answer.status_code == 200
    request = json.loads((session_dir / "resume-request.json").read_text())
    assert request["message"] == "Run the tests" and request["fresh"] is False
    missing = client.post("/api/sessions/cactus-0123456789abcdef/resume", json={"action": "schedule", "message": "x"})
    assert missing.status_code == 400 and "at a time" in missing.json()["detail"]


def test_a_new_session_is_scheduled_and_started_at_its_time(client, layout, monkeypatch, tmp_path):
    from api import schedule_runner
    from cactus.schedule import Runner, load_jobs

    workspace = tmp_path / "proj"
    workspace.mkdir()
    answer = client.post("/api/remote/schedule", json={"at": "+1h", "start": {
        "workspace": str(workspace), "permissions": ["dev"], "agent": "codex", "task": "Fix the build"}})
    assert answer.status_code == 200, answer.text
    job = answer.json()["job"]
    assert (job["kind"], job["where"], job["task"], job["target"]) == ("start", "local", "Fix the build", str(workspace))
    assert "task" not in job["options"] and job["options"]["agent"] == "codex"
    assert client.get("/api/remote/schedule").json()["jobs"][0]["id"] == job["id"]

    started = {}

    def fake_start(manager, **kwargs):
        started.update(kwargs)
        return "cactus-0123456789abcdef"
    monkeypatch.setattr(SessionManager, "start_session", lambda self, **kw: fake_start(self, **kw))
    monkeypatch.setattr(SessionManager, "wait_running", lambda self, session_id, timeout: True)
    layout.session_dir("cactus-0123456789abcdef").mkdir(parents=True)
    from cactus.config import Config
    runner = Runner(layout, lambda: Config(), say=lambda _: None, start_session=schedule_runner.start_session)
    from datetime import datetime, timedelta, timezone
    runner.run_once(datetime.now(timezone.utc) + timedelta(hours=2))
    assert started["workspace"] == str(workspace) and started["config"].agent_records[0].name == "codex"
    import json
    request = json.loads((layout.session_dir("cactus-0123456789abcdef") / "resume-request.json").read_text())
    assert (request["action"], request["message"], request["fresh"]) == ("now", "Fix the build", True)
    assert load_jobs(layout)[0].status == "done"


def test_a_scheduled_start_is_checked_when_it_is_set(client, tmp_path):
    workspace = tmp_path / "proj"
    workspace.mkdir()
    remote = client.post("/api/remote/schedule", json={"at": "+1h", "start": {
        "workspace": str(workspace), "remote": True, "permissions": ["dev"]}})
    assert remote.status_code == 400 and "first instruction" in remote.json()["detail"]
    far = client.post("/api/remote/schedule", json={"at": "2099-01-01T10:00", "start": {"workspace": str(workspace)}})
    assert far.status_code == 400
    missing = client.post("/api/remote/schedule", json={"at": "+1h", "start": {"workspace": str(tmp_path / "nope")}})
    assert missing.status_code == 400
