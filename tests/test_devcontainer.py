"""devcontainer.json generation and Docker helpers."""

import base64
import json
import subprocess
from pathlib import Path

import pytest

from cactus import devcontainer
from cactus.launcher import VSCODE, attached
from cactus.devcontainer import (
    CLAUDE_HOME,
    CONTEXT_MOUNT,
    FORWARDED_SOCKETS,
    SOCKET_BLOCK_FILE,
    PERM_COMMAND_MOUNT,
    REQUESTS_MOUNT,
    RESPONSES_MOUNT,
    WorkspaceSafetyError,
    ensure_network,
    find_container_by_workspace,
    remove_container,
    remove_network,
    workspace_hash,
)
from cactus.credentials import AWS_MOUNT


def generate_devcontainer_json(workspace, ws_hash="hash123", network=None, session_id="cactus-s1", **flags):
    return devcontainer.generate_devcontainer_json(workspace, ws_hash, session_id, network, **flags)


def write_devcontainer_json(workspace, ws_hash="hash123", network=None, session_id="cactus-s1"):
    """With Dev Containers: the file in the workspace, where the editor looks for it."""
    return devcontainer.write_devcontainer_json(workspace, ws_hash, session_id, network,
                                                editor=attached(VSCODE, "dev-container"))


def mount_for(config: dict, target: str) -> str:
    """The mount whose target is exactly `target`."""
    for mount in config["mounts"]:
        if f"target={target}," in mount or mount.endswith(f"target={target}"):
            return mount
    raise AssertionError(f"no mount with target={target} in {config['mounts']}")


class TestWorkspaceHash:
    def test_stable_and_short(self):
        assert workspace_hash("/home/u/p") == workspace_hash("/home/u/p")
        assert workspace_hash("/home/u/p") != workspace_hash("/home/u/q")
        assert len(workspace_hash("/x")) == 12


class TestGenerate:
    def test_credentials_are_per_session_and_read_only(self, tmp_path):
        a = mount_for(generate_devcontainer_json(tmp_path, session_id="claude-a"), AWS_MOUNT)
        b = mount_for(generate_devcontainer_json(tmp_path, session_id="claude-b"), AWS_MOUNT)
        assert "/sessions/claude-a/aws," in a
        assert a.endswith("readonly")
        assert a != b

    def test_claude_home_is_per_workspace(self, tmp_path):
        """~/.claude holds IDE tokens and session keys: never shared."""
        a = mount_for(generate_devcontainer_json(tmp_path, "aaaaaaaaaaaa"), CLAUDE_HOME)
        b = mount_for(generate_devcontainer_json(tmp_path, "bbbbbbbbbbbb"), CLAUDE_HOME)
        assert "/workspaces/aaaaaaaaaaaa/claude-data" in a
        assert a != b

    def test_login_is_not_wired_inside_the_container(self, tmp_path):
        """The shared login is synced by the host into claude-data: no auth mount, no symlink, nothing at start."""
        config = generate_devcontainer_json(tmp_path, "h")
        assert not any("claude-auth" in m for m in config["mounts"])
        assert "postStartCommand" not in config and "postCreateCommand" not in config

    def test_tools_come_from_a_prebuilt_image_not_per_start_features(self, tmp_path):
        """The tools image (aws + terraform) is built once and referenced by name; nothing at start."""
        config = generate_devcontainer_json(tmp_path, "h")
        assert config["image"] == "cactus-devcontainer"
        assert "features" not in config  # no per-start feature install/download
        assert "remoteEnv" not in config
        assert "DISABLE_AUTOUPDATER" not in config["containerEnv"]

    def test_agent_cli_uses_the_cli_variant_image(self, tmp_path):
        config = generate_devcontainer_json(tmp_path, "h", agent_cli=True)
        assert config["image"] == "cactus-devcontainer-cli"
        assert "features" not in config
        assert config["containerEnv"]["DISABLE_AUTOUPDATER"] == "1"  # no self-replacement at run time

    def test_the_editors_image_replaces_the_tools_image(self, tmp_path):
        """The tools image with the editor's server installed (sshremote.ensure_editor_image)."""
        config = generate_devcontainer_json(tmp_path, "h", agent_cli=True, image="cactus-devcontainer-cli-vscode")
        assert config["image"] == "cactus-devcontainer-cli-vscode"
        assert config["containerEnv"]["DISABLE_AUTOUPDATER"] == "1"  # the rest follows the tools image's variant

    def test_extensions_are_added_after_the_builtin_ones(self, tmp_path):
        base = generate_devcontainer_json(tmp_path, "h")["customizations"]["vscode"]["extensions"]
        assert base == ["anthropic.claude-code", "ms-vscode.live-server"]  # Claude Code and Live Preview, always
        with_extra = generate_devcontainer_json(
            tmp_path, "h", extensions=["hashicorp.terraform", "anthropic.claude-code", "ms-python.python", "ms-vscode.live-server"],
        )["customizations"]["vscode"]["extensions"]
        # The built-in ones stay first and are not duplicated; the rest follow in order.
        assert with_extra == ["anthropic.claude-code", "ms-vscode.live-server", "hashicorp.terraform", "ms-python.python"]

    def test_aws_files_at_the_default_location(self, tmp_path):
        """~/.aws is the session directory, read-only: no AWS_CONFIG_FILE needed, no credentials file possible."""
        config = generate_devcontainer_json(tmp_path, "h")
        assert AWS_MOUNT == "/home/vscode/.aws"
        assert mount_for(config, AWS_MOUNT).endswith("readonly")
        assert "AWS_CONFIG_FILE" not in config["containerEnv"]
        assert "AWS_SHARED_CREDENTIALS_FILE" not in config["containerEnv"]

    def test_context_and_channel_mounts_come_together(self, tmp_path):
        """
        `ask_access` is one switch for the request channel (the instructions
        are in the managed directory, which is always mounted: it carries the
        journal's hooks).
        """
        base = (Path.home() / ".cactus").as_posix()
        plain = generate_devcontainer_json(tmp_path, "h")
        assert not any(REQUESTS_MOUNT in m or PERM_COMMAND_MOUNT in m for m in plain["mounts"])
        assert mount_for(plain, CONTEXT_MOUNT) == f"source={base}/sessions/cactus-s1/context,target={CONTEXT_MOUNT},type=bind,readonly"

        config = generate_devcontainer_json(tmp_path, "h", ask_access=True)
        assert mount_for(config, PERM_COMMAND_MOUNT).endswith("readonly")
        assert mount_for(config, RESPONSES_MOUNT).endswith("readonly")
        requests = mount_for(config, REQUESTS_MOUNT)
        assert "readonly" not in requests and "/sessions/cactus-s1/requests," in requests

    def test_devcontainer_dir_is_read_only(self, tmp_path):
        config = generate_devcontainer_json(tmp_path, "h", editor=attached(VSCODE, "dev-container"))
        assert "readonly" in mount_for(config, "/workspaces/${localWorkspaceFolderBasename}/.devcontainer")
        # Over SSH there is none in the workspace to protect (devcontainer_file).
        assert not any(".devcontainer" in m for m in generate_devcontainer_json(tmp_path, "h")["mounts"])

    def test_git_mounts_only_when_present(self, tmp_path):
        assert not any(".git/" in m for m in generate_devcontainer_json(tmp_path, "h")["mounts"])

        (tmp_path / ".git" / "hooks").mkdir(parents=True)
        (tmp_path / ".git" / "config").write_text("[core]\n")
        config = generate_devcontainer_json(tmp_path, "h")
        for path in ("hooks", "config"):
            mount = mount_for(config, f"/workspaces/${{localWorkspaceFolderBasename}}/.git/{path}")
            assert mount.endswith("readonly")

    def test_the_git_directory_is_a_mount_point_so_it_cannot_be_moved_aside(self, tmp_path):
        """
        Renaming .git and making a new one would escape the read-only hooks and config: a mount point cannot be
        renamed, so .git is bound onto itself (read-write: git writes inside it).
        """
        (tmp_path / ".git" / "hooks").mkdir(parents=True)
        mount = mount_for(generate_devcontainer_json(tmp_path, "h"), "/workspaces/${localWorkspaceFolderBasename}/.git")
        assert mount == f"source={tmp_path.as_posix()}/.git,target=/workspaces/${{localWorkspaceFolderBasename}}/.git,type=bind"

        (tmp_path / "pointer").mkdir()
        (tmp_path / "pointer" / ".git").write_text("gitdir: ../.git\n")  # a submodule or a linked worktree
        assert not any(m.endswith("/.git,type=bind") for m in generate_devcontainer_json(tmp_path / "pointer")["mounts"])

    def test_network_pinned_when_available(self, tmp_path):
        assert "--network=cactus-h" in generate_devcontainer_json(tmp_path, "h", "cactus-h")["runArgs"]
        assert not any(a.startswith("--network=") for a in generate_devcontainer_json(tmp_path, "h", None)["runArgs"])

    def test_hardening_run_args(self, tmp_path):
        run_args = generate_devcontainer_json(tmp_path, "h")["runArgs"]
        assert "--cap-drop=ALL" in run_args
        assert "--security-opt=no-new-privileges:true" in run_args
        assert not any("privileged" in a for a in run_args)

    def test_container_env(self, tmp_path):
        env = generate_devcontainer_json(tmp_path, "h")["containerEnv"]
        assert env["AWS_SDK_LOAD_CONFIG"] == "1"
        assert env["AWS_EC2_METADATA_DISABLED"] == "true"
        assert env["CLAUDE_CONFIG_DIR"] == CLAUDE_HOME
        assert env["NPM_CONFIG_IGNORE_SCRIPTS"] == "true"
        assert env["DISABLE_IAM_POLICY_AUTOPILOT_TELEMETRY"] == "true"
        # git reads only the session's own config: not the ~/.gitconfig VS Code
        # copies in, nor the credential helper it installs (gitaccess.py)
        assert env["GIT_CONFIG_GLOBAL"] == "/run/cactus/git/gitconfig" and env["GIT_CONFIG_NOSYSTEM"] == "1"

    def test_no_host_secrets_mounted(self, tmp_path):
        """Only the session's own aws/ directory reaches ~/.aws; the host's never does."""
        mounts = generate_devcontainer_json(tmp_path, "h", ask_access=True)["mounts"]
        sources = [m.split(",")[0].removeprefix("source=") for m in mounts]
        for forbidden in ("/.aws", "docker.sock", "/.ssh", "/.gitconfig", "claude-auth"):
            assert not any(forbidden in s for s in sources), forbidden
        assert all(s.startswith(((Path.home() / ".cactus").as_posix() + "/", tmp_path.as_posix() + "/")) for s in sources)

    def test_mount_sources_are_absolute_host_paths_under_the_tools_own_directory(self, tmp_path):
        """No ${localEnv:HOME}: VS Code on Windows has no HOME, and the layout may live elsewhere."""
        mounts = generate_devcontainer_json(tmp_path / "ws", "h", cactus_home=tmp_path / "cactus-home")["mounts"]
        assert not any("${localEnv" in m or "${localWorkspaceFolder}" in m for m in mounts)
        assert any(m.startswith(f"source={(tmp_path / 'cactus-home').as_posix()}/sessions/") for m in mounts)

    def test_vs_code_does_not_forward_a_container_port_onto_the_api(self, tmp_path):
        attributes = generate_devcontainer_json(tmp_path, "h")["portsAttributes"]
        assert attributes == {"8420": {"onAutoForward": "ignore"}}

    def test_the_container_carries_the_tools_own_workspace_label(self, tmp_path):
        run_args = generate_devcontainer_json(tmp_path, "abc123def456")["runArgs"]
        assert f"--label={devcontainer.WORKSPACE_LABEL}=abc123def456" in run_args


class TestForwardedSockets:
    """
    VS Code forwards the host gpg-agent and X11 sockets into every container on
    its own; an empty read-only file over each path stops the relay binding it.
    """

    def test_blocked_by_default(self, tmp_path):
        config = generate_devcontainer_json(tmp_path, session_id="cactus-s1")
        for socket_path in FORWARDED_SOCKETS:
            mount = mount_for(config, socket_path)
            assert f"/sessions/cactus-s1/{SOCKET_BLOCK_FILE}" in mount
            assert mount.endswith("readonly")

    def test_no_display_is_forwarded_at_another_number(self, tmp_path):
        """
        Dev Containers forwards the host's X11 display at the next free number when X0 is taken, and Wayland
        too, unless the container already has a display: it gets one that leads nowhere.
        """
        env = generate_devcontainer_json(tmp_path)["containerEnv"]
        assert env["DISPLAY"] == ":0" and "/tmp/.X11-unix/X0" in FORWARDED_SOCKETS  # the blocked path  # nosec B108
        assert env["WAYLAND_DISPLAY"]

    def test_ensure_mount_sources_creates_a_file_not_a_directory(self, tmp_path):
        """Docker turns a missing bind source into a directory, which shadows nothing."""
        devcontainer.ensure_mount_sources(tmp_path)
        path = tmp_path / SOCKET_BLOCK_FILE
        assert path.is_file() and path.stat().st_size == 0
        assert (tmp_path / devcontainer.CONTROL_DIR).is_dir()  # the host writes the stop marker there
        devcontainer.ensure_mount_sources(tmp_path)  # idempotent

    def test_the_control_directory_is_mounted_read_only_in_every_session(self, tmp_path):
        for kwargs in ({}, {"ask_access": True}, {"aws_credentials": False}):
            config = devcontainer.generate_devcontainer_json(tmp_path, "abc123", "cactus-s1", **kwargs)
            control = [m for m in config["mounts"] if f"target={devcontainer.CONTROL_MOUNT}," in m]
            assert len(control) == 1 and control[0].endswith(",readonly")
            assert f"/sessions/cactus-s1/{devcontainer.CONTROL_DIR}," in control[0]


class TestNoAwsCredentials:
    def test_aws_is_not_mounted(self, tmp_path):
        """`-p none`: there is no credential file, so ~/.aws must not be mounted."""
        config = generate_devcontainer_json(tmp_path, aws_credentials=False)
        assert not any(f"target={AWS_MOUNT}" in m for m in config["mounts"])

    def test_everything_else_is_unchanged(self, tmp_path):
        config = generate_devcontainer_json(tmp_path, aws_credentials=False)
        assert mount_for(config, CLAUDE_HOME)
        assert "--security-opt=no-new-privileges:true" in config["runArgs"]
        assert config["containerEnv"]["AWS_EC2_METADATA_DISABLED"] == "true"


class TestWrite:
    def test_writes_valid_json_and_reports_protected_paths(self, tmp_path):
        (tmp_path / ".git" / "hooks").mkdir(parents=True)
        protected = write_devcontainer_json(tmp_path, "h", "net")
        data = json.loads((tmp_path / ".devcontainer" / "devcontainer.json").read_text())
        assert data["name"] == "Claude Code Session h"  # the hash lets `stop` find the VS Code window
        assert protected == [".git/hooks"]

    def test_overwrites_existing(self, tmp_path):
        (tmp_path / ".devcontainer").mkdir()
        (tmp_path / ".devcontainer" / "devcontainer.json").write_text('{"stale": true}')
        write_devcontainer_json(tmp_path, "h")
        assert "stale" not in (tmp_path / ".devcontainer" / "devcontainer.json").read_text()

    def test_refuses_symlinked_devcontainer_dir(self, tmp_path):
        """A symlinked .devcontainer would turn a write into an arbitrary write."""
        (tmp_path / "elsewhere").mkdir()
        workspace = tmp_path / "ws"
        workspace.mkdir()
        (workspace / ".devcontainer").symlink_to(tmp_path / "elsewhere")
        with pytest.raises(WorkspaceSafetyError):
            write_devcontainer_json(workspace, "h")

    def test_over_ssh_the_workspace_gets_no_devcontainer(self, tmp_path):
        """cactus starts the container itself with `--config`: the file stays in the session's directory."""
        workspace, home = tmp_path / "ws", tmp_path / ".cactus"
        workspace.mkdir()
        devcontainer.write_devcontainer_json(workspace, "h", "cactus-s1", "net", cactus_home=home, editor=VSCODE)
        written = devcontainer.devcontainer_file(workspace, "cactus-s1", VSCODE, home)
        assert written == home / "sessions" / "cactus-s1" / "devcontainer" / "devcontainer.json"
        data = json.loads(written.read_text())
        assert not (workspace / ".devcontainer").exists()
        # No mount point in the workspace either: Docker would create the folder there.
        assert not any(".devcontainer" in m for m in data["mounts"])
        assert "--name=cactus-h" in data["runArgs"]

    def test_refuses_symlinked_devcontainer_file(self, tmp_path):
        (tmp_path / "target.json").write_text("{}")
        (tmp_path / ".devcontainer").mkdir()
        (tmp_path / ".devcontainer" / "devcontainer.json").symlink_to(tmp_path / "target.json")
        with pytest.raises(WorkspaceSafetyError):
            write_devcontainer_json(tmp_path, "h")


class TestDocker:
    def test_ensure_network_creates_once(self, fake_docker):
        assert ensure_network("n")
        assert ensure_network("n")
        creates = [c for c in fake_docker.calls if c[:2] == ["network", "create"]]
        assert len(creates) == 1

    def test_ensure_network_false_without_docker(self, fake_docker):
        fake_docker.available = False
        assert not ensure_network("n")

    def test_remove_network(self, fake_docker):
        ensure_network("n")
        assert remove_network("n")
        assert not remove_network("n")

    def test_find_and_remove_container(self, fake_docker):
        assert find_container_by_workspace("/home/u/p") is None
        fake_docker.container_for("/home/u/p", "cafe0000cafe")
        assert find_container_by_workspace("/home/u/p") == "cafe0000cafe"
        assert remove_container("cafe0000cafe")
        assert find_container_by_workspace("/home/u/p") is None

    def test_a_container_is_found_by_the_tools_own_label_only(self, fake_docker):
        """Not by Dev Containers' `devcontainer.local_folder` label, the editor's view of the path."""
        find_container_by_workspace("/home/u/p")
        assert [c for c in fake_docker.calls if c[0] == "ps"] == [
            ["ps", "-aq", "--filter", f"label={devcontainer.WORKSPACE_LABEL}={devcontainer.workspace_hash('/home/u/p')}"]]

    def test_docker_context_only_when_not_the_default(self, monkeypatch):
        answers = {"colima\n": "colima", "default\n": None, "": None}
        for stdout, expected in answers.items():
            monkeypatch.setattr(devcontainer, "_docker", lambda *a, out=stdout: subprocess.CompletedProcess(a, 0, out, ""))
            assert devcontainer.docker_context() == expected
        monkeypatch.setattr(devcontainer, "_docker", lambda *a: subprocess.CompletedProcess(a, 1, "colima\n", "old CLI"))
        assert devcontainer.docker_context() is None

    def test_docker_missing_is_a_failure_not_a_crash(self, monkeypatch):
        def missing(*a, **k):
            raise FileNotFoundError("docker")

        monkeypatch.setattr(subprocess, "run", missing)
        assert devcontainer._docker("ps").returncode == 1
        assert not ensure_network("n")

    def test_tools_get_their_own_image_and_build_arg(self, monkeypatch, tmp_path):
        """A `tools` set names its own image (order-independent) and reaches the build as one arg."""
        with_tools = devcontainer.devcontainer_image(False, ["ripgrep", "jq"])
        assert with_tools.startswith("cactus-devcontainer-") and with_tools != "cactus-devcontainer"
        assert with_tools == devcontainer.devcontainer_image(False, ["jq", "ripgrep"])
        assert devcontainer.devcontainer_image(True, ["jq"]).startswith("cactus-devcontainer-cli-")
        assert devcontainer.devcontainer_image(False, []) == "cactus-devcontainer"

        calls = []

        def fake_docker(*args, **kwargs):
            calls.append(list(args))
            return subprocess.CompletedProcess(args, 1 if args[0] == "image" else 0, "", "")

        monkeypatch.setattr(devcontainer, "_docker", fake_docker)
        devcontainer.ensure_devcontainer_image(with_tools, tools=["ripgrep", "jq"])
        build = next(a for a in calls if a[0] == "build")
        assert "EXTRA_APT_PACKAGES=jq ripgrep" in build and with_tools in build

        config = devcontainer.generate_devcontainer_json(tmp_path, "abc", "cactus-1", tools=["jq"])
        assert config["image"] == devcontainer.devcontainer_image(False, ["jq"])

    def test_built_in_tools_left_out_reach_the_build_and_name_their_image(self, monkeypatch):
        calls = []

        def fake_docker(*args, **kwargs):
            calls.append(list(args))
            return subprocess.CompletedProcess(args, 1 if args[0] == "image" else 0, "", "")

        monkeypatch.setattr(devcontainer, "_docker", fake_docker)
        image = devcontainer.devcontainer_image(False, ["-terraform", "jq"])
        assert image != devcontainer.devcontainer_image(False, ["jq"])
        devcontainer.ensure_devcontainer_image(image, tools=["-terraform", "jq"])
        build = next(a for a in calls if a[0] == "build")
        assert "EXTRA_APT_PACKAGES=jq" in build and "WITHOUT_TOOLS=terraform" in build

    def test_ensure_image_builds_only_when_absent(self, monkeypatch):
        calls = []
        # The image label holds the digest of the Dockerfile it was built from;
        # `docker image inspect --format` prints it (empty string when absent).
        label = {"cactus-devcontainer": None}

        def fake_docker(*args, **kwargs):
            calls.append(list(args))
            if args[0] == "image":  # inspect --format '{{index .Config.Labels "..."}}'
                stored = label[args[-1]]
                if stored is None:
                    return subprocess.CompletedProcess(args, 1, "", "No such image")
                return subprocess.CompletedProcess(args, 0, stored + "\n", "")
            if args[0] == "build":
                label["cactus-devcontainer"] = dict(zip(args, args[1:], strict=False))["--label"].split("=", 1)[1]
                return subprocess.CompletedProcess(args, 0, "built", "")
            return subprocess.CompletedProcess(args, 1, "", "")

        monkeypatch.setattr(devcontainer, "_docker", fake_docker)
        built, msg = devcontainer.ensure_devcontainer_image("cactus-devcontainer", agent_cli=False)
        assert built and "built" in msg
        assert any(a[0] == "build" and "AGENT_CLI_PACKAGE=" in a for a in calls)
        assert label["cactus-devcontainer"] == devcontainer.dockerfile_digest()
        # Second call: present and built from this Dockerfile, so no rebuild.
        calls.clear()
        built, msg = devcontainer.ensure_devcontainer_image("cactus-devcontainer")
        assert not built and "ready" in msg
        assert not any(a[0] == "build" for a in calls)

    def test_ensure_image_rebuilds_when_the_dockerfile_changed(self, monkeypatch):
        """An image from an older Dockerfile is missing its newer layers; rebuild it."""
        calls = []

        def fake_docker(*args, **kwargs):
            calls.append(list(args))
            if args[0] == "image":
                return subprocess.CompletedProcess(args, 0, "an-older-digest\n", "")
            return subprocess.CompletedProcess(args, 0, "built", "")

        monkeypatch.setattr(devcontainer, "_docker", fake_docker)
        built, msg = devcontainer.ensure_devcontainer_image("cactus-devcontainer")
        assert built and "built" in msg
        assert any(a[0] == "build" for a in calls)

    def test_ensure_image_reports_a_docker_failure(self, monkeypatch):
        monkeypatch.setattr(devcontainer, "_docker", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "boom"))
        built, msg = devcontainer.ensure_devcontainer_image("cactus-devcontainer")
        assert not built and "Could not build" in msg and "ca-certificates.pem" in msg

    def test_a_failed_rebuild_keeps_the_image_built_before(self, monkeypatch):
        """Offline, or a download refused: the session starts from the older image instead of failing."""
        monkeypatch.setattr(devcontainer, "_docker", lambda *a, **k: subprocess.CompletedProcess(
            a, 0 if a[0] == "image" else 1, "an-older-digest\n" if a[0] == "image" else "", "network down"))
        built, msg = devcontainer.ensure_devcontainer_image("cactus-devcontainer")
        assert not built and "could not rebuild" in msg and "starts from the one built before" in msg

    def test_extra_cas(self, monkeypatch, tmp_path):
        """~/.cactus/ca-certificates.pem: checked, then a build arg and part of the image's label."""
        path = tmp_path / "ca-certificates.pem"
        assert devcontainer.extra_ca(path) == ""
        for bad in ("not a certificate", "-----BEGIN CERTIFICATE-----\n-----BEGIN PRIVATE KEY-----\n"):  # refused on purpose  # pragma: allowlist secret
            path.write_text(bad)
            with pytest.raises(ValueError, match="expected PEM certificates"):
                devcontainer.extra_ca(path)
        pem = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n"
        path.write_text(pem)
        assert devcontainer.extra_ca(path) == pem
        calls = []
        monkeypatch.setattr(devcontainer, "_docker", lambda *a, **k: calls.append(a) or subprocess.CompletedProcess(
            a, 0, devcontainer.dockerfile_digest() + "\n" if a[0] == "image" else "", ""))
        devcontainer.ensure_devcontainer_image("img", ca=pem)  # built without them: rebuilt
        build = next(c for c in calls if c[0] == "build")
        arg = next(a for a in build if a.startswith("EXTRA_CA_CERTS="))
        assert base64.b64decode(arg.split("=", 1)[1]).decode() == pem
        assert f"{devcontainer.DOCKERFILE_LABEL}={devcontainer.with_ca(devcontainer.dockerfile_digest(), pem)}" in build

    def test_extra_cas_fit_one_build_arg(self, tmp_path):
        """The largest file accepted still fits Linux's limit on one argument (MAX_ARG_STRLEN, 128 KiB)."""
        path = tmp_path / "ca-certificates.pem"
        head, tail = "-----BEGIN CERTIFICATE-----\n", "-----END CERTIFICATE-----\n"
        path.write_text(head + "A" * (devcontainer.MAX_CA_BYTES - len(head) - len(tail)) + tail)
        arg = devcontainer.ca_build_args(devcontainer.extra_ca(path))[1]
        assert len(arg.encode()) < 128 * 1024
        path.write_text(head + "A" * devcontainer.MAX_CA_BYTES + tail)
        with pytest.raises(ValueError, match="larger than"):
            devcontainer.extra_ca(path)


class TestAgentsAndEditors:
    """What the container sees with Codex, and with an editor that attaches over SSH (Kiro)."""

    def test_codex_home_managed_directory_and_extension(self, tmp_path):
        from cactus.agents import CODEX
        config = generate_devcontainer_json(tmp_path, agents=CODEX, agent_cli=True)
        base = (Path.home() / ".cactus").as_posix()
        assert mount_for(config, "/home/vscode/.codex") == \
            f"source={base}/workspaces/hash123/codex-data,target=/home/vscode/.codex,type=bind"
        assert mount_for(config, "/etc/codex").endswith("readonly")
        assert not any("/home/vscode/.claude" in m for m in config["mounts"])
        assert config["containerEnv"]["CODEX_HOME"] == "/home/vscode/.codex"
        assert "DISABLE_AUTOUPDATER" not in config["containerEnv"]  # Claude Code's switch
        assert config["customizations"]["vscode"]["extensions"][0] == "openai.chatgpt"
        assert config["image"] == "cactus-devcontainer-cli-codex" and config["name"] == "Codex Session hash123"

    def test_both_agents(self, tmp_path):
        from cactus.agents import CLAUDE_CODE, CODEX
        config = generate_devcontainer_json(tmp_path, agents=(CLAUDE_CODE, CODEX), agent_cli=True, bedrock=True)
        for home in ("/home/vscode/.claude", "/home/vscode/.codex"):
            assert mount_for(config, home).endswith(f"target={home},type=bind")
        # One context directory, each agent's managed directory: their files have different names.
        assert mount_for(config, "/etc/claude-code").split(",")[0] == mount_for(config, "/etc/codex").split(",")[0]
        assert config["containerEnv"]["CLAUDE_CONFIG_DIR"] == "/home/vscode/.claude"
        assert config["containerEnv"]["CODEX_HOME"] == "/home/vscode/.codex"
        assert config["containerEnv"]["DISABLE_AUTOUPDATER"] == "1"
        assert config["customizations"]["vscode"]["extensions"][:3] == ["anthropic.claude-code", "openai.chatgpt",
                                                                        "ms-vscode.live-server"]
        assert config["customizations"]["vscode"]["settings"]["claudeCode.disableLoginPrompt"] is True
        assert config["image"] == "cactus-devcontainer-cli-claude-code-codex"
        assert config["name"] == "Claude Code and Codex Session hash123"
        assert devcontainer.devcontainer_image(True, None, (CODEX, CLAUDE_CODE)) == config["image"]  # not by order

    def test_mcp_only_gets_its_own_image_with_the_proxy(self, monkeypatch):
        """mcp_only: AWS's MCP proxy is installed in an image of its own; without it, the build arg is empty."""
        assert devcontainer.devcontainer_image(False, None, aws_mcp=True) == "cactus-devcontainer-aws-mcp"
        assert devcontainer.devcontainer_image(True, ["jq"], aws_mcp=True).startswith("cactus-devcontainer-cli-aws-mcp-")
        calls = []
        monkeypatch.setattr(devcontainer, "_docker", lambda *a, **k: calls.append(a) or
                            subprocess.CompletedProcess(a, 1 if a[0] == "image" else 0, "", ""))
        devcontainer.ensure_devcontainer_image("img", aws_mcp=True)
        devcontainer.ensure_devcontainer_image("img")
        with_proxy, without = (c for c in calls if c[0] == "build")
        assert "AWS_MCP_PROXY=1" in with_proxy and "AWS_MCP_PROXY=" in without

    def test_both_clis_in_one_build(self, monkeypatch):
        from cactus.agents import CLAUDE_CODE, CODEX
        calls = []
        monkeypatch.setattr(devcontainer, "_docker", lambda *a, **k: calls.append(a) or
                            subprocess.CompletedProcess(a, 1 if a[0] == "image" else 0, "", ""))
        devcontainer.ensure_devcontainer_image("img", agent_cli=True, agents=(CLAUDE_CODE, CODEX))
        build = next(c for c in calls if c[0] == "build")
        assert "AGENT_CLI_PACKAGE=@anthropic-ai/claude-code @openai/codex" in build

    def test_the_journal_channel(self, tmp_path):
        config = generate_devcontainer_json(tmp_path)
        assert mount_for(config, "/usr/local/bin/cactus-record").endswith("/bin/cactus-record,target=/usr/local/bin/cactus-record,type=bind,readonly")
        assert "readonly" not in mount_for(config, devcontainer.RECORD_MOUNT)
        assert mount_for(config, devcontainer.RECORD_ACK_MOUNT).endswith("readonly")
        assert not any(devcontainer.RECORD_MOUNT in m for m in generate_devcontainer_json(tmp_path, record=False)["mounts"])

    def test_kiro_gets_a_named_container_and_the_ssh_key(self, tmp_path):
        from cactus.launcher import KIRO, VSCODE, attached
        config = generate_devcontainer_json(tmp_path, editor=KIRO)
        assert "--name=cactus-hash123" in config["runArgs"]
        assert mount_for(config, devcontainer.SSH_MOUNT).endswith("/ssh,target=/run/cactus/ssh,type=bind,readonly")
        # Kiro's own AI signs in in the container: its login, inside the read-only ~/.aws, after it.
        login = mount_for(config, "/home/vscode/.aws/sso/cache")
        assert login.endswith("/workspaces/hash123/kiro-data,target=/home/vscode/.aws/sso/cache,type=bind")
        assert config["mounts"].index(mount_for(config, "/home/vscode/.aws")) < config["mounts"].index(login)
        # VS Code attaches over SSH too by default; with its Dev Containers it needs neither.
        assert "--name=cactus-hash123" in generate_devcontainer_json(tmp_path, editor=VSCODE)["runArgs"]
        plain = generate_devcontainer_json(tmp_path, editor=attached(VSCODE, "dev-container"))
        assert not any(a.startswith("--name=") for a in plain["runArgs"])
        assert not any(devcontainer.SSH_MOUNT in m or "kiro-data" in m for m in plain["mounts"])

    def test_image_names_per_agent(self):
        from cactus.agents import CODEX
        assert devcontainer.devcontainer_image(False, None, CODEX) == "cactus-devcontainer"
        assert devcontainer.devcontainer_image(True) == "cactus-devcontainer-cli"
        assert devcontainer.devcontainer_image(True, ["jq"], CODEX).startswith("cactus-devcontainer-cli-codex-")

    def test_the_agents_cli_is_the_build_argument(self, monkeypatch):
        from cactus.agents import CODEX
        calls = []
        monkeypatch.setattr(devcontainer, "_docker", lambda *a, **k: calls.append(a) or subprocess.CompletedProcess(
            a, 1 if a[0] == "image" else 0, stdout="", stderr=""))
        devcontainer.ensure_devcontainer_image("img", True, None, CODEX)
        assert any(a[0] == "build" and "AGENT_CLI_PACKAGE=@openai/codex" in a for a in calls)

    def test_mount_sources_for_the_journal(self, tmp_path):
        devcontainer.ensure_mount_sources(tmp_path)
        assert all((tmp_path / name).is_dir() for name in ("record", "record-ack", "context", "control"))
