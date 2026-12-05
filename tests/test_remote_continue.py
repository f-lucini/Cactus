"""
Continuing a remote session on its stopped instance, sessions on a new folder (remote.templates), and what
comes back of them: remote.py's computer side and remotehost.py's clone, with AWS and SSH faked, git real.
"""

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from cactus import remote as remote_module
from cactus.config import Config
from cactus.remote import (STATUS_FETCHED, STATUS_LAUNCHED, Bundle, RemoteError, RemoteState, apply_new_folder,
                           apply_template, load_state, new_folder_path)
from cactus.shadow import ShadowRepo

REMOTE_ID = "r20300101-000000-abcdef"


def git(*args, cwd):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                          capture_output=True).stdout.decode().strip()


class Shell:
    """ssh to the instance: each command recorded, the answers by the command's start."""

    commands: list = []
    answers: dict = {}

    def __init__(self, *args, **kwargs):
        pass

    def prepare(self):
        pass

    def forget_running(self):
        pass

    def ssh(self, command, stdin=None, timeout=600, check=True):
        Shell.commands.append(command)
        for start, (code, out) in Shell.answers.items():
            if command.startswith(start):
                return SimpleNamespace(returncode=code, stdout=out, stderr=b"")
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")


@pytest.fixture
def world(monkeypatch, layout, tmp_path):
    def make(instance="stopped", reason=None, statuses=None, alive=False, status=STATUS_LAUNCHED):
        state = RemoteState(id=REMOTE_ID, workspace=str(tmp_path / "proj"), ws_hash="h", profile="sandbox",
                            region="eu-west-1", status=status, instance_id="i-0123456789abcdef0",
                            endpoint="eice-0123456789abcdef0", bot_id=7, bot="proj_s1_bot",
                            instance_account="123456789012")
        state.save(layout)
        calls, uploads, bundles = [], [], []
        described = {"State": {"Name": instance}, **({"StateReason": {"Code": reason}} if reason else {})}
        ec2 = SimpleNamespace(describe_instances=lambda **kw: {"Reservations": [{"Instances": [described]}]},
                              start_instances=lambda **kw: calls.append(("start", kw["InstanceIds"])))
        monkeypatch.setattr(remote_module, "check_tools", lambda: None)
        monkeypatch.setattr(remote_module, "aws_session", lambda profile, region: SimpleNamespace(
            client=lambda name: ec2, region_name=region))
        monkeypatch.setattr(remote_module, "check_user_data", lambda ec2, state: calls.append("user-data"))
        monkeypatch.setattr(remote_module, "other_ways_in", lambda connection: [])
        monkeypatch.setattr(remote_module, "Connection", Shell)
        monkeypatch.setattr(remote_module, "wait_for", lambda check, *a, **kw: check())
        monkeypatch.setattr(remote_module, "profile_identities", lambda profiles: {})
        monkeypatch.setattr(remote_module, "lease_bot", lambda *a: calls.append("lease") or None)
        monkeypatch.setattr(remote_module, "upload", lambda connection, data, target: uploads.append(target))
        monkeypatch.setattr(remote_module, "package_tarball", lambda: b"")
        monkeypatch.setattr(remote_module, "tar_directory", lambda directory: b"")
        monkeypatch.setattr(remote_module, "host_alive", lambda connection, remote_id: alive)
        sequence = list(statuses or [
            {"status": "ended", "session_id": "s1", "runs": ["s1"], "thread_id": "t-1",
             "limit": {"agent": "claude-code"}},
            {"status": "running", "session_id": "s2"}])
        monkeypatch.setattr(remote_module, "remote_status",
                            lambda connection, remote_id: sequence.pop(0) if len(sequence) > 1 else sequence[0])

        def bundle(*args, **kwargs):
            made = Bundle(public=tmp_path / "public", secret=tmp_path / "secret",
                          data={"ends_by": "2030-01-01T08:00:00+00:00", "task": args[5]})
            made.public.mkdir(exist_ok=True)
            bundles.append((args, kwargs, made))
            return made
        monkeypatch.setattr(remote_module, "prepare_bundle", bundle)
        Shell.commands, Shell.answers = [], {}
        config = Config._from_dict({"agent": "claude-code", "profiles": ["dev"],
                                    "remote": {"profile": "sandbox", "region": "eu-west-1"},
                                    "resume": {"message": "limit gone, go on"}})
        return state, config, calls, uploads, bundles
    return make


class TestContinue:
    def test_a_stopped_instance_is_checked_started_and_given_a_new_run(self, world, layout):
        state, config, calls, uploads, bundles = world()
        remote_module.continue_session(config, layout, REMOTE_ID, say=lambda _: None)
        assert calls[:2] == ["user-data", ("start", ["i-0123456789abcdef0"])] and "lease" in calls
        (args, kwargs, made), = bundles
        # The limit stopped it: it resumes with resume.message; its conversation and earlier runs go too.
        assert made.data["continued"] and made.data["thread_id"] == "t-1" and made.data["runs"] == ["s1"]
        assert args[5] == "limit gone, go on" and made.data["setup"] is None
        written = json.loads((made.public / "bundle.json").read_text())
        assert written["thread_id"] == "t-1"
        assert any("/etc/cactus-deadline" in c and "shutdown -h +480" in c for c in Shell.commands)
        assert any(f"--unit cactus-{REMOTE_ID}-2 " in c for c in Shell.commands)
        assert uploads[-1] == f"/run/cactus/{REMOTE_ID}"
        after = load_state(layout, REMOTE_ID)
        assert after.runs == 2 and after.continued_at and after.status == STATUS_LAUNCHED

    def test_the_users_task_wins(self, world, layout):
        state, config, calls, uploads, bundles = world()
        remote_module.continue_session(config, layout, REMOTE_ID, "now add tests", say=lambda _: None)
        assert bundles[0][0][5] == "now add tests"

    def test_its_work_must_still_be_on_the_instance(self, world, layout):
        state, config, *_ = world(status=STATUS_FETCHED)
        with pytest.raises(RemoteError, match="can be continued only"):
            remote_module.continue_session(config, layout, REMOTE_ID, say=lambda _: None)

    def test_a_running_session_is_not_started_twice(self, world, layout):
        state, config, calls, uploads, bundles = world(instance="running", alive=True,
                                                       statuses=[{"status": "running", "session_id": "s1"}])
        with pytest.raises(RemoteError, match="still running"):
            remote_module.continue_session(config, layout, REMOTE_ID, say=lambda _: None)
        assert bundles == [] and uploads == []

    def test_a_spot_interruption_waits_for_ec2(self, world, layout):
        state, config, calls, uploads, bundles = world(reason="Server.SpotInstanceShutdown")
        with pytest.raises(RemoteError, match="capacity returns"):
            remote_module.continue_session(config, layout, REMOTE_ID, say=lambda _: None)
        assert ("start", ["i-0123456789abcdef0"]) not in calls

    def test_another_way_in_sends_nothing(self, world, layout, monkeypatch):
        state, config, calls, uploads, bundles = world()
        monkeypatch.setattr(remote_module, "other_ways_in", lambda connection: ["other-keys"])
        with pytest.raises(RemoteError, match="another way in"):
            remote_module.continue_session(config, layout, REMOTE_ID, say=lambda _: None)
        assert bundles == [] and uploads == []

    def test_a_run_that_died_is_finished_first(self, world, layout):
        state, config, calls, uploads, bundles = world(statuses=[
            {"status": "running", "session_id": "s1"}, {"status": "ended", "session_id": "s1", "runs": ["s1"]},
            {"status": "running", "session_id": "s2"}])
        remote_module.continue_session(config, layout, REMOTE_ID, say=lambda _: None)
        assert any("remotehost finalize" in c for c in Shell.commands)

    def test_the_plan_is_shown_and_can_be_declined(self, world, layout):
        state, config, calls, uploads, bundles = world()
        seen = []
        with pytest.raises(RemoteError, match="aborted"):
            remote_module.continue_session(config, layout, REMOTE_ID, confirm_send=lambda plan: seen.append(plan)
                                           and False, say=lambda _: None)
        assert "Continues on its instance" in seen[0].lines[0] and calls == []


class TestTemplates:
    def test_a_template_sets_the_start(self):
        config = Config._from_dict({"tools": ["jq"], "remote": {"profile": "sandbox", "templates": {
            "api": {"tools": ["make"], "instance_type": "t3.xlarge", "volume_gb": 80, "spot": False}}}})
        template = apply_template(config, "api")
        assert template.name == "api" and config.tools == ["jq", "make"]
        assert (config.remote.instance_type, config.remote.volume_gb, config.remote.spot) == ("t3.xlarge", 80, False)
        with pytest.raises(RemoteError, match="no 'nope'"):
            apply_template(config, "nope")
        assert apply_template(Config(), None) is None

    @pytest.mark.parametrize("bad", ["git@github.com:a/b.git", "ssh://git@github.com/a/b", "file:///etc",
                                     "https://user:token@github.com/a/b", "https://github.com/../x", "-u https://x/y",  # refused on purpose  # pragma: allowlist secret
                                     "http://github.com/a/b"])
    def test_repository_urls(self, bad):
        with pytest.raises(ValueError):
            Config._from_dict({"remote": {"templates": {"t": {"repos": [bad]}}}})

    def test_repository_paths(self):
        config = Config._from_dict({"remote": {"templates": {"t": {"repos": [
            "https://github.com/acme/api.git", {"url": "https://gitlab.com/acme/web", "path": "front"}]}}}})
        assert [r.path for r in config.remote.templates["t"].repos] == ["api", "front"]
        for bad in ({"url": "https://github.com/a/b", "path": "../x"}, {"url": "https://github.com/a/b", "path": "a/b"}):
            with pytest.raises(ValueError):
                Config._from_dict({"remote": {"templates": {"t": {"repos": [bad]}}}})
        with pytest.raises(ValueError, match="path of its own"):
            Config._from_dict({"remote": {"templates": {"t": {"repos": [
                {"url": "https://github.com/a/b", "path": "."}, "https://github.com/a/c"]}}}})

    def test_base_images(self):
        assert Config._from_dict({"remote": {"templates": {"t": {"base": "ami-0123456789abcdef0"}}}}) \
            .remote.templates["t"].base == "ami-0123456789abcdef0"
        with pytest.raises(ValueError):
            Config._from_dict({"remote": {"templates": {"t": {"base": "ubuntu"}}}})
        with pytest.raises(ValueError, match="must name one of"):
            Config._from_dict({"remote": {"template": "x"}})

    def test_an_image_of_another_account_is_refused(self, monkeypatch):
        template = SimpleNamespace(name="t", base="ami-0123456789abcdef0")
        ec2 = SimpleNamespace(describe_images=lambda **kw: {"Images": []} if kw.get("Owners") == ["self"] else
                              {"Images": [{"State": "available"}]})
        from cactus import remotesetup
        monkeypatch.setattr(remotesetup, "usable_image", lambda *a, **k: None)
        with pytest.raises(RemoteError, match="this account's own"):
            remote_module.base_image(SimpleNamespace(client=lambda name: ec2), {}, "amd64", template, lambda _: None)

    def test_a_new_folder_must_be_new(self, tmp_path):
        config = Config._from_dict({"remote": {"folders": str(tmp_path)}})
        assert new_folder_path(config, "fix-1") == tmp_path / "fix-1"
        (tmp_path / "taken").mkdir()
        for bad in ("taken", "../up", "a/b", ""):
            with pytest.raises(RemoteError):
                new_folder_path(config, bad)


class TestNewFolderBack:
    """A session on a new folder, brought back: the agent's work over fresh clones, or every file without them."""

    def instance_side(self, layout, tmp_path, upstream_files):
        upstream = tmp_path / "upstream"
        upstream.mkdir()
        for name, text in upstream_files.items():
            (upstream / name).write_text(text)
        git("init", "-q", cwd=upstream)
        git("add", ".", cwd=upstream)
        git("commit", "-q", "-m", "first", cwd=upstream)
        commit = git("rev-parse", "HEAD", cwd=upstream)
        # The computer's empty snapshot, the instance's base (the clone's files) and the agent's result.
        shadow_dir = layout.shadow_repo("h")
        empty_dir = tmp_path / "empty"
        empty_dir.mkdir()
        empty = ShadowRepo(shadow_dir, empty_dir).empty_snapshot(f"refs/cactus/snapshot/{REMOTE_ID}", "empty")
        work = tmp_path / "instance-work"
        (work / "api").mkdir(parents=True)
        for name, text in upstream_files.items():
            (work / "api" / name).write_text(text)
        repo = ShadowRepo(shadow_dir, work)
        base = repo.snapshot(f"refs/cactus/base/{REMOTE_ID}", "base", parent=empty.commit)
        (work / "api" / "main.py").write_text("print('fixed')\n")
        (work / "api" / "new.py").write_text("x = 1\n")
        (work / "api" / "old.py").unlink()
        repo.snapshot(f"refs/cactus/result/{REMOTE_ID}", "result", parent=base.commit)
        state = RemoteState(id=REMOTE_ID, workspace=str(tmp_path / "back" / "proj"), ws_hash="h", profile="p",
                            region="r", status=STATUS_FETCHED, snapshot=empty.commit, new_folder=True,
                            base=base.commit, repos=[{"url": "https://github.com/acme/api", "path": "api",
                                                      "commit": commit}])
        state.save(layout)
        return upstream, state

    def test_the_agents_changes_show_in_a_clone(self, layout, tmp_path, monkeypatch):
        upstream, state = self.instance_side(layout, tmp_path, {"main.py": "print('bug')\n", "old.py": "o\n"})

        def clone(repo, target):
            subprocess.run(["git", "clone", "-q", str(upstream), str(target)], check=True, capture_output=True)
            git("checkout", "-q", repo["commit"], cwd=target)
            return None
        monkeypatch.setattr(remote_module, "local_clone", clone)
        outcome = remote_module.apply_result(layout, REMOTE_ID)
        folder = tmp_path / "back" / "proj"
        assert outcome.folder == folder and outcome.cloned == ["api"]
        status = git("status", "--porcelain", cwd=folder / "api")
        assert "M main.py" in status and "D old.py" in status and "?? new.py" in status
        assert (folder / "api" / "main.py").read_text() == "print('fixed')\n"

    def test_without_a_clone_every_file_comes_back(self, layout, tmp_path, monkeypatch):
        upstream, state = self.instance_side(layout, tmp_path, {"main.py": "print('bug')\n", "old.py": "o\n"})
        monkeypatch.setattr(remote_module, "local_clone", lambda repo, target: "no access")
        outcome = apply_new_folder(layout, load_state(layout, REMOTE_ID))
        folder = tmp_path / "back" / "proj"
        assert sorted(p.name for p in (folder / "api").iterdir()) == ["main.py", "new.py"]
        assert not (folder / "api" / ".git").exists() and "could not be cloned" in outcome.notes[0]

    def test_a_folder_made_meanwhile_is_left_alone(self, layout, tmp_path, monkeypatch):
        upstream, state = self.instance_side(layout, tmp_path, {"main.py": "a\n", "old.py": "o\n"})
        (tmp_path / "back" / "proj").mkdir(parents=True)
        (tmp_path / "back" / "proj" / "mine.txt").write_text("mine")
        monkeypatch.setattr(remote_module, "local_clone", lambda repo, target: "no access")
        outcome = apply_new_folder(layout, load_state(layout, REMOTE_ID))
        assert outcome.folder.name == f"proj.cactus-{REMOTE_ID}"
        assert (tmp_path / "back" / "proj" / "mine.txt").read_text() == "mine"

    def test_local_clone_refuses_what_is_not_a_repository(self, tmp_path):
        assert remote_module.local_clone({"url": "file:///etc", "commit": "a" * 40}, tmp_path / "x")
        assert remote_module.local_clone({"url": "https://github.com/a/b", "commit": "HEAD; rm"}, tmp_path / "x")


class TestCloneOnTheInstance:
    """remotehost.clone_repos: the host's git, hooks and other transports off, the session's token by file."""

    def host(self, tmp_path, layout, credentials=()):
        from cactus.remote import encode
        from cactus.remotehost import RemoteHost

        token = tmp_path / "token"
        token.write_text("ghp_secret")
        entry = {"host": "github.com", "token_file": str(token)}
        if isinstance(credentials, list):
            entry["remotes"] = credentials
        config = Config._from_dict({"profiles": [], "agent": "claude-code", "remote": {"profile": "sandbox"},
                                    "git": {"credentials": [entry]} if credentials else {}})
        root = tmp_path / "root"
        root.mkdir()
        bundle = tmp_path / "bundle.json"
        bundle.write_text(json.dumps({
            "id": REMOTE_ID, "root": str(root), "secrets": str(tmp_path / "secrets"), "workspace_name": "proj",
            "task": "t", "config": encode(config), "options": {}, "profiles": [], "regions": {}, "saved": {},
            "ends_by": "2030-01-01T00:00:00+00:00", "idle_minutes": 15}))
        commands = []

        def run(command, **kwargs):
            commands.append((command, kwargs.get("env")))
            if "clone" in command:
                target = Path(command[-1])
                (target / ".git").mkdir(parents=True)
                (target / "README.md").write_text("hi")
                (target / "src").mkdir()
                (target / "src" / "a.py").write_text("a = 1")
            return subprocess.CompletedProcess(command, 0, b"0" * 40 + b"\n", b"")
        made = RemoteHost(bundle, layout=layout, run=run)
        made.workspace.mkdir(parents=True)
        repo = ShadowRepo(root / "repo.git", made.workspace)
        repo.empty_snapshot("refs/heads/snapshot", "empty")
        return made, commands, token

    def test_files_only_and_a_base_snapshot(self, tmp_path, layout):
        host, commands, _token = self.host(tmp_path, layout)
        host.clone_repos([{"url": "https://github.com/acme/api.git", "branch": "main", "path": "api"}])
        command, env = commands[0]
        assert command[:1] == ["git"] and "core.hooksPath=/dev/null" in command and "protocol.allow=never" in command
        assert ["--branch", "main"] == command[command.index("--branch"):command.index("--branch") + 2]
        assert command[-3] == "--" and env["GIT_CONFIG_GLOBAL"] == "/dev/null"
        assert (host.workspace / "api" / "README.md").read_text() == "hi"
        assert not (host.workspace / "api" / ".git").exists()
        assert host.base and host.repos == [{"url": "https://github.com/acme/api.git", "branch": "main",
                                             "path": "api", "commit": "0" * 40}]
        state = {}
        host.write_state("starting")
        state = json.loads((host.root / "state.json").read_text())
        assert state["base"] == host.base

    def test_the_token_goes_by_its_file_only_for_its_host(self, tmp_path, layout):
        host, commands, token = self.host(tmp_path, layout, credentials=True)
        host.clone_repos([{"url": "https://github.com/acme/api.git", "path": "api"}])
        command = " ".join(commands[0][0])
        assert "ghp_secret" not in command and str(token) in command and "credential.https://github.com.helper" in command
        commands.clear()
        host.clone_repos([{"url": "https://gitlab.com/acme/web", "path": "web"}])
        assert str(token) not in " ".join(commands[0][0])

    def test_the_token_goes_only_to_the_repositories_its_credential_names(self, tmp_path, layout):
        host, commands, token = self.host(tmp_path, layout, credentials=["acme/web*"])
        host.clone_repos([{"url": "https://github.com/acme/api.git", "path": "api"}])
        assert str(token) not in " ".join(commands[0][0])
        commands.clear()
        host.clone_repos([{"url": "https://github.com/acme/web-ui.git", "path": "web"}])
        assert str(token) in " ".join(commands[0][0])

    @pytest.mark.parametrize("repo", [{"url": "file:///etc", "path": "x"}, {"url": "https://github.com/a/b",
                                      "path": "../x"}, {"url": "https://github.com/a/b", "path": "x",
                                                        "branch": "--upload-pack=sh"}])
    def test_what_the_bundle_names_is_checked_again(self, tmp_path, layout, repo):
        host, commands, _token = self.host(tmp_path, layout)
        with pytest.raises(RuntimeError):
            host.clone_repos([repo])
        assert commands == []


def test_only_the_repositories_this_computer_sent_are_cloned_here():
    """The instance's state is its own writing: it names commits, never the repositories the user's git fetches."""
    state = RemoteState(id=REMOTE_ID, workspace="/w/new", ws_hash="h", profile="p", region="r", new_folder=True,
                        planned_repos=[{"url": "https://github.com/acme/api.git", "branch": None, "path": "api"}])
    reported = [{"url": "https://github.com/acme/api.git", "path": "api", "commit": "a" * 40},
                {"url": "https://evil.example.com/x", "path": "x", "commit": "b" * 40},
                {"url": "https://github.com/acme/api.git", "path": "elsewhere", "commit": "c" * 40}, "junk"]
    assert remote_module.sent_repos(state, reported) == [
        {"url": "https://github.com/acme/api.git", "path": "api", "commit": "a" * 40}]
    assert remote_module.sent_repos(state, "not a list") == []


def test_the_deadline_command_is_valid_shell():
    command = remote_module.set_deadline_command(1893456000, 480)
    assert subprocess.run(["bash", "-n", "-c", command]).returncode == 0
    assert "cactus: the remote session's time limit" in subprocess.run(
        ["bash", "-c", f"set -- {command.split('shutdown -h +480 ', 1)[1]}; echo \"$1\""], capture_output=True,
        text=True).stdout


def test_the_deadline_is_set_before_anything_else_is_sent(world, layout):
    state, config, calls, uploads, bundles = world()
    remote_module.continue_session(config, layout, REMOTE_ID, say=lambda _: None)
    deadline = next(i for i, c in enumerate(Shell.commands) if "/etc/cactus-deadline" in c)
    secrets = next(i for i, c in enumerate(Shell.commands) if c.startswith("rm -rf /run/cactus/"))
    assert deadline < secrets


def test_a_continuation_that_fails_stops_the_instance_again(world, layout, monkeypatch):
    state, config, calls, uploads, bundles = world()
    monkeypatch.setattr(remote_module, "prepare_bundle", lambda *a, **k: (_ for _ in ()).throw(RemoteError("no")))
    with pytest.raises(RemoteError):
        remote_module.continue_session(config, layout, REMOTE_ID, say=lambda _: None)
    assert any("shutdown -h +1" in c for c in Shell.commands)


def test_bring_back_waits_for_a_continuation(layout):
    RemoteState(id=REMOTE_ID, workspace="/w", ws_hash="h", profile="p", region="r", status=STATUS_LAUNCHED,
                instance_id="i-0123456789abcdef0").save(layout)
    held = remote_module.hold_launch(layout, REMOTE_ID)
    try:
        with pytest.raises(RemoteError, match="being started or continued"):
            remote_module.retrieve(layout, REMOTE_ID, stop_running=True, say=lambda _: None)
    finally:
        held.close()
