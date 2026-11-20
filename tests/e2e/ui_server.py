"""
The Web UI's server for test_ui_server_e2e.py, driven the way users drive
it: `cactus-ui` (api/launcher.py) starts and stops it, and the API is called
with the token the server writes to ~/.cactus/api-token, from no browser
(no Origin header), as the VS Code extension calls it.

The launcher keeps one server per machine (~/.cactus/api.pid): the tests
start theirs on a free port and only when no other runs.
"""

import json
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from typing import Any, Optional

from .conftest import run

LAUNCHER = [sys.executable, "-m", "api.launcher"]


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def api_token() -> Optional[str]:
    """The token in ~/.cactus/api-token as the server wrote it, or None (never made here: the server does that)."""
    from api.auth import token_file

    try:
        return token_file().read_text(encoding="ascii").strip() or None
    except OSError:
        return None


class UiServer:
    def __init__(self, port: int):
        self.port = port

    def launcher(self, *args: str, timeout: int = 180) -> subprocess.CompletedProcess:
        """`cactus-ui --port PORT ARGS`, from this Python."""
        return run([*LAUNCHER, "--port", str(self.port), *args], timeout=timeout, check=False,
                   stdin=subprocess.DEVNULL)

    def start(self) -> subprocess.CompletedProcess:
        # No browser on a test machine, and no desktop shortcut made as a side
        # effect of the first start (test_desktop_shortcut makes and removes its own).
        return self.launcher("--no-browser", "--no-auto-shortcut")

    def stop(self) -> subprocess.CompletedProcess:
        # The launcher gives the server 90 s to stop its sessions (launcher.STOP_TIMEOUT), then ends it by force.
        return self.launcher("--stop", timeout=240)

    def request(self, method: str, path: str, body: Any = None, token: Optional[str] = None,
                timeout: int = 60) -> tuple[int, Any]:
        """(status, JSON body) of /api<path>; an HTTP error is a status, not an exception."""
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = json.dumps(body).encode() if body is not None else (b"" if method == "POST" else None)
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api{path}", data=data, method=method,
                                     headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:  # the test's own http://127.0.0.1 server  # nosec B310
                status, raw = response.status, response.read()
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read()
        try:
            return status, json.loads(raw.decode("utf-8") or "null")
        except ValueError:
            return status, raw.decode("utf-8", errors="replace")

    def api(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        """The same, with the server's current token."""
        return self.request(method, path, body, token=api_token())

    def answers(self) -> bool:
        try:
            return self.request("GET", "/health", timeout=5)[0] == 200
        except OSError:
            return False
