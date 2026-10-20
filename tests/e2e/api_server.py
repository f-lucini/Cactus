"""
The Web UI's server, for real, in the end-to-end scenarios that drive a
session through the API.

The server is started as `cactus-ui` starts it (the launcher, in the
background, on a port of its own, no browser, no desktop shortcut), signed in
with the token it writes to ~/.cactus/api-token, and driven with the HTTP and
WebSocket calls the Web UI and the VS Code extension make. Sessions start
without an editor (`launch_ide: false`), the Dev Containers way (`attach:
dev-container`); their container comes up with the Dev Containers CLI,
exactly as in `running_session` (conftest.py). The agent's
side is played with `cactus-perm` in the container, the user's side with the
API, and the effect is checked with the AWS CLI in the container.

Like the product, the server uses the real ~/.cactus: its token, its pid file
and log (api.log), the session and workspace records (removed afterwards). A
Cactus server already running on this machine is left alone and the scenarios
skip: a second one would replace the token the first signs its pages in with.

Needs the `ui` extra (FastAPI, uvicorn, websockets) and httpx (`dev`):
pip install -e '.[dev,ui]'.
"""

import configparser
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

import pytest

httpx = pytest.importorskip("httpx", reason="the API scenarios need httpx: pip install -e '.[dev,ui]'")
pytest.importorskip("fastapi", reason="the API scenarios need the ui extra: pip install -e '.[dev,ui]'")
ws_client = pytest.importorskip("websockets.sync.client", reason="the API scenarios need websockets (the ui extra)")

from cactus.config import Layout  # noqa: E402 (after the importorskip above)
from cactus.credentials import AWS_MOUNT  # noqa: E402 (after the importorskip above)
from cactus.devcontainer import network_name, workspace_hash  # noqa: E402 (after the importorskip above)
from cactus.egress import outbound_network, proxy_name  # noqa: E402 (after the importorskip above)
from cactus.revoke import REVOKE_POLICY_NAME, statement_id  # noqa: E402 (after the importorskip above)
from cactus.session import session_role_name  # noqa: E402 (after the importorskip above)

from .conftest import CONTAINER_USER, PROFILE, Container, run, wait_for  # noqa: E402 (after the importorskip above)

READ_ONLY = "arn:aws:iam::aws:policy/ReadOnlyAccess"
LIVE = ("starting", "running", "stopping")

# Probes: EC2 calls run with --dry-run, which create nothing. EC2 checks the
# permission and answers DryRunOperation when the call would be allowed,
# UnauthorizedOperation when it would not. None of these is in ReadOnlyAccess,
# and none needs an existing resource.
CREATE_VPC = "ec2 create-vpc --cidr-block 10.99.0.0/16"
CREATE_INTERNET_GATEWAY = "ec2 create-internet-gateway"
CREATE_KEY_PAIR = "ec2 create-key-pair --key-name cactus-e2e-dry-run"
ALLOCATE_ADDRESS = "ec2 allocate-address --domain vpc"
CREATE_DHCP_OPTIONS = "ec2 create-dhcp-options --dhcp-configurations Key=domain-name,Values=example.com"

AWS_WRITE = os.environ.get("CACTUS_E2E_AWS_WRITE") == "1"


def aws_write(test: Callable) -> Callable:
    """
    For the scenarios that change IAM: taking a grant back and revoking a
    session's credentials put an inline policy, CactusRevokedSessions, on the
    cactus role (revoke.py). The AWS scenarios otherwise only call STS and
    read-only APIs, so these run only with CACTUS_E2E_AWS_WRITE=1, and the
    entries they cause are removed afterwards (forget_revocations).
    """
    skip = pytest.mark.skipif(not AWS_WRITE, reason="changes IAM (an inline policy on the cactus role): "
                                                    "set CACTUS_E2E_AWS_WRITE=1")
    return pytest.mark.aws_write(skip(test))


def server_log(lines: int = 40) -> str:
    """The end of the background server's log (~/.cactus/api.log): the session threads print there."""
    from api.launcher import log_tail

    return log_tail(lines)


def free_ports(count: int) -> list[int]:
    """Ports nothing listens on now, held open together so they differ from each other."""
    sockets = [socket.socket(socket.AF_INET, socket.SOCK_STREAM) for _ in range(count)]
    try:
        for sock in sockets:
            sock.bind(("127.0.0.1", 0))
        return [sock.getsockname()[1] for sock in sockets]
    finally:
        for sock in sockets:
            sock.close()


class Events:
    """
    The /api/ws event stream, read as the VS Code extension reads it: the
    token in the Authorization header, no Origin (not a browser). The client
    queues what arrives while nobody waits, so an event is never missed
    between two waits.
    """

    def __init__(self, port: int, token: str):
        self.ws = ws_client.connect(f"ws://127.0.0.1:{port}/api/ws",
                                    additional_headers={"Authorization": f"Bearer {token}"}, open_timeout=15)

    def wait(self, kind: str, match: Callable[[dict], bool] = lambda data: True, timeout: float = 60) -> dict:
        """The next event of type `kind` whose data `match`es; the others are skipped."""
        deadline, seen = time.time() + timeout, []
        while time.time() < deadline:
            try:
                message = json.loads(self.ws.recv(timeout=max(0.1, deadline - time.time())))
            except TimeoutError:
                break
            seen.append(message.get("type"))
            if message.get("type") == kind and match(message.get("data") or {}):
                return message
        raise AssertionError(f"no matching {kind} event in {timeout}s; received: {seen}")

    def __enter__(self) -> "Events":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.ws.close()


class ApiServer:
    """One running server: its API port, its token, and the calls the scenarios make."""

    def __init__(self, port: int, token: str):
        self.port, self.token = port, token
        # Generous: stopping a session joins its thread (container removal included).
        self.client = httpx.Client(base_url=f"http://127.0.0.1:{port}/api",
                                   headers={"Authorization": f"Bearer {token}"}, timeout=180)

    def call(self, method: str, path: str, body: Any = None, expect: tuple[int, ...] = (200,)) -> Any:
        response = self.client.request(method, path, json=body)
        assert response.status_code in expect, (
            f"{method} {path}: {response.status_code} {response.text}\nEnd of the server log:\n{server_log()}")
        return response.json() if response.content else None

    def session(self, session_id: str) -> dict:
        return self.call("GET", f"/sessions/{session_id}")

    def events(self) -> Events:
        return Events(self.port, self.token)


@contextmanager
def api_server(extra_env: Optional[dict[str, str]] = None) -> Iterator[ApiServer]:
    """
    `cactus-ui --no-browser` on a free port, the Web UI on another one
    (CACTUS_UI_PORT), with `extra_env` on top of this environment; stopped
    with `cactus-ui --stop`, which asks the server to stop its sessions first.
    """
    from api import launcher

    running = launcher.get_running_pid()
    if running:
        pytest.skip(f"a Cactus server is already running (pid {running}); these scenarios start their own, "
                    f"which would replace its token: stop it with `cactus-ui --stop`")
    port, ui_port = free_ports(2)
    env = {**os.environ, "CACTUS_UI_PORT": str(ui_port), **(extra_env or {})}
    command = [sys.executable, "-m", "api.launcher", "--port", str(port)]
    server = None
    try:
        started = run([*command, "--no-browser", "--no-auto-shortcut"], timeout=90, check=False, env=env)
        assert started.returncode == 0, f"cactus-ui did not start:\n{started.stdout}\n{started.stderr}\n{server_log()}"
        # As the extension does: the token is sent only to a server that proves it holds it.
        token = launcher.verified_token(port)
        assert token, f"the server on port {port} did not prove it holds the API token"
        server = ApiServer(port, token)
        assert server.call("GET", "/health")["authenticated"]
        yield server
    finally:
        if server:
            server.client.close()
        run([*command, "--stop"], timeout=180, check=False, env=env)


def allow(action: str, resource: str = "*") -> dict:
    """A statement as the agent writes it."""
    return {"Effect": "Allow", "Action": action, "Resource": resource}


def granted(request_id: str, action: str, index: int = 0) -> dict:
    """The same statement as the host keeps it (permissions.parse_statements): lists, and a Sid tied to the request."""
    return {"Sid": f"Grant{request_id}" + (f"S{index}" if index else ""), "Effect": "Allow",
            "Action": [action], "Resource": ["*"]}


def request_for(statements: list[dict], profile: Optional[str] = None) -> dict:
    """A permission request as the managed instructions tell the agent to write it."""
    return {**({"profile": profile} if profile else {}), "reason": "cactus e2e: exercise the permission flow",
            "statements": statements, "expected_calls": ["aws ec2 ... --dry-run"]}


# The credentials of a file kept by save_credentials, as environment variables:
# printed by Python in the container, so the secret never crosses `docker exec`.
_SAVED_ENV = ('import json, shlex, sys; c = json.load(open(sys.argv[1])); '
              'print("; ".join("export " + k + "=" + shlex.quote(c[v]) for k, v in ('
              '("AWS_ACCESS_KEY_ID", "AccessKeyId"), ("AWS_SECRET_ACCESS_KEY", "SecretAccessKey"), '
              '("AWS_SESSION_TOKEN", "SessionToken"))))')


class ApiSession:
    """
    Sessions started through the API on one workspace (a restart adds one),
    the current one's container, and what the scenarios do with them.
    """

    def __init__(self, server: ApiServer, env: dict, workspace: Path):
        self.server, self.env = server, env
        self.workspace = workspace.resolve()  # what the API records (macOS: /var is /private/var)
        self.layout = Layout()
        self.ws_hash = workspace_hash(str(self.workspace))
        self.session_ids: list[str] = []
        self.session_id: Optional[str] = None
        self.container: Optional[Container] = None
        self.regions: dict[str, str] = {}
        self.roles: dict[str, str] = {}  # profile -> role name
        # Set by the aws_write scenarios before they act: the teardown then
        # removes what they left on the role.
        self.wrote_iam = False

    # --- lifecycle ---------------------------------------------------------

    def start(self, **fields: Any) -> dict:
        """POST /sessions as the Web UI's Start form does, without an editor and without the selected organization."""
        body = {"workspace": str(self.workspace), "launch_ide": False, "attach": "dev-container", "org": "", **fields}
        return self._came_up(self.server.call("POST", "/sessions", body, expect=(202,)))

    def restart(self) -> dict:
        """POST /sessions/{id}/restart: the same options again, on the same workspace."""
        return self._came_up(self.server.call("POST", f"/sessions/{self.session_id}/restart", expect=(202,)))

    def _came_up(self, answer: dict) -> dict:
        self.session_id = answer["session_id"]
        self.session_ids.append(self.session_id)
        self.container = None
        detail = wait_for(self._running, timeout=1800, interval=2,
                          what=f"session {self.session_id} to run (the first start builds the images)")
        self.regions = {p["name"]: p["region"] for p in detail["profiles"]}
        self.roles = {p["name"]: p["role_arn"].rsplit("/", 1)[-1] for p in detail["profiles"]}
        self.container = devcontainer_up(self.env, self.workspace)
        return answer

    def _running(self) -> Optional[dict]:
        detail = self.detail()
        if detail["status"] in ("error", "stopped"):
            raise AssertionError(f"session {self.session_id} did not start: {detail.get('error')}\n{server_log()}")
        return detail if detail["status"] == "running" else None

    def stop(self) -> dict:
        """DELETE /sessions/{id}, then until the session has finished stopping."""
        self.server.call("DELETE", f"/sessions/{self.session_id}", expect=(204,))
        return wait_for(lambda: self._finished(self.session_id), timeout=180, what="the session to stop")

    def _finished(self, session_id: str) -> Optional[dict]:
        detail = self.server.session(session_id)
        return detail if detail["status"] not in LIVE else None

    def detail(self) -> dict:
        return self.server.session(self.session_id)

    def assert_torn_down(self, session_id: str) -> None:
        """What a stop must leave behind: no container, no network, no credential file, no active session."""
        containers = run(["docker", "ps", "-aq", "--filter", f"label=devcontainer.local_folder={self.workspace}"]).stdout
        assert containers.strip() == "", f"containers left: {containers}"
        assert run(["docker", "network", "inspect", network_name(self.ws_hash)], check=False).returncode != 0
        assert not self.layout.aws_dir(session_id).exists()
        assert not self.layout.active_file(self.ws_hash).exists()

    def tear_down(self) -> None:
        """Everything the sessions left, as running_session does, whatever state the scenarios ended in."""
        for session_id in self.session_ids:
            try:
                self.server.call("DELETE", f"/sessions/{session_id}", expect=(204, 404))
                wait_for(lambda session_id=session_id: self._finished(session_id), timeout=180, what=f"session {session_id} to stop")
            except Exception as e:  # the cleanup below still runs; the server's own stop is the last resort
                print(f"cleanup: session {session_id}: {e!r}")
        end_scheduled_scans(self.session_ids)
        if self.wrote_iam:
            for profile, role in self.roles.items():
                try:
                    forget_revocations(profile, role, self.session_ids)
                except Exception as e:  # said loudly: the role keeps entries that expire within the hour
                    print(f"cleanup: could not remove this run's entries from {REVOKE_POLICY_NAME} on {role}: {e!r}")
        found = run(["docker", "ps", "-aq", "--filter", f"label=devcontainer.local_folder={self.workspace}"],
                    check=False).stdout.split()
        for container_id in found:
            run(["docker", "rm", "-f", container_id], check=False)
        for command in (["rm", "-f", proxy_name(self.ws_hash)], ["network", "rm", outbound_network(self.ws_hash)],
                        ["network", "rm", network_name(self.ws_hash)]):
            run(["docker", *command], check=False)
        for session_id in self.session_ids:  # keep the real base dir free of test sessions
            shutil.rmtree(self.layout.session_dir(session_id), ignore_errors=True)
        shutil.rmtree(self.layout.workspace_dir(self.ws_hash), ignore_errors=True)  # saved grants included

    # --- AWS in the container ----------------------------------------------

    @property
    def aws_dir(self) -> Path:
        return self.layout.aws_dir(self.session_id)

    def aws(self, profile: str, args: str, check: bool = False) -> subprocess.CompletedProcess:
        """The AWS CLI in the container on a session profile (no region in the container's config: given here)."""
        return self.container.sh(f"aws {args} --profile {profile} --region {self.regions[profile]}",
                                 check=check, timeout=120)

    def identity(self, profile: str) -> dict:
        return json.loads(self.aws(profile, "sts get-caller-identity --output json", check=True).stdout)

    def save_credentials(self, profile: str) -> str:
        """A copy of the credentials the container holds now, kept in the container's /tmp; its path."""
        path = f"/tmp/cactus-e2e-{profile}-{secrets.token_hex(4)}.json"
        self.container.sh(f"cp {AWS_MOUNT}/{profile}.json {path}")
        return path

    def aws_saved(self, saved: str, profile: str, args: str) -> subprocess.CompletedProcess:
        """The AWS CLI with credentials kept by save_credentials, not the session's current ones."""
        script = (f"eval \"$(python3 -c '{_SAVED_ENV}' {saved})\"; unset AWS_PROFILE; "
                  f"aws {args} --region {self.regions[profile]}")
        return self.container.sh(script, check=False, timeout=120)

    def dry_run(self, profile: str, command: str, saved: Optional[str] = None) -> str:
        """`allowed` or `refused`, as EC2 answers the call with --dry-run; any other answer fails the test."""
        args = f"{command} --dry-run"
        result = self.aws_saved(saved, profile, args) if saved else self.aws(profile, args)
        if "DryRunOperation" in result.stderr:
            return "allowed"
        if "UnauthorizedOperation" in result.stderr:
            return "refused"
        raise AssertionError(f"unexpected answer to `aws {args}` ({result.returncode}):\n{result.stdout}\n{result.stderr}")

    def key_on_host(self, profile: str) -> str:
        return json.loads((self.aws_dir / f"{profile}.json").read_text())["AccessKeyId"]

    def key_inside(self, profile: str) -> str:
        return json.loads(self.container.sh(f"cat {AWS_MOUNT}/{profile}.json").stdout)["AccessKeyId"]

    # --- permission requests -----------------------------------------------

    def send(self, request: dict) -> str:
        """`cactus-perm request` in the container, the request on stdin; its id."""
        result = run(["docker", "exec", "-i", "-u", CONTAINER_USER, self.container.id, "cactus-perm", "request"],
                     input=json.dumps(request), timeout=30)
        request_id = result.stdout.strip()
        assert request_id.isdigit(), result
        return request_id

    def answer_of(self, request_id: str) -> dict:
        """`cactus-perm wait` in the container: the answer as the agent reads it."""
        answer = json.loads(self.container.sh(f"cactus-perm wait {request_id}", timeout=90).stdout)
        assert answer["status"] != "pending", answer
        return answer

    def pending(self, request_id: str, settled: bool = True) -> dict:
        """The request as GET /permissions lists it; with `settled`, once its Access Analyzer checks are done."""
        def listed() -> Optional[dict]:
            found = next((p for p in self.server.call("GET", f"/sessions/{self.session_id}/permissions")
                          if p["id"] == request_id), None)
            return found if found and not (settled and found["analysis"].get("status") == "running") else None
        return wait_for(listed, timeout=180, interval=1, what=f"request {request_id} in the pending list")

    def respond(self, request_id: str, action: str, edited: Optional[list[dict]] = None) -> None:
        body: dict[str, Any] = {"action": action}
        if edited is not None:
            body["edited_statements"] = edited
        self.server.call("POST", f"/sessions/{self.session_id}/permissions/{request_id}", body, expect=(204,))

    def grant(self, statements: list[dict], action: str = "approve", profile: Optional[str] = None,
              edited: Optional[list[dict]] = None) -> tuple[str, dict]:
        """The agent asks, the user answers through the API, the agent reads the answer: (request id, answer)."""
        request_id = self.send(request_for(statements, profile))
        info = self.pending(request_id)
        assert info["profile"] == (profile or next(iter(self.regions))), info
        self.respond(request_id, action, edited)
        return request_id, self.answer_of(request_id)

    def granted_permissions(self) -> dict[str, dict]:
        return {g["id"]: g for g in self.detail()["granted_permissions"]}

    def log_entry(self, request_id: str) -> dict:
        """The last entry for a request in the session's permission-requests.jsonl."""
        lines = self.layout.permission_log(self.session_id).read_text(encoding="utf-8").splitlines()
        entries = [json.loads(line) for line in lines if line.strip()]
        return [e for e in entries if e.get("id") == request_id][-1]

    def grants_file(self, profile: str) -> Path:
        return self.layout.workspace_policy_file(self.ws_hash, profile)


@contextmanager
def api_session(server: ApiServer, env: dict, workspace: Path) -> Iterator[ApiSession]:
    session = ApiSession(server, env, workspace)
    try:
        yield session
    finally:
        session.tear_down()


def devcontainer_up(env: dict, workspace: Path) -> Container:
    """`devcontainer up` as VS Code would (and as running_session does): the API starts sessions without an editor."""
    started = run([*env["cli"], "up", "--workspace-folder", str(workspace)], timeout=1800, check=False)
    assert started.returncode == 0, f"devcontainer up failed:\n{started.stdout}\n{started.stderr}\n{server_log()}"
    result = json.loads(started.stdout.strip().splitlines()[-1])
    assert result["outcome"] == "success", result
    return Container(result["containerId"])


def end_scheduled_scans(session_ids: list[str]) -> None:
    """
    With analysis.auto_minutes, a stop schedules `cactus scan <id>` in a
    detached process that sleeps first (Session._schedule_auto_report). It is
    ended here, so no CloudTrail lookup or model call outlives the scenario.
    """
    if not session_ids:
        return
    for line in run(["ps", "-eo", "pid=,args="], check=False).stdout.splitlines():
        pid, _, args = line.strip().partition(" ")
        if pid.isdigit() and int(pid) != os.getpid() and any(f"scan {sid}" in args for sid in session_ids):
            try:
                os.kill(int(pid), signal.SIGTERM)
            except OSError:
                pass


def forget_revocations(profile: str, role_name: str, session_ids: list[str]) -> None:
    """
    Take these sessions' entries out of the role's CactusRevokedSessions, and
    the policy itself when nothing else is left. The product keeps an entry
    until it can no longer match (an hour) and the next start prunes it; a
    test run should not leave its mark on a shared role for that long. Host
    credentials, as the product uses (revoke.py); other entries are kept.
    """
    import boto3
    from botocore.exceptions import ClientError

    iam = boto3.Session(profile_name=profile).client("iam")
    ours = {statement_id(session_role_name(session_id)) for session_id in session_ids}
    try:
        document = iam.get_role_policy(RoleName=role_name, PolicyName=REVOKE_POLICY_NAME)["PolicyDocument"]
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") == "NoSuchEntity":
            return
        raise
    if isinstance(document, str):
        document = json.loads(document)
    statements = document.get("Statement") or []
    statements = [statements] if isinstance(statements, dict) else statements
    kept = [s for s in statements if s.get("Sid") not in ours]
    if len(kept) == len(statements):
        return
    if kept:
        iam.put_role_policy(RoleName=role_name, PolicyName=REVOKE_POLICY_NAME,
                            PolicyDocument=json.dumps({"Version": "2012-10-17", "Statement": kept}, separators=(",", ":")))
    else:
        iam.delete_role_policy(RoleName=role_name, PolicyName=REVOKE_POLICY_NAME)


def profile_copy(directory: Path, new_name: str) -> dict[str, str]:
    """
    Copies of this machine's AWS config and shared credentials files in
    `directory`, with the e2e profile's sections also under `new_name`, as
    AWS_CONFIG_FILE / AWS_SHARED_CREDENTIALS_FILE for a process: ~/.aws is
    never edited. Whatever the profile is (SSO, a role, keys with a session
    token), its section is copied as it is. Skips when neither file has it.
    """
    home = Path.home() / ".aws"
    sources = {"AWS_CONFIG_FILE": Path(os.environ.get("AWS_CONFIG_FILE") or home / "config"),
               "AWS_SHARED_CREDENTIALS_FILE": Path(os.environ.get("AWS_SHARED_CREDENTIALS_FILE") or home / "credentials")}
    env, copied = {}, False
    for variable, source in sources.items():
        in_config = variable == "AWS_CONFIG_FILE"
        old = f"profile {PROFILE}" if in_config and PROFILE != "default" else PROFILE
        new = f"profile {new_name}" if in_config else new_name
        parser = configparser.RawConfigParser()  # raw: no '%' interpolation in values
        parser.optionxform = str  # keys as written
        try:
            if source.is_file():
                parser.read(source, encoding="utf-8")
        except configparser.Error as e:
            pytest.skip(f"cannot read {source} to copy profile {PROFILE}: {e}")
        if parser.has_section(old):
            parser.remove_section(new)  # a profile of that name already there is replaced, in the copy only
            parser.add_section(new)
            for key in parser.options(old):
                parser.set(new, key, parser.get(old, key, raw=True))
            copied = True
        target = directory / f"{'config' if in_config else 'credentials'}"
        # 0600 from the start: the credentials file may hold a session token.
        with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            parser.write(f)
        env[variable] = str(target)
    if not copied:
        pytest.skip(f"profile {PROFILE} is in neither {sources['AWS_CONFIG_FILE']} nor "
                    f"{sources['AWS_SHARED_CREDENTIALS_FILE']}: the second profile is made by copying its section")
    return env
