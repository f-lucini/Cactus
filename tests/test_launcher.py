"""VS Code launcher."""

import base64
import json
import subprocess
from pathlib import Path

import pytest
from unittest.mock import patch

from cactus import host, launcher

from cactus.launcher import (
    close_editor_window,
    detect_platform,
    devcontainer_uri,
    open_in_devcontainer,
    powershell_literal,
    wsl_path_to_unc,
)


# The editors as their Dev Containers extensions attach them (attach: dev-container).
VSCODE_DC = launcher.attached(launcher.VSCODE, "dev-container")
CURSOR_DC = launcher.attached(launcher.CURSOR, "dev-container")


def decode_uri(uri: str) -> tuple[dict, str]:
    assert uri.startswith("vscode-remote://dev-container+")
    hex_part, _, path = uri.removeprefix("vscode-remote://dev-container+").partition("/")
    return json.loads(bytes.fromhex(hex_part)), "/" + path


class TestDetectPlatform:
    def test_linux(self):
        with patch("platform.system", return_value="Linux"), patch("platform.release", return_value="6.1.0-generic"), \
                patch.object(host, "_proc_version", return_value="linux version 6.1.0"):
            assert detect_platform() == "linux"

    def test_wsl_from_release(self):
        with patch("platform.system", return_value="Linux"), \
                patch("platform.release", return_value="5.15.146.1-microsoft-standard-WSL2"):
            assert detect_platform() == "wsl"

    def test_wsl_from_proc_version(self):
        with patch("platform.system", return_value="Linux"), patch("platform.release", return_value="6.6.0"), \
                patch.object(host, "_proc_version", return_value="... microsoft ..."):
            assert detect_platform() == "wsl"

    def test_macos_and_other(self):
        with patch("platform.system", return_value="Darwin"):
            assert detect_platform() == "macos"
        with patch("platform.system", return_value="Windows"):
            assert detect_platform() == "other"
        with patch("platform.system", return_value="FreeBSD"):
            assert detect_platform() == "other"


class TestUri:
    def test_wsl_uses_unc_host_path(self, monkeypatch):
        monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu-24.04")
        monkeypatch.setattr(launcher, "detect_platform", lambda: "wsl")
        config, path = decode_uri(devcontainer_uri("/home/user/project", VSCODE_DC))
        assert config == {"hostPath": "\\\\wsl.localhost\\Ubuntu-24.04\\home\\user\\project"}
        assert path == "/workspaces/project"

    def test_linux_uses_native_path(self, monkeypatch):
        monkeypatch.setattr(launcher, "detect_platform", lambda: "linux")
        config, _ = decode_uri(devcontainer_uri("/home/user/project", VSCODE_DC))
        assert config == {"hostPath": "/home/user/project"}

    def test_the_folder_name_is_percent_encoded(self, monkeypatch):
        monkeypatch.setattr(launcher, "detect_platform", lambda: "linux")
        uri = devcontainer_uri("/home/user/R&D #1^x?", VSCODE_DC)
        config, path = decode_uri(uri)
        assert config == {"hostPath": "/home/user/R&D #1^x?"}
        assert path == "/workspaces/R%26D%20%231%5Ex%3F"
        assert not set("&^#? ") & set(uri)

    def test_a_docker_context_goes_into_the_uri(self, monkeypatch):
        monkeypatch.setattr(launcher, "detect_platform", lambda: "macos")
        config, path = decode_uri(devcontainer_uri("/Users/me/project", VSCODE_DC, context="colima"))
        assert config == {"hostPath": "/Users/me/project", "settings": {"context": "colima"}}
        assert path == "/workspaces/project"

    def test_open_passes_the_current_context(self, monkeypatch):
        monkeypatch.setattr(launcher, "detect_platform", lambda: "macos")
        monkeypatch.setattr(launcher.shutil, "which", lambda _, path=None: "/opt/homebrew/bin/code")
        monkeypatch.setattr(launcher, "docker_context", lambda: "colima")
        calls = []
        monkeypatch.setattr(subprocess, "run", lambda cmd, **k: calls.append(cmd) or subprocess.CompletedProcess(cmd, 0))
        assert open_in_devcontainer("/Users/me/project", VSCODE_DC)[0]
        assert decode_uri(calls[0][2])[0]["settings"] == {"context": "colima"}

    def test_unc_conversion(self, monkeypatch):
        monkeypatch.setenv("WSL_DISTRO_NAME", "Debian")
        assert wsl_path_to_unc("/") == "\\\\wsl.localhost\\Debian\\"
        monkeypatch.delenv("WSL_DISTRO_NAME")
        assert wsl_path_to_unc("/x").startswith("\\\\wsl.localhost\\Ubuntu\\")


class TestOpen:
    def test_no_code_command_gives_manual_instructions(self, monkeypatch):
        monkeypatch.setattr(launcher, "detect_platform", lambda: "linux")
        monkeypatch.setattr(launcher.shutil, "which", lambda _, path=None: None)
        ok, message = open_in_devcontainer("/home/u/p", VSCODE_DC)
        assert not ok
        assert "code --folder-uri" in message
        assert "Reopen in Container" in message

    def test_runs_code_with_folder_uri(self, monkeypatch):
        monkeypatch.setattr(launcher, "detect_platform", lambda: "linux")
        monkeypatch.setattr(launcher.shutil, "which", lambda _, path=None: "/usr/bin/code")
        monkeypatch.setattr(launcher, "docker_context", lambda: None)
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        monkeypatch.setattr(subprocess, "run", fake_run)
        ok, _ = open_in_devcontainer("/home/u/p", VSCODE_DC)
        assert ok
        assert calls[0][:2] == ["/usr/bin/code", "--folder-uri"]  # the resolved path
        assert decode_uri(calls[0][2])[0] == {"hostPath": "/home/u/p"}

    def test_code_failure_reports_stderr(self, monkeypatch):
        monkeypatch.setattr(launcher, "detect_platform", lambda: "linux")
        monkeypatch.setattr(launcher.shutil, "which", lambda _, path=None: "/usr/bin/code")
        monkeypatch.setattr(subprocess, "run", lambda cmd, **k: subprocess.CompletedProcess(cmd, 1, "", "no display"))
        ok, message = open_in_devcontainer("/home/u/p", VSCODE_DC)
        assert not ok
        assert "no display" in message


class TestClose:
    def test_only_on_wsl(self, monkeypatch):
        monkeypatch.setattr(launcher, "detect_platform", lambda: "linux")
        assert close_editor_window("/home/u/p") is False

    def test_powershell_matches_name_hash_and_dev_container(self, monkeypatch):
        monkeypatch.setattr(launcher, "detect_platform", lambda: "wsl")
        scripts = []

        def fake_run(cmd, **kwargs):
            assert cmd[:2] == ["powershell.exe", "-NoProfile"] and "-EncodedCommand" in cmd
            scripts.append(base64.b64decode(cmd[-1]).decode("utf-16-le"))
            return subprocess.CompletedProcess(cmd, 0, "closed\n", "")

        monkeypatch.setattr(subprocess, "run", fake_run)
        assert close_editor_window("/home/u/it's mine", "abc123def456", VSCODE_DC) is True  # a container id  # pragma: allowlist secret
        script = scripts[0]
        assert "$name = 'it''s mine'" in script
        assert "$hash = 'abc123def456'" in script  # a test fixture, not a credential  # pragma: allowlist secret
        # Every top-level window is enumerated: MainWindowTitle sees one window per process.
        assert "EnumWindows" in script and "MainWindowTitle" not in script
        assert "$marker = 'Dev Container'" in script and "Contains($marker)" in script
        assert "'Code', 'Code - Insiders'" in script

    def test_nothing_closed(self, monkeypatch):
        monkeypatch.setattr(launcher, "detect_platform", lambda: "wsl")
        monkeypatch.setattr(subprocess, "run", lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, "", ""))
        assert close_editor_window("/home/u/p") is False

    def test_powershell_failure(self, monkeypatch):
        monkeypatch.setattr(launcher, "detect_platform", lambda: "wsl")

        def fake_run(cmd, **kwargs):
            raise subprocess.TimeoutExpired(cmd, 30)

        monkeypatch.setattr(subprocess, "run", fake_run)
        assert close_editor_window("/home/u/p") is False


class TestPowershellLiteral:
    """Workspace directory names reach a host PowerShell command."""

    def test_quotes_and_escapes(self):
        assert powershell_literal("my-project") == "'my-project'"
        assert powershell_literal("it's") == "'it''s'"
        assert powershell_literal("x'; Remove-Item C:\\") == "'x''; Remove-Item C:\\'"

    def test_strips_control_characters(self):
        assert "\n" not in powershell_literal("a\nb")


class TestEditors:
    """VS Code, Cursor and Kiro: each opens the session's container its own way (launcher.py)."""

    def test_cursor_on_wsl_resolves_the_container_inside_wsl(self, monkeypatch):
        monkeypatch.setattr(launcher, "detect_platform", lambda: launcher.WSL)
        monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu-24.04")
        uri = launcher.devcontainer_uri("/home/me/proj", CURSOR_DC)
        authority = uri.split("://", 1)[1].split("/", 1)[0]
        encoded, suffix = authority.removeprefix("dev-container+").split("@", 1)
        assert suffix == "wsl+Ubuntu-24.04" and uri.endswith("/workspaces/proj")
        assert json.loads(bytes.fromhex(encoded)) == {
            "settingType": "config", "workspacePath": "/home/me/proj",
            "devcontainerPath": "/home/me/proj/.devcontainer/devcontainer.json"}

    def test_cursor_elsewhere_takes_the_host_paths(self, monkeypatch):
        monkeypatch.setattr(launcher, "detect_platform", lambda: host.LINUX)
        uri = launcher.devcontainer_uri("/home/me/proj", CURSOR_DC)
        assert "@wsl" not in uri
        encoded = uri.split("dev-container+", 1)[1].split("/", 1)[0]
        assert json.loads(bytes.fromhex(encoded))["workspacePath"] == str(Path("/home/me/proj"))

    def test_kiro_attaches_over_ssh_to_the_named_container(self):
        assert launcher.devcontainer_uri("/home/me/proj", launcher.KIRO, "abc123") == \
            "vscode-remote://ssh-remote+cactus-abc123/workspaces/proj"
        with pytest.raises(ValueError, match="SSH"):
            launcher.devcontainer_uri("/home/me/proj", launcher.KIRO)

    def test_the_manual_recipe_names_the_editor(self, monkeypatch):
        monkeypatch.setattr(launcher.shutil, "which", lambda _, path=None: None)
        ok, message = launcher.open_in_devcontainer("/home/me/proj", launcher.KIRO, "abc123")
        assert not ok and "kiro --folder-uri" in message and "jeanp413.open-remote-ssh" in message
        ok, message = launcher.open_in_devcontainer("/home/me/proj", CURSOR_DC)
        assert "cursor --folder-uri" in message and "anysphere.remote-containers" in message
        ok, message = launcher.open_in_devcontainer("/home/me/proj", launcher.CURSOR, "abc123")
        assert "cursor --folder-uri" in message and "anysphere.remote-ssh" in message

    def test_editor_version_reads_the_commit(self, monkeypatch):
        monkeypatch.setattr(launcher, "detect_platform", lambda: host.LINUX)
        monkeypatch.setattr(launcher.shutil, "which", lambda _, path=None: "/usr/bin/kiro")
        monkeypatch.setattr(launcher.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(
            a[0], 0, stdout="1.1.14\nf694ef1b025756b1ae27ae7c3d9ed4215b0160fe\nx64\n", stderr=""))
        assert launcher.editor_version(launcher.KIRO) == ("1.1.14", "f694ef1b025756b1ae27ae7c3d9ed4215b0160fe")  # a commit hash  # pragma: allowlist secret

    def test_editor_version_after_the_wsl_server_install(self, monkeypatch):
        """Through a WSL `code` script cactus does not recognise, right after an update, it installs the WSL server first."""
        monkeypatch.setattr(launcher, "detect_platform", lambda: host.LINUX)
        monkeypatch.setattr(launcher.shutil, "which", lambda _, path=None: "/usr/bin/code")
        monkeypatch.setattr(launcher.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(
            a[0], 0, stdout=("Updating VS Code Server to version " + "b" * 40 + "\nRemoving previous installation...\n"
                             "Installing VS Code Server for Linux x64 (" + "b" * 40 + ")\nUnpacked 1 files.\n"
                             "1.148.0\n" + "b" * 40 + "\nx64\n"), stderr=""))
        assert launcher.editor_version(launcher.VSCODE) == ("1.148.0", "b" * 40)

    def test_editor_version_without_commit_is_not_kept(self, monkeypatch):
        """A garbled answer is asked again at the next step: the server install may have finished since."""
        outputs = iter(["Updating VS Code Server\nRemoving previous installation...\n", "1.148.0\n" + "b" * 40 + "\nx64\n"])
        monkeypatch.setattr(launcher, "detect_platform", lambda: host.LINUX)
        monkeypatch.setattr(launcher.shutil, "which", lambda _, path=None: "/usr/bin/code")
        monkeypatch.setattr(launcher.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(
            a[0], 0, stdout=next(outputs), stderr=""))
        assert launcher.editor_version(launcher.VSCODE)[1] is None
        assert launcher.editor_version(launcher.VSCODE) == ("1.148.0", "b" * 40)

    def test_editor_version_is_asked_once_per_start(self, monkeypatch):
        """Three steps of a start ask it, each a Windows program on WSL: kept a few minutes, then asked again."""
        runs = []
        monkeypatch.setattr(launcher, "detect_platform", lambda: host.LINUX)
        monkeypatch.setattr(launcher.shutil, "which", lambda _, path=None: "/usr/bin/code")
        monkeypatch.setattr(launcher.subprocess, "run", lambda *a, **k: runs.append(a[0]) or subprocess.CompletedProcess(
            a[0], 0, stdout="1.100.0\n" + "a" * 40 + "\nx64\n", stderr=""))
        now = [1000.0]
        monkeypatch.setattr(launcher.time, "monotonic", lambda: now[0])
        assert launcher.editor_version(launcher.VSCODE) == launcher.editor_version(launcher.VSCODE) == ("1.100.0", "a" * 40)
        assert len(runs) == 1
        now[0] += launcher.VERSION_CACHE_SECONDS + 1  # an editor updated since: seen at the next start
        launcher.editor_version(launcher.VSCODE)
        assert len(runs) == 2

    @staticmethod
    def _windows_vscode(tmp_path, product: str) -> Path:
        """A Windows VS Code install as WSL sees it; returns its `code` script."""
        root = tmp_path / "Microsoft VS Code"
        app = root / "abc123" / "resources" / "app"
        (app / "out").mkdir(parents=True)
        (app / "out" / "cli.js").write_text("")
        (app / "product.json").write_text(product)
        (root / "Code.exe").write_text("")
        (root / "bin").mkdir()
        script = root / "bin" / "code"
        script.write_text('#!/usr/bin/env sh\nNAME="Code"\nVERSIONFOLDER="abc123"\n')
        script.chmod(0o755)
        return script

    def test_editor_version_on_wsl_runs_nothing(self, monkeypatch, tmp_path):
        """
        Right after an update the WSL `code` script installs its WSL server before it answers (minutes):
        the version and commit are read from the Windows install's product.json instead.
        """
        script = self._windows_vscode(tmp_path, json.dumps({"version": "1.149.0", "commit": "f" * 40}))
        monkeypatch.setattr(launcher, "detect_platform", lambda: launcher.WSL)
        monkeypatch.setattr(launcher, "editor_cli_env", lambda: {"PATH": str(script.parent)})
        monkeypatch.setattr(launcher.subprocess, "run", lambda *a, **k: pytest.fail(f"ran {a[0]}"))
        assert launcher.editor_version(launcher.VSCODE) == ("1.149.0", "f" * 40)

    def test_editor_version_on_wsl_asks_the_windows_executable(self, monkeypatch, tmp_path):
        """No usable product.json: the Windows executable's own CLI, never the `code` script that installs the server."""
        script = self._windows_vscode(tmp_path, "{}")
        monkeypatch.setattr(launcher, "detect_platform", lambda: launcher.WSL)
        monkeypatch.setattr(launcher, "editor_cli_env", lambda: {"PATH": str(script.parent)})
        runs = []

        def run(cmd, **kwargs):
            runs.append(cmd)
            if cmd[0] == "wslpath":
                return subprocess.CompletedProcess(cmd, 0, stdout="C:/x/cli.js\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="1.149.0\n" + "e" * 40 + "\nx64\n", stderr="")

        monkeypatch.setattr(launcher.subprocess, "run", run)
        assert launcher.editor_version(launcher.VSCODE) == ("1.149.0", "e" * 40)
        assert runs[-1] == [str(script.parent.parent / "Code.exe"), "C:/x/cli.js", "--version"]

    def test_editor_named(self):
        assert launcher.editor_named(None) is launcher.VSCODE and launcher.editor_named("kiro") is launcher.KIRO
        with pytest.raises(ValueError, match="ide must be one of"):
            launcher.editor_named("emacs")

    def test_every_editor_attaches_over_ssh_by_default(self):
        for editor in launcher.EDITORS.values():
            assert editor.attach == launcher.ATTACH_SSH and editor.window_marker == "SSH:" and not editor.forwards
            assert editor.server_download and editor.server_path and editor.server_command
        assert launcher.VSCODE.remote_extension == "ms-vscode-remote.remote-ssh"
        assert launcher.CURSOR.remote_extension == "anysphere.remote-ssh"
        assert launcher.KIRO.remote_extension == "jeanp413.open-remote-ssh"

    def test_dev_containers_is_the_other_way_for_vs_code_and_cursor(self):
        assert VSCODE_DC.attach == "dev-container" and VSCODE_DC.window_marker == "Dev Container"
        assert VSCODE_DC.remote_extension == "ms-vscode-remote.remote-containers"
        assert VSCODE_DC.forwards == ("ssh-agent", "git", "docker") and not VSCODE_DC.agent_setting
        # Cursor's forwards the agent only, with a setting of its own, and brings a removed container back.
        assert CURSOR_DC.forwards == ("ssh-agent",) and CURSOR_DC.agent_setting
        assert CURSOR_DC.recreates_container and not launcher.CURSOR.recreates_container
        assert launcher.editor_named("cursor", "dev-container") == CURSOR_DC
        assert launcher.attached(CURSOR_DC, "ssh") is launcher.CURSOR
        assert launcher.attached(launcher.VSCODE, None) is launcher.VSCODE
        with pytest.raises(ValueError, match="SSH only"):
            launcher.attached(launcher.KIRO, "dev-container")
        with pytest.raises(ValueError, match="attach must be one of"):
            launcher.attached(launcher.VSCODE, "tunnel")

    def test_vs_code_and_cursor_attach_over_ssh_to_the_named_container(self):
        for editor in (launcher.VSCODE, launcher.CURSOR):
            assert launcher.devcontainer_uri("/home/me/proj", editor, "abc123") == \
                "vscode-remote://ssh-remote+cactus-abc123/workspaces/proj"

    def test_kiro_windows_are_found_by_their_ssh_title(self, monkeypatch):
        monkeypatch.setattr(launcher, "detect_platform", lambda: launcher.WSL)
        scripts = []
        monkeypatch.setattr(launcher.subprocess, "run", lambda cmd, **k: scripts.append(cmd) or
                            subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""))
        launcher.close_editor_window("/home/me/proj", "abc123", launcher.KIRO)
        script = base64.b64decode(scripts[0][-1]).decode("utf-16-le")
        assert "$marker = 'SSH:'" in script and "Get-Process -Name 'Kiro'" in script

    def test_a_wsl_interop_timeout_is_retried_once(self, monkeypatch):
        monkeypatch.setattr(launcher.shutil, "which", lambda _, path=None: "/usr/bin/kiro")
        monkeypatch.setattr(launcher.time, "sleep", lambda s: None)
        answers = [subprocess.CompletedProcess([], 1, stdout="", stderr="<3>WSL (1 - ) ERROR: UtilAcceptVsock:273: accept4 failed 110"),
                   subprocess.CompletedProcess([], 0, stdout="", stderr="")]
        calls = []
        monkeypatch.setattr(launcher.subprocess, "run", lambda *a, **k: calls.append(a) or answers.pop(0))
        assert launcher.open_in_devcontainer("/home/me/proj", launcher.KIRO, "abc")[0] is True and len(calls) == 2
        # Any other failure is not retried: a window may have opened.
        answers[:] = [subprocess.CompletedProcess([], 1, stdout="", stderr="something else")]
        calls.clear()
        assert launcher.open_in_devcontainer("/home/me/proj", launcher.KIRO, "abc")[0] is False and len(calls) == 1

    def test_cursor_gets_the_docker_context_in_its_own_form(self, monkeypatch):
        monkeypatch.setattr(launcher, "detect_platform", lambda: host.MACOS)
        uri = launcher.devcontainer_uri("/Users/me/proj", CURSOR_DC, context="colima")
        encoded = uri.split("dev-container+", 1)[1].split("/", 1)[0]
        assert json.loads(bytes.fromhex(encoded))["dockerContext"] == "colima"
        # Kiro needs none: cactus runs docker itself, with the CLI's own context.
        assert "colima" not in launcher.devcontainer_uri("/Users/me/proj", launcher.KIRO, "abc", context="colima")


class TestHostEditorCli:
    """On WSL the extensions that attach are the Windows editor's, not its WSL server's."""

    def test_wsl_runs_the_windows_executables_cli(self, monkeypatch, tmp_path):
        root = tmp_path / "Microsoft VS Code"
        (root / "bin").mkdir(parents=True)
        (root / "Code.exe").write_text("")
        (root / "abc123" / "resources" / "app" / "out").mkdir(parents=True)
        (root / "abc123" / "resources" / "app" / "out" / "cli.js").write_text("")
        script = root / "bin" / "code"
        script.write_text('#!/usr/bin/env sh\nNAME="Code"\nVERSIONFOLDER="abc123"\n')
        script.chmod(0o755)
        remote = tmp_path / "server" / "bin" / "remote-cli"
        remote.mkdir(parents=True)
        (remote / "code").write_text("#!/bin/sh\n")
        (remote / "code").chmod(0o755)
        monkeypatch.setattr(launcher, "detect_platform", lambda: launcher.WSL)
        monkeypatch.setattr(launcher.subprocess, "run", lambda cmd, **k: subprocess.CompletedProcess(
            cmd, 0, stdout="C:/x/cli.js\n", stderr=""))
        # A window's remote `code` first on the PATH, as in a VS Code terminal: the Windows one is used.
        command, env = launcher.host_editor_cli(launcher.VSCODE, {"PATH": f"{remote}:{root / 'bin'}", "WSLENV": "A/u"})
        assert command == [str(root / "Code.exe"), "C:/x/cli.js"]
        assert env["ELECTRON_RUN_AS_NODE"] == "1" and env["WSLENV"] == "ELECTRON_RUN_AS_NODE/w:A/u"

    def test_elsewhere_the_command_itself(self, monkeypatch):
        monkeypatch.setattr(launcher, "detect_platform", lambda: host.LINUX)
        monkeypatch.setattr(launcher.shutil, "which", lambda _, path=None: "/usr/bin/code")
        assert launcher.host_editor_cli(launcher.VSCODE, {"PATH": "/usr/bin"}) == (["/usr/bin/code"], {"PATH": "/usr/bin"})
        monkeypatch.setattr(launcher.shutil, "which", lambda _, path=None: None)
        assert launcher.host_editor_cli(launcher.VSCODE, {"PATH": "/usr/bin"}) is None


class TestEditorEnvironment:
    """A shell in an editor's remote window hands its `code` and socket to what it starts, the Web UI's server too."""

    def test_a_dead_window_socket_and_its_remote_commands_are_dropped(self, tmp_path, socket_dir):
        import socket
        remote_cli = "/home/me/.vscode-server/bin/abc/bin/remote-cli"
        env = {"PATH": f"{remote_cli}:/usr/bin:/mnt/c/Program Files/Microsoft VS Code/bin",
               launcher.IPC_HOOK_ENV: str(tmp_path / "vscode-ipc-gone.sock")}
        cleaned = launcher.editor_cli_env(env)
        assert launcher.IPC_HOOK_ENV not in cleaned
        assert cleaned["PATH"] == "/usr/bin:/mnt/c/Program Files/Microsoft VS Code/bin"

        server_dir = tmp_path / "vscode-server" / "bin" / "abc"
        (server_dir / "bin" / "remote-cli").mkdir(parents=True)
        (server_dir / "node").touch()
        env["PATH"] = f"{server_dir}/bin/remote-cli:/usr/bin"
        live = socket_dir / "vscode-ipc-live.sock"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            server.bind(str(live))
            server.listen(1)
            env[launcher.IPC_HOOK_ENV] = str(live)
            assert launcher.editor_cli_env(env) == env  # the window is there: its `code` opens the session in it
        assert launcher.editor_cli_env({"PATH": "/usr/bin"}) == {"PATH": "/usr/bin"}

    def test_remote_commands_without_a_window_or_a_node_binary_are_dropped(self, tmp_path, socket_dir):
        # A shell that kept a remote `code` on its PATH after its window went
        # (no socket at all), or whose server lost node in an update, must
        # fall back to the host's own command instead of "node: not found".
        import socket
        server_dir = tmp_path / "vscode-server" / "bin" / "abc"
        remote_cli = server_dir / "bin" / "remote-cli"
        remote_cli.mkdir(parents=True)
        host_code = "/mnt/c/Program Files/Microsoft VS Code/bin"
        env = {"PATH": f"{remote_cli}:/usr/bin:{host_code}"}
        assert launcher.editor_cli_env(env)["PATH"] == f"/usr/bin:{host_code}"

        live = socket_dir / "vscode-ipc-live.sock"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            server.bind(str(live))
            server.listen(1)
            env[launcher.IPC_HOOK_ENV] = str(live)
            assert launcher.editor_cli_env(env)["PATH"] == f"/usr/bin:{host_code}"  # no node next to it
