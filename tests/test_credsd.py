"""AWS Credential Daemon as the source of a host profile (src/credsd.py) and what the session does with it."""

import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError, CredentialRetrievalError

from cactus import credsd
from cactus.config import Config, EscalationConfig, PoliciesConfig, PolicySpec
from cactus.credentials import SessionCredentials, renewal_threshold
from cactus.devcontainer import WorkspaceSafetyError, check_workspace_location
from cactus.session import Session, SessionError
from tests.test_session import make_session, stubbed_sts, use_sts

CREDS = "/usr/local/bin/creds"
BOUNDARY = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": ["s3:*", "sts:GetScopedCredentials",
                                                                                 "sts:GetCallerIdentity"],
                                                    "Resource": "*"}]}


def profile(command):
    return {"credential_process": command, "region": "eu-west-1"}


class FakeCreds:
    """`creds` as subprocess.run sees it: boundary show, list; records every command."""

    def __init__(self, boundary=None, listed=None, fail=None):
        self.boundary, self.listed, self.fail, self.calls = boundary, listed or [], fail, []

    def __call__(self, argv, **kwargs):
        self.calls.append(argv)
        if self.fail:
            return SimpleNamespace(returncode=1, stdout="", stderr=self.fail)
        if "boundary" in argv:
            name = argv[argv.index("--credential") + 1]
            text = (f"Boundary for '{name}'  sha256:0123456789abcdef\n{json.dumps(self.boundary, indent=2)}\n"
                    if self.boundary else f"'{name}' has no boundary. Sessions carry every permission of its role.\n")
            return SimpleNamespace(returncode=0, stdout=text, stderr="")
        if "list" in argv:
            return SimpleNamespace(returncode=0, stdout=json.dumps(self.listed), stderr="")
        raise AssertionError(f"unexpected {argv}")


class TestSource:
    def test_a_creds_get_command_is_a_daemon_profile(self):
        source = credsd.source_of("work", profile(
            f"{CREDS} --socket /tmp/s.sock get --credential work --agentic --format credential-process"))
        assert (source.credential, source.options, source.narrowed) == ("work", ["--socket", "/tmp/s.sock"], False)
        assert source.command("list") == [CREDS, "--socket", "/tmp/s.sock", "list"]
        assert source.login_command() == f"{CREDS} --socket /tmp/s.sock login --credential work"
        assert credsd.source_of("w", profile(f"{CREDS} get --name=agent --policy '{{\"x\": 1}}'")).policy == '{"x": 1}'

    @pytest.mark.parametrize("command", ["aws configure export-credentials", "/opt/creds list", "creds get",
                                         "cat /home/vscode/.aws/x.json", "unbalanced 'quote"])
    def test_anything_else_is_not(self, command):
        assert credsd.source_of("p", profile(command)) is None
        assert credsd.source_of("p", {"sso_session": "x"}) is None

    def test_a_policy_file_is_read_for_the_check(self, tmp_path):
        (tmp_path / "p.json").write_text('{"Statement": []}')
        source = credsd.source_of("p", profile(f"creds get --credential a --policy file://{tmp_path}/p.json"))
        assert source.narrowed and source.policy == '{"Statement": []}'
        missing = credsd.source_of("p", profile("creds get --credential a --policy file:///nowhere.json"))
        assert missing.narrowed and missing.policy is None  # counted as a layer, left to STS


class TestDaemon:
    def test_boundary_status_and_layers(self, monkeypatch):
        fake = FakeCreds(BOUNDARY, [{"name": "work", "kind": "session_credentials", "status": "sign in required",
                                     "tags": {}}, {"name": "other", "status": "active"}])
        monkeypatch.setattr(credsd.subprocess, "run", fake)
        source = credsd.source_of("work", profile(f"{CREDS} get --credential work"))
        assert credsd.boundary(source) == BOUNDARY
        assert credsd.layers(source, BOUNDARY) == 1 and credsd.layers(source, None) == 0
        assert credsd.status(source) == "sign in required"
        assert fake.calls[0] == [CREDS, "--quiet", "boundary", "show", "--credential", "work"]
        assert credsd.status(credsd.source_of("x", profile(f"{CREDS} get --credential gone"))) is None

    def test_no_boundary_and_an_unreachable_daemon(self, monkeypatch):
        monkeypatch.setattr(credsd.subprocess, "run", FakeCreds())
        source = credsd.source_of("work", profile(f"{CREDS} get --credential work"))
        assert credsd.boundary(source) is None
        monkeypatch.setattr(credsd.subprocess, "run", FakeCreds(fail="cannot reach the daemon at socket"))
        with pytest.raises(credsd.CredsdError, match="cannot reach the daemon"):
            credsd.boundary(source)

        def missing(*_args, **_kwargs):
            raise FileNotFoundError("creds")

        monkeypatch.setattr(credsd.subprocess, "run", missing)
        with pytest.raises(credsd.CredsdError, match="cannot run"):
            credsd.status(source)

    def test_a_boundary_must_allow_what_cactus_calls(self):
        source = credsd.source_of("w", profile(f"{CREDS} get --credential w"))
        assert credsd.refusals(source, BOUNDARY, "sts:GetScopedCredentials") == []
        assert credsd.refusals(source, BOUNDARY, "sts:AssumeRole") == ["its boundary does not allow sts:AssumeRole"]
        denied = {"Statement": [{"Effect": "Allow", "Action": "*", "Resource": "*"},
                                {"Effect": "Deny", "Action": "sts:*", "Resource": "*"}]}
        assert credsd.refusals(source, denied, "sts:GetScopedCredentials")
        narrowed = credsd.source_of("w", profile(f"{CREDS} get --credential w --policy '{json.dumps(BOUNDARY)}'"))
        assert credsd.layers(narrowed, BOUNDARY) == 2 and credsd.refusals(narrowed, None, "sts:AssumeRole") == [
            "the --policy of its command does not allow sts:AssumeRole"]


class TestSocketNeverMounted:
    HOME = PurePosixPath("/home/me")

    @pytest.mark.parametrize("folder", ["/run/credsd", "/run/credsd/x", "/run", "/home/me/.local/share/credsd",
                                        "/home/me/.local", "/home/me/.local/share", "/var/lib/credsd",
                                        "/home/me/.credsd", "/home/me/Library/Application Support/credsd/x"])
    def test_its_directories(self, folder):
        assert credsd.exposed_by(PurePosixPath(folder), self.HOME, {}) is not None
        with pytest.raises(WorkspaceSafetyError, match="AWS Credential Daemon"):
            check_workspace_location(PurePosixPath(folder), self.HOME)

    def test_the_variables_and_projects_beside_a_socket(self):
        environ = {"CREDSD_SOCKET": "/tmp/credsd.sock", "XDG_DATA_HOME": "/data/me", "CREDSD_CONFIG_DIR": "/etc/cd"}
        assert credsd.exposed_by(PurePosixPath("/tmp"), self.HOME, environ) == Path("/tmp/credsd.sock")
        assert credsd.exposed_by(PurePosixPath("/tmp/project"), self.HOME, environ) is None
        assert credsd.exposed_by(PurePosixPath("/data/me/credsd/sock"), self.HOME, environ) is not None
        assert credsd.exposed_by(PurePosixPath("/etc/cd"), self.HOME, environ) is not None
        assert credsd.exposed_by(PurePosixPath("/home/me/projects/app"), self.HOME, environ) is None

    def test_a_read_only_folder_too(self, tmp_path, monkeypatch):
        from cactus.devcontainer import read_only_mounts

        folder = tmp_path / "credsd-data"
        folder.mkdir()
        monkeypatch.setenv("CREDSD_DATA_DIR", str(folder))
        with pytest.raises(WorkspaceSafetyError, match="AWS Credential Daemon"):
            read_only_mounts([str(folder)], tmp_path / "ws", Path("/home/nobody"), tmp_path / ".cactus")


class TestShortParents:
    def credentials(self, minutes, issued_ago=0):
        now = datetime.now(timezone.utc)
        return SessionCredentials("ASIA", "s", "t", now + timedelta(minutes=minutes - issued_ago),
                                  issued_at=now - timedelta(minutes=issued_ago))

    def test_short_ones_are_renewed_halfway_others_at_the_threshold(self):
        assert renewal_threshold(self.credentials(30)) == 900
        assert renewal_threshold(self.credentials(14)) == 7 * 60  # scoped from a 15-minute aws login session
        assert renewal_threshold(self.credentials(30, issued_ago=20)) == 900  # an old one: its whole life counts
        assert renewal_threshold(SessionCredentials("A", "s", "t", datetime.now(timezone.utc))) == 900  # unknown


# --- the session ------------------------------------------------------------------------------------------


def start_with_daemon(monkeypatch, layout, workspace, fake, command=f"{CREDS} get --credential work", config=None,
                      issues=1):
    monkeypatch.setattr(credsd.subprocess, "run", fake)
    monkeypatch.setattr(Session, "_profile_config", staticmethod(lambda name: profile(command)))
    sts, stubber = stubbed_sts(issues=issues)
    use_sts(monkeypatch, sts)
    session = make_session(config or Config(), workspace, layout)
    session.start()
    return session, stubber


class TestSession:
    def test_a_boundary_takes_a_layer_and_is_checked(self, monkeypatch, quiet_host, layout, workspace, capsys):
        session, stubber = start_with_daemon(monkeypatch, layout, workspace, FakeCreds(BOUNDARY))
        try:
            state = session._states[0]
            assert state.credsd.credential == "work" and state.policy.guard_room == 1
            assert "AWS Credential Daemon credential work (a boundary): 1 + 1 of 3 scoped layers" in capsys.readouterr().out
            stubber.assert_no_pending_responses()
        finally:
            session.stop()

    def test_a_boundary_refusing_the_scope_stops_the_start(self, monkeypatch, quiet_host, layout, workspace):
        no_scope = {"Statement": [{"Effect": "Allow", "Action": "s3:*", "Resource": "*"}]}
        monkeypatch.setattr(credsd.subprocess, "run", FakeCreds(no_scope))
        monkeypatch.setattr(Session, "_profile_config", staticmethod(lambda name: profile(f"{CREDS} get --credential w")))
        sts, _ = stubbed_sts(issues=0)
        use_sts(monkeypatch, sts)
        session = make_session(Config(), workspace, layout)
        with pytest.raises(SessionError, match=r"its boundary does not allow sts:GetScopedCredentials.*Add it to "
                                               r"the boundary \(creds boundary set\)\.$"):
            session.start()

    def test_a_policy_refusing_the_scope_points_at_the_command(self, monkeypatch, quiet_host, layout, workspace):
        """The --policy is the profile's, not the daemon's: the fix named is the command, not the boundary."""
        no_scope = {"Statement": [{"Effect": "Allow", "Action": "s3:*", "Resource": "*"}]}
        command = f"{CREDS} get --credential w --policy '{json.dumps(no_scope)}'"
        monkeypatch.setattr(credsd.subprocess, "run", FakeCreds(None))
        monkeypatch.setattr(Session, "_profile_config", staticmethod(lambda name: profile(command)))
        sts, _ = stubbed_sts(issues=0)
        use_sts(monkeypatch, sts)
        session = make_session(Config(), workspace, layout)
        with pytest.raises(SessionError, match=r"the --policy of its command does not allow "
                                               r"sts:GetScopedCredentials.*Add it to the --policy in the profile's "
                                               r"credential_process\.$"):
            session.start()

    def test_too_many_layers_stop_the_start(self, monkeypatch, quiet_host, layout, workspace):
        """A boundary and a --policy leave one layer: the session's own guards need more."""
        broad = Config(escalation_guard=EscalationConfig(level="high", inline=True), destructive_guard="on",
                       policies=PoliciesConfig(default=PolicySpec(managed=["unrestricted"])))
        command = f"{CREDS} get --credential w --policy '{json.dumps(BOUNDARY)}'"
        monkeypatch.setattr(credsd.subprocess, "run", FakeCreds(BOUNDARY))
        monkeypatch.setattr(Session, "_profile_config", staticmethod(lambda name: profile(command)))
        sts, _ = stubbed_sts(issues=0)
        use_sts(monkeypatch, sts)
        with pytest.raises(SessionError, match="AWS Credential Daemon adds 2 scoped layer"):
            make_session(broad, workspace, layout).start()

    @pytest.mark.parametrize("error, daemon", [
        (CredentialRetrievalError(provider="custom-process", error_msg="error: sign in required"), True),
        (ClientError({"Error": {"Code": "Throttling", "Message": "Rate exceeded"}}, "GetCallerIdentity"), False),
    ])
    def test_only_a_failed_fetch_asks_for_a_daemon_sign_in(self, monkeypatch, quiet_host, layout, workspace,
                                                         error, daemon):
        """An AWS error after the daemon served (throttling, the network) is not its refusal: no sign-in hint."""
        def get_caller_identity():
            raise error

        monkeypatch.setattr(credsd.subprocess, "run", FakeCreds(None))
        monkeypatch.setattr(Session, "_profile_config", staticmethod(lambda name: profile(f"{CREDS} get --credential w")))
        use_sts(monkeypatch, SimpleNamespace(get_caller_identity=get_caller_identity))
        session = make_session(Config(), workspace, layout)
        with pytest.raises(Exception) as raised:
            session.start()
        said = str(raised.value)
        assert ("did not serve credential 'w'" in said and f"{CREDS} login --credential w" in said) is daemon

    def test_the_sign_in_is_watched(self, monkeypatch, quiet_host, layout, workspace):
        fake = FakeCreds(None, [{"name": "work", "status": "active"}])
        session, _ = start_with_daemon(monkeypatch, layout, workspace, fake)
        published = []
        monkeypatch.setattr("cactus.session.publish", lambda notification, path: published.append(notification))
        try:
            for status in ("active", "expiring", "expiring", "expiring", "sign in required", "sign in required",
                           "active"):
                fake.listed = [{"name": "work", "status": status}]
                session._daemons_checked = float("-inf")
                session._watch_daemons()
            titles = [n.title for n in published]
            assert titles == ["AWS sign-in for default ends within 15 minutes (AWS Credential Daemon)",
                              "AWS sign-in for default has ended (AWS Credential Daemon: sign in required)"]
            assert published[1].reasons[0] == f"Run: {CREDS} login --credential work"
            fake.fail = "cannot reach the daemon"
            session._daemons_checked = float("-inf")
            session._watch_daemons()
            assert published[-1].title == "AWS Credential Daemon is not answering for default"
            # At most every five minutes.
            fake.fail, before = None, len(fake.calls)
            session._watch_daemons()
            assert len(fake.calls) == before
        finally:
            session.stop()


def test_its_log_lines_are_left_out_of_a_reason():
    text = ('Error when retrieving credentials from custom-process: 2026-12-03T23:39:28.680775Z  INFO logging '
            'initialized destinations="stderr"\n2026-12-03T23:39:28.680864Z  INFO client socket path\n'
            "error: credential not found: cactus-test\n")
    assert credsd.without_log(text) == ("Error when retrieving credentials from custom-process: "
                                        "error: credential not found: cactus-test")
    assert credsd.without_log("2026-12-03T23:39:28Z  INFO x\nerror: gone\n") == "error: gone"


def test_the_daemon_cli_is_run_without_a_shell(monkeypatch):
    seen = {}

    def run(argv, **kwargs):
        seen.update(kwargs, argv=argv)
        return subprocess.CompletedProcess(argv, 0, "[]", "")

    monkeypatch.setattr(credsd.subprocess, "run", run)
    credsd.status(credsd.source_of("p", profile("creds --config-dir /c get --credential 'a b'")))
    assert seen["argv"] == ["creds", "--quiet", "--config-dir", "/c", "list", "--format", "json"]
    assert "shell" not in seen and seen["timeout"] == credsd.TIMEOUT and seen["stdin"] == subprocess.DEVNULL
