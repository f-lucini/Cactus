"""
Helpers for the scenarios around a session's edges (test_budget_e2e.py,
test_cli_flags_e2e.py, test_lifecycle_e2e.py, test_ui_server_e2e.py,
test_scan_e2e.py): `cactus` run as a user runs it, the scripted model and the
real Claude Code CLI, what Docker still holds of a workspace, and the
session's notifications in the real ~/.cactus.

The session fixture itself (running_session) stays in conftest.py.
"""

import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import Optional

from cactus.config import Layout
from cactus.credentials import atomic_write
from cactus.devcontainer import network_name
from cactus.egress import outbound_network, proxy_name

from .conftest import run, wait_for

MOCK = Path(__file__).with_name("mock_models.py")
# Where the scripted Anthropic API listens, on the container's loopback.
ANTHROPIC_PORT = 8766


def cactus(*args: str, timeout: int = 180) -> subprocess.CompletedProcess:
    """`cactus ARGS` from this Python, as a user types it; the caller checks the outcome."""
    return run([sys.executable, "-m", "cactus", *args], timeout=timeout, check=False, stdin=subprocess.DEVNULL)


# --- the agent --------------------------------------------------------------


def copy_mock(workspace: Path) -> str:
    """The scripted model, copied into the workspace; returns the workspace's path in the container."""
    shutil.copy(MOCK, workspace / "mock_models.py")
    return f"/workspaces/{workspace.name}"


def start_mock(container, folder: str, command: str, port: int = ANTHROPIC_PORT) -> None:
    """The scripted Anthropic API inside the container, answering every prompt with one Bash call to `command`."""
    container.sh(f"cd {folder} && (MOCK_CMD={json.dumps(command)} MOCK_LOG=/tmp/mock-anthropic.jsonl "
                 f"nohup python3 mock_models.py anthropic {port} > /tmp/mock-anthropic.log 2>&1 &)")
    wait_for(lambda: container.sh(f"curl -s -o /dev/null http://127.0.0.1:{port}/", check=False).returncode == 0,
             timeout=30, what="the scripted model to listen")


def run_claude(container, folder: str, prompt: str, timeout: int = 240) -> subprocess.CompletedProcess:
    """The real Claude Code CLI (agent_cli: true) on the scripted model: no account, no token spent."""
    return container.sh(
        f"cd {folder} && ANTHROPIC_BASE_URL=http://127.0.0.1:{ANTHROPIC_PORT} ANTHROPIC_API_KEY=sk-test-not-a-key "
        f"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 timeout {timeout - 20} "
        f"claude -p {json.dumps(prompt)} --allowedTools Bash --model claude-sonnet-4-5 2>&1",
        check=False, timeout=timeout)


# --- the network, from inside -------------------------------------------------


def http_status(container, url: str) -> str:
    """curl's HTTP status for `url` (any answer: the request got through), or `exit <n>` when none came back."""
    result = container.sh(f"curl -sS -o /dev/null -m 20 -w '%{{http_code}}' {url}", check=False)
    return result.stdout.strip() if result.returncode == 0 else f"exit {result.returncode}"


def refused_by_proxy(container, url: str) -> bool:
    """The egress proxy turned the CONNECT down (its 403), as opposed to a host that answered."""
    result = container.sh(f"curl -sS -o /dev/null -m 20 {url}", check=False)
    return result.returncode != 0 and "403" in result.stderr


# --- what Docker still holds ----------------------------------------------------


def workspace_containers(ws_hash: str) -> list[str]:
    """Every container, running or not, cactus labelled for this workspace."""
    return run(["docker", "ps", "-aq", "--filter", f"label=cactus.workspace={ws_hash}"], check=False).stdout.split()


def leftovers(ws_hash: str) -> list[str]:
    """What a session on this workspace leaves in Docker until it is torn down: container, proxy, networks."""
    found = [f"container {c}" for c in workspace_containers(ws_hash)]
    for kind, name in (("container", proxy_name(ws_hash)), ("network", outbound_network(ws_hash)),
                       ("network", network_name(ws_hash))):
        if run(["docker", kind, "inspect", name], check=False).returncode == 0:
            found.append(f"{kind} {name}")
    return found


def remove_leftovers(ws_hash: str) -> None:
    """Best effort, for a fixture's teardown: whatever a failed test left behind."""
    for container in workspace_containers(ws_hash):
        run(["docker", "rm", "-f", container], check=False)
    for command in (["rm", "-f", proxy_name(ws_hash)], ["network", "rm", outbound_network(ws_hash)],
                    ["network", "rm", network_name(ws_hash)]):
        run(["docker", *command], check=False)


# --- the session's process -----------------------------------------------------


def kill_hard(pid: int) -> None:
    """
    End a process the way a crash does, with no handler and no teardown:
    SIGKILL on POSIX, `taskkill /F` on Windows. /T because a venv's python.exe
    on Windows is a launcher whose child is the real interpreter.
    """
    if os.name == "nt":
        run(["taskkill", "/F", "/T", "/PID", str(pid)], check=False)
    else:
        os.kill(pid, signal.SIGKILL)


# --- records in the real ~/.cactus -----------------------------------------------


def notifications_of(layout: Layout, session_id: str) -> list[dict]:
    """This session's entries in the notification queue the Web UI and VS Code read."""
    path = layout.notifications
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    return [n for n in (json.loads(line) for line in lines if line.strip()) if n.get("session_id") == session_id]


def forget_notifications(layout: Layout, session_id: Optional[str]) -> None:
    """Take a test session's notifications out of the real queue; everyone else's stay as they were."""
    path = layout.notifications
    if not session_id or not path.is_file():
        return
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    kept = [line for line in lines if json.loads(line).get("session_id") != session_id]
    if len(kept) != len(lines):
        atomic_write(path, "".join(line + "\n" for line in kept), 0o600)


def remove_records(layout: Layout, ws_hash: str, session_id: Optional[str]) -> None:
    """The workspace's and the session's directories, so the real base dir keeps no test session."""
    shutil.rmtree(layout.workspace_dir(ws_hash), ignore_errors=True)
    if session_id:
        shutil.rmtree(layout.session_dir(session_id), ignore_errors=True)
