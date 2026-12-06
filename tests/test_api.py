"""The UI backend: launcher, browser-side guards, and the session manager over a real Session."""

import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketDenialResponse
from starlette.websockets import WebSocketDisconnect

from api import auth, launcher, session_manager as sm_module
from api.launcher import _is_our_server, get_running_pid, start_server_background
from api.models import SessionStatus, WSEventType
from api.security import is_allowed_origin
from api.session_manager import ManagedSession, SessionManager
from cactus.requestchat import request_digest
from cactus.session import SessionError, SessionMetadata, load_metadata

from cactus.host import detached

from .conftest import api_headers

from .conftest import add_scoped_issue, stubbed_sts
from .test_session import (
    REQUEST,
    drop_request,
    perm_config,
    read_response,
    use_sts,
)


# --- launcher ---------------------------------------------------------------


class TestLauncher:
    def test_background_server_is_detached_without_preexec_fn(self, monkeypatch, tmp_path):
        """setsid() (start_new_session) and setpgrp() together fail: the child is a session leader."""
        monkeypatch.setattr(launcher, "PID_FILE", tmp_path / "s" / "api.pid")
        calls = []

        def fake_popen(cmd, **kwargs):
            calls.append((cmd, kwargs))
            return SimpleNamespace(pid=4242)

        monkeypatch.setattr(launcher.platform, "system", lambda: "Linux")
        monkeypatch.setattr(launcher.subprocess, "Popen", fake_popen)

        assert start_server_background(8420) == 4242
        cmd, kwargs = calls[0]
        assert cmd[1:3] == ["-m", "api.main"] and cmd[3:] == ["--port", "8420", "--ui-port", "0"]
        assert all(kwargs[k] == v for k, v in detached().items())  # setsid
        assert "preexec_fn" not in kwargs
        assert kwargs["stdout"].closed  # the parent does not keep the log handle
        assert (tmp_path / "s" / "api.pid").read_text() == "4242"

    def test_stale_pid_file_is_dropped_and_a_reused_pid_is_not_ours(self, monkeypatch, tmp_path):
        pid_file = tmp_path / "api.pid"
        monkeypatch.setattr(launcher, "PID_FILE", pid_file)
        monkeypatch.setattr(launcher.platform, "system", lambda: "Linux")

        pid_file.write_text("999999999")
        assert get_running_pid() is None
        assert not pid_file.exists()

        # Alive, but running something else: never signalled.
        pid_file.write_text("1")
        monkeypatch.setattr(launcher.os, "kill", lambda pid, sig: None)
        monkeypatch.setattr(launcher.Path, "read_bytes", lambda self: b"/sbin/init\0splash\0")
        assert _is_our_server(1) is False
        assert get_running_pid() is None

        pid_file.write_text("1")
        monkeypatch.setattr(launcher.Path, "read_bytes", lambda self: b"python\0-m\0uvicorn\0api.main:app\0")
        assert get_running_pid() == 1

    def test_wsl_shortcut_is_a_lnk_with_icon_over_a_bat(self, monkeypatch, tmp_path):
        desktop = tmp_path / "Desktop"
        desktop.mkdir()
        monkeypatch.setattr(launcher, "_get_windows_desktop_from_wsl", lambda: desktop)
        monkeypatch.setattr(launcher, "_wsl_to_windows_path", lambda p: "C:" + str(p).replace("/", "\\"))
        monkeypatch.setattr(launcher.sys, "executable", "/home/me/my venv/bin/python")
        monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu-24.04")
        lnks = []
        monkeypatch.setattr(launcher, "_write_lnk", lambda **kw: lnks.append(kw))

        path = launcher._create_shortcut_wsl(9000)

        app_dir = tmp_path / "AppData" / "Local" / "cactus"
        text = (app_dir / "cactus-ui.bat").read_bytes().decode()
        assert path == str(desktop / "Cactus UI.lnk")
        # The distro name is unquoted (quoted, wsl.exe reports WSL_E_DISTRO_NOT_FOUND
        # when run from a batch file) and the file has CRLF line endings for cmd.exe.
        assert "wsl.exe -d Ubuntu-24.04 '/home/me/my venv/bin/python' -m api.launcher --port 9000\r\n" in text
        assert "\n" not in text.replace("\r\n", "")
        assert (app_dir / launcher._ico_name()).read_bytes() == launcher.ICON_ICO.read_bytes()
        assert lnks[0]["target"].endswith("cactus-ui.bat")
        assert lnks[0]["icon"].endswith(launcher._ico_name())
        assert not (desktop / "cactus-ui.bat").exists()

    def test_wsl_shortcut_made_by_an_older_version_gets_the_new_icon(self, monkeypatch, tmp_path):
        desktop = tmp_path / "Desktop"
        desktop.mkdir()
        monkeypatch.setattr(launcher, "_is_wsl", lambda: True)
        monkeypatch.setattr(launcher, "_get_windows_desktop_from_wsl", lambda: desktop)
        monkeypatch.setattr(launcher, "_wsl_to_windows_path", lambda p: str(p))
        lnks = []
        monkeypatch.setattr(launcher, "_write_lnk", lambda **kw: (lnks.append(kw), Path(kw["lnk_path"]).write_text("lnk")))
        launcher._create_shortcut_wsl(9000)
        app_dir = tmp_path / "AppData" / "Local" / "cactus"
        # Up to date: nothing is made again.
        assert launcher.ensure_shortcut(8420) is None and len(lnks) == 1
        # An older version's icon: the shortcut is made again, on its own port, with only the new icon left.
        (app_dir / launcher._ico_name()).rename(app_dir / "cactus.ico")
        assert launcher.ensure_shortcut(8420) == str(desktop / "Cactus UI.lnk")
        assert lnks[-1]["icon"].endswith(launcher._ico_name())
        assert "--port 9000" in (app_dir / "cactus-ui.bat").read_text()
        assert [p.name for p in app_dir.glob("*.ico")] == [launcher._ico_name()]

    def test_wsl_shortcut_falls_back_to_a_desktop_bat_without_powershell(self, monkeypatch, tmp_path):
        desktop = tmp_path / "Desktop"
        desktop.mkdir()
        monkeypatch.setattr(launcher, "_get_windows_desktop_from_wsl", lambda: desktop)
        monkeypatch.setattr(launcher, "_wsl_to_windows_path", lambda p: str(p))
        monkeypatch.setattr(launcher.sys, "executable", "/home/me/venv/bin/python")

        def fail(**kw):
            raise RuntimeError("no powershell")

        monkeypatch.setattr(launcher, "_write_lnk", fail)
        path = launcher._create_shortcut_wsl(9000)
        assert path == str(desktop / "cactus-ui.bat")
        assert "-m api.launcher --port 9000" in (desktop / "cactus-ui.bat").read_text()
        assert launcher._shortcut_exists_wsl()

    def test_linux_desktop_entry_has_the_cactus_icon(self, monkeypatch, tmp_path):
        monkeypatch.setattr(launcher.Path, "home", lambda: tmp_path)
        path = launcher._create_shortcut_linux(8420)
        text = Path(path).read_text()
        assert f"Icon={launcher.ICON_PNG}" in text
        assert launcher.ICON_PNG.exists()

    def test_linux_shortcut_is_also_on_the_desktop_when_there_is_one(self, monkeypatch, tmp_path):
        monkeypatch.setattr(launcher.Path, "home", lambda: tmp_path)
        monkeypatch.setattr(launcher.shutil, "which", lambda name: None)  # no xdg-user-dir, no gio
        assert launcher._create_shortcut_linux(8420).endswith(".local/share/applications/cactus-ui.desktop")
        (tmp_path / "Desktop").mkdir()
        monkeypatch.setattr(launcher.sys, "executable", '/opt/my "py"/bin/python')
        path = Path(launcher._create_shortcut_linux(8420))
        assert path == tmp_path / "Desktop" / "cactus-ui.desktop" and path.stat().st_mode & 0o111
        # The desktop-entry spec's quoting, not a shell's.
        assert 'Exec="/opt/my \\"py\\"/bin/python" -m api.launcher --port 8420' in path.read_text()
        assert launcher._shortcut_exists_linux()

    def test_macos_shortcut_is_an_app_that_runs_the_launcher_in_a_login_shell(self, monkeypatch, tmp_path):
        monkeypatch.setattr(launcher.Path, "home", lambda: tmp_path)
        monkeypatch.setattr(launcher.shutil, "which", lambda name: None)  # no sips: generic icon
        (tmp_path / "Desktop").mkdir()
        monkeypatch.setattr(launcher.sys, "executable", "/Users/me/venv/bin/python")
        app = Path(launcher._create_shortcut_macos(8420))
        assert app == tmp_path / "Applications" / "Cactus UI.app"
        script = app / "Contents" / "MacOS" / "cactus-ui"
        assert script.stat().st_mode & 0o111
        assert "exec /bin/zsh -lc '/Users/me/venv/bin/python -m api.launcher --port 8420'" in script.read_text()
        plist = (app / "Contents" / "Info.plist").read_text()
        assert "<string>cactus-ui</string>" in plist
        # A script has no CPU type: without this, Apple silicon with no Rosetta refuses to open it.
        assert "<key>LSArchitecturePriority</key><array><string>arm64</string>" in plist
        assert (tmp_path / "Desktop" / "Cactus UI").resolve() == app.resolve()
        assert launcher._shortcut_exists_macos()
        launcher._create_shortcut_macos(8420)  # again: the alias is kept, nothing fails

    def test_stop_asks_the_server_first_and_signals_only_if_it_cannot(self, monkeypatch):
        monkeypatch.setattr(launcher, "get_running_pid", lambda: 4242)
        alive = iter([True, False])
        monkeypatch.setattr(launcher, "process_alive", lambda pid: next(alive, False))
        monkeypatch.setattr(launcher.time, "sleep", lambda s: None)
        signals = []
        monkeypatch.setattr(launcher.os, "kill", lambda pid, sig: signals.append(sig))
        monkeypatch.setattr(launcher, "_request_shutdown", lambda port: True)
        assert launcher.stop_server(8420) and signals == []  # the server stops its sessions on its way out
        alive = iter([True, False])
        monkeypatch.setattr(launcher, "_request_shutdown", lambda port: False)
        assert launcher.stop_server(8420) and signals == [launcher.signal.SIGTERM]

    def test_the_token_goes_only_to_a_server_that_proves_it_holds_it(self, monkeypatch):
        import io
        answers = {}

        def urlopen(url, timeout=None):
            challenge = url.split("challenge=")[1]
            answers["challenge"] = challenge
            return io.BytesIO(json.dumps({"proof": answers["proof"](challenge)}).encode())

        monkeypatch.setattr(launcher, "_loopback_open", urlopen)
        token = auth.load_token()
        answers["proof"] = lambda c: auth.server_proof(token, c)
        assert launcher.verified_token(8420) == token and len(answers["challenge"]) == 32
        answers["proof"] = lambda c: auth.server_proof("0" * 64, c)  # someone else on the port
        assert launcher.verified_token(8420) is None
        answers["proof"] = lambda c: "é" * 64  # whatever it sends: refused, not a crash
        assert launcher.verified_token(8420) is None
        called = []
        monkeypatch.setattr(launcher, "_api", lambda *a: called.append(a))
        assert launcher._request_shutdown(8420) is False and called == []  # never sent the token
        assert launcher.signed_in_url(8420) is None

    def test_loopback_calls_ignore_the_proxy(self, monkeypatch):
        """`--url` and `--stop` with HTTP_PROXY set and 127.0.0.1 not in NO_PROXY: straight to the server."""
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        token, seen = auth.load_token(), []

        class Server(BaseHTTPRequestHandler):
            def answer(self, body):
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                seen.append(("GET", self.path))
                if self.path.startswith("/api/health?challenge="):
                    self.answer({"proof": auth.server_proof(token, self.path.split("=", 1)[1])})
                else:
                    self.answer({"url": "http://127.0.0.1:4321"})

            def do_POST(self):
                seen.append(("POST", self.path, self.headers.get("Authorization")))
                self.answer({"status": "stopping"})

            def log_message(self, *args):
                pass

        for name in ("NO_PROXY", "no_proxy", "REQUEST_METHOD"):
            monkeypatch.delenv(name, raising=False)
        for name in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
            monkeypatch.setenv(name, "http://127.0.0.1:1")  # nothing listens there
        server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            port = server.server_address[1]
            assert launcher.signed_in_url(port).startswith("http://127.0.0.1:4321/#/?login=")
            assert launcher._request_shutdown(port) is True
            assert seen[-1] == ("POST", "/api/shutdown", f"Bearer {token}")
        finally:
            server.shutdown()
            server.server_close()

    def test_port_held_by_another_program_is_an_error(self, monkeypatch, capsys):
        monkeypatch.setattr(launcher, "is_port_in_use", lambda port: True)
        monkeypatch.setattr(launcher, "get_running_pid", lambda: None)
        monkeypatch.setattr(launcher, "verified_token", lambda port: None)  # not this user's Cactus
        monkeypatch.setattr(launcher, "ensure_shortcut", lambda port: None)
        opened = []
        monkeypatch.setattr(launcher, "open_browser", lambda url: opened.append(url))
        assert launcher.main(["--port", "8420"]) == 1
        assert "in use by another program" in capsys.readouterr().err
        assert opened == []

    def test_a_server_that_lost_its_pid_file_is_found_again(self, monkeypatch, tmp_path):
        """Started slowly, it answered after the launcher had given up on it: later starts open it."""
        pid_file = tmp_path / "api.pid"
        monkeypatch.setattr(launcher, "PID_FILE", pid_file)
        monkeypatch.setattr(launcher, "is_port_in_use", lambda port: True)
        monkeypatch.setattr(launcher, "ensure_shortcut", lambda port: None)
        monkeypatch.setattr(launcher, "_is_our_server", lambda pid: pid == 77)
        monkeypatch.setattr(launcher, "verified_token", lambda port: auth.load_token())
        monkeypatch.setattr(launcher, "_api",
                            lambda port, method, path, token: {"url": "http://127.0.0.1:50123", "pid": 77})
        opened = []
        monkeypatch.setattr(launcher, "open_browser", lambda url: opened.append(url))
        assert launcher.main(["--port", "8420"]) == 0
        assert pid_file.read_text() == "77"
        assert len(opened) == 1 and opened[0].startswith("http://127.0.0.1:50123/#/?login=")

        # A pid that is not a Cactus server is never adopted (nor signalled by --stop).
        pid_file.unlink()
        monkeypatch.setattr(launcher, "_api", lambda port, method, path, token: {"url": "x", "pid": 1})
        assert launcher.running_pid(8420) is None and not pid_file.exists()

    def test_a_slow_start_keeps_its_pid_file(self, monkeypatch, tmp_path, capsys):
        pid_file = tmp_path / "api.pid"
        monkeypatch.setattr(launcher, "PID_FILE", pid_file)
        monkeypatch.setattr(launcher, "is_port_in_use", lambda port: False)
        monkeypatch.setattr(launcher, "ensure_shortcut", lambda port: None)
        monkeypatch.setattr(launcher, "start_server_background",
                            lambda port, ui_port: pid_file.write_text("55") and 55)
        monkeypatch.setattr(launcher, "wait_for_server", lambda port, timeout, pid=None: False)
        monkeypatch.setattr(launcher, "_is_our_server", lambda pid: True)  # alive, still starting
        assert launcher.main(["--port", "8420", "--no-browser"]) == 1
        assert "still starting" in capsys.readouterr().err
        assert pid_file.read_text() == "55"

    def test_running_server_just_opens_the_browser(self, monkeypatch):
        monkeypatch.setattr(launcher, "is_port_in_use", lambda port: True)
        monkeypatch.setattr(launcher, "get_running_pid", lambda: 77)
        monkeypatch.setattr(launcher, "ensure_shortcut", lambda port: None)
        opened = []
        monkeypatch.setattr(launcher, "open_browser", lambda url: opened.append(url))
        monkeypatch.setattr(launcher, "verified_token", lambda port: auth.load_token())
        monkeypatch.setattr(launcher, "_api", lambda port, method, path, token: {"url": "http://127.0.0.1:50123"})
        assert launcher.main(["--port", "8420"]) == 0
        # Signed in on the Web UI's port of this start: a one-time code in the fragment, never the token.
        assert len(opened) == 1 and opened[0].startswith("http://127.0.0.1:50123/#/?login=")
        code = opened[0].split("login=", 1)[1]
        assert auth.load_token() not in opened[0]
        assert auth.LoginCodes().redeem(auth.load_token(), code)


# --- browser-side guards ----------------------------------------------------


@pytest.fixture
def client(monkeypatch, layout):
    """The app with a throwaway session manager (no ~/.cactus access)."""
    manager = SessionManager(layout=layout)
    monkeypatch.setattr(sm_module, "_manager", manager)
    from api.main import app

    # The default base URL sends `Host: testserver`, which the host guard refuses.
    with TestClient(app, base_url="http://127.0.0.1:8420") as client:
        client.headers.update(api_headers())  # after the lifespan, which makes a new token
        yield client


class TestToken:
    """Every /api/ call needs the token; the browser gets it from a one-time code."""

    @pytest.fixture
    def anonymous(self, client):
        # Same app and session manager as `client`, without the token (and without
        # a second lifespan: `client` runs it).
        return TestClient(client.app, base_url="http://127.0.0.1:8420")

    def test_calls_without_the_token_are_refused(self, anonymous):
        r = anonymous.get("/api/sessions")
        assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
        assert anonymous.post("/api/sessions/cactus-abc/permissions/1", json={"action": "approve"}).status_code == 401
        assert anonymous.get("/api/sessions", headers={"Authorization": "Bearer " + "0" * 64}).status_code == 401
        assert anonymous.get("/api/sessions", headers={"Authorization": "Basic x"}).status_code == 401

    def test_the_health_check_and_the_docs_stay_public_and_say_who_is_signed_in(self, anonymous, client):
        assert anonymous.get("/api/health").json()["authenticated"] is False
        assert client.get("/api/health").json()["authenticated"] is True
        assert anonymous.get("/api/documentation/file", params={"path": "README.md"}).status_code == 200
        # Windows drops a trailing dot or space, which would get past the check on suffixes.
        for path in ("README.md.", "docs./ui.md", "docs /ui.md"):
            assert anonymous.get("/api/documentation/file", params={"path": path}).status_code == 404, path
        assert anonymous.get("/api/documentation").status_code == 401  # the page list is fetched with the token

    def test_a_login_code_is_traded_for_the_token_once(self, anonymous):
        token = auth.load_token()
        code = auth.mint_login_code(token)
        r = anonymous.post("/api/auth/exchange", json={"code": code})
        assert r.status_code == 200 and r.json() == {"token": token}
        assert anonymous.get("/api/sessions", headers={"Authorization": f"Bearer {token}"}).status_code == 200
        assert anonymous.post("/api/auth/exchange", json={"code": code}).status_code == 401  # used

    def test_forged_stale_and_foreign_codes_are_refused(self, anonymous):
        token = auth.load_token()
        stale = auth.mint_login_code(token, now=time.time() - auth.LOGIN_CODE_TTL - 10)
        forged = auth.mint_login_code("f" * 64)
        stamp, nonce, _ = auth.mint_login_code(token).split(".")
        for code in (stale, forged, f"{stamp}.{nonce}.{'0' * 64}", "garbage", ""):
            assert anonymous.post("/api/auth/exchange", json={"code": code}).status_code == 401, code
        # The exchange is the page's own: another page cannot trade a code it saw.
        code = auth.mint_login_code(token)
        assert anonymous.post("/api/auth/exchange", json={"code": code},
                              headers={"origin": "http://localhost:3000"}).status_code == 403

    def test_websocket_needs_the_token_and_a_browser_sends_it_as_a_subprotocol(self, anonymous):
        host = {"host": "127.0.0.1:8420", "origin": "http://127.0.0.1:8420"}
        with pytest.raises((WebSocketDisconnect, WebSocketDenialResponse)):
            with anonymous.websocket_connect("/api/ws", headers=host):
                pass
        protocols = ["cactus", auth.WS_TOKEN_PREFIX + auth.load_token()]
        with anonymous.websocket_connect("/api/ws", headers=host, subprotocols=protocols) as ws:
            assert ws.accepted_subprotocol == "cactus"  # never the token echoed back
            ws.send_text(json.dumps({"type": "ping"}))
            assert ws.receive_json() == {"type": "pong"}

    def test_shutdown_needs_the_token_and_stops_like_ctrl_c(self, anonymous, client, monkeypatch):
        import signal as signal_module
        raised = []
        monkeypatch.setattr(signal_module, "raise_signal", lambda sig: raised.append(sig))
        monkeypatch.setattr("api.main._stopping", False)
        assert anonymous.post("/api/shutdown").status_code == 401
        assert client.post("/api/shutdown").status_code == 202
        assert client.post("/api/shutdown").status_code == 202  # a second SIGINT would skip the teardown
        time.sleep(0.4)  # scheduled after the answer
        assert raised == [signal_module.SIGINT]

    def test_the_health_check_proves_the_token_to_whoever_asks(self, anonymous):
        challenge = "ab" * 16
        body = anonymous.get("/api/health", params={"challenge": challenge}).json()
        assert body["proof"] == auth.server_proof(auth.load_token(), challenge)
        assert anonymous.get("/api/health").json()["proof"] is None
        assert anonymous.get("/api/health", params={"challenge": "not-hex"}).status_code == 422

    def test_the_web_ui_address_needs_the_token(self, anonymous, client, monkeypatch):
        from api import security
        monkeypatch.setitem(security.PORTS, "ui", 50123)
        assert anonymous.get("/api/ui").status_code == 401
        assert client.get("/api/ui").json() == {"url": "http://127.0.0.1:50123", "pid": os.getpid()}

    def test_the_api_port_turns_browsers_away(self, client, monkeypatch):
        """The Web UI is on the port of this start; a browser on the fixed one gets a page without script."""
        from api import security
        monkeypatch.setitem(security.PORTS, "api", 8420)
        monkeypatch.setitem(security.PORTS, "ui", 50123)
        page = client.get("/", headers={"sec-fetch-mode": "navigate", "sec-fetch-site": "none", "sec-fetch-dest": "document"})
        assert page.status_code == 200 and b"<script" not in page.content and "shortcut" in page.text
        assert page.headers["content-security-policy"] == "default-src 'none'"
        assert client.get("/api/sessions", headers={"origin": "http://127.0.0.1:8420"}).status_code == 403
        assert client.get("/api/sessions", headers={"sec-fetch-site": "same-origin"}).status_code == 403
        assert client.get("/api/sessions").status_code == 200  # the extension, the CLI
        # Node's fetch (the extension's) sends Sec-Fetch-Mode, never Sec-Fetch-Site or -Dest.
        assert client.get("/api/sessions", headers={"sec-fetch-mode": "cors"}).status_code == 200
        with pytest.raises((WebSocketDisconnect, WebSocketDenialResponse)):
            with client.websocket_connect("ws://127.0.0.1:8420/api/ws", headers={"origin": "http://127.0.0.1:8420"}):
                pass

    def test_every_answer_carries_the_security_headers(self, anonymous):
        r = anonymous.get("/api/health")
        assert r.headers["x-content-type-options"] == "nosniff" and r.headers["referrer-policy"] == "no-referrer"
        assert r.headers["cross-origin-resource-policy"] == "same-origin"
        doc = anonymous.get("/api/documentation/file", params={"path": "README.md"})
        assert "sandbox" in doc.headers["content-security-policy"]

    def test_the_theme_is_kept_on_the_host(self, client, monkeypatch, tmp_path):
        from api.routes import preferences
        monkeypatch.setattr(preferences, "preferences_file", lambda: tmp_path / "ui-preferences.json")
        assert client.get("/api/preferences").json() == {"theme": "auto"}
        assert client.put("/api/preferences", json={"theme": "light"}).json() == {"theme": "light"}
        assert client.get("/api/preferences").json() == {"theme": "light"}
        assert client.put("/api/preferences", json={"theme": "pink"}).status_code == 422

    def test_the_token_file_is_private_random_and_kept(self, api_token_file):
        token = auth.load_token()
        assert len(token) == 64 and api_token_file.stat().st_mode & 0o777 == 0o600
        assert auth.load_token() == token
        api_token_file.write_text("tampered")
        replaced = auth.load_token()
        assert replaced != token and len(replaced) == 64 and api_token_file.stat().st_mode & 0o777 == 0o600
        assert not [p for p in api_token_file.parent.iterdir() if p != api_token_file]  # no temp file left

    def test_every_server_start_makes_a_new_token(self, monkeypatch, layout):
        """A token handed to whatever held the port while the server was down is worthless."""
        monkeypatch.setattr(sm_module, "_manager", SessionManager(layout=layout))
        stale = auth.load_token()
        from api.main import app
        with TestClient(app, base_url="http://127.0.0.1:8420") as started:
            assert auth.load_token() != stale
            assert started.get("/api/sessions", headers={"Authorization": f"Bearer {stale}"}).status_code == 401

    def test_a_code_that_is_not_ascii_hex_is_refused_not_a_crash(self, anonymous):
        for code in ("1.é.abc", "١٢.aa.bb", "1." + "a" * 32 + "." + "g" * 64):
            assert anonymous.post("/api/auth/exchange", json={"code": code}).status_code == 401

    def test_the_health_check_names_the_token_file_only_for_a_windows_client_of_wsl(self, anonymous, monkeypatch):
        from api import main
        monkeypatch.setattr(main, "detect_platform", lambda: "linux")
        assert anonymous.get("/api/health").json()["token_file"] == ""
        monkeypatch.setattr(main, "detect_platform", lambda: "wsl")
        monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
        body = anonymous.get("/api/health").json()
        assert body["token_file"].endswith("api-token") and body["wsl_distro"] == "Ubuntu"

    def test_no_swagger_pages_on_the_tokens_origin(self, client):
        assert client.get("/api/docs").status_code in (401, 404)
        assert client.get("/api/openapi.json").status_code == 200


class TestOriginAndHost:
    def test_origin_rule(self, monkeypatch):
        monkeypatch.delenv("CACTUS_DEV_ORIGIN", raising=False)
        assert is_allowed_origin(None, "127.0.0.1:8420")  # curl, the VS Code extension
        assert is_allowed_origin("http://127.0.0.1:8420", "127.0.0.1:8420")
        assert is_allowed_origin("http://localhost:9000", "localhost:9000")  # --port 9000
        # Another page on localhost - a web server in the container that VS Code forwarded - is not the UI.
        assert not is_allowed_origin("http://localhost:3000", "localhost:8420")
        assert not is_allowed_origin("http://127.0.0.1:3000", "127.0.0.1:8420")
        assert not is_allowed_origin("http://evil.example", "127.0.0.1:8420")
        assert not is_allowed_origin("null", "127.0.0.1:8420")
        monkeypatch.setenv("CACTUS_DEV_ORIGIN", "http://localhost:3000")  # the Vite dev server, by choice
        assert is_allowed_origin("http://localhost:3000", "127.0.0.1:8420")

    def test_dns_rebinding_host_is_refused(self, client):
        assert client.get("/api/health", headers={"host": "evil.example"}).status_code == 400
        assert client.get("/api/health", headers={"host": "testserver"}).status_code == 400
        assert client.get("/api/health").status_code == 200  # Host: 127.0.0.1:8420
        assert client.get("/api/health", headers={"host": "localhost"}).status_code == 200

    def test_other_pages_can_neither_write_nor_read(self, client):
        # sendBeacon / form posts carry Origin and skip the preflight
        for origin in ("http://evil.example", "http://localhost:3000"):
            r = client.post("/api/sessions/cactus-abc/permissions/1",
                            headers={"origin": origin}, content=b'{"action":"always"}')
            assert r.status_code == 403
            assert client.get("/api/sessions", headers={"origin": origin}).status_code == 403
        # No CORS at all: nothing is ever shared with another origin.
        r = client.options("/api/sessions", headers={"origin": "http://localhost:3000", "access-control-request-method": "POST"})
        assert "access-control-allow-origin" not in r.headers

    def test_same_origin_and_non_browser_requests_go_through(self, client):
        # 404: past the guard, no such session
        r = client.post("/api/sessions/cactus-abc/permissions/1",
                        headers={"origin": "http://127.0.0.1:8420"}, json={"action": "deny"})
        assert r.status_code == 404
        r = client.post("/api/sessions/cactus-abc/permissions/1", json={"action": "deny"})
        assert r.status_code == 404

    def test_the_page_forbids_inline_scripts_and_framing(self, client, monkeypatch, tmp_path):
        from api import main
        (tmp_path / "index.html").write_text("<html></html>")
        monkeypatch.setattr(main, "STATIC_DIR", tmp_path)
        monkeypatch.setattr(main, "STATIC_ROOT", tmp_path.resolve())
        headers = client.get("/").headers
        assert "script-src 'self'" in headers["content-security-policy"]
        assert "frame-ancestors 'none'" in headers["content-security-policy"]

    def test_websocket_from_a_foreign_page_is_closed(self, client):
        # websocket_connect does not take Host from base_url; a browser sends it
        host = {"host": "127.0.0.1:8420"}
        with pytest.raises((WebSocketDisconnect, WebSocketDenialResponse)):
            with client.websocket_connect("/api/ws", headers={**host, "origin": "http://evil.example"}):
                pass
        with pytest.raises((WebSocketDisconnect, WebSocketDenialResponse)):  # DNS rebinding
            with client.websocket_connect("/api/ws", headers={"host": "evil.example"}):
                pass
        with client.websocket_connect("/api/ws", headers={**host, "origin": "http://127.0.0.1:8420"}) as ws:
            ws.send_text(json.dumps({"type": "ping"}))
            assert ws.receive_json() == {"type": "pong"}
            ws.send_text("not json")
            assert ws.receive_json()["type"] == "error"
            ws.send_text(json.dumps({"type": "subscribe", "session_id": 5}))  # ignored: not a string
            ws.send_text(json.dumps({"type": "ping"}))
            assert ws.receive_json() == {"type": "pong"}

    def test_web_ui_is_served_when_built_without_a_restart(self, client, monkeypatch, tmp_path):
        from api import main

        monkeypatch.setattr(main, "STATIC_DIR", tmp_path / "dist")
        monkeypatch.setattr(main, "STATIC_ROOT", (tmp_path / "dist").resolve())
        assert client.get("/").json()["web_ui"].startswith("not built")
        assert client.get("/reports").status_code == 404

        (tmp_path / "dist" / "assets").mkdir(parents=True)
        (tmp_path / "dist" / "index.html").write_text("<html>ui</html>")
        (tmp_path / "dist" / "assets" / "app.js").write_text("js")
        (tmp_path / "secret.txt").write_text("no")
        assert client.get("/").text == "<html>ui</html>"
        assert client.get("/reports").text == "<html>ui</html>"  # SPA route
        assert client.get("/assets/app.js").text == "js"
        # Traversal never reaches the file: the SPA page comes back instead
        assert client.get("/assets/../secret.txt").text == "<html>ui</html>"
        assert client.get("/%2e%2e/secret.txt").text == "<html>ui</html>"
        assert client.get("/api/nope").status_code == 404

    def test_static_files_are_never_served_through_a_symbolic_link(self, client, monkeypatch, tmp_path):
        """
        The checkout can be a session's workspace: a link the agent puts in
        dist's place (to ~/.cactus, say), or inside it, serves nothing, as the
        token-less static route would otherwise hand out the API token.
        """
        from api import main
        dist = tmp_path / "dist"
        monkeypatch.setattr(main, "STATIC_DIR", dist)
        monkeypatch.setattr(main, "STATIC_ROOT", dist.resolve())
        (dist / "assets").mkdir(parents=True)
        (dist / "index.html").write_text("<html>ui</html>")
        secrets_dir = tmp_path / "cactus-home"
        secrets_dir.mkdir()
        (secrets_dir / "api-token").write_text("a" * 64)
        assert client.get("/").text == "<html>ui</html>"
        # A link inside dist
        (dist / "assets" / "leak.js").symlink_to(secrets_dir / "api-token")
        assert client.get("/assets/leak.js").text == "<html>ui</html>"
        # dist itself replaced by a link
        import shutil
        shutil.rmtree(dist)
        dist.symlink_to(secrets_dir)
        assert client.get("/api-token").status_code == 404
        assert "a" * 64 not in client.get("/api-token").text
        assert client.get("/").json()["web_ui"].startswith("not built")

    def test_the_documentation_serves_tracked_files_only(self, client, monkeypatch):
        """Without the token: a platform run's logs or keys under tests/ are the user's, never a link's target."""
        from api.routes import docs
        assert client.get("/api/documentation/file", params={"path": "tests/README.md"}).status_code == 200
        monkeypatch.setattr(docs, "tracked_files", lambda: frozenset({"docs/cli.md"}))
        assert client.get("/api/documentation/file", params={"path": "tests/README.md"}).status_code == 404
        assert client.get("/api/documentation/file", params={"path": "docs/cli.md"}).status_code == 200
        monkeypatch.setattr(docs, "tracked_files", lambda: None)  # no git: the roots and suffixes decide
        assert client.get("/api/documentation/file", params={"path": "tests/README.md"}).status_code == 200

    def test_the_documentation_follows_no_link_on_the_way(self, client, monkeypatch, tmp_path):
        """A directory link inside the checkout (a session's agent can make one) serves nothing, even pointing inside it."""
        from api.routes import docs
        monkeypatch.setattr(docs, "REPO_ROOT", tmp_path)
        monkeypatch.setattr(docs, "tracked_files", lambda: None)
        (tmp_path / "src" / "real").mkdir(parents=True)
        (tmp_path / "src" / "real" / "x.py").write_text("x = 1\n")
        (tmp_path / "src" / "link").symlink_to(tmp_path / "src" / "real")
        (tmp_path / "docs" / "images").mkdir(parents=True)
        (tmp_path / "docs" / "images" / "a.png").write_bytes(b"\x89PNG")
        (tmp_path / "docs" / "pictures").symlink_to(tmp_path / "docs" / "images")
        assert client.get("/api/documentation/file", params={"path": "src/real/x.py"}).text == "x = 1\n"
        assert client.get("/api/documentation/file", params={"path": "src/link/x.py"}).status_code == 404
        assert client.get("/api/documentation/image", params={"path": "docs/images/a.png"}).status_code == 200
        (tmp_path / "docs" / "images" / "b.png").symlink_to(tmp_path / "docs" / "images" / "a.png")
        assert client.get("/api/documentation/image", params={"path": "docs/images/b.png"}).status_code == 404

    def test_served_file_is_the_one_check_on_a_requested_path(self, tmp_path):
        from api.security import served_file
        (tmp_path / "root" / "dir").mkdir(parents=True)
        (tmp_path / "root" / "dir" / "f.txt").write_text("f")
        (tmp_path / "outside.txt").write_text("no")
        (tmp_path / "root" / "out.txt").symlink_to(tmp_path / "outside.txt")
        (tmp_path / "root" / "alias").symlink_to(tmp_path / "root" / "dir")
        root = tmp_path / "root"
        assert served_file(root, "dir/f.txt") == (root / "dir" / "f.txt").resolve()
        for bad in ("", "/etc/passwd", "../outside.txt", "dir/../dir/f.txt", "dir//f.txt", "./dir/f.txt", "dir/f.txt/",
                    "dir\\f.txt", "dir/f.txt:stream", "C:dir/f.txt", "dir/f.txt\0", "dir/f.txt.", "dir/f.txt ",
                    "out.txt", "alias/f.txt", "dir", "dir/missing.txt"):
            assert served_file(root, bad) is None, repr(bad)

    def test_a_build_older_than_the_server_says_so(self, client, monkeypatch, tmp_path):
        """A page built before the server's API revision (or before the tag) asks to be rebuilt."""
        import re
        from api import main
        monkeypatch.setattr(main, "STATIC_DIR", tmp_path)
        monkeypatch.setattr(main, "STATIC_ROOT", tmp_path.resolve())
        page = tmp_path / "index.html"
        page.write_text("<html><body><div id=root></div></body></html>")
        r = client.get("/")
        assert r.text.startswith("<html><body><div role=\"alert\"") and "npm run build" in r.text
        assert "script-src 'self'" in r.headers["content-security-policy"]
        page.write_text(f'<html><head><meta name="cactus-api-revision" content="{main.API_REVISION}" /></head>'
                        f'<body></body></html>')
        assert "npm run build" not in client.get("/").text
        # The source page and the build's requirement name the server's revision.
        root = Path(__file__).resolve().parents[1] / "ui" / "web"
        assert main.ui_build_revision((root / "index.html").read_bytes()) == main.API_REVISION
        required = re.search(r"REQUIRED_API_REVISION = (\d+);", (root / "src" / "App.tsx").read_text()).group(1)
        assert int(required) == main.API_REVISION
        extension = (root.parent / "vscode-extension" / "src" / "api.ts").read_text()
        assert int(re.search(r"export const API_REVISION = (\d+);", extension).group(1)) == main.API_REVISION

    def test_measure_takes_the_start_options_and_creates_nothing(self, client, monkeypatch, tmp_path):
        """The start form's meter: the same parsing as a start, a missing workspace left alone, no AWS: nothing."""
        import cactus.session as session_module

        seen = {}

        def fake_measure(config, workspace, layout=None, guard_chosen=False):
            seen.update(config=config, workspace=workspace, guard_chosen=guard_chosen)
            return [{"profile": "dev", "role": False, "used": 1500, "room": 548, "grants": 0, "error": None}]

        monkeypatch.setattr(session_module, "measure_layers", fake_measure)
        monkeypatch.setattr("cactus.config.DEFAULT_CONFIG_PATH", tmp_path / "none.yaml")
        ws = tmp_path / "not-yet"
        r = client.post("/api/sessions/measure", json={
            "workspace": str(ws), "create_workspace": True, "permissions": ["dev=readonly", "dev=AWSLambda_FullAccess"],
            "settings": ["ceiling=netadmin"], "escalation_guard": "high"})
        assert r.status_code == 200, r.text
        assert r.json() == [{"profile": "dev", "role": False, "used": 1500, "room": 548, "grants": 0, "escalates": [],
                             "guard_layers": 0, "guard_used": 0, "guard_room": 2, "named": 0, "max_named": 10,
                             "error": None}]
        assert not ws.exists() and seen["workspace"] is None and seen["guard_chosen"] is True
        assert seen["config"].policies.rules[0].spec.managed == ["readonly", "AWSLambda_FullAccess"]
        assert seen["config"].ceiling == "netadmin"
        assert client.post("/api/sessions/measure", json={"workspace": str(ws), "no_aws": True}).json() == []

    def test_start_session_takes_the_cli_options(self, client, monkeypatch, tmp_path):
        """-p / --policy-file / --region / --ask-access / --ide none / --yes, parsed by the CLI's own code."""
        seen = {}

        def fake_start(workspace, config, launch_ide, config_path=None, options=None):
            seen.update(workspace=workspace, config=config, launch_ide=launch_ide, config_path=config_path, options=options)
            return "cactus-0123456789abcdef"

        monkeypatch.setattr(sm_module._manager, "start_session", fake_start)
        monkeypatch.setattr("cactus.config.DEFAULT_CONFIG_PATH", tmp_path / "none.yaml")
        (tmp_path / "inline.json").write_text("{}")
        ws = tmp_path / "new-project"

        r = client.post("/api/sessions", json={"workspace": str(ws), "permissions": ["dev=poweruser", "prod"]})
        assert r.status_code == 400 and "does not exist" in r.json()["detail"]

        r = client.post("/api/sessions", json={
            "workspace": str(ws), "create_workspace": True,
            "permissions": ["dev=poweruser", "dev=AWSLambda_FullAccess", "prod"],
            "policy_files": [f"prod={tmp_path / 'inline.json'}"],
            "region": "eu-west-1", "ask_access": False, "launch_ide": False,
            "escalation_guard": "medium", "exfiltration_guard": "org", "extensions": ["ms-python.python"], "tools": ["jq"],
        })
        assert r.status_code == 202, r.text
        assert ws.is_dir()
        config = seen["config"]
        assert seen["workspace"] == str(ws) and seen["launch_ide"] is False and seen["config_path"] is None
        assert config.profiles == ["dev", "prod"]
        assert config.region == "eu-west-1" and config.ask_access is False
        assert config.policies.rules[0].match == ["dev"]
        assert config.policies.rules[0].spec.managed == ["poweruser", "AWSLambda_FullAccess"]
        assert config.policies.inline_overrides == {"prod": tmp_path / "inline.json"}
        assert config.escalation_guard.session_level == "medium" and config.exfiltration_guard == "org"
        assert config.extensions == ["ms-python.python"] and config.tools == ["jq"]
        # What "start again" will post: the options as given, nothing the config decided
        assert seen["options"] == r.json()["options"] == {
            "workspace": str(ws), "launch_ide": False,
            "permissions": ["dev=poweruser", "dev=AWSLambda_FullAccess", "prod"],
            "policy_files": [f"prod={tmp_path / 'inline.json'}"],
            "region": "eu-west-1", "ask_access": False, "escalation_guard": "medium", "exfiltration_guard": "org",
            "extensions": ["ms-python.python"], "tools": ["jq"],
        }

        # PROFILE:ROLE names a role for that profile, as the terminal's -p does.
        r = client.post("/api/sessions", json={"workspace": str(ws), "permissions": ["prod:ProdRole"]})
        assert r.status_code == 202, r.text
        assert seen["config"].role_for("prod") == "ProdRole" and seen["config"].profiles == ["prod"]
        r = client.post("/api/sessions", json={"workspace": str(ws), "permissions": ["prod:bad role"]})
        assert r.status_code == 400 and "not an IAM role name" in r.json()["detail"]
        # What sessions and schedules of earlier versions recorded, replayed by Start again: the same credentials.
        r = client.post("/api/sessions", json={"workspace": str(ws), "permissions": ["prod"], "roles": ["CactusAgentRole"],
                                               "no_role": True})
        assert r.status_code == 202, r.text
        assert seen["config"].role_name == "CactusAgentRole" and seen["config"].roles == {"*": "own"}
        assert seen["options"]["roles"] == ["CactusAgentRole"] and seen["options"]["no_role"] is True
        r = client.post("/api/sessions", json={"workspace": str(ws), "permissions": ["prod"], "roles": ["none"]})
        assert r.status_code == 202 and seen["config"].role_name is None
        r = client.post("/api/sessions", json={"workspace": str(ws), "exfiltration_guard": True})
        assert r.status_code == 422  # a level, not a switch
        r = client.post("/api/sessions", json={"workspace": str(ws), "escalation_guard": "extreme"})
        assert r.status_code == 400 and "escalation_guard must be one of" in r.json()["detail"]
        r = client.post("/api/sessions", json={"workspace": str(ws), "tools": ["jq; rm -rf /"]})
        assert r.status_code == 400 and "not a valid package name" in r.json()["detail"]
        r = client.post("/api/sessions", json={"workspace": "relative/path"})
        assert r.status_code == 422

    def test_start_session_without_aws(self, client, monkeypatch, tmp_path):
        """`no_aws` (the UI's checkbox, `-p none` on the CLI) beats the config file's profiles."""
        seen = {}

        def fake_start(workspace, config, launch_ide, config_path=None, options=None):
            seen.update(config=config, options=options)
            return "cactus-0123456789abcdef"

        monkeypatch.setattr(sm_module._manager, "start_session", fake_start)
        cfg = tmp_path / "c.yaml"
        cfg.write_text("profiles: [from-file]\n")
        ws = tmp_path / "project"
        ws.mkdir()

        r = client.post("/api/sessions", json={"workspace": str(ws), "no_aws": True, "config_path": str(cfg)})
        assert r.status_code == 202, r.text
        assert seen["config"].profiles == [] and seen["config"].no_aws is True
        assert seen["options"]["no_aws"] is True and "permissions" not in seen["options"]

        # `-p none` spelled as a permission works the same way, from an older client too.
        r = client.post("/api/sessions", json={"workspace": str(ws), "permissions": ["none"]})
        assert r.status_code == 202 and seen["config"].no_aws is True

        r = client.post("/api/sessions", json={"workspace": str(ws), "no_aws": True, "permissions": ["dev"]})
        assert r.status_code == 400 and "cannot be combined" in r.json()["detail"]

        # null is "not set" (what the form sends when the box is unticked), never a validation error.
        r = client.post("/api/sessions", json={"workspace": str(ws), "no_aws": None, "config_path": str(cfg)})
        assert r.status_code == 202, r.text
        assert seen["config"].profiles == ["from-file"] and "no_aws" not in seen["options"]

    def test_start_session_takes_the_analysis_flags(self, client, monkeypatch, tmp_path):
        """--scan after= / every= set their `analysis:` key, the file keeps the rest."""
        seen = {}

        def fake_start(workspace, config, launch_ide, config_path=None, options=None):
            seen.update(config=config, options=options)
            return "cactus-0123456789abcdef"

        monkeypatch.setattr(sm_module._manager, "start_session", fake_start)
        cfg = tmp_path / "c.yaml"
        cfg.write_text("analysis: {level: medium, monitor_minutes: 30}\n")
        ws = tmp_path / "project"
        ws.mkdir()
        base = {"workspace": str(ws), "config_path": str(cfg)}

        r = client.post("/api/sessions", json={**base, "report_after": 10, "monitor_every": 0})
        assert r.status_code == 202, r.text
        analysis = seen["config"].analysis
        assert (analysis.auto_minutes, analysis.monitor_minutes, analysis.level) == (10, 0, "medium")
        assert seen["options"]["report_after"] == 10 and seen["options"]["monitor_every"] == 0

        r = client.post("/api/sessions", json=base)
        assert r.status_code == 202 and seen["config"].analysis.monitor_minutes == 30
        assert "report_after" not in seen["options"] and "monitor_every" not in seen["options"]

        r = client.post("/api/sessions", json={**base, "monitor_every": 2})
        assert r.status_code == 400 and "analysis.monitor_minutes must be 0 (off) or" in r.json()["detail"]
        r = client.post("/api/sessions", json={**base, "report_after": -1})
        assert r.status_code == 400 and "analysis.auto_minutes must be" in r.json()["detail"]
        for bad in (True, "10"):  # never read as a number of minutes
            assert client.post("/api/sessions", json={**base, "report_after": bad}).status_code == 422

    def test_start_session_takes_the_budget(self, client, monkeypatch, tmp_path):
        """-b tokens= / aws= set their `budget:` key (0: none), the file keeps enforce; Start again replays them."""
        seen = {}

        def fake_start(workspace, config, launch_ide, config_path=None, options=None):
            seen.update(config=config, options=options)
            return "cactus-0123456789abcdef"

        monkeypatch.setattr(sm_module._manager, "start_session", fake_start)
        cfg = tmp_path / "c.yaml"
        cfg.write_text("budget: {agent_tokens: 5000, enforce: true}\nanalysis: {monitor_minutes: 10}\n")
        ws = tmp_path / "project"
        ws.mkdir()
        base = {"workspace": str(ws), "config_path": str(cfg)}

        r = client.post("/api/sessions", json={**base, "aws_budget": 7.5})
        assert r.status_code == 202, r.text
        budget = seen["config"].budget
        assert (budget.agent_tokens, budget.aws_usd, budget.enforce) == (5000, 7.5, True)
        assert seen["options"]["aws_budget"] == 7.5 and "token_budget" not in seen["options"]

        r = client.post("/api/sessions", json={**base, "token_budget": 0})
        assert r.status_code == 202 and seen["config"].budget.agent_tokens is None
        assert client.post("/api/sessions", json={**base, "aws_budget": -2}).status_code == 400
        assert client.post("/api/sessions", json={**base, "token_budget": "10"}).status_code == 422

    def test_session_detail_has_its_budget(self, client, layout):
        sid = "cactus-00000000000000aa"
        (layout.session_dir(sid)).mkdir(parents=True)
        (layout.session_dir(sid) / "meta.json").write_text(json.dumps({"session_id": sid, "start_time": "2026-09-01T10:00:00+00:00"}))
        (layout.session_dir(sid) / "budget.json").write_text(json.dumps({"agent_tokens": {"budget": 10, "used": 3}}))
        detail = client.get(f"/api/sessions/{sid}").json()
        assert detail["budget"]["agent_tokens"]["used"] == 3

    def test_session_timeline(self, client, layout):
        sid = "cactus-00000000000000aa"
        (layout.session_dir(sid)).mkdir(parents=True)
        (layout.session_dir(sid) / "meta.json").write_text(json.dumps({"session_id": sid, "start_time": "2026-09-01T10:00:00+00:00"}))
        layout.permission_log(sid).write_text(json.dumps(
            {"time": "2026-09-01T10:05:00+00:00", "id": "1", "status": "denied", "message": "denied by the user",
             "request": {"profile": "dev", "reason": "r", "statements": []}}) + "\n")
        body = client.get(f"/api/sessions/{sid}/timeline").json()
        assert body["running"] is True and [(i["lane"], i["status"]) for i in body["items"]] == [("requests", "denied")]
        assert (body["aws"], body["scanning"]) == (False, False)
        (layout.session_dir(sid) / ".report-generating").touch()  # a scan started from Reports
        assert client.get(f"/api/sessions/{sid}/timeline").json()["scanning"] is True
        assert client.get("/api/sessions/cactus-00000000000000ff/timeline").status_code == 404
        assert client.get("/api/sessions/bad..id/timeline").status_code in (400, 404)

    def test_config_has_the_budget_and_the_assistant(self, client, monkeypatch, tmp_path):
        monkeypatch.setattr("cactus.config.DEFAULT_CONFIG_PATH", tmp_path / "none.yaml")
        body = client.get("/api/config").json()
        assert body["budget"] == {"agent_tokens": None, "aws_usd": None, "enforce": False, "pricing_profile": None} and body["assistant"] is True
        assert body["defaults"]["budget"]["enforce"] is False and "budget" in body["defaults"]["known_keys"]

    def test_start_session_takes_the_agent_and_the_editor(self, client, monkeypatch, tmp_path):
        """--agent and --ide from the form: the config's unless given, checked by the config's parser."""
        seen = {}

        def fake_start(workspace, config, launch_ide, config_path=None, options=None):
            seen.update(config=config, options=options)
            return "cactus-0123456789abcdef"

        monkeypatch.setattr(sm_module._manager, "start_session", fake_start)
        cfg = tmp_path / "c.yaml"
        cfg.write_text("ide: cursor\n")
        ws = tmp_path / "project"
        ws.mkdir()
        base = {"workspace": str(ws), "config_path": str(cfg)}

        r = client.post("/api/sessions", json={**base, "agent": "codex", "ide": "kiro"})
        assert r.status_code == 202, r.text
        assert (seen["config"].agent, seen["config"].ide) == ("codex", "kiro")
        assert (seen["options"]["agent"], seen["options"]["ide"]) == ("codex", "kiro")  # kept for Start again

        r = client.post("/api/sessions", json={**base, "agent": "", "ide": None})
        # Cursor brings its own AI: no agent unless one is asked for.
        assert r.status_code == 202 and (seen["config"].agent, seen["config"].ide) == ("none", "cursor")
        assert "agent" not in seen["options"] and "ide" not in seen["options"]

        r = client.post("/api/sessions", json={**base, "agent": ["claude-code", "codex"]})
        assert r.status_code == 202 and seen["config"].agents == ["claude-code", "codex"]
        assert seen["options"]["agent"] == ["claude-code", "codex"]
        r = client.post("/api/sessions", json={**base, "agent": "codex,claude-code"})
        assert r.status_code == 202 and seen["config"].agents == ["codex", "claude-code"]

        r = client.post("/api/sessions", json={**base, "agent": "gemini"})
        assert r.status_code == 400 and "agent must be one of" in r.json()["detail"]

        # How the editor attaches: SSH unless asked, and kept for Start again.
        r = client.post("/api/sessions", json={**base, "attach": "dev-container"})
        assert r.status_code == 202 and seen["config"].editor_record.attach == "dev-container"
        assert seen["options"]["attach"] == "dev-container"
        r = client.post("/api/sessions", json={**base})
        assert r.status_code == 202 and seen["config"].editor_record.attach == "ssh" and "attach" not in seen["options"]
        r = client.post("/api/sessions", json={**base, "attach": "tunnel"})
        assert r.status_code == 400 and "attach must be one of" in r.json()["detail"]

    def test_the_config_route_lists_agents_and_editors(self, client):
        defaults = client.get("/api/config").json()["defaults"]
        assert [a["value"] for a in defaults["agents"]] == ["claude-code", "codex"]
        assert {i["value"]: i["attach"] for i in defaults["ides"]} == {"vscode": "ssh", "cursor": "ssh", "kiro": "ssh"}
        # The other way, with what it forwards: VS Code's and Cursor's Dev Containers; Kiro has none.
        ways = {i["value"]: {w["value"]: w["forwards"] for w in i["attaches"]} for i in defaults["ides"]}
        assert ways == {"vscode": {"ssh": [], "dev-container": ["ssh-agent", "git", "docker"]},
                        "cursor": {"ssh": [], "dev-container": ["ssh-agent"]}, "kiro": {"ssh": []}}
        assert defaults["attach"] == "ssh"
        assert defaults["builtin_extensions_by_agent"]["codex"][0] == "openai.chatgpt"

    def test_start_session_takes_the_egress_settings(self, client, monkeypatch, tmp_path):
        """Extra allow / deny hosts are added to the config's, checked by the config's own parser."""
        seen = {}

        def fake_start(workspace, config, launch_ide, config_path=None, options=None):
            seen.update(config=config, options=options)
            return "cactus-0123456789abcdef"

        monkeypatch.setattr(sm_module._manager, "start_session", fake_start)
        cfg = tmp_path / "c.yaml"
        cfg.write_text("egress: {mode: allowlist, allow: [registry.example.com], deny: [bad.example.com], analysis: true}\n")
        ws = tmp_path / "project"
        ws.mkdir()
        base = {"workspace": str(ws), "config_path": str(cfg)}

        r = client.post("/api/sessions", json={**base, "egress_allow": ["*.Acme.io", "registry.example.com"],
                                               "egress_deny": ["pypi.org"], "egress_packages": False})
        assert r.status_code == 202, r.text
        egress = seen["config"].egress
        assert egress.mode == "allowlist" and egress.analysis is True
        assert egress.allow == ["registry.example.com", "*.acme.io"]
        assert egress.deny == ["bad.example.com", "pypi.org"] and egress.packages is False
        assert seen["options"]["egress_allow"] == ["*.Acme.io", "registry.example.com"]
        assert seen["options"]["egress_deny"] == ["pypi.org"] and seen["options"]["egress_packages"] is False

        # With --egress too: the mode from the request, the hosts from both.
        cfg.write_text("egress: {allow: [registry.example.com]}\n")
        r = client.post("/api/sessions", json={**base, "egress": "allowlist", "egress_allow": ["acme.io"]})
        assert r.status_code == 202, r.text
        assert seen["config"].egress.mode == "allowlist"
        assert seen["config"].egress.allow == ["registry.example.com", "acme.io"]
        assert seen["config"].egress.packages is True and "egress_packages" not in seen["options"]

        r = client.post("/api/sessions", json={**base, "egress_allow": ["https://acme.io/path"]})
        assert r.status_code == 400 and "egress.allow: 'https://acme.io/path' is not a host name" in r.json()["detail"]
        r = client.post("/api/sessions", json={**base, "egress_deny": ["acme.io:443"]})
        assert r.status_code == 400 and "egress.deny" in r.json()["detail"]
        assert client.post("/api/sessions", json={**base, "egress_allow": "acme.io"}).status_code == 422
        assert client.post("/api/sessions", json={**base, "egress_packages": "no"}).status_code == 422

    def test_start_session_takes_the_git_settings(self, client, monkeypatch, tmp_path):
        """Identity and host_config as in the file; tokens and the key only chosen among the config's."""
        seen = {}

        def fake_start(workspace, config, launch_ide, config_path=None, options=None):
            seen.update(config=config, options=options)
            return "cactus-0123456789abcdef"

        monkeypatch.setattr(sm_module._manager, "start_session", fake_start)
        cfg = tmp_path / "c.yaml"
        cfg.write_text(
            "egress: allowlist\n"
            "git:\n"
            "  identity: {name: File Name, email: file@example.com}\n"
            "  host_config: [pull.rebase]\n"
            f"  ssh_key: {tmp_path / 'id_ed25519'}\n"
            "  credentials:\n"
            f"    - {{host: github.com, token_file: {tmp_path / 'gh.token'}, remotes: [acme/*]}}\n"
            f"    - {{host: gitlab.example.com, token_file: {tmp_path / 'gl.token'}}}\n"
        )
        ws = tmp_path / "project"
        ws.mkdir()
        base = {"workspace": str(ws), "config_path": str(cfg)}

        # Nothing given: the config's git, untouched.
        r = client.post("/api/sessions", json=base)
        assert r.status_code == 202, r.text
        git = seen["config"].git
        assert (git.identity, git.name, git.host_config) == ("set", "File Name", ["pull.rebase"])
        assert git.hosts == ["github.com", "gitlab.example.com"] and git.ssh_key == tmp_path / "id_ed25519"

        r = client.post("/api/sessions", json={
            **base, "git_identity": {"name": "Client Dev", "email": "dev@client.example"},
            "git_host_config": ["Core.AutoCRLF"], "git_credentials": ["GitHub.com"], "git_ssh_key": False,
        })
        assert r.status_code == 202, r.text
        git = seen["config"].git
        assert (git.identity, git.name, git.email) == ("set", "Client Dev", "dev@client.example")
        assert git.host_config == ["pull.rebase", "core.autocrlf"]
        assert git.hosts == ["github.com"] and git.credentials[0].remotes == ["acme/*"]
        assert git.credentials[0].token_file == tmp_path / "gh.token" and git.ssh_key is None
        assert seen["options"]["git_credentials"] == ["GitHub.com"] and seen["options"]["git_ssh_key"] is False
        assert seen["options"]["git_identity"] == {"name": "Client Dev", "email": "dev@client.example"}
        # Unticking a token does not take its host off the allowlist.
        from cactus.egress import session_policy
        policy = session_policy(seen["config"])
        assert "gitlab.example.com" in policy["allow"] and "gitlab.example.com" in policy["allow_private"]

        # host_config alone keeps the file's identity; no token at all is [].
        r = client.post("/api/sessions", json={**base, "git_host_config": ["init.defaultBranch"], "git_credentials": []})
        assert r.status_code == 202, r.text
        git = seen["config"].git
        assert (git.identity, git.email) == ("set", "file@example.com") and git.credentials == []
        assert git.ssh_key == tmp_path / "id_ed25519"
        r = client.post("/api/sessions", json={**base, "git_identity": "none", "git_ssh_key": True})
        assert r.status_code == 202 and seen["config"].git.identity == "none"

        for body, message in (
            ({"git_identity": "someone"}, "git.identity must be host, none, or a mapping"),
            ({"git_identity": {"name": "X"}}, "needs exactly 'name' and 'email'"),
            ({"git_identity": {"name": "X", "email": "not-an-address"}}, "must be an e-mail address"),
            ({"git_host_config": ["credential.helper"]}, "can make git run a command"),
            ({"git_host_config": ["no-dot"]}, "is not a git config key"),
            ({"git_credentials": ["bitbucket.org"]}, "the config has no token for bitbucket.org"),
        ):
            r = client.post("/api/sessions", json={**base, **body})
            assert r.status_code == 400 and message in r.json()["detail"], (body, r.text)
        # git_credentials only names hosts; a key path is never taken from the request.
        r = client.post("/api/sessions", json={**base, "git_credentials": [{"host": "x.com", "token_file": "/t"}]})
        assert r.status_code == 422
        assert client.post("/api/sessions", json={**base, "git_ssh_key": "/home/me/.ssh/id_rsa"}).status_code == 422

        cfg.write_text("git: {identity: host}\n")
        r = client.post("/api/sessions", json={**base, "git_ssh_key": True})
        assert r.status_code == 400 and "sets no git.ssh_key" in r.json()["detail"]

        # Clone mode for one session, with its own branches instead of the config's (agent/*).
        r = client.post("/api/sessions", json={**base, "git_clone": True, "git_push_branches": ["fix/*", "agent/*"]})
        assert r.status_code == 202, r.text
        assert seen["config"].git.clone is True and seen["config"].git.push_branches == ["fix/*", "agent/*"]
        assert seen["options"]["git_clone"] is True and seen["options"]["git_push_branches"] == ["fix/*", "agent/*"]
        cfg.write_text("git: {clone: true}\n")
        r = client.post("/api/sessions", json={**base, "git_clone": False})
        assert r.status_code == 202 and seen["config"].git.clone is False
        r = client.post("/api/sessions", json={**base, "git_push_branches": ["../main"]})
        assert r.status_code == 400 and "git.push_branches must be" in r.json()["detail"]
        assert client.post("/api/sessions", json={**base, "git_clone": "yes"}).status_code == 422

    def test_start_session_takes_settings_undeny_and_tokens_of_its_own(self, client, monkeypatch, tmp_path):
        """--set items, egress_undeny and git_tokens: laid over the file and checked by its parsers."""
        seen = {}

        def fake_start(workspace, config, launch_ide, config_path=None, options=None):
            seen.update(config=config, options=options)
            return "cactus-0123456789abcdef"

        monkeypatch.setattr(sm_module._manager, "start_session", fake_start)
        cfg = tmp_path / "c.yaml"
        cfg.write_text(f"egress: allowlist\ngit:\n  credentials:\n    - {{host: github.com, token_file: {tmp_path / 'gh'}}}\n")
        ws = tmp_path / "project"
        ws.mkdir()
        base = {"workspace": str(ws), "config_path": str(cfg)}
        token = {"host": "gitlab.example.com", "token_file": str(tmp_path / "gl"), "remotes": ["acme/*"]}

        r = client.post("/api/sessions", json={**base, "settings": ["egress.allow+=a.example.com"],
                                               "egress_undeny": ["*.elb.amazonaws.com"], "git_tokens": [token],
                                               "git_credentials": []})
        assert r.status_code == 202, r.text
        config, options = seen["config"], seen["options"]
        assert config.egress.allow[0] == "a.example.com" and config.egress.undeny == ["*.elb.amazonaws.com"]
        # The session's own token is kept when none of the config's is chosen.
        assert config.git.hosts == ["gitlab.example.com"] and config.git.credentials[0].remotes == ["acme/*"]
        assert options["settings"] == ["egress.allow+=a.example.com"]
        assert options["egress_undeny"] == ["*.elb.amazonaws.com"] and options["git_tokens"] == [token]

        for body, message in (
            ({"egress_undeny": ["pypi.org"]}, "entries of the built-in deny list"),
            ({"git_tokens": [{"host": "https://x", "token_file": "/t"}]}, "must be a host name"),
            ({"settings": ["unknown=1"]}, "is not a config key"),
        ):
            r = client.post("/api/sessions", json={**base, **body})
            assert r.status_code == 400 and message in r.json()["detail"], (body, r.text)

    def test_start_session_uses_the_selected_org(self, client, monkeypatch, tmp_path):
        """The organization chosen in Settings applies to sessions started from the UI, as it does on the CLI."""
        from cactus.config import write_active_org

        seen = {}

        def fake_start(workspace, config, launch_ide, config_path=None, options=None):
            seen.update(config=config, options=options)
            return "cactus-0123456789abcdef"

        monkeypatch.setattr(sm_module._manager, "start_session", fake_start)
        orgs = tmp_path / "orgs"
        orgs.mkdir()
        (orgs / "acme.yaml").write_text("profiles: [acme-dev]\n")
        cfg = tmp_path / "c.yaml"
        cfg.write_text(f"profiles: [base]\norgs_dir: {orgs}\n")
        ws = tmp_path / "project"
        ws.mkdir()

        write_active_org("acme")
        r = client.post("/api/sessions", json={"workspace": str(ws), "config_path": str(cfg)})
        assert r.status_code == 202, r.text
        assert seen["config"].profiles == ["acme-dev"] and seen["options"]["org"] == "acme"

        # "" is an explicit "no organization", kept for Start again.
        r = client.post("/api/sessions", json={"workspace": str(ws), "config_path": str(cfg), "org": ""})
        assert r.status_code == 202, r.text
        assert seen["config"].profiles == ["base"] and seen["options"]["org"] == ""

    def test_restart_uses_the_recorded_options(self, client, monkeypatch, tmp_path, layout):
        from cactus.session import SessionMetadata, save_metadata

        seen = []
        monkeypatch.setattr(sm_module._manager, "start_session",
                            lambda workspace, config, launch_ide, config_path=None, options=None: seen.append(options) or "cactus-new")
        monkeypatch.setattr("cactus.config.DEFAULT_CONFIG_PATH", tmp_path / "none.yaml")
        ws = tmp_path / "proj"
        ws.mkdir()

        recorded = {"workspace": str(ws), "launch_ide": True, "permissions": ["dev=poweruser"], "escalation_guard": "high",
                    "report_after": 5, "egress_allow": ["acme.io"], "git_identity": "none", "git_credentials": []}
        save_metadata(SessionMetadata(session_id="cactus-0000000000000001", start_time="2026-01-01T00:00:00+00:00",
                                      workspace_path=str(ws), start_options=recorded),
                      layout.session_dir("cactus-0000000000000001"))
        r = client.post("/api/sessions/cactus-0000000000000001/restart")
        assert r.status_code == 202, r.text
        assert r.json()["session_id"] == "cactus-new" and "reconstructed" not in r.json()
        assert r.json()["restarted_from"] == "cactus-0000000000000001"
        assert seen[-1] == recorded

        # No recorded options: nothing is reconstructed from the rest of the record.
        save_metadata(SessionMetadata(
            session_id="cactus-0000000000000002", start_time="2026-01-02T00:00:00+00:00", workspace_path=str(ws),
            profiles=["dev"],
        ), layout.session_dir("cactus-0000000000000002"))
        r = client.post("/api/sessions/cactus-0000000000000002/restart", json={"create_workspace": False})
        assert r.status_code == 400 and "no workspace recorded" in r.json()["detail"]

        # A role an earlier Cactus recorded (-r, -n) comes back with it: the same credentials, not scoped ones.
        older = {"workspace": str(ws), "launch_ide": True, "permissions": ["dev=readonly"], "roles": ["DevRole"],
                 "no_role": True}
        save_metadata(SessionMetadata(session_id="cactus-0000000000000004", start_time="2026-01-04T00:00:00+00:00",
                                      workspace_path=str(ws), start_options=older),
                      layout.session_dir("cactus-0000000000000004"))
        r = client.post("/api/sessions/cactus-0000000000000004/restart")
        assert r.status_code == 202, r.text
        assert seen[-1]["roles"] == ["DevRole"] and seen[-1]["no_role"] is True and seen[-1]["permissions"] == ["dev=readonly"]

        # A workspace that is gone is created only on request, like --yes.
        gone = {**recorded, "workspace": str(tmp_path / "gone")}
        save_metadata(SessionMetadata(session_id="cactus-0000000000000003", start_time="2026-01-03T00:00:00+00:00",
                                      workspace_path=gone["workspace"], start_options=gone),
                      layout.session_dir("cactus-0000000000000003"))
        r = client.post("/api/sessions/cactus-0000000000000003/restart")
        assert r.status_code == 400 and "does not exist" in r.json()["detail"]
        r = client.post("/api/sessions/cactus-0000000000000003/restart", json={"create_workspace": True})
        assert r.status_code == 202 and (tmp_path / "gone").is_dir()
        assert client.post("/api/sessions/cactus-0000000000000009/restart").status_code == 404

    def test_restart_of_a_remote_session_starts_a_remote_one(self, client, monkeypatch, tmp_path, layout):
        """The instance's record says remote and which instance: the new start is remote, on an instance of its own."""
        from api.routes import remote as remote_routes
        from cactus.session import SessionMetadata, save_metadata

        seen = []
        monkeypatch.setattr(sm_module._manager, "start_session", lambda *a, **k: pytest.fail("started locally"))
        monkeypatch.setattr(remote_routes, "launch_job",
                            lambda config, workspace, options, task, continue_session=None, **kw:
                            seen.append((options, task, continue_session)) or {"remote_id": "r20300102-000000-abcdef"})
        monkeypatch.setattr("cactus.config.DEFAULT_CONFIG_PATH", tmp_path / "none.yaml")
        ws = tmp_path / "proj"
        ws.mkdir()
        recorded = {"workspace": str(ws), "remote": True, "remote_id": "r20300101-000000-abcdef", "task": "t"}
        save_metadata(SessionMetadata(session_id="cactus-0000000000000005", start_time="2026-01-05T00:00:00+00:00",
                                      workspace_path=str(ws), start_options=recorded),
                      layout.session_dir("cactus-0000000000000005"))
        r = client.post("/api/sessions/cactus-0000000000000005/restart")
        assert r.status_code == 202, r.text
        assert r.json() == {"remote_id": "r20300102-000000-abcdef", "restarted_from": "cactus-0000000000000005"}
        options, task, continue_session = seen[-1]
        assert task == "t" and continue_session is None
        # launch_job is the remote start (the instance's record adds `remote` and its new id itself)
        assert options["workspace"] == str(ws) and "remote_id" not in options

    def test_restart_after_a_start_that_left_no_record(self, client, monkeypatch, tmp_path, layout):
        """An expired SSO login fails the start before meta.json: Start again uses the record the server holds."""
        from cactus.session import SessionMetadata

        seen = []
        monkeypatch.setattr(sm_module._manager, "start_session",
                            lambda workspace, config, launch_ide, config_path=None, options=None: seen.append(options) or "cactus-new")
        monkeypatch.setattr("cactus.config.DEFAULT_CONFIG_PATH", tmp_path / "none.yaml")
        ws = tmp_path / "proj"
        ws.mkdir()
        recorded = {"workspace": str(ws), "launch_ide": False, "permissions": ["dev"]}
        session = type("FailedStart", (), {"metadata": SessionMetadata(
            session_id="cactus-000000000000000a", start_time="2026-01-01T00:00:00+00:00",
            workspace_path=str(ws), start_options=recorded)})()
        sm_module._manager._sessions["cactus-000000000000000a"] = ManagedSession(
            session_id="cactus-000000000000000a", workspace=str(ws), status=SessionStatus.ERROR, session=session,
            error="your AWS SSO session for profile 'dev' has expired. Run: aws sso login")
        try:
            assert not layout.session_dir("cactus-000000000000000a").exists()
            r = client.post("/api/sessions/cactus-000000000000000a/restart")
            assert r.status_code == 202, r.text
            assert seen[-1] == recorded
        finally:
            sm_module._manager._sessions.pop("cactus-000000000000000a")

    def test_path_stat_and_pasted_policy_file(self, client, monkeypatch, tmp_path):
        r = client.get("/api/fs/stat", params={"path": str(tmp_path)})
        assert r.json() == {"path": str(tmp_path), "exists": True, "is_dir": True}
        assert client.get("/api/fs/stat", params={"path": str(tmp_path / "new")}).json()["exists"] is False
        assert client.get("/api/fs/stat", params={"path": "relative"}).status_code == 400
        r = client.get("/api/fs/stat", params={"path": f"{tmp_path}/a\0b"})  # a 400 that says why, not a 500
        assert r.status_code == 400 and "NUL" in r.json()["detail"]

        monkeypatch.setattr("api.routes.config.POLICIES_DIR", tmp_path / "policies")
        document = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "s3:ListBucket", "Resource": "*"}]}
        r = client.post("/api/config/policy-files", json={"name": "s3-list", "content": json.dumps(document)})
        assert r.status_code == 200, r.text
        assert r.json() == {"path": str(tmp_path / "policies" / "s3-list.json"), "statements": 1}
        assert json.loads((tmp_path / "policies" / "s3-list.json").read_text()) == document
        r = client.post("/api/config/policy-files", json={"content": json.dumps(document)})
        assert Path(r.json()["path"]).name.startswith("inline-")
        r = client.post("/api/config/policy-files", json={"content": "{not json"})
        assert r.status_code == 400 and "not valid JSON" in r.json()["detail"]
        r = client.post("/api/config/policy-files", json={"content": json.dumps({"Statement": []})})
        assert r.status_code == 400 and "Version" in r.json()["detail"]
        assert client.post("/api/config/policy-files", json={"name": "../x", "content": "{}"}).status_code == 422
        # Saved policies come back as session policies of their own; what is not one is left out.
        (tmp_path / "policies" / "broken.json").write_text("{not json")
        (tmp_path / "policies" / "link.json").symlink_to(tmp_path / "policies" / "s3-list.json")
        saved = client.get("/api/config/policy-files").json()
        assert [p["name"] for p in saved if not p["name"].startswith("inline-")] == ["s3-list"]
        s3_list = next(p for p in saved if p["name"] == "s3-list")
        assert s3_list["statements"] == 1 and s3_list["path"] == str(tmp_path / "policies" / "s3-list.json")
        assert s3_list["chars"] == len(json.dumps(document["Statement"], separators=(",", ":")))

    def test_documentation_pages(self, client):
        pages = client.get("/api/documentation").json()
        assert [p["name"] for p in pages][:2] == ["readme", "getting-started"] and all(p["available"] for p in pages)
        assert [p["section"] for p in pages][-3] == "Architecture and design" and pages[-1]["name"] == "contributing"
        # A design page's links resolve against docs/design: to its section, and back to the guide.
        design = client.get("/api/documentation/design-container").json()
        assert design["base"] == "docs/design"
        assert "](#/docs/agents-and-editors)" in design["markdown"] and "](#/docs/design-overview)" in design["markdown"]
        assert "](#/docs/design-overview#the-web-ui-and-its-tokens)" in design["markdown"]
        assert "](#/docs/design-container#agents)" in client.get("/api/documentation/agents-and-editors").json()["markdown"]
        page = client.get("/api/documentation/readme").json()
        assert page["section"] == "Overview" and page["markdown"].startswith("# Cactus\n")
        assert "](#/docs/getting-started)" in page["markdown"]  # docs/*.md links are rewritten to the UI's routes
        assert (page["previous"], page["next"]) == (None, "getting-started")
        assert page["base"] == "" and client.get("/api/documentation/cli").json()["base"] == "docs"
        assert client.get("/api/documentation/nope").status_code == 404

    def test_documentation_search_finds_sections_by_the_words_typed(self, client):
        hits = client.get("/api/documentation/search", params={"q": "egress allowlist"}).json()
        assert hits and hits[0]["page"] in ("egress", "design-container", "configuration")
        assert all({"page", "title", "heading", "anchor", "snippet"} <= set(h) for h in hits)
        assert any(h["page"] == "egress" and h["anchor"] == "turning-on-the-allowlist" for h in hits)
        # Every word, each as the start of a word: "allowl" finds "allowlist", "lowlist" finds nothing.
        assert client.get("/api/documentation/search", params={"q": "allowl"}).json()
        assert client.get("/api/documentation/search", params={"q": "lowlist"}).json() == []
        assert client.get("/api/documentation/search", params={"q": "allowlist zzqx"}).json() == []
        assert client.get("/api/documentation/search", params={"q": "the"}).json() == []  # stop words only
        assert len(client.get("/api/documentation/search", params={"q": "session"}).json()) <= 8
        # The snippet is plain text around the match, Markdown stripped.
        snippet = next(h["snippet"] for h in hits if h["anchor"] == "turning-on-the-allowlist")
        assert "allowlist" in snippet.lower() and "`" not in snippet and "**" not in snippet
        assert client.get("/api/documentation/search", params={"q": "x" * 201}).status_code == 422
        # A comment line (the cards marker) is left out, as the page leaves it out; nothing else is taken for markup.
        from api.routes.docs import _prose
        assert _prose("<!-- cards -->\n  <!--x-->  \nThe **allowlist** a<!--b-->c\n```\n<!-- in code -->\nls\n```") == [
            "The allowlist a<!--b--c", "ls"]

        # Repository files the docs link to are readable as text; nothing else is
        r = client.get("/api/documentation/file", params={"path": "src/escalation.py"})
        assert r.status_code == 200 and "ESCALATION_LEVELS_ORDER" in r.text and r.headers["content-type"].startswith("text/plain")
        assert client.get("/api/documentation/file", params={"path": "examples/cactus.yaml"}).status_code == 200
        # Backslashes and colons are separators or drives on Windows: never past the "/" checks.
        for bad in ("../etc/passwd", "src/../../x", "venv/bin/python", ".git/config", "api/assets/cactus.png", "cactus",
                    "src\\..\\..\\x", "src/x\\..\\..\\..\\Users\\me\\.aws\\credentials", "src/C:x", "docs/a.md:stream"):
            assert client.get("/api/documentation/file", params={"path": bad}).status_code == 404, bad

        # The images the pages embed, from docs/images only, served so an SVG cannot run anything
        r = client.get("/api/documentation/image", params={"path": "docs/images/cactus-session.png"})
        assert r.status_code == 200 and r.headers["content-type"] == "image/png"
        assert "default-src 'none'" in r.headers["content-security-policy"]
        for bad in ("docs/images/../../README.md", "docs/cli.md", "api/assets/cactus.png", "docs/images/nope.svg",
                    "docs/images\\..\\..\\README.md.png", "docs/images/C:x.png"):
            assert client.get("/api/documentation/image", params={"path": bad}).status_code == 404, bad

    def test_config_file_read_write_and_validation(self, client, monkeypatch, tmp_path):
        path = tmp_path / "cfg" / "cactus.yaml"
        monkeypatch.setattr("cactus.config.DEFAULT_CONFIG_PATH", path)
        monkeypatch.setattr("api.routes.config.DEFAULT_CONFIG_PATH", path)

        r = client.get("/api/config")
        assert r.status_code == 200
        body = r.json()
        assert body["config_exists"] is False and body["file_data"] == {}
        # No cactus role by default: the profile's own credentials, scoped; no destructive guard, no ceiling.
        assert body["role_name"] is None and body["destructive_guard"] == "off" and body["ceiling"] is None
        assert body["defaults"]["escalation_levels"] == ["off", "low", "medium", "high"]
        assert body["defaults"]["escalation_costs"]["high"] < body["defaults"]["inline_policy_max_chars"] == 2048
        assert body["escalation_guard"] == {"level": "off"} and body["tools"] == []
        assert body["exfiltration_guard"] == "off" and body["egress"]["exfiltration_guard"] is None
        assert body["defaults"]["egress"]["exfiltration_guard"] is None
        assert body["defaults"]["exfiltration_levels"] == ["off", "org", "account"]
        costs = body["defaults"]["exfiltration_costs"]
        assert costs["off"] == 0 < costs["account"] < costs["org"] and "exfiltration_budget" not in body["defaults"]
        assert body["defaults"]["builtin_tools"] == ["aws-cli", "terraform", "git", "python3", "pip"]
        assert body["defaults"]["builtin_extensions"] == ["anthropic.claude-code", "ms-vscode.live-server"]
        assert any(p["value"] == "PowerUserAccess" for p in body["defaults"]["common_policies"])
        # Only what fits a session layer: AWS's ReadOnlyAccess never does, Cactus's readonly first.
        assert body["defaults"]["common_policies"][0]["value"] == "readonly"
        assert not any(p["value"] == "ReadOnlyAccess" for p in body["defaults"]["common_policies"])
        # The broad ones in the Admin group: AWS's job functions, too large to scope, as Cactus's parts of them
        # (on a cactus role, the job functions themselves), usable either way. What may pass a role or rewrite
        # IAM is flagged. Any other is still typed by name.
        policies = body["defaults"]["common_policies"]
        admin = [p["value"] for p in policies if p["group"] == "Admin"]
        assert admin == ["PowerUserAccess", "netadmin", "dbadmin", "sysadmin", "AdministratorAccess"]
        assert not any(p["value"].startswith("job-function/") for p in policies)
        assert [p["value"] for p in policies if p.get("escalates")] == ["netadmin", "dbadmin", "sysadmin",
                                                                        "AdministratorAccess"]
        # Cactus's own are labelled for each kind of credentials, under one value: on a role, the AWS policy.
        netadmin = next(p for p in policies if p["value"] == "netadmin")
        assert "NetworkAdministrator" in netadmin["label"] and netadmin["role_label"] == "netadmin (AWS NetworkAdministrator)"
        assert next(p for p in policies if p["value"] == "readonly")["role_label"] == "readonly (AWS ReadOnlyAccess)"
        assert "role_label" not in next(p for p in policies if p["value"] == "PowerUserAccess")
        assert not any("IAMFullAccess" in p["value"] for p in body["defaults"]["common_policies"])

        r = client.put("/api/config", json={"data": {"profiles": ["dev-*"], "escalation_guard": "medium", "agent_cli": True, "tools": ["jq"]}})
        assert r.status_code == 200, r.text
        assert r.json()["profiles"] == ["dev-*"] and r.json()["agent_cli"] is True
        assert r.json()["escalation_guard"] == {"level": "medium"} and r.json()["tools"] == ["jq"]
        assert r.json()["file_data"] == {"profiles": ["dev-*"], "escalation_guard": "medium", "agent_cli": True, "tools": ["jq"]}
        assert "profiles:\n- dev-*" in path.read_text()

        for bad, message in (
            ({"nope": 1}, "unknown keys: nope"),
            ({"claude_cli": True}, "unknown keys: claude_cli"),  # agent_cli's earlier name: no longer read
            ({"escalation_guard": "extreme"}, "escalation_guard must be one of"),
        ):
            r = client.put("/api/config", json={"data": bad})
            assert r.status_code == 400 and message in r.json()["detail"], (bad, r.text)
        assert "dev-*" in path.read_text()  # untouched by the refused writes

        raw = "# my config\nprofiles: [prod]\nregion: eu-south-1\n"
        r = client.put("/api/config/file", json={"content": raw})
        assert r.status_code == 200 and r.json()["content"] == raw
        assert client.get("/api/config/file").json()["content"] == raw  # comments and layout kept
        assert client.get("/api/config").json()["region"] == "eu-south-1"
        r = client.put("/api/config/file", json={"content": "profiles: [\n"})
        assert r.status_code == 400 and "not valid YAML" in r.json()["detail"]

    def test_directory_listing_and_recent_workspaces(self, client, tmp_path, layout):
        (tmp_path / "b-dir").mkdir()
        (tmp_path / "a-dir").mkdir()
        (tmp_path / ".hidden").mkdir()
        (tmp_path / "file.json").write_text("{}")
        r = client.get("/api/fs/list", params={"path": str(tmp_path)})
        assert r.status_code == 200
        body = r.json()
        assert body["path"] == str(tmp_path) and body["parent"] == str(tmp_path.parent)
        assert [e["name"] for e in body["entries"]] == ["a-dir", "b-dir"]
        r = client.get("/api/fs/list", params={"path": str(tmp_path), "files": "true", "hidden": "true"})
        assert [(e["name"], e["type"]) for e in r.json()["entries"]] == [  # dotfiles never, whatever is asked
            ("a-dir", "dir"), ("b-dir", "dir"), ("file.json", "file")]
        r = client.get("/api/fs/list", params={"path": f"{tmp_path}/a-dir/../b-dir/."})
        assert r.json()["path"] == str(tmp_path / "b-dir")  # taken as its normal form
        assert client.get("/api/fs/stat", params={"path": "b-dir/../.."}).status_code == 400
        assert client.get("/api/fs/list", params={"path": "relative"}).status_code == 400
        assert client.get("/api/fs/list", params={"path": f"{tmp_path}/a\0b"}).status_code == 400
        assert client.get("/api/fs/list", params={"path": str(tmp_path / "file.json")}).status_code == 400

        from cactus.session import SessionMetadata, save_metadata

        for i, ws in enumerate(["a-dir", "b-dir", "gone"]):
            save_metadata(SessionMetadata(session_id=f"claude-{i}", start_time=f"2026-01-0{i + 1}T00:00:00+00:00",
                                          workspace_path=str(tmp_path / ws)), layout.session_dir(f"claude-{i}"))
        assert client.get("/api/workspaces").json() == [str(tmp_path / "b-dir"), str(tmp_path / "a-dir")]

    def test_a_scan_that_fails_in_the_background_is_shown(self, client, layout, monkeypatch):
        """An expired AWS sign-in in a scan started from the UI: the list and the timeline say why."""
        from cactus.session import SessionError, SessionMetadata, save_metadata

        sid = "cactus-00000000000000ab"
        save_metadata(SessionMetadata(session_id=sid, start_time="2026-09-01T10:00:00+00:00",
                                      end_time="2026-09-01T11:00:00+00:00", profiles=["dev"],
                                      access_key_ids=["ASIAEXAMPLE"]), layout.session_dir(sid))

        def expired(session_id, config, layout, analyze=True, rebuild_image=False):
            raise SessionError("cannot read CloudTrail: the AWS SSO sign-in for profile 'dev' has expired")
        monkeypatch.setattr("cactus.report.run_report", expired)
        assert client.post(f"/api/reports/{sid}").status_code == 202
        [summary] = [r for r in client.get("/api/reports").json() if r["session_id"] == sid]
        assert summary["scan"]["status"] == "failed" and "has expired" in summary["scan"]["error"]
        assert "has expired" in client.get(f"/api/sessions/{sid}/timeline").json()["scan_error"]
        assert not (layout.session_dir(sid) / ".report-generating").exists()

    def test_a_scan_takes_the_cli_s_options(self, client, layout, monkeypatch):
        """--engine, --athena, --no-notify and --no-analysis from the Web UI, checked before it starts."""
        from cactus.session import SessionMetadata, save_metadata

        sid = "cactus-00000000000000ac"
        save_metadata(SessionMetadata(session_id=sid, start_time="2026-09-01T10:00:00+00:00",
                                      end_time="2026-09-01T11:00:00+00:00", profiles=["dev"]), layout.session_dir(sid))
        config_file = layout.base / "cactus.yaml"  # not this machine's: the checks below read the file
        monkeypatch.setattr("cactus.config.DEFAULT_CONFIG_PATH", config_file)
        seen = {}

        def scan(session_id, config, layout, analyze=True, rebuild_image=False):
            seen.update(engine=config.analysis.engine, notify=config.analysis.notify, level=config.analysis.level,
                        analyze=analyze)
            return 0
        monkeypatch.setattr("cactus.report.run_report", scan)
        assert client.post(f"/api/reports/{sid}?engine=gpt").status_code == 400
        refused = client.post(f"/api/reports/{sid}?athena=true")
        assert refused.status_code == 400 and "logging_account.profile" in refused.json()["detail"]
        assert client.post(f"/api/reports/{sid}?level=low&engine=codex&notify=false&no_analysis=true").status_code == 202
        assert seen == {"engine": "codex", "notify": False, "level": "low", "analyze": False}
        # The bar's "The session's agent", over a file that names an engine: the session's agents choose.
        config_file.write_text("analysis:\n  engine: codex\n")
        assert client.post(f"/api/reports/{sid}?engine=agent").status_code == 202
        assert seen["engine"] == "claude"

    def test_the_list_shows_each_report_s_verdict(self, client, layout):
        from cactus.session import SessionMetadata, save_metadata

        for sid, report in (("cactus-00000000000000c1", "## Analysis (Claude, sandboxed)\n\n**Verdict: inconsistent**\n"),
                            ("cactus-00000000000000c2", None)):
            save_metadata(SessionMetadata(session_id=sid, start_time="2026-09-01T10:00:00+00:00",
                                          end_time="2026-09-01T11:00:00+00:00"), layout.session_dir(sid))
            if report:
                (layout.session_dir(sid) / "report.md").write_text(report)
        verdicts = {r["session_id"]: r["verdict"] for r in client.get("/api/reports").json()}
        assert verdicts["cactus-00000000000000c1"] == "inconsistent"
        assert verdicts["cactus-00000000000000c2"] is None

    def test_session_id_format_is_enforced(self, client):
        assert client.get("/api/sessions/../etc").status_code in (400, 404)
        assert client.get("/api/sessions/claude-%2e%2e").status_code == 400
        assert client.get("/api/reports/x%20y").status_code == 400


# --- session manager over a real Session ------------------------------------


def wait_for(predicate, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


class TestSessionManager:
    def start(self, monkeypatch, layout, workspace, issues=2, config=None, layers=1):
        sts, stubber = stubbed_sts(issues=issues, layers=layers)
        use_sts(monkeypatch, sts)
        manager = SessionManager(layout=layout)
        events = []
        manager.add_event_callback(events.append)
        sid = manager.start_session(str(workspace), config=config or perm_config(), launch_ide=False)
        assert wait_for(lambda: manager.get_session(sid).status == SessionStatus.RUNNING), manager.get_session(sid).error
        return manager, sid, events, stubber

    def session(self, manager, sid):
        return manager._sessions[sid].session

    def test_start_poll_approve_stop(self, monkeypatch, quiet_host, layout, workspace):
        manager, sid, events, stubber = self.start(monkeypatch, layout, workspace)
        try:
            assert [e.type for e in events] == [WSEventType.SESSION_STARTED]
            assert manager.get_active_count() == 1
            assert manager.list_sessions()[0].status == SessionStatus.RUNNING
            with pytest.raises(SessionError):  # one per workspace
                manager.start_session(str(workspace), config=perm_config(), launch_ide=False)

            session = self.session(manager, sid)
            drop_request(session, "100", {**REQUEST, "profile": "default"})
            manager._poll_sessions()
            manager._poll_sessions()  # the second pass sees the file again: no duplicate
            detail = manager.get_session(sid)
            assert [r.id for r in detail.pending_permissions] == ["100"]
            assert [e.type for e in events].count(WSEventType.PERMISSION_REQUEST) == 1
            assert manager.list_sessions()[0].has_pending_permissions

            assert manager.respond_to_permission(sid, "100", "approve") is True
            assert manager.respond_to_permission(sid, "100", "approve") is False  # answered once
            assert read_response(session, "100")["status"] == "approved"
            assert manager.get_session(sid).pending_permissions == []
            # Applied by the core path: new credentials, the policy, and the audit log.
            creds = json.loads((session.aws_dir / "default.json").read_text())
            assert creds["AccessKeyId"] == "ASIAEXAMPLE000001"
            assert "Grant100" in session._states[0].policy.inline_document
            log = [json.loads(line) for line in layout.permission_log(sid).read_text().splitlines()]
            assert log[0]["status"] == "approved" and log[0]["answer"] == "session"
            assert [e.type for e in events][-2:] == [WSEventType.PERMISSION_RESPONDED, WSEventType.CREDENTIALS_RENEWED]
            stubber.assert_no_pending_responses()
        finally:
            assert manager.stop_session(sid) is True
        assert manager.get_session(sid).status == SessionStatus.STOPPED
        assert manager.get_session(sid).end_time
        assert events[-1].type == WSEventType.SESSION_STOPPED
        assert not (session.aws_dir / "default.json").exists()
        assert manager.stop_session(sid) is False

    def test_the_sessions_chat_answers_through_the_same_path(self, monkeypatch, quiet_host, layout, workspace):
        """channel.notify: an answer from the phone, even before the poll listed it, is the UI's; the first one wins."""
        manager, sid, events, _ = self.start(monkeypatch, layout, workspace)
        try:
            session = self.session(manager, sid)
            assert session.phone_hooks is not None
            data = {**REQUEST, "profile": "default"}
            drop_request(session, "100", data)
            shown = request_digest(data)
            assert session.phone_hooks.answer("100", True, None, shown) is None  # not polled yet: listed, then applied
            assert read_response(session, "100")["status"] == "approved"
            responded = [e for e in events if e.type == WSEventType.PERMISSION_RESPONDED]
            assert responded[-1].data["by"] == "phone"
            assert session.phone_hooks.answer("100", False, None, shown) == "answered on the computer"
        finally:
            manager.stop_session(sid)

    def test_the_chat_approves_only_the_version_it_showed(self, monkeypatch, quiet_host, layout, workspace):
        """A request rewritten by the container after the chat read it: the shown version or nothing, never the other."""
        from cactus.channel import Event
        from cactus.localchat import LocalChat

        from .test_localchat import FakeMessenger

        manager, sid, _, _ = self.start(monkeypatch, layout, workspace)
        try:
            session = self.session(manager, sid)
            narrow = {"profile": "default", "reason": "read the report",
                      "statements": [{"Effect": "Allow", "Action": "s3:GetObject",
                                      "Resource": "arn:aws:s3:::bucket/report.json"}],
                      "expected_calls": ["aws s3 cp s3://bucket/report.json ."]}
            broad = {**narrow, "statements": [{"Effect": "Allow", "Action": "iam:*", "Resource": "*"}]}

            # The server listed the broad one, then the file was rewritten: the chat shows the server's copy.
            drop_request(session, "100", broad)
            manager._poll_sessions()
            drop_request(session, "100", narrow)
            chat = LocalChat(session, session.phone_hooks)
            chat.messenger = FakeMessenger()
            chat.tick()
            text, _ = chat.messenger.sent[-1]
            assert "HIGH RISK" in text and "iam:*" in text and "low risk" not in text

            # An answer on another version than the server holds is refused, and the request stays waiting.
            assert "changed since it was shown" in session.phone_hooks.answer("100", True, None, request_digest(narrow))
            assert [r.id for r in manager.get_session(sid).pending_permissions] == ["100"]
            assert not (session.layout.responses_dir(sid) / "req-100.json").exists()

            # Shown first, rewritten before the server listed it: the shown (narrow) version is the one applied.
            drop_request(session, "101", narrow)
            chat.tick()
            text, buttons = chat.messenger.sent[-1]
            assert "low risk" in text
            drop_request(session, "101", broad)
            chat.on_event(Event(kind="button", data=buttons[0][1], message_id="2"))
            assert read_response(session, "101")["status"] == "approved"
            policy = session._states[0].policy.inline_document
            assert "s3:GetObject" in policy and "iam:*" not in policy
        finally:
            manager.stop_session(sid)

    def test_a_give_back_seen_by_the_chat_is_the_servers_to_apply(self, monkeypatch, quiet_host, layout, workspace):
        """The chat leaves it to the server, which applies it once and tells the Web UI."""
        from cactus.localchat import LocalChat

        from .test_localchat import FakeMessenger

        manager, sid, events, _ = self.start(monkeypatch, layout, workspace, issues=3)
        try:
            session = self.session(manager, sid)
            drop_request(session, "100", {**REQUEST, "profile": "default"})
            manager._poll_sessions()
            assert manager.respond_to_permission(sid, "100", "approve")
            drop_request(session, "101", {"profile": "default", "remove": [session.grants[0].id]})
            chat = LocalChat(session, session.phone_hooks)
            chat.messenger = FakeMessenger()
            handled = []
            original = session._handle_request
            monkeypatch.setattr(session, "_handle_request", lambda *a, **k: handled.append(1) or original(*a, **k))
            chat.tick()
            manager._poll_sessions()
            assert read_response(session, "101")["status"] == "approved"
            assert len(handled) == 1 and chat.messenger.sent == []
            assert [e.data["grant_ids"] for e in events if e.type == WSEventType.PERMISSIONS_REMOVED] == [["100"]]
        finally:
            manager.stop_session(sid)

    def test_reopen_editor_is_done_by_the_sessions_own_loop(self, monkeypatch, quiet_host, layout, workspace):
        """Reopen editor: the request file, picked up within a second; nothing to open for a session with no editor."""
        import cactus.session as session_module

        opened = []
        monkeypatch.setattr(session_module, "open_in_devcontainer",
                            lambda folder, editor, ws_hash: opened.append(folder) or (True, "opened"))
        manager, sid, _, _ = self.start(monkeypatch, layout, workspace, issues=1)
        try:
            session = self.session(manager, sid)
            request = layout.editor_request_file(sid)
            request.write_text("")
            assert wait_for(lambda: not request.exists())
            assert opened == []  # started with --ide none: its container was never prepared for an editor
            session.launch_ide = True
            request.write_text("")
            assert wait_for(lambda: opened == [session.folder])
        finally:
            manager.stop_session(sid)

    def test_the_list_says_whether_a_session_has_an_editor_to_reopen(self, layout):
        """From the start's record: `cactus start --ide none` and the Web UI's tick record launch_ide false."""
        meta = SessionMetadata(session_id="cactus-0123456789abcdef", start_time="2026-01-01T00:00:00+00:00", start_options={"launch_ide": False})
        assert SessionManager._agents_and_editor(meta)["launch_ide"] is False
        assert SessionManager._agents_and_editor(SessionMetadata(session_id="cactus-0123456789abcdef", start_time="2026-01-01T00:00:00+00:00"))["launch_ide"] is True

    def test_a_network_request_is_shown_and_answered(self, monkeypatch, quiet_host, layout, workspace):
        from cactus.config import EgressConfig

        # The allowlist brings the exfiltration guard, whose ecr upload deny readonly can meet: a guard layer.
        manager, sid, events, _ = self.start(monkeypatch, layout, workspace, issues=1, layers=2,
                                             config=perm_config(egress=EgressConfig(mode="allowlist")))
        try:
            session = self.session(manager, sid)
            drop_request(session, "5", {"type": "network", "reason": "Task: build", "hosts": ["registry.example.com"]})
            manager._poll_sessions()
            [info] = manager.get_session(sid).pending_permissions
            assert (info.type, info.hosts, info.statements, info.analysis) == ("network", ["registry.example.com"], [],
                                                                               {"status": "off"})
            assert manager.respond_to_permission(sid, "5", "approve") is True
            assert manager.respond_to_permission(sid, "5", "approve") is False  # answered once
            assert read_response(session, "5")["status"] == "approved"
            assert "registry.example.com" in json.loads(session.egress.config_file.read_text())["allow"]
            assert [e.type for e in events][-1] == WSEventType.PERMISSION_RESPONDED
        finally:
            manager.stop_session(sid)

    def test_deny_and_always(self, monkeypatch, quiet_host, layout, workspace):
        manager, sid, events, stubber = self.start(monkeypatch, layout, workspace)
        try:
            session = self.session(manager, sid)
            drop_request(session, "1", REQUEST)
            drop_request(session, "2", REQUEST)
            manager._poll_sessions()
            assert manager.respond_to_permission(sid, "1", "deny")
            assert read_response(session, "1")["status"] == "denied"
            assert manager.respond_to_permission(sid, "2", "always")
            assert read_response(session, "2")["status"] == "approved"
            assert layout.workspace_policy_file(session.ws_hash, "default").exists()
            assert [e.type for e in events].count(WSEventType.CREDENTIALS_RENEWED) == 1
            stubber.assert_no_pending_responses()
        finally:
            manager.stop_session(sid)

    def test_edited_statements_are_what_is_granted(self, monkeypatch, quiet_host, layout, workspace):
        manager, sid, _, _ = self.start(monkeypatch, layout, workspace)
        try:
            session = self.session(manager, sid)
            drop_request(session, "800", REQUEST)
            manager._poll_sessions()
            narrower = [{"Effect": "Allow", "Action": "s3:PutObject", "Resource": "arn:aws:s3:::bucket/reports/report.json"}]
            assert manager.respond_to_permission(sid, "800", "approve", edited_statements=narrower)
            response = read_response(session, "800")
            assert response["status"] == "approved" and response["edited"] is True
            assert session._states[0].policy.grants[0]["Resource"] == ["arn:aws:s3:::bucket/reports/report.json"]
            # The log keeps what the agent asked next to what the user granted.
            log = [json.loads(line) for line in layout.permission_log(sid).read_text().splitlines()]
            assert log[0]["edited"] is True
            assert log[0]["request"]["statements"][0]["Resource"] == ["arn:aws:s3:::bucket/reports/*"]
            assert log[0]["edited_statements"][0]["Resource"] == ["arn:aws:s3:::bucket/reports/report.json"]
        finally:
            manager.stop_session(sid)

    def test_granted_permissions_are_listed_and_can_be_taken_back(self, monkeypatch, quiet_host, layout, workspace, client):
        manager, sid, events, stubber = self.start(monkeypatch, layout, workspace, issues=3)
        monkeypatch.setattr(sm_module, "_manager", manager)
        try:
            session = self.session(manager, sid)
            drop_request(session, "100", REQUEST)
            manager._poll_sessions()
            assert manager.respond_to_permission(sid, "100", "approve")

            detail = client.get(f"/api/sessions/{sid}").json()
            assert [g["id"] for g in detail["granted_permissions"]] == ["100"]
            assert detail["granted_permissions"][0]["scope"] == "session"
            assert detail["credentials_revoked"] is False

            assert client.delete(f"/api/sessions/{sid}/grants/nope").status_code == 400
            r = client.delete(f"/api/sessions/{sid}/grants/100")
            # Scoped credentials cannot be revoked: the user is told until when a copy keeps the grant.
            assert r.status_code == 200 and "keeps the permission until" in r.json()["warnings"][0]
            assert client.get(f"/api/sessions/{sid}").json()["granted_permissions"] == []
            assert "Grant100" not in session._states[0].policy.inline_document
            assert events[-1].type == WSEventType.PERMISSIONS_REMOVED
            stubber.assert_no_pending_responses()

            r = client.post(f"/api/sessions/{sid}/revoke-credentials")
            assert r.status_code == 200 and client.get(f"/api/sessions/{sid}").json()["credentials_revoked"] is True
            assert not (session.aws_dir / "default.json").exists()
            assert manager.get_session(sid).status == SessionStatus.RUNNING  # the container keeps going
            assert client.delete(f"/api/sessions/{sid}/grants").status_code == 400
        finally:
            manager.stop_session(sid)
        assert client.post(f"/api/sessions/{sid}/revoke-credentials").status_code == 404

    def test_a_give_back_is_applied_and_listed_never_asked(self, monkeypatch, quiet_host, layout, workspace, client):
        manager, sid, events, stubber = self.start(monkeypatch, layout, workspace, issues=3)
        monkeypatch.setattr(sm_module, "_manager", manager)
        try:
            session = self.session(manager, sid)
            drop_request(session, "100", REQUEST)
            manager._poll_sessions()
            assert manager.respond_to_permission(sid, "100", "approve")
            drop_request(session, "101", {"reason": "done", "remove": ["100"]})
            manager._poll_sessions()
            detail = client.get(f"/api/sessions/{sid}").json()
            assert detail["pending_permissions"] == [] and detail["granted_permissions"] == []
            assert [(g["id"], g["request_id"]) for g in detail["given_back"]] == [("100", "101")]
            assert events[-1].type == WSEventType.PERMISSIONS_REMOVED and events[-1].data["given_back"] is True
            stubber.assert_no_pending_responses()
        finally:
            manager.stop_session(sid)

    def test_a_give_back_s_sts_call_runs_outside_the_manager_lock(self, monkeypatch, quiet_host, layout, workspace):
        """Regression: the poll applied a give-back (an STS call) under the manager lock, freezing every endpoint."""
        manager, sid, events, stubber = self.start(monkeypatch, layout, workspace, issues=3)
        try:
            session = self.session(manager, sid)
            drop_request(session, "100", REQUEST)
            manager._poll_sessions()
            assert manager.respond_to_permission(sid, "100", "approve")
            locked = []
            give_back = session._give_back
            monkeypatch.setattr(session, "_give_back", lambda *a: (locked.append(manager._lock.locked()), give_back(*a)))
            drop_request(session, "101", {"reason": "done", "remove": ["100"]})
            manager._poll_sessions()
            assert locked == [False]
            assert read_response(session, "101")["status"] == "approved"
            assert session.grants == [] and not manager._sessions[sid].answering
            assert events[-1].type == WSEventType.PERMISSIONS_REMOVED and events[-1].data["grant_ids"] == ["100"]
            manager._poll_sessions()  # answered once
            assert locked == [False]
            stubber.assert_no_pending_responses()
        finally:
            manager.stop_session(sid)

    def test_a_request_of_a_profile_removed_while_running_is_denied(self, monkeypatch, quiet_host, layout, workspace):
        """Regression: it could be neither approved nor denied (no profile left) and `cactus-perm wait` never ended."""
        from tests.test_session import IDENTITY

        manager, sid, events, stubber = self.start(monkeypatch, layout, workspace, issues=1)
        try:
            session = self.session(manager, sid)
            stubber.add_response("get_caller_identity", IDENTITY)
            stubber.add_response("get_caller_identity", IDENTITY)
            add_scoped_issue(stubber, "ASIADEVPROFILE001")
            assert manager.reconfigure(sid, perm_config(profiles=["default", "dev"]),
                                       {"workspace": str(workspace)}).changed is True
            drop_request(session, "200", {**REQUEST, "profile": "dev"})
            drop_request(session, "201", {**REQUEST, "profile": "default"})
            manager._poll_sessions()
            assert {r.id for r in manager.get_session(sid).pending_permissions} == {"200", "201"}

            stubber.add_response("get_caller_identity", IDENTITY)
            result = manager.reconfigure(sid, perm_config(profiles=["default"]), {"workspace": str(workspace)})
            assert result.changed is True and result.denied == ["200"]
            response = read_response(session, "200")
            assert response["status"] == "denied" and "removed profile dev" in response["message"]
            assert [r.id for r in manager.get_session(sid).pending_permissions] == ["201"]
            assert any(e.type == WSEventType.PERMISSION_RESPONDED and e.data["request_id"] == "200" for e in events)
            log = [json.loads(line) for line in layout.permission_log(sid).read_text().splitlines()]
            assert any(entry["id"] == "200" and entry["status"] == "denied" for entry in log)
            stubber.assert_no_pending_responses()
        finally:
            manager.stop_session(sid)

    def test_a_change_that_changes_nothing_says_so(self, monkeypatch, quiet_host, layout, workspace):
        from tests.test_session import IDENTITY

        manager, sid, _, stubber = self.start(monkeypatch, layout, workspace, issues=1)
        try:
            stubber.add_response("get_caller_identity", IDENTITY)
            result = manager.reconfigure(sid, perm_config(), {"workspace": str(workspace)})
            assert result.changed is False and result.denied == []
            assert result.warnings == ["nothing changes for the session's AWS access"]
        finally:
            manager.stop_session(sid)

    def test_a_running_session_s_aws_access_changes_and_nothing_else(self, monkeypatch, quiet_host, layout, workspace,
                                                                     client):
        from cactus.session import start_options

        sts, stubber = stubbed_sts(issues=1)
        use_sts(monkeypatch, sts)
        manager = SessionManager(layout=layout)
        monkeypatch.setattr(sm_module, "_manager", manager)
        sid = manager.start_session(str(workspace), config=perm_config(), launch_ide=False,
                                    options=start_options(str(workspace)))
        assert wait_for(lambda: manager.get_session(sid).status == SessionStatus.RUNNING), manager.get_session(sid).error
        try:
            r = client.post(f"/api/sessions/{sid}/reconfigure", json={"workspace": str(workspace), "agent": "codex"})
            assert r.status_code == 400 and "agent" in r.json()["detail"] and "only when a session starts" in r.json()["detail"]
            stubber.add_response("get_caller_identity", {"Account": "123456789012", "UserId": "AROAEXAMPLE:jane.doe",
                                 "Arn": "arn:aws:sts::123456789012:assumed-role/AWSReservedSSO_Admin_abc/jane.doe"})
            add_scoped_issue(stubber, "ASIARECONF0000002", layers=2)  # `high` brings a guard layer readonly meets
            r = client.post(f"/api/sessions/{sid}/reconfigure", json={"workspace": str(workspace), "escalation_guard": "high"})
            assert r.status_code == 200, r.text
            session = self.session(manager, sid)
            assert session.config.escalation_guard.level == "high"
            assert json.loads((session.aws_dir / "default.json").read_text())["AccessKeyId"] == "ASIARECONF0000002"
            assert manager.get_metadata(sid).start_options["escalation_guard"] == "high"
            stubber.assert_no_pending_responses()
        finally:
            manager.stop_session(sid)
        assert client.post(f"/api/sessions/{sid}/reconfigure", json={"workspace": str(workspace)}).status_code == 404

    def test_the_analysis_is_shown_when_ready_and_an_approval_stays_an_approval(self, monkeypatch, quiet_host, layout, workspace):
        """
        Regression: with a fixable finding, the core asked "apply the fix?" and
        took the UI's approval as that answer, then denied the request for want
        of another one. The findings now travel with the request, and the
        answer is only ever the answer.
        """
        from tests.test_session import FakeAccessAnalyzer, invalid_action_finding, use_aws

        analyzer = FakeAccessAnalyzer([invalid_action_finding(element_index=1)])
        sts, stubber = stubbed_sts(issues=2)
        use_aws(monkeypatch, lambda profile: {"sts": sts, "accessanalyzer": analyzer})
        manager = SessionManager(layout=layout)
        events = []
        manager.add_event_callback(events.append)
        config = perm_config()
        config.analysis.auto_minutes = 5
        sid = manager.start_session(str(workspace), config=config, launch_ide=False)
        assert wait_for(lambda: manager.get_session(sid).status == SessionStatus.RUNNING)
        try:
            session = self.session(manager, sid)
            drop_request(session, "77", {**REQUEST, "statements": [{
                "Effect": "Allow", "Action": ["s3:PutObject", "s3:NoSuchAction"], "Resource": "arn:aws:s3:::bucket/reports/*"}]})
            manager._poll_sessions()
            # The analysis thread may already have reported (the fake analyzer answers at once): look for the request.
            shown = next(e for e in events if e.type == WSEventType.PERMISSION_REQUEST)
            assert shown.data["analysis"]["status"] == "running"
            assert wait_for(lambda: manager.get_session(sid).pending_permissions[0].analysis.get("status") == "done")
            analysis = manager.get_session(sid).pending_permissions[0].analysis
            assert analysis["fixed_statements"][0]["Action"] == ["s3:PutObject"] and analysis["lines"]
            assert any(e.type == WSEventType.PERMISSION_ANALYSIS for e in events)

            assert manager.respond_to_permission(sid, "77", "approve")
            assert read_response(session, "77")["status"] == "approved"
            assert len(analyzer.validated) == 1  # not run again when answering
            stubber.assert_no_pending_responses()
        finally:
            manager.stop_session(sid)

    def test_invalid_edit_keeps_the_request_pending(self, monkeypatch, quiet_host, layout, workspace):
        manager, sid, _, _ = self.start(monkeypatch, layout, workspace, issues=1)
        try:
            session = self.session(manager, sid)
            drop_request(session, "9", REQUEST)
            manager._poll_sessions()
            with pytest.raises(SessionError, match="Invalid edited statements"):
                manager.respond_to_permission(sid, "9", "approve", edited_statements=[{"Effect": "Allow", "Action": "*", "NotResource": "*", "Resource": "*"}])
            assert [r.id for r in manager.get_session(sid).pending_permissions] == ["9"]
            assert not (layout.responses_dir(sid) / "req-9.json").exists()
        finally:
            manager.stop_session(sid)

    def test_malformed_requests_are_answered_not_left_hanging(self, monkeypatch, quiet_host, layout, workspace):
        manager, sid, events, _ = self.start(monkeypatch, layout, workspace, issues=1)
        try:
            session = self.session(manager, sid)
            (layout.requests_dir(sid) / "req-5.json").write_text("{not json")
            drop_request(session, "6", {**REQUEST, "profile": "nope"})
            manager._poll_sessions()
            assert read_response(session, "5")["status"] == "rejected"
            assert read_response(session, "6")["status"] == "rejected"
            assert manager.get_session(sid).pending_permissions == []
            assert not any(e.type == WSEventType.PERMISSION_REQUEST for e in events)
            assert not (layout.requests_dir(sid) / "req-5.json").exists()
        finally:
            manager.stop_session(sid)

    def test_expiry_warning_only_when_renewal_is_late_and_once(self, monkeypatch, quiet_host, layout, workspace):
        manager, sid, events, _ = self.start(monkeypatch, layout, workspace, issues=1)
        try:
            state = self.session(manager, sid)._states[0]
            expires = state.credentials.expiration.timestamp()
            # Just past the renewal threshold, before the rotator's next tick: an ordinary renewal, no news; nor
            # before ten minutes remain.
            for left in (14 * 60 + 30, 10 * 60 + 30):
                monkeypatch.setattr(sm_module.time, "time", lambda left=left: expires - left)
                manager._poll_sessions()
            assert not [e for e in events if e.type == WSEventType.CREDENTIALS_EXPIRING]
            monkeypatch.setattr(sm_module.time, "time", lambda: expires - 120)  # renewal failing: told once
            manager._poll_sessions()
            manager._poll_sessions()
            warnings = [e for e in events if e.type == WSEventType.CREDENTIALS_EXPIRING]
            assert len(warnings) == 1 and warnings[0].data["profile"] == "default"
        finally:
            monkeypatch.undo()
            manager.stop_session(sid)

    def test_failed_start_is_reported_as_error(self, monkeypatch, quiet_host, layout, workspace):
        from botocore.stub import Stubber
        import boto3

        sts = boto3.client("sts", region_name="us-east-1")
        stubber = Stubber(sts)
        stubber.add_client_error("get_caller_identity", "ExpiredToken", "expired")
        stubber.activate()
        use_sts(monkeypatch, sts)
        manager = SessionManager(layout=layout)
        events = []
        manager.add_event_callback(events.append)
        sid = manager.start_session(str(workspace), config=perm_config(), launch_ide=False)
        assert wait_for(lambda: manager.get_session(sid).status == SessionStatus.ERROR)
        assert wait_for(lambda: events and events[-1].type == WSEventType.SESSION_STOPPED)
        detail = manager.get_session(sid)
        assert detail.status == SessionStatus.ERROR and "aws sso login" in detail.error
        assert manager.list_sessions()[0].error == detail.error
        assert manager.get_active_count() == 0
        assert load_metadata(layout.session_dir(sid)) is None  # nothing to audit

    def test_stop_all_tears_every_session_down(self, monkeypatch, quiet_host, layout, workspace):
        manager, sid, _, _ = self.start(monkeypatch, layout, workspace, issues=1)
        other = workspace.parent / "other"
        other.mkdir()
        sts, _ = stubbed_sts()
        use_sts(monkeypatch, sts)
        sid2 = manager.start_session(str(other), config=perm_config(), launch_ide=False)
        assert wait_for(lambda: manager.get_session(sid2).status == SessionStatus.RUNNING)
        manager.stop_all()
        assert manager.get_active_count() == 0
        for s in (sid, sid2):
            assert manager.get_session(s).status == SessionStatus.STOPPED
            assert not layout.active_file(self.session(manager, s).ws_hash).exists()


class TestSavedPermissions:
    def test_listed_by_workspace_and_removed(self, client, layout, tmp_path, monkeypatch):
        from cactus.devcontainer import workspace_hash
        from cactus.policies import save_grant

        monkeypatch.setattr(sm_module, "_manager", SessionManager(layout=layout))
        workspace = tmp_path / "proj"
        workspace.mkdir()
        ws = workspace_hash(str(workspace))
        save_grant(layout.workspace_policy_file(ws, "default"),
                   [{"Sid": "A", "Effect": "Allow", "Action": "s3:GetObject", "Resource": "*"}])
        [entry] = client.get("/api/permissions/saved", params={"workspace": str(workspace)}).json()
        assert entry["workspace"] == str(workspace) and entry["profile"] == "default" and len(entry["statements"]) == 1
        assert client.post("/api/permissions/saved/remove", json={"workspace_hash": "nothex", "profile": "default"}
                           ).status_code == 422
        assert client.post("/api/permissions/saved/remove", json={"workspace_hash": ws, "profile": "default"}
                           ).status_code == 204
        assert client.get("/api/permissions/saved").json() == []

    def test_an_unreadable_file_is_listed_and_can_be_removed(self, client, layout, tmp_path, monkeypatch):
        """The Permissions page's Remove all stays enabled for it: removing all needs no reading."""
        from cactus.devcontainer import workspace_hash

        monkeypatch.setattr(sm_module, "_manager", SessionManager(layout=layout))
        ws = workspace_hash(str(tmp_path / "proj"))
        path = layout.workspace_policy_file(ws, "default")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json")
        [entry] = client.get("/api/permissions/saved").json()
        assert entry["error"] and entry["statements"] == []
        assert client.post("/api/permissions/saved/remove", json={"workspace_hash": ws, "profile": "default"}
                           ).status_code == 204
        assert not path.exists() and client.get("/api/permissions/saved").json() == []


class TestShutdownBudget:
    """The server's shutdown: each session gets the whole wait, and all of it fits in what --stop waits."""

    @staticmethod
    def fake(manager, sid, teardown):
        """A running session whose teardown takes `teardown` (an Event: until it is set) once asked to stop."""
        managed = ManagedSession(session_id=sid, workspace=f"/w/{sid}", status=SessionStatus.RUNNING)

        def run():
            managed._stop_event.wait()
            teardown.wait(5) if isinstance(teardown, threading.Event) else time.sleep(teardown)
        managed.thread = threading.Thread(target=run, daemon=True)
        managed.thread.start()
        manager._sessions[sid] = managed
        return managed

    def test_sessions_stop_in_parallel_each_with_the_whole_timeout(self, layout):
        manager = SessionManager(layout=layout)
        for i in range(4):
            self.fake(manager, f"cactus-{i}", 0.3)
        started = time.time()
        assert manager.stop_all(timeout=1.0) == []
        assert time.time() - started < 1.0  # one after the other, 4 x 0.3 s would not fit

    def test_a_session_still_stopping_is_named_not_waited_for(self, layout, capsys):
        manager = SessionManager(layout=layout)
        release = threading.Event()
        self.fake(manager, "cactus-quick", 0)
        self.fake(manager, "cactus-stuck", release)
        try:
            started = time.time()
            assert manager.stop_all(timeout=0.3) == ["cactus-stuck"]
            assert time.time() - started < 2
            assert "cactus-stuck" in capsys.readouterr().out
        finally:
            release.set()

    def test_cactus_ui_stop_waits_for_the_whole_shutdown(self):
        """Ended by force any earlier, a session cut off mid-teardown leaves its container behind."""
        from api import main

        assert SessionManager.stop_all.__defaults__ == (sm_module.STOP_ALL_TIMEOUT,)
        assert launcher.STOP_TIMEOUT >= main.CONNECTIONS_GRACE + sm_module.STOP_ALL_TIMEOUT + 15


class TestRecentSessions:
    """The Recent list: each workspace + permissions combination once, its latest run, at most ten."""

    @staticmethod
    def record(layout, session_id, workspace, start, policies=None, options=None):
        from cactus.session import SessionMetadata, save_metadata

        meta = SessionMetadata(
            session_id=session_id, start_time=start, end_time=start, workspace_path=workspace,
            profiles=list(policies or {}), session_policies={
                p: {"managed": [f"arn:aws:iam::aws:policy/{m}" for m in managed], "inline_file": None}
                for p, managed in (policies or {}).items()},
            start_options=options,
        )
        save_metadata(meta, layout.session_dir(session_id))

    def test_only_the_latest_run_of_each_combination(self, client, layout):
        self.record(layout, "cactus-a1", "/w/one", "2026-01-01T10:00", {"dev": ["PowerUserAccess"]})
        self.record(layout, "cactus-a2", "/w/one", "2026-01-02T10:00", {"dev": ["PowerUserAccess"]})
        self.record(layout, "cactus-b1", "/w/one", "2026-01-03T10:00", {"dev": ["ReadOnlyAccess"]})
        self.record(layout, "cactus-c1", "/w/two", "2026-01-04T10:00", options={"no_aws": True})

        sessions = client.get("/api/sessions").json()
        assert [s["session_id"] for s in sessions] == ["cactus-c1", "cactus-b1", "cactus-a2"]
        by_id = {s["session_id"]: s for s in sessions}
        assert by_id["cactus-a2"]["permissions"] == ["dev=PowerUserAccess"]
        assert by_id["cactus-b1"]["permissions"] == ["dev=ReadOnlyAccess"]
        assert by_id["cactus-c1"]["permissions"] == []

    def test_at_most_ten(self, client, layout):
        for i in range(15):
            self.record(layout, f"cactus-{i:02d}", f"/w/{i}", f"2026-01-01T10:{i:02d}", {"dev": ["ReadOnlyAccess"]})
        sessions = client.get("/api/sessions").json()
        assert len(sessions) == 10 and sessions[0]["session_id"] == "cactus-14"

    def test_a_combination_removed_from_recent_comes_back_with_a_new_run(self, client, layout):
        """Removing hides the combination's runs up to then (not the older one under it); nothing is deleted."""
        self.record(layout, "cactus-a1", "/w/one", "2026-01-01T10:00", {"dev": ["PowerUserAccess"]})
        self.record(layout, "cactus-a2", "/w/one", "2026-01-02T10:00", {"dev": ["PowerUserAccess"]})
        self.record(layout, "cactus-b1", "/w/two", "2026-01-03T10:00", {"dev": ["ReadOnlyAccess"]})

        assert {s["session_id"]: s["runs"] for s in client.get("/api/sessions").json()} == {"cactus-b1": 1, "cactus-a2": 2}
        response = client.post("/api/sessions/cactus-a2/hide")
        assert response.status_code == 200 and response.json() == {"sessions": ["cactus-a2"], "deleted": []}
        assert [s["session_id"] for s in client.get("/api/sessions").json()] == ["cactus-b1"]
        assert layout.session_dir("cactus-a2").is_dir() and client.get("/api/sessions/cactus-a2").status_code == 200
        # Still in Analysis: only Recent leaves it out.
        assert {"cactus-a1", "cactus-a2"} <= {r["session_id"] for r in client.get("/api/reports").json()}

        self.record(layout, "cactus-a3", "/w/one", "2026-01-04T10:00", {"dev": ["PowerUserAccess"]})
        assert [s["session_id"] for s in client.get("/api/sessions").json()] == ["cactus-a3", "cactus-b1"]
        assert client.post("/api/sessions/cactus-zz/hide").status_code == 404

    def test_removed_from_analysis_too_its_earlier_runs_with_it(self, client, layout):
        self.record(layout, "cactus-a1", "/w/one", "2026-01-01T10:00", {"dev": ["PowerUserAccess"]})
        self.record(layout, "cactus-a2", "/w/one", "2026-01-02T10:00", {"dev": ["PowerUserAccess"]})
        self.record(layout, "cactus-b1", "/w/two", "2026-01-03T10:00", {"dev": ["ReadOnlyAccess"]})

        response = client.post("/api/sessions/cactus-a2/hide", json={"analysis": True})
        assert response.status_code == 200 and sorted(response.json()["sessions"]) == ["cactus-a1", "cactus-a2"]
        assert [r["session_id"] for r in client.get("/api/reports").json()] == ["cactus-b1"]
        # Kept on disk: listed no more.
        assert layout.session_dir("cactus-a1").is_dir() and layout.session_dir("cactus-a2").is_dir()

    def test_only_the_runs_the_entry_counts_leave_or_are_deleted(self, client, layout):
        """Regression: a run removed from Recent earlier (kept in Analysis) was deleted with a later one."""
        self.record(layout, "cactus-a1", "/w/one", "2026-01-01T10:00", {"dev": ["PowerUserAccess"]})
        assert client.post("/api/sessions/cactus-a1/hide").status_code == 200
        self.record(layout, "cactus-a2", "/w/one", "2026-01-02T10:00", {"dev": ["PowerUserAccess"]})
        self.record(layout, "cactus-a3", "/w/one", "2026-01-03T10:00", {"dev": ["PowerUserAccess"]})
        assert [(s["session_id"], s["runs"]) for s in client.get("/api/sessions").json()] == [("cactus-a3", 2)]

        response = client.post("/api/sessions/cactus-a3/hide", json={"analysis": True, "delete": True})
        assert response.status_code == 200 and sorted(response.json()["deleted"]) == ["cactus-a2", "cactus-a3"]
        assert layout.session_dir("cactus-a1").is_dir()
        assert [r["session_id"] for r in client.get("/api/reports").json()] == ["cactus-a1"]

    def test_runs_are_counted_past_the_tenth_entry(self, client, layout):
        """The count covers every earlier run, also those older than the tenth combination listed."""
        self.record(layout, "cactus-old", "/w/0", "2026-01-01T09:00", {"dev": ["ReadOnlyAccess"]})
        for i in range(12):
            self.record(layout, f"cactus-{i:02d}", f"/w/{i}", f"2026-01-01T10:{i:02d}", {"dev": ["ReadOnlyAccess"]})
        sessions = {s["session_id"]: s["runs"] for s in client.get("/api/sessions").json()}
        assert len(sessions) == 10 and "cactus-00" not in sessions
        self.record(layout, "cactus-new", "/w/11", "2026-01-01T08:00", {"dev": ["ReadOnlyAccess"]})
        assert {s["session_id"]: s["runs"] for s in client.get("/api/sessions").json()}["cactus-11"] == 2

    def test_deleted_from_disk_on_request_only(self, client, layout):
        self.record(layout, "cactus-a1", "/w/one", "2026-01-01T10:00", {"dev": ["PowerUserAccess"]})
        self.record(layout, "cactus-a2", "/w/one", "2026-01-02T10:00", {"dev": ["PowerUserAccess"]})
        (layout.session_dir("cactus-a2") / "journal").mkdir()
        (layout.session_dir("cactus-a2") / "report.md").write_text("# report\n")

        response = client.post("/api/sessions/cactus-a2/hide", json={"analysis": True, "delete": True})
        assert response.status_code == 200 and sorted(response.json()["deleted"]) == ["cactus-a1", "cactus-a2"]
        assert not layout.session_dir("cactus-a1").exists() and not layout.session_dir("cactus-a2").exists()
        assert client.get("/api/reports").json() == [] and client.get("/api/sessions").json() == []

    def test_a_running_session_is_neither_removed_nor_deleted(self, client, layout, monkeypatch):
        import cactus.session as core

        self.record(layout, "cactus-a1", "/w/one", "2026-01-01T10:00", {"dev": ["PowerUserAccess"]})
        monkeypatch.setattr(core, "live_sessions", lambda _layout, exclude=None: [({"session_id": "cactus-a1"}, None)])
        assert client.delete("/api/reports/cactus-a1?delete=true").status_code == 400
        assert layout.session_dir("cactus-a1").is_dir()

    def test_analysis_removes_one_session_and_keeps_or_deletes_it(self, client, layout):
        self.record(layout, "cactus-a1", "/w/one", "2026-01-01T10:00", {"dev": ["PowerUserAccess"]})
        self.record(layout, "cactus-a2", "/w/one", "2026-01-02T10:00", {"dev": ["PowerUserAccess"]})

        assert client.delete("/api/reports/cactus-a2").json() == {"sessions": ["cactus-a2"], "deleted": []}
        assert [r["session_id"] for r in client.get("/api/reports").json()] == ["cactus-a1"]
        # Recent shows the run before it, which stands for itself alone now.
        assert [(s["session_id"], s["runs"]) for s in client.get("/api/sessions").json()] == [("cactus-a1", 1)]
        assert layout.session_dir("cactus-a2").is_dir()

        assert client.delete("/api/reports/cactus-a1?delete=true").json()["deleted"] == ["cactus-a1"]
        assert not layout.session_dir("cactus-a1").exists()
        assert client.delete("/api/reports/cactus-zz").status_code == 404
