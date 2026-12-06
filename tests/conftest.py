"""Shared fixtures."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import boto3
import pytest
from botocore.stub import Stubber

from cactus import session as session_module
from cactus.config import Layout


@pytest.fixture
def layout(tmp_path) -> Layout:
    """A throwaway ~/.cactus."""
    return Layout(tmp_path / ".cactus")


@pytest.fixture(autouse=True)
def no_host_login(monkeypatch, tmp_path):
    """
    The host's own agent login (`~/.claude/.credentials.json`,
    `~/.codex/auth.json`, Kiro's `~/.aws/sso/cache/kiro-auth-token.json`) is
    a candidate for the shared login: point the
    lookup at an empty directory under tmp so the developer's real login never
    reaches a test layout, nor is written back to. No test asks Anthropic
    whose a token is (login.token_account).
    """
    from cactus import login

    monkeypatch.setattr(login, "host_login_paths",
                        lambda agent=login.CLAUDE_CODE: [tmp_path / f"host-{agent.host_home.lstrip('.')}" / agent.login_file])
    monkeypatch.setattr(login, "token_account", lambda token, timeout=0: None)
    monkeypatch.setattr(login, "codex_identity", lambda token, timeout=0: None)


@pytest.fixture(autouse=True)
def no_update_check(monkeypatch):
    """No test asks GitHub for releases: `cactus start` would, in the background, from a clone of it."""
    from cactus import updates

    def offline(repo):
        raise OSError("no network in unit tests")

    monkeypatch.setattr(updates, "fetch", offline)
    monkeypatch.setattr(updates, "check_in_background", lambda config, layout=None: None)


@pytest.fixture(autouse=True)
def no_schedule_runner(monkeypatch):
    """
    The Web UI server's lifespan starts the schedule's runner, which reads the developer's own config and, with
    channel.commands, their cactus chat: never in a test (test_schedule.py runs it on its own).
    """
    try:
        from api import schedule_runner
    except ImportError:  # the UI's extras are not installed
        return
    monkeypatch.setattr(schedule_runner, "start", lambda layout: True)


@pytest.fixture(autouse=True)
def no_host_git_identity(monkeypatch):
    """The developer's own ~/.gitconfig must not reach a test session (gitaccess.host_identity)."""
    from cactus import gitaccess

    monkeypatch.setattr(gitaccess, "host_identity", lambda run=None: (None, None))


@pytest.fixture(autouse=True)
def no_host_active_org(monkeypatch, tmp_path):
    """
    The organization selected on the developer's machine must not leak into
    tests. Tests that point Path.home() somewhere else keep their own.
    """
    from pathlib import Path

    from cactus import config

    real_home = Path.home()

    def path(base=None):
        home = Path.home()
        default = tmp_path / "home-cactus" if home == real_home else home / config.BASE_DIR_NAME
        return (base or default) / config.ACTIVE_ORG_FILE

    monkeypatch.setattr(config, "active_org_path", path)


@pytest.fixture(autouse=True)
def no_cached_host_lookups():
    """What a start keeps for its next steps (the Windows home, the editor's version): each test asks again."""
    from cactus import host, launcher

    host._windows_profile.cache_clear()
    launcher._VERSION_CACHE.clear()
    yield
    host._windows_profile.cache_clear()
    launcher._VERSION_CACHE.clear()


@pytest.fixture(autouse=True)
def no_window_close_wait(monkeypatch):
    """The grace the session window gets to close itself is real time: none in tests."""
    monkeypatch.setattr(session_module, "WINDOW_CLOSE_GRACE", 0)
    monkeypatch.setattr(session_module, "RECREATE_GRACE", 0)


@pytest.fixture(autouse=True)
def api_token_file(monkeypatch, tmp_path_factory):
    """The API token lives in the test's own directory, never in the real ~/.cactus."""
    try:
        from api import auth
    except ImportError:  # the UI extras are not installed
        return None
    path = tmp_path_factory.mktemp("api-auth") / "api-token"
    monkeypatch.setattr(auth, "token_file", lambda: path)
    return path


@pytest.fixture(autouse=True)
def api_pid_file(monkeypatch, tmp_path_factory):
    """
    The launcher's pid file too: `stop_server` removes it, and removing the
    real one orphans a Web UI server that runs while the tests do (`cactus-ui
    --stop` then says it is not running, and the next start finds the port taken).
    """
    try:
        from api import launcher
    except ImportError:
        return None
    path = tmp_path_factory.mktemp("api-pid") / "api.pid"
    monkeypatch.setattr(launcher, "PID_FILE", path)
    return path


def api_headers() -> dict:
    """What the extension sends: the API token as a bearer."""
    from api import auth
    return {"Authorization": f"Bearer {auth.load_token()}"}


@pytest.fixture
def fake_docker(monkeypatch):
    """
    Replace every docker CLI call with an in-memory fake.

    Records the commands issued and simulates one container labelled, as
    cactus labels it (WORKSPACE_LABEL), with the workspace given via
    `fake_docker.container_for(path)`.
    """
    import subprocess

    from cactus import devcontainer

    class FakeDocker:
        def __init__(self):
            self.calls: list[list[str]] = []
            self.networks: set[str] = set()
            self.internal: set[str] = set()  # created with --internal
            self.started: list[str] = []  # names given to `docker run -d`
            self.containers: dict[str, str] = {}  # label value (the workspace's hash) -> container id
            self.available = True

        def container_for(self, workspace_path: str, container_id: str = "abc123def456") -> None:
            self.containers[devcontainer.workspace_hash(workspace_path)] = container_id

        def __call__(self, *args: str, **kwargs) -> subprocess.CompletedProcess:
            self.calls.append(list(args))
            if not self.available:
                return subprocess.CompletedProcess(args, 1, "", "docker: not found")
            cmd = args[0]
            if cmd == "image":
                # image inspect --format '{{index .Config.Labels "..."}}': report the
                # tools image as present and built from this Dockerfile, so no build runs.
                return self._result(0, devcontainer.dockerfile_digest() + "\n")
            if cmd == "build":
                return self._result(0)
            if cmd == "network":
                sub, name = args[1], args[-1]
                if sub == "inspect":
                    found = name in self.networks
                    return self._result(0 if found else 1, f"{str(name in self.internal).lower()}\n" if found else "")
                if sub == "create":
                    self.networks.add(name)
                    if "--internal" in args:
                        self.internal.add(name)
                    return self._result(0)
                if sub == "rm":
                    ok = name in self.networks
                    self.networks.discard(name)
                    self.internal.discard(name)
                    return self._result(0 if ok else 1)
                if sub == "connect":
                    return self._result(0 if args[2] in self.networks else 1)
            if cmd == "run":
                self.started.append(args[args.index("--name") + 1])
                return self._result(0, "f00d\n")
            if cmd == "ps":
                label = next(a for a in args if a.startswith("label=")).split("=", 2)[2]
                cid = self.containers.get(label, "")
                return self._result(0, cid + "\n" if cid else "")
            if cmd == "rm":
                cid = args[-1]
                removed = [k for k, v in self.containers.items() if v == cid]
                for k in removed:
                    del self.containers[k]
                return self._result(0 if removed else 1)
            return self._result(1)

        @staticmethod
        def _result(code: int, stdout: str = "") -> subprocess.CompletedProcess:
            return subprocess.CompletedProcess([], code, stdout, "")

    fake = FakeDocker()
    monkeypatch.setattr(devcontainer, "_docker", fake)
    return fake


def stubbed_sts(account: str = "123456789012", caller_arn: str = None, issues: int = 1, layers: int = 1):
    """
    An STS client with get_caller_identity and `issues` scoped issues queued:
    each one `layers` get_scoped_credentials calls (the guard layers, then the
    session layer), whose last returns ASIAEXAMPLE<n>. One by default: the
    default session (`readonly`, no guard) has only the session layer, since a
    deny of what `readonly` never allows is dropped (policies.fit_denies).
    """
    caller_arn = caller_arn or f"arn:aws:sts::{account}:assumed-role/AWSReservedSSO_Admin_abc/jane.doe"
    sts = boto3.client("sts", region_name="us-east-1")
    stubber = Stubber(sts)
    stubber.add_response(
        "get_caller_identity",
        {"Account": account, "Arn": caller_arn, "UserId": "AROAEXAMPLE:jane.doe"},
    )
    for i in range(issues):
        add_scoped_issue(stubber, f"ASIAEXAMPLE{i:06d}", layers)
    stubber.activate()
    return sts, stubber


def add_scoped_issue(stubber: Stubber, access_key_id: str, layers: int = 1, minutes: int = 30) -> None:
    """One issue of scoped credentials: `layers` calls, the last returning `access_key_id`."""
    for n in range(layers - 1):
        stubber.add_response("get_scoped_credentials", scoped_response(f"ASIALAYER{n}{access_key_id[-6:]}", minutes))
    stubber.add_response("get_scoped_credentials", scoped_response(access_key_id, minutes))


def scoped_response(access_key_id: str = "ASIAEXAMPLE000000", minutes: int = 30) -> dict:
    return {
        "Credentials": {
            "AccessKeyId": access_key_id,
            "SecretAccessKey": "secret" * 5,  # fake  # pragma: allowlist secret
            "SessionToken": "token" * 20,
            "Expiration": datetime.now(timezone.utc) + timedelta(minutes=minutes),
        },
        "SessionInfo": {"ScopedSessionId": "AROAEXAMPLE:jane.doe",
                        "Arn": "arn:aws:sts::123456789012:assumed-role/AWSReservedSSO_Admin_abc/jane.doe"},
        "ScopedPoliciesCount": 1,
        "SessionTokenSize": 1400,
        "SessionTokenUtilization": 34,
    }


def host_credentials(hours: float = 1.0, access_key: str = "ASIAHOST00000000") -> Any:
    """What botocore resolves a host profile to: temporary credentials with an expiration (an SSO permission set's)."""
    from botocore.credentials import ReadOnlyCredentials

    return SimpleNamespace(get_frozen_credentials=lambda: ReadOnlyCredentials(access_key, "hostsecret", "hosttoken"),
                           _expiry_time=datetime.now(timezone.utc) + timedelta(hours=hours))


@pytest.fixture(autouse=True)
def no_review_sandbox(monkeypatch):
    """
    The AI review of permission requests runs the analysis sandbox in Docker.
    Tests get no review (as if the model had nothing to say) unless they
    replace Session._ai_review themselves; test_review.py tests the module.
    """
    from cactus.session import Session

    monkeypatch.setattr(Session, "_ai_review", lambda self, state, request, warnings: (None, None, False))
    monkeypatch.setattr(Session, "_prepare_review_sandbox", lambda self: None)


@pytest.fixture
def quiet_host(monkeypatch, fake_docker, tmp_path):
    """
    No VS Code, fake Docker, no host ~/.aws lookup. The editor attaches over
    SSH by default: no key made, no container started by the Dev Containers
    CLI, no server installed, no SSH config written; with Dev Containers, no
    look at the host's SSH agent and credential helpers.
    """
    from cactus import bridges, sshremote

    key = tmp_path / "quiet-host-ssh" / "id_ed25519"
    key.parent.mkdir()
    key.write_text("private")
    key.with_suffix(".pub").write_text("ssh-ed25519 AAAA cactus")
    monkeypatch.setattr(sshremote, "client_key", lambda base: key)
    monkeypatch.setattr(sshremote, "editor_has_extension", lambda editor: True)
    monkeypatch.setattr(sshremote, "start_container", lambda workspace, config=None: "container-id")
    monkeypatch.setattr(sshremote, "prepare_editor_server", lambda *_args, **_kwargs: "server ready")
    # The editor's image (a docker build of the server): named, never built.
    monkeypatch.setattr(sshremote, "ensure_editor_image", lambda tools, editor, extensions:
                        (sshremote.editor_image_name(tools, editor), "editor image ready"))
    monkeypatch.setattr(sshremote, "lock_extensions", lambda container, editor: "extensions locked")
    monkeypatch.setattr(sshremote, "ensure_ssh_config", lambda key: [])
    monkeypatch.setattr(sshremote, "ensure_remote_platform", lambda editor, host: [])  # the real editor settings
    monkeypatch.setattr(session_module, "editor_version", lambda editor: ("1.0", "c" * 40))
    monkeypatch.setattr(bridges, "exposure", lambda *_args: bridges.Exposure())
    monkeypatch.setattr(session_module, "open_in_devcontainer", lambda *_: (True, "opened"))
    monkeypatch.setattr(session_module, "close_editor_window", lambda *_: False)
    monkeypatch.setattr(session_module.Session, "_available_profiles", staticmethod(lambda: ["default", "dev-a", "dev-b", "prod-x"]))
    # Nor the host's AWS config for a profile's settings (an AWS Credential Daemon source, credsd.py).
    monkeypatch.setattr(session_module.Session, "_profile_config", staticmethod(lambda profile: {}))
    # Renewal is driven by hand in these tests; the thread must not race them.
    monkeypatch.setattr(session_module.CredentialRotator, "start", lambda self: None)
    # The automatic analysis (analysis.auto_minutes) would otherwise spawn a real detached
    # report process; record the command instead of running it.
    fake_docker.auto_report_cmds = []
    monkeypatch.setattr(
        session_module.subprocess, "Popen",
        lambda cmd, **kwargs: fake_docker.auto_report_cmds.append(cmd) or SimpleNamespace(pid=4321),
    )
    return fake_docker


@pytest.fixture
def workspace(tmp_path):
    ws = tmp_path / "project"
    ws.mkdir()
    return ws


@pytest.fixture
def socket_dir():
    """
    A directory for Unix sockets, short enough for their 104-byte path limit
    on macOS: tmp_path lives under a long $TMPDIR there (/var/folders/...).
    """
    import os
    import shutil
    import tempfile
    from pathlib import Path

    path = Path(tempfile.mkdtemp(prefix="cactus-", dir="/tmp" if os.name != "nt" else None))  # mkdtemp: private, 0700  # nosec B108
    yield path
    shutil.rmtree(path, ignore_errors=True)
