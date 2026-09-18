"""devcontainer.json generation and Docker helpers."""

import json
import subprocess

import pytest

from claude_session import devcontainer
from claude_session.devcontainer import (
    CLAUDE_HOME,
    CONTEXT_MOUNT,
    PERM_COMMAND_MOUNT,
    REQUESTS_MOUNT,
    RESPONSES_MOUNT,
    WorkspaceSafetyError,
    ensure_network,
    find_container_by_workspace,
    network_name,
    remove_container,
    remove_network,
    workspace_hash,
)
from claude_session.credentials import AWS_MOUNT

from .conftest import requires_posix


def generate_devcontainer_json(workspace, ws_hash="hash123", network=None, session_id="claude-s1", **flags):
    return devcontainer.generate_devcontainer_json(workspace, ws_hash, session_id, network, **flags)


def write_devcontainer_json(workspace, ws_hash="hash123", network=None, session_id="claude-s1"):
    return devcontainer.write_devcontainer_json(workspace, ws_hash, session_id, network)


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
        assert config["image"] == "claude-session-devcontainer"
        assert "features" not in config  # no per-start feature install/download
        assert "remoteEnv" not in config
        assert "DISABLE_AUTOUPDATER" not in config["containerEnv"]

    def test_claude_cli_uses_the_cli_variant_image(self, tmp_path):
        config = generate_devcontainer_json(tmp_path, "h", claude_cli=True)
        assert config["image"] == "claude-session-devcontainer-cli"
        assert "features" not in config
        assert config["containerEnv"]["DISABLE_AUTOUPDATER"] == "1"  # no self-replacement at run time

    def test_extensions_are_added_after_claude_code(self, tmp_path):
        base = generate_devcontainer_json(tmp_path, "h")["customizations"]["vscode"]["extensions"]
        assert base == ["anthropic.claude-code"]
        with_extra = generate_devcontainer_json(
            tmp_path, "h", extensions=["hashicorp.terraform", "anthropic.claude-code", "ms-python.python"],
        )["customizations"]["vscode"]["extensions"]
        # claude-code stays first and is not duplicated; the rest follow in order.
        assert with_extra == ["anthropic.claude-code", "hashicorp.terraform", "ms-python.python"]

    def test_aws_files_at_the_default_location(self, tmp_path):
        """~/.aws is the session directory, read-only: no AWS_CONFIG_FILE needed, no credentials file possible."""
        config = generate_devcontainer_json(tmp_path, "h")
        assert AWS_MOUNT == "/home/vscode/.aws"
        assert mount_for(config, AWS_MOUNT).endswith("readonly")
        assert "AWS_CONFIG_FILE" not in config["containerEnv"]
        assert "AWS_SHARED_CREDENTIALS_FILE" not in config["containerEnv"]

    def test_context_and_channel_mounts_come_together(self, tmp_path):
        """`ask_access` is one switch: the instructions file and the request channel, or neither."""
        plain = generate_devcontainer_json(tmp_path, "h")["mounts"]
        assert not any(CONTEXT_MOUNT in m or REQUESTS_MOUNT in m or PERM_COMMAND_MOUNT in m for m in plain)

        config = generate_devcontainer_json(tmp_path, "h", ask_access=True)
        assert mount_for(config, CONTEXT_MOUNT) == f"source=${{localEnv:HOME}}/.claude-session/sessions/claude-s1/context,target={CONTEXT_MOUNT},type=bind,readonly"
        assert mount_for(config, PERM_COMMAND_MOUNT).endswith("readonly")
        assert mount_for(config, RESPONSES_MOUNT).endswith("readonly")
        requests = mount_for(config, REQUESTS_MOUNT)
        assert "readonly" not in requests and "/sessions/claude-s1/requests," in requests

    def test_devcontainer_dir_is_read_only(self, tmp_path):
        config = generate_devcontainer_json(tmp_path, "h")
        assert "readonly" in mount_for(config, "/workspaces/${localWorkspaceFolderBasename}/.devcontainer")

    def test_git_mounts_only_when_present(self, tmp_path):
        assert not any(".git/" in m for m in generate_devcontainer_json(tmp_path, "h")["mounts"])

        (tmp_path / ".git" / "hooks").mkdir(parents=True)
        (tmp_path / ".git" / "config").write_text("[core]\n")
        config = generate_devcontainer_json(tmp_path, "h")
        for path in ("hooks", "config"):
            mount = mount_for(config, f"/workspaces/${{localWorkspaceFolderBasename}}/.git/{path}")
            assert mount.endswith("readonly")

    def test_network_pinned_when_available(self, tmp_path):
        assert "--network=claude-session-h" in generate_devcontainer_json(tmp_path, "h", "claude-session-h")["runArgs"]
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

    def test_no_host_secrets_mounted(self, tmp_path):
        """Only the session's own aws/ directory reaches ~/.aws; the host's never does."""
        mounts = generate_devcontainer_json(tmp_path, "h", ask_access=True)["mounts"]
        sources = [m.split(",")[0].removeprefix("source=") for m in mounts]
        for forbidden in ("/.aws", "docker.sock", "/.ssh", "/.gitconfig", "claude-auth"):
            assert not any(forbidden in s for s in sources), forbidden
        assert all(s.startswith(("${localEnv:HOME}/.claude-session/", "${localWorkspaceFolder}")) for s in sources)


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

    @requires_posix
    def test_refuses_symlinked_devcontainer_dir(self, tmp_path):
        """A symlinked .devcontainer would turn a write into an arbitrary write."""
        (tmp_path / "elsewhere").mkdir()
        workspace = tmp_path / "ws"
        workspace.mkdir()
        (workspace / ".devcontainer").symlink_to(tmp_path / "elsewhere")
        with pytest.raises(WorkspaceSafetyError):
            write_devcontainer_json(workspace, "h")

    @requires_posix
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

    def test_find_and_remove_container(self, fake_docker, monkeypatch):
        monkeypatch.setattr(devcontainer, "detect_platform", lambda: "linux")
        assert find_container_by_workspace("/home/u/p") is None
        fake_docker.container_for("/home/u/p", "cafe0000cafe")
        assert find_container_by_workspace("/home/u/p") == "cafe0000cafe"
        assert remove_container("cafe0000cafe")
        assert find_container_by_workspace("/home/u/p") is None

    def test_find_container_tries_unc_path_on_wsl(self, fake_docker, monkeypatch):
        """VS Code on Windows labels the container with the UNC path."""
        monkeypatch.setattr(devcontainer, "detect_platform", lambda: "wsl")
        monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu-24.04")
        fake_docker.container_for("\\\\wsl.localhost\\Ubuntu-24.04\\home\\u\\p", "beef")
        assert find_container_by_workspace("/home/u/p") == "beef"

    def test_docker_missing_is_a_failure_not_a_crash(self, monkeypatch):
        def missing(*a, **k):
            raise FileNotFoundError("docker")

        monkeypatch.setattr(subprocess, "run", missing)
        assert devcontainer._docker("ps").returncode == 1
        assert not ensure_network("n")

    def test_network_name(self):
        assert network_name("abc") == "claude-session-abc"

    def test_devcontainer_image_name(self):
        assert devcontainer.devcontainer_image(False) == "claude-session-devcontainer"
        assert devcontainer.devcontainer_image(True) == "claude-session-devcontainer-cli"

    def test_ensure_image_builds_only_when_absent(self, monkeypatch):
        calls = []
        present = {"claude-session-devcontainer": False}

        def fake_docker(*args, **kwargs):
            calls.append(list(args))
            if args[0] == "image":  # inspect
                return subprocess.CompletedProcess(args, 0 if present[args[-1]] else 1, "", "")
            if args[0] == "build":
                present["claude-session-devcontainer"] = True
                return subprocess.CompletedProcess(args, 0, "built", "")
            return subprocess.CompletedProcess(args, 1, "", "")

        monkeypatch.setattr(devcontainer, "_docker", fake_docker)
        built, msg = devcontainer.ensure_devcontainer_image("claude-session-devcontainer", claude_cli=False)
        assert built and "built" in msg
        assert any(a[0] == "build" and "INCLUDE_CLAUDE_CLI=false" in a for a in calls)
        # Second call: present now, so no rebuild.
        calls.clear()
        built, msg = devcontainer.ensure_devcontainer_image("claude-session-devcontainer")
        assert not built and "ready" in msg
        assert not any(a[0] == "build" for a in calls)

    def test_ensure_image_reports_a_docker_failure(self, monkeypatch):
        monkeypatch.setattr(devcontainer, "_docker", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "boom"))
        built, msg = devcontainer.ensure_devcontainer_image("claude-session-devcontainer")
        assert not built and "could not build" in msg
