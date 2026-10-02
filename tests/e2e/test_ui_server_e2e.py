"""
The Web UI's server process, as users run it (api/launcher.py, `cactus-ui`).

- `cactus-ui --no-browser` starts the server in the background: the public
  health check answers, a new API token is written (0600), the server proves
  it holds it, and nothing else under /api answers without it.
- A session started through POST /api/sessions (no AWS, no editor) comes up
  in the server's process; its container is brought up by the Dev Containers
  CLI, as VS Code would.
- `cactus-ui --stop` ends the server and, on its way out, the session it runs:
  no container, proxy or network is left, the active record is gone and the
  session's record is closed.
- `cactus-ui --create-shortcut` writes the platform's shortcut (a .desktop
  entry, an app in ~/Applications, a .lnk on the Windows Desktop); the test
  puts back whatever was there before.

The server runs on a free port. A Cactus server already running on this
machine (it owns ~/.cactus/api.pid) makes the server tests skip rather than
take it over. The server needs the `ui` extra (pip install -e '.[ui]').

    CACTUS_E2E=1 pytest tests/e2e/test_ui_server_e2e.py -v -s
"""

import importlib.util
import json
import os
import platform
import re
import secrets
import shutil
import stat
from pathlib import Path

import pytest

from api import launcher
from cactus.config import Layout
from cactus.devcontainer import workspace_hash
from cactus.host import WSL, detect_platform, process_alive
from cactus.session import load_metadata, read_active

from .conftest import Container, new_workspace, run, wait_for
from .session_helpers import leftovers, remove_leftovers, remove_records
from .ui_server import UiServer, api_token, free_port

pytestmark = pytest.mark.e2e

STATUSES_DONE = ("running", "error", "stopped")


def opted_in() -> None:
    if os.environ.get("CACTUS_E2E") != "1":
        pytest.skip("set CACTUS_E2E=1 to run the end-to-end tests")


@pytest.fixture(scope="module")
def server():
    """A server of the tests' own, started by the launcher; stopped, and its session cleared, whatever happens."""
    opted_in()
    if importlib.util.find_spec("fastapi") is None or importlib.util.find_spec("uvicorn") is None:
        pytest.skip("the Web UI's server needs the `ui` extra: pip install -e '.[ui]'")
    if launcher.get_running_pid() is not None:
        pytest.skip("a Cactus UI server already runs on this machine (~/.cactus/api.pid): stop it with cactus-ui --stop")
    ui = UiServer(free_port())
    state = {"ui": ui, "token_before": api_token(), "session": {}}
    state["started"] = ui.start()
    try:
        yield state
    finally:
        if launcher.get_running_pid() is not None:
            ui.stop()
        started = state["session"]
        if started.get("ws_hash"):
            remove_leftovers(started["ws_hash"])
            remove_records(Layout(), started["ws_hash"], started.get("session_id"))


def session_status(ui: UiServer, session_id: str):
    """The session's detail once it is up or has failed, else None."""
    status, detail = ui.api("GET", f"/sessions/{session_id}")
    return detail if status == 200 and detail.get("status") in STATUSES_DONE else None


class TestServer:
    def test_the_server_starts_and_answers(self, server):
        ui, started = server["ui"], server["started"]
        assert started.returncode == 0, f"{started.stdout}\n{started.stderr}\n{launcher.log_tail(40)}"
        assert "Server started" in started.stdout
        pid = launcher.get_running_pid()
        assert pid and process_alive(pid)

        status, health = ui.request("GET", "/health")
        assert status == 200 and health["status"] == "ok" and health["authenticated"] is False

        # A new token at every start, private to the user.
        token = api_token()
        assert token and token != server["token_before"]
        if os.name == "posix":
            from api.auth import token_file
            assert stat.S_IMODE(token_file().stat().st_mode) == 0o600
        assert ui.api("GET", "/health")[1]["authenticated"] is True
        # The server proves it holds the token before a client hands it over (launcher.verified_token).
        from api.auth import server_proof
        challenge = secrets.token_hex(16)
        assert ui.request("GET", f"/health?challenge={challenge}")[1]["proof"] == server_proof(token, challenge)

        # Nothing else under /api without it.
        assert ui.request("GET", "/sessions")[0] == 401
        assert ui.request("GET", "/sessions", token="0" * 64)[0] == 401
        assert ui.api("GET", "/sessions")[0] == 200

        status_line = ui.launcher("--status")
        assert status_line.returncode == 0 and "Server running" in status_line.stdout

    def test_a_session_started_through_the_api_comes_up(self, server, docker_env, tmp_path_factory):
        ui = server["ui"]
        if not ui.answers():
            pytest.fail("the server is not running (see the test above)")
        workspace = new_workspace(tmp_path_factory, "e2e-ui").resolve()
        config = workspace.parent / f"{workspace.name}.yaml"
        config.write_text("profiles: []\nanalysis:\n  auto_minutes: 0\n")
        ws_hash = workspace_hash(str(workspace))
        server["session"].update(workspace=workspace, ws_hash=ws_hash)

        status, body = ui.api("POST", "/sessions", {"workspace": str(workspace), "no_aws": True,
                                                     "launch_ide": False, "config_path": str(config)})
        assert status == 202, body
        session_id = body["session_id"]
        server["session"]["session_id"] = session_id

        detail = wait_for(lambda: session_status(ui, session_id), timeout=900,
                          what="the session to come up (the first run builds the tools image)")
        assert detail["status"] == "running", f"{detail}\n{launcher.log_tail(40)}"
        active = read_active(Layout().active_file(ws_hash))
        assert active["session_id"] == session_id and active["api"] is True  # the server's process runs it

        up = run([*docker_env["cli"], "up", "--workspace-folder", str(workspace)], timeout=1800, check=False)
        assert up.returncode == 0, f"devcontainer up failed:\n{up.stdout}\n{up.stderr}"
        result = json.loads(up.stdout.strip().splitlines()[-1])
        assert result["outcome"] == "success", result
        container = Container(result["containerId"])
        assert container.sh("test ! -e ~/.aws/config && echo ok").stdout.strip() == "ok"
        assert leftovers(ws_hash), "the session's container and network, for the stop to remove"

        status, sessions = ui.api("GET", "/sessions")
        assert any(s["session_id"] == session_id and s["status"] == "running" for s in sessions)

    def test_stop_ends_the_server_and_the_session_it_runs(self, server):
        """Runs last: the session above, if it came up, must go with the server."""
        ui = server["ui"]
        pid = launcher.get_running_pid()
        assert pid, "no server to stop (see the first test)"
        stopped = ui.stop()
        assert stopped.returncode == 0 and "Server stopped" in stopped.stdout, stopped.stdout + stopped.stderr

        wait_for(lambda: not process_alive(pid), timeout=30, what="the server's process to end")
        assert not ui.answers() and not launcher.is_port_in_use(ui.port)
        assert launcher.get_running_pid() is None
        assert ui.launcher("--status").returncode == 1

        session = server["session"]
        if not session.get("session_id"):
            return
        log = launcher.log_tail(80)
        assert leftovers(session["ws_hash"]) == [], log
        assert not Layout().active_file(session["ws_hash"]).exists(), log
        meta = load_metadata(Layout().session_dir(session["session_id"]))
        assert meta and meta.end_time, log


# --- the desktop shortcut ------------------------------------------------------


def shortcut_paths() -> list[Path]:
    """Every file or directory `--create-shortcut` may write on this platform."""
    home = Path.home()
    if detect_platform() == WSL:
        desktop = launcher._get_windows_desktop_from_wsl()
        if desktop is None:
            pytest.skip("no Windows Desktop reachable from WSL (interop off?)")
        app_dir = desktop.parent / "AppData" / "Local" / "cactus"
        return [desktop / f"{launcher.SHORTCUT_NAME}.lnk", desktop / "cactus-ui.bat",
                app_dir / "cactus-ui.bat", app_dir / "cactus.ico"]
    if platform.system() == "Windows":
        desktop = launcher._windows_desktop()
        return [desktop / f"{launcher.SHORTCUT_NAME}.lnk", desktop / "cactus-ui.bat"]
    if platform.system() == "Darwin":
        return [home / "Applications" / f"{launcher.SHORTCUT_NAME}.app", home / "Desktop" / launcher.SHORTCUT_NAME]
    paths = [home / ".local" / "share" / "applications" / "cactus-ui.desktop"]
    desktop_dir = launcher._linux_desktop_dir()
    return paths + ([desktop_dir / "cactus-ui.desktop"] if desktop_dir else [])


@pytest.fixture
def own_shortcut(tmp_path):
    """The shortcut files as they were (a user's own shortcut included), put back afterwards."""
    opted_in()
    paths = shortcut_paths()
    before = {}
    for i, path in enumerate(paths):
        if path.is_symlink():
            before[path] = ("link", os.readlink(path))
        elif path.is_dir():
            copy = tmp_path / f"saved-{i}"
            shutil.copytree(path, copy, symlinks=True)
            before[path] = ("dir", copy)
        elif path.is_file():
            before[path] = ("file", path.read_bytes())
    yield paths
    for path in paths:
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path)
        if path not in before:
            continue
        kind, value = before[path]
        if kind == "link":
            path.symlink_to(value)
        elif kind == "dir":
            shutil.copytree(value, path, symlinks=True)
        else:
            path.write_bytes(value)


def test_desktop_shortcut_is_created(own_shortcut):
    port = free_port()
    made = UiServer(port).launcher("--create-shortcut")
    assert made.returncode == 0, made.stdout + made.stderr
    match = re.search(r"Created shortcut: (.+)", made.stdout)
    assert match, made.stdout
    shortcut = Path(match.group(1).strip())
    command = f"-m api.launcher --port {port}"

    if detect_platform() == WSL:
        # A .lnk on the Windows Desktop, pointing at a .bat that runs this venv's launcher in this distro.
        desktop_lnk, _, bat, icon = own_shortcut
        assert shortcut == desktop_lnk and shortcut.read_bytes()[:4] == b"L\x00\x00\x00"
        script = bat.read_text()
        assert "wsl.exe" in script and command in script and icon.is_file()
    elif platform.system() == "Windows":
        # A .lnk on the Desktop (OneDrive's too), running this Python with the launcher.
        assert shortcut == own_shortcut[0], made.stdout
        data = shortcut.read_bytes()
        assert data[:4] == b"L\x00\x00\x00"  # a shell link
        assert command.encode("utf-16-le") in data or command.encode() in data  # its arguments
    elif platform.system() == "Darwin":
        # An app in ~/Applications, with an alias on the Desktop when there is one.
        app, alias = own_shortcut
        assert shortcut == app
        script = app / "Contents" / "MacOS" / "cactus-ui"
        assert os.access(script, os.X_OK) and command in script.read_text()
        assert "<string>cactus-ui</string>" in (app / "Contents" / "Info.plist").read_text()
        if alias.parent.is_dir():
            assert alias.is_symlink() and alias.resolve() == app.resolve()
    else:
        # An application entry, copied to the desktop folder when there is one.
        assert shortcut in own_shortcut
        for entry in own_shortcut:
            text = entry.read_text()
            assert "[Desktop Entry]" in text and command in text and os.access(entry, os.X_OK)
