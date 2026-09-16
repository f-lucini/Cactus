"""
End-to-end test against the real environment.

It uses the real ~/.claude-session, the host profile `default` (which must have
a valid `aws sso login`), Docker, and the Dev Containers CLI to bring the
generated devcontainer.json up exactly as VS Code would. Every check then runs
through `docker exec`.

AWS usage is limited to what a session needs: `sts:GetCallerIdentity` and
`sts:AssumeRole` with the ReadOnlyAccess session policy (plus one denied
`sts:AssumeRole` attempt from inside the container). No resource is created
or modified. `claude-session report` is not exercised here: it needs
CloudTrail delivery time and an analyzer token.

Opt in with:

    CLAUDE_SESSION_E2E=1 pytest tests/e2e -m e2e -s

The first run downloads the Dev Containers CLI (npx) and the AWS CLI inside the
container; allow a few minutes.
"""

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from claude_session.config import Layout
from claude_session.devcontainer import AUTH_MOUNT, network_name, workspace_hash
from claude_session.credentials import AWS_MOUNT
from claude_session.session import load_metadata, read_active

pytestmark = pytest.mark.e2e

PROFILE = "default"
ROLE_NAME = "ClaudeCodeSession"
CONTAINER_USER = "vscode"
CONTAINER_PATH = "/home/vscode/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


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


def devcontainer_cli() -> list[str]:
    if shutil.which("devcontainer"):
        return ["devcontainer"]
    if shutil.which("npx"):
        return ["npx", "-y", "@devcontainers/cli"]
    pytest.skip("neither `devcontainer` nor `npx` is available")


@pytest.fixture(scope="module")
def environment():
    if os.environ.get("CLAUDE_SESSION_E2E") != "1":
        pytest.skip("set CLAUDE_SESSION_E2E=1 to run the end-to-end test")
    if sys.platform == "win32":
        pytest.skip("runs on Linux, WSL or macOS")
    if run(["docker", "info"], check=False).returncode != 0:
        pytest.skip("Docker is not reachable")
    identity = run(["aws", "sts", "get-caller-identity", "--profile", PROFILE, "--output", "json"], check=False)
    if identity.returncode != 0:
        pytest.skip(f"profile {PROFILE} has no valid session (run `aws sso login`): {identity.stderr.strip()}")
    return {"cli": devcontainer_cli(), "host_identity": json.loads(identity.stdout)}


class Container:
    """docker exec helper bound to one container id."""

    def __init__(self, container_id: str):
        self.id = container_id

    def sh(self, script: str, check: bool = True, timeout: int = 60) -> subprocess.CompletedProcess:
        return run(
            ["docker", "exec", "-u", CONTAINER_USER, "-e", f"PATH={CONTAINER_PATH}", self.id, "bash", "-c", script],
            timeout=timeout,
            check=check,
        )

    def inspect(self) -> dict:
        return json.loads(run(["docker", "inspect", self.id]).stdout)[0]


@pytest.fixture(scope="module")
def session(environment, tmp_path_factory):
    """
    Start a real session on a temporary workspace, bring the devcontainer up,
    yield everything the tests need, then stop and clean up.
    """
    workspace = tmp_path_factory.mktemp("e2e-workspace")
    run(["git", "init", "-q", str(workspace)], check=False)  # exercise the .git read-only mounts if git exists
    (workspace / "README.md").write_text("e2e\n")

    config_file = workspace.parent / "claude-session.yaml"
    # Renew almost immediately and then every tick, so rotation is observable.
    config_file.write_text(f"source_profile: {PROFILE}\nrole_name: {ROLE_NAME}\ndebug_renewal_seconds: 3590\n")

    layout = Layout()
    ws_hash = workspace_hash(str(workspace))
    log = open(workspace.parent / "claude-session.log", "w+", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "claude_session", "start", str(workspace), "--no-ide", "--yes", "--config", str(config_file),
         "--task", "e2e test"],
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    container: Container = None
    state = {
        "workspace": workspace, "layout": layout, "ws_hash": ws_hash, "proc": proc, "log": log,
        "host_identity": environment["host_identity"], "session_id": None,
    }

    try:
        def log_text() -> str:
            log.seek(0)
            return log.read()

        wait_for(
            lambda: read_active(layout.active_file(ws_hash)) or proc.poll() is not None,
            timeout=90, what="the session to come up",
        )
        assert proc.poll() is None, f"claude-session exited early:\n{log_text()}"
        state["session_id"] = read_active(layout.active_file(ws_hash))["session_id"]
        state["aws_dir"] = layout.aws_dir(state["session_id"])
        assert (state["aws_dir"] / f"{PROFILE}.json").exists()

        up = run(
            [*environment["cli"], "up", "--workspace-folder", str(workspace)],
            timeout=900, check=False,
        )
        assert up.returncode == 0, f"devcontainer up failed:\n{up.stdout}\n{up.stderr}"
        result = json.loads(up.stdout.strip().splitlines()[-1])
        assert result["outcome"] == "success", result
        container = Container(result["containerId"])
        state["container"] = container
        # postStartCommand (AWS CLI install) may still be running; wait for the binary.
        wait_for(lambda: container.sh("command -v aws", check=False).returncode == 0, timeout=300, what="aws cli")

        yield state
    finally:
        if proc.poll() is None:
            run([sys.executable, "-m", "claude_session", "stop", str(workspace)], timeout=90, check=False)
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
        if container:
            run(["docker", "rm", "-f", container.id], check=False)
        run(["docker", "network", "rm", network_name(ws_hash)], check=False)
        log.close()
        shutil.rmtree(layout.workspace_dir(ws_hash), ignore_errors=True)
        if state["session_id"]:  # keep the real base dir free of test sessions
            shutil.rmtree(layout.session_dir(state["session_id"]), ignore_errors=True)


class TestCredentialsInsideContainer:
    def test_identity_is_the_session_role(self, session):
        identity = json.loads(session["container"].sh("aws sts get-caller-identity --output json").stdout)
        session_hex = session["session_id"].removeprefix("claude-")
        assert identity["Account"] == session["host_identity"]["Account"]
        assert f":assumed-role/{ROLE_NAME}/claude-" in identity["Arn"]
        assert identity["Arn"].endswith(f"-{session_hex}"), identity["Arn"]

    def test_metadata_records_the_resolved_policy(self, session):
        meta = load_metadata(session["layout"].session_dir(session["session_id"]))
        policy = meta.session_policies[PROFILE]
        assert policy["managed"] == ["arn:aws:iam::aws:policy/ReadOnlyAccess"]
        assert policy["inline"]["Statement"][-1]["Sid"] == "ClaudeSessionDenyAssumeRole"
        assert meta.access_keys[PROFILE][0] == meta.access_key_ids[0]

    def test_role_assumption_is_denied_inside(self, session):
        """The inline session deny (I4) and the role deny both block sts:AssumeRole."""
        account = session["host_identity"]["Account"]
        result = session["container"].sh(
            f"aws sts assume-role --role-arn arn:aws:iam::{account}:role/{ROLE_NAME} --role-session-name claude-hop",
            check=False,
        )
        assert result.returncode != 0
        assert "AccessDenied" in result.stderr

    def test_only_the_session_profile_is_visible(self, session):
        profiles = session["container"].sh("aws configure list-profiles").stdout.split()
        assert profiles == ["default"]

    def test_no_host_aws_files(self, session):
        """Nothing from the host ~/.aws reaches the container. (The CLI creates ~/.aws/cli/cache itself.)"""
        for path in ("~/.aws/config", "~/.aws/credentials", "~/.aws/sso"):
            assert session["container"].sh(f"test ! -e {path} && echo ok").stdout.strip() == "ok", path

    def test_environment(self, session):
        env = dict(line.split("=", 1) for line in session["container"].sh("env").stdout.splitlines() if "=" in line)
        assert env["AWS_CONFIG_FILE"] == f"{AWS_MOUNT}/config"
        assert env["AWS_SHARED_CREDENTIALS_FILE"] == "/dev/null"
        assert env["AWS_EC2_METADATA_DISABLED"] == "true"
        assert env["CLAUDE_CONFIG_DIR"] == "/home/vscode/.claude"
        assert env["NPM_CONFIG_IGNORE_SCRIPTS"] == "true"

    def test_credential_file_matches_host(self, session):
        host = json.loads((session["aws_dir"] / f"{PROFILE}.json").read_text())
        inside = json.loads(session["container"].sh(f"cat {AWS_MOUNT}/{PROFILE}.json").stdout)
        assert inside["AccessKeyId"] == host["AccessKeyId"]

    def test_rotation_delivers_a_new_key_that_works(self, session):
        session_dir = session["layout"].session_dir(session["session_id"])

        def renewed():
            meta = load_metadata(session_dir)
            return meta and len(meta.access_key_ids) >= 2 and meta

        meta = wait_for(renewed, timeout=120, what="a second AccessKeyId in meta.json", interval=2)
        latest = meta.access_key_ids[-1]
        wait_for(
            lambda: json.loads((session["aws_dir"] / f"{PROFILE}.json").read_text())["AccessKeyId"] == latest,
            timeout=30, what="credential file to carry the new key",
        )
        inside = json.loads(session["container"].sh(f"cat {AWS_MOUNT}/{PROFILE}.json").stdout)
        assert inside["AccessKeyId"] == latest
        identity = json.loads(session["container"].sh("aws sts get-caller-identity --output json").stdout)
        assert f":assumed-role/{ROLE_NAME}/" in identity["Arn"]


class TestConfinement:
    def test_credential_mount_is_read_only(self, session):
        result = session["container"].sh(f"touch {AWS_MOUNT}/x", check=False)
        assert result.returncode != 0
        assert "Read-only file system" in result.stderr

    def test_devcontainer_dir_is_read_only(self, session):
        name = session["workspace"].name
        result = session["container"].sh(f"touch /workspaces/{name}/.devcontainer/x", check=False)
        assert result.returncode != 0
        assert "Read-only file system" in result.stderr

    def test_git_config_and_hooks_are_read_only(self, session):
        if not (session["workspace"] / ".git").is_dir():
            pytest.skip("git not available on the host")
        name = session["workspace"].name
        for path in (".git/config", ".git/hooks/pre-commit"):
            result = session["container"].sh(f"echo x >> /workspaces/{name}/{path}", check=False)
            assert result.returncode != 0, path
            assert "Read-only file system" in result.stderr, path

    def test_workspace_is_writable(self, session):
        name = session["workspace"].name
        session["container"].sh(f"echo hi > /workspaces/{name}/from-container.txt")
        assert (session["workspace"] / "from-container.txt").read_text() == "hi\n"

    def test_login_token_is_a_symlink_into_the_shared_mount(self, session):
        target = session["container"].sh("readlink ~/.claude/.credentials.json").stdout.strip()
        assert target == f"{AUTH_MOUNT}/.credentials.json"

    def test_sudo_is_not_possible(self, session):
        """no-new-privileges blocks setuid, so root is out of reach even with passwordless sudo."""
        assert session["container"].sh("sudo -n true", check=False).returncode != 0

    def test_docker_hardening_and_labels(self, session):
        info = session["container"].inspect()
        host_config = info["HostConfig"]
        assert "ALL" in host_config["CapDrop"]
        assert any("no-new-privileges" in opt for opt in host_config["SecurityOpt"])
        assert host_config["NetworkMode"] == network_name(session["ws_hash"])
        assert not host_config["Privileged"]
        assert info["Config"]["Labels"]["devcontainer.local_folder"] == str(session["workspace"])
        assert not any("docker.sock" in m["Source"] for m in info["Mounts"])
        assert not any(m["Source"].endswith("/.aws") for m in info["Mounts"])

    def test_effective_capabilities_are_minimal(self, session):
        cap_eff = session["container"].sh("grep CapEff /proc/self/status").stdout.split()[-1]
        # CHOWN(0) DAC_OVERRIDE(1) FOWNER(3) SETGID(6) SETUID(7) AUDIT_WRITE(29) as a bounding set;
        # the exec'd process must not carry anything else.
        allowed = (1 << 0) | (1 << 1) | (1 << 3) | (1 << 6) | (1 << 7) | (1 << 29)
        assert int(cap_eff, 16) & ~allowed == 0, cap_eff


class TestStop:
    def test_stop_removes_every_trace(self, session):
        """Runs last: after this the session is gone."""
        layout, ws_hash, workspace, proc = session["layout"], session["ws_hash"], session["workspace"], session["proc"]

        run([sys.executable, "-m", "claude_session", "stop", str(workspace)], timeout=120)
        proc.wait(timeout=60)

        assert proc.returncode == 0
        assert not session["aws_dir"].exists()
        assert not layout.active_file(ws_hash).exists()
        containers = run(["docker", "ps", "-aq", "--filter", f"label=devcontainer.local_folder={workspace}"]).stdout
        assert containers.strip() == ""
        assert run(["docker", "network", "inspect", network_name(ws_hash)], check=False).returncode != 0
        meta = load_metadata(layout.session_dir(session["session_id"]))
        assert meta.end_time is not None
        assert len(meta.access_key_ids) >= 2
        assert meta.task_description == "e2e test"
