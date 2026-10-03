"""
Shared pieces of the opt-in end-to-end tests: real Docker, the Dev Containers
CLI, and - only for the scenarios that need them - a real AWS profile, the
internet, or a real model.

    CACTUS_E2E=1 pytest tests/e2e -m e2e -v -s                      # all this machine can run
    CACTUS_E2E=1 pytest tests/e2e -m "e2e and not aws" -v -s        # without an AWS login
    CACTUS_E2E=1 CACTUS_E2E_MODEL=1 pytest tests/e2e -m model -v -s  # real model calls (a few tokens)

Markers (pyproject.toml): `aws` needs `aws sso login` on CACTUS_E2E_PROFILE
(default `default`) and the cactus role there; `network` needs the internet
beyond the image builds; `model` sends a small synthetic prompt to the model
and runs only with CACTUS_E2E_MODEL=1; `slow` waits many minutes (CloudTrail
delivery) and runs only with CACTUS_E2E_SLOW=1; `wsl`, `macos` and `linux` run only on
that platform (linux means native Linux, not WSL). Everything else a scenario
needs is skipped with a reason, never failed.

Sessions run against the real ~/.cactus, like the product does, and remove
their own session and workspace records afterwards.
"""

import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import pytest

from cactus.config import DEFAULT_ROLE_NAME, Config, Layout
from cactus.devcontainer import network_name, workspace_hash
from cactus.egress import outbound_network, proxy_name
from cactus.host import MACOS, WSL, detect_platform
from cactus.session import read_active

PROFILE = os.environ.get("CACTUS_E2E_PROFILE", "default")


def configured_role(profile: str) -> str:
    """The role your own config assumes for `profile` (role_name, roles:), as `cactus start` would."""
    try:
        return Config.load().role_for(profile)
    except ValueError:
        return DEFAULT_ROLE_NAME


ROLE_NAME = os.environ.get("CACTUS_E2E_ROLE") or configured_role(PROFILE)
CONTAINER_USER = "vscode"
PLATFORM = detect_platform()


# The unit tests' isolation (tests/conftest.py) undone: these scenarios drive the real product, which
# uses the real ~/.cactus (the Web UI server's token and pid file) and the host's own agent logins.
@pytest.fixture(autouse=True)
def api_token_file():
    return None


@pytest.fixture(autouse=True)
def api_pid_file():
    return None


@pytest.fixture(autouse=True)
def no_host_login():
    return None


def pytest_collection_modifyitems(config, items):
    """Platform markers and the model gate are decided once, here, with a reason."""
    native_linux = sys.platform.startswith("linux") and PLATFORM != WSL
    wanted = {"wsl": PLATFORM == WSL, "macos": PLATFORM == MACOS, "linux": native_linux}
    for item in items:
        for marker, here in wanted.items():
            if marker in item.keywords and not here:
                item.add_marker(pytest.mark.skip(reason=f"runs on {marker} only (this is {PLATFORM})"))
        if "model" in item.keywords and os.environ.get("CACTUS_E2E_MODEL") != "1":
            item.add_marker(pytest.mark.skip(reason="sends a prompt to the model: set CACTUS_E2E_MODEL=1"))
        if "aws_write" in item.keywords and os.environ.get("CACTUS_E2E_AWS_WRITE") != "1":
            item.add_marker(pytest.mark.skip(reason="changes IAM in the e2e account: set CACTUS_E2E_AWS_WRITE=1"))
        if "slow" in item.keywords and os.environ.get("CACTUS_E2E_SLOW") != "1":
            item.add_marker(pytest.mark.skip(reason="waits many minutes on CloudTrail: set CACTUS_E2E_SLOW=1"))


def run(cmd: list[str], timeout: int = 60, check: bool = True, **kwargs) -> subprocess.CompletedProcess:
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **kwargs)
    if check and result.returncode != 0:
        raise AssertionError(f"{' '.join(cmd)} failed ({result.returncode}):\n{result.stdout}\n{result.stderr}")
    return result


def wait_for(predicate, timeout: float, what: str, interval: float = 1.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError(f"timed out after {timeout}s waiting for {what}")


class Container:
    """docker exec helper bound to one container id."""

    def __init__(self, container_id: str):
        self.id = container_id

    def sh(self, script: str, check: bool = True, timeout: int = 60) -> subprocess.CompletedProcess:
        """Runs with the image's own PATH and the container's environment (proxy and git settings included)."""
        return run(["docker", "exec", "-u", CONTAINER_USER, self.id, "bash", "-c", script], timeout=timeout, check=check)

    def inspect(self) -> dict:
        return json.loads(run(["docker", "inspect", self.id]).stdout)[0]

    def confinement(self) -> tuple[int, bool]:
        """
        The capability bounding set and no_new_privs of the container's first
        process, as the kernel enforces them: engines report --cap-drop=ALL
        differently (Docker "ALL", podman the list it removed from its default).
        """
        status = self.sh("cat /proc/1/status").stdout
        fields = dict(line.split(":", 1) for line in status.splitlines() if ":" in line)
        return int(fields["CapBnd"].strip(), 16), fields["NoNewPrivs"].strip() == "1"


# What devcontainer.py adds back after --cap-drop=ALL: CHOWN, DAC_OVERRIDE,
# FOWNER, SETGID, SETUID, AUDIT_WRITE.
ALLOWED_CAPABILITIES = (1 << 0) | (1 << 1) | (1 << 3) | (1 << 6) | (1 << 7) | (1 << 29)


@pytest.fixture(scope="session")
def docker_env() -> dict:
    """Docker and the Dev Containers CLI: what every session scenario needs."""
    if os.environ.get("CACTUS_E2E") != "1":
        pytest.skip("set CACTUS_E2E=1 to run the end-to-end tests")
    if shutil.which("docker") is None or run(["docker", "info"], check=False).returncode != 0:
        pytest.skip("Docker is not reachable")
    # Full paths: on Windows these are .cmd files, found only with their extension.
    if shutil.which("devcontainer"):
        cli = [shutil.which("devcontainer")]
    elif shutil.which("npx"):
        cli = [shutil.which("npx"), "-y", "@devcontainers/cli"]
    else:
        pytest.skip("neither `devcontainer` nor `npx` is available")
    return {"cli": cli}


@pytest.fixture(scope="session")
def aws_env(docker_env) -> dict:
    """docker_env plus a valid login on the e2e profile."""
    if shutil.which("aws") is None:
        pytest.skip("the AWS CLI is not installed")
    identity = run(["aws", "sts", "get-caller-identity", "--profile", PROFILE, "--output", "json"], check=False)
    if identity.returncode != 0:
        pytest.skip(f"profile {PROFILE} has no valid session (run `aws sso login`): {identity.stderr.strip()}")
    return {**docker_env, "host_identity": json.loads(identity.stdout)}


def new_workspace(tmp_path_factory, name: str) -> Path:
    if os.name == "nt":
        # Not under pytest's directories: their mode 0o700 becomes, with Python 3.13 on Windows, an
        # inherited owner-only ACL, and files the container writes there (through Podman's machine)
        # are then unreadable to the user. A plain directory, as a user's workspace is.
        workspace = Path.home() / "cactus-e2e" / f"{name}-{secrets.token_hex(4)}"
        workspace.mkdir(parents=True)
    else:
        workspace = tmp_path_factory.mktemp(name)
    run(["git", "init", "-q", str(workspace)], check=False)  # exercises the .git read-only mounts
    (workspace / "README.md").write_text("e2e\n")
    return workspace


@contextmanager
def running_session(env: dict, workspace: Path, config_text: str, *start_args: str, up: bool = True) -> Iterator[dict]:
    """
    `cactus start --no-ide --yes` on `workspace` with `config_text` as its
    config file, then `devcontainer up` exactly as VS Code would; yields the
    session's state (the container among it) and tears everything down.

    `up=False` for an editor that attaches over SSH (Kiro): cactus starts the
    container itself, and a second `devcontainer up` would race it.
    """
    config_file = workspace.parent / f"{workspace.name}.yaml"
    config_file.write_text(config_text)
    layout, ws_hash = Layout(), workspace_hash(str(workspace))
    log = open(workspace.parent / f"{workspace.name}.log", "w+", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "cactus", "start", str(workspace), "--no-ide", "--yes", "--config", str(config_file),
         *start_args],
        stdin=subprocess.DEVNULL,  # no terminal: a permission request is denied, never blocks
        stdout=log, stderr=subprocess.STDOUT,
    )

    def log_text() -> str:
        log.seek(0)
        return log.read()

    state = {"workspace": workspace, "layout": layout, "ws_hash": ws_hash, "proc": proc, "log": log,
             "log_text": log_text, "session_id": None, "container": None, **env}
    try:
        wait_for(lambda: read_active(layout.active_file(ws_hash)) or proc.poll() is not None,
                 timeout=600, what="the session to come up (the first run builds images)")
        assert proc.poll() is None, f"cactus exited early:\n{log_text()}"
        state["session_id"] = read_active(layout.active_file(ws_hash))["session_id"]
        state["session_dir"] = layout.session_dir(state["session_id"])
        state["aws_dir"] = layout.aws_dir(state["session_id"])

        if up:
            started = run([*env["cli"], "up", "--workspace-folder", str(workspace)], timeout=1800, check=False)
            assert started.returncode == 0, f"devcontainer up failed:\n{started.stdout}\n{started.stderr}\n{log_text()}"
            result = json.loads(started.stdout.strip().splitlines()[-1])
            assert result["outcome"] == "success", result
            state["container"] = Container(result["containerId"])
        else:
            found = wait_for(lambda: run(["docker", "ps", "-q", "--filter", f"label=cactus.workspace={ws_hash}"],
                                         check=False).stdout.split() or proc.poll() is not None,
                             timeout=1800, what="cactus to start the container")
            assert proc.poll() is None, f"cactus exited early:\n{log_text()}"
            state["container"] = Container(found[0])
        yield state
    finally:
        if proc.poll() is None:
            run([sys.executable, "-m", "cactus", "stop", str(workspace)], timeout=120, check=False)
            try:
                proc.wait(timeout=60)
            except subprocess.TimeoutExpired:
                proc.kill()
        if state["container"]:
            run(["docker", "rm", "-f", state["container"].id], check=False)
        for command in (["rm", "-f", proxy_name(ws_hash)], ["network", "rm", outbound_network(ws_hash)],
                        ["network", "rm", network_name(ws_hash)]):
            run(["docker", *command], check=False)
        log.close()
        shutil.rmtree(layout.workspace_dir(ws_hash), ignore_errors=True)
        if state["session_id"]:  # keep the real base dir free of test sessions
            shutil.rmtree(layout.session_dir(state["session_id"]), ignore_errors=True)


def stop(state: dict) -> None:
    """`cactus stop` from another terminal, as a user would, and wait for the session process to end."""
    run([sys.executable, "-m", "cactus", "stop", str(state["workspace"])], timeout=120)
    state["proc"].wait(timeout=60)
