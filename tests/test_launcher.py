"""VS Code launcher."""

import base64
import json
import subprocess
from unittest.mock import patch

from cactus import host, launcher

from .conftest import requires_posix
from cactus.launcher import (
    close_vscode_window,
    detect_platform,
    devcontainer_uri,
    open_in_devcontainer,
    powershell_literal,
    wsl_path_to_unc,
)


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

    def test_macos_windows_and_other(self):
        with patch("platform.system", return_value="Darwin"):
            assert detect_platform() == "macos"
        with patch("platform.system", return_value="Windows"):
            assert detect_platform() == "windows"
        with patch("platform.system", return_value="FreeBSD"):
            assert detect_platform() == "other"


class TestUri:
    def test_wsl_uses_unc_host_path(self, monkeypatch):
        monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu-24.04")
        monkeypatch.setattr(launcher, "detect_platform", lambda: "wsl")
        config, path = decode_uri(devcontainer_uri("/home/user/project"))
        assert config == {"hostPath": "\\\\wsl.localhost\\Ubuntu-24.04\\home\\user\\project"}
        assert path == "/workspaces/project"

    @requires_posix
    def test_linux_uses_native_path(self, monkeypatch):
        monkeypatch.setattr(launcher, "detect_platform", lambda: "linux")
        config, _ = decode_uri(devcontainer_uri("/home/user/project"))
        assert config == {"hostPath": "/home/user/project"}

    @requires_posix
    def test_the_folder_name_is_percent_encoded(self, monkeypatch):
        monkeypatch.setattr(launcher, "detect_platform", lambda: "linux")
        uri = devcontainer_uri("/home/user/R&D #1^x?")
        config, path = decode_uri(uri)
        assert config == {"hostPath": "/home/user/R&D #1^x?"}
        assert path == "/workspaces/R%26D%20%231%5Ex%3F"
        assert not set("&^#? ") & set(uri)

    @requires_posix
    def test_a_docker_context_goes_into_the_uri(self, monkeypatch):
        monkeypatch.setattr(launcher, "detect_platform", lambda: "macos")
        config, path = decode_uri(devcontainer_uri("/Users/me/project", context="colima"))
        assert config == {"hostPath": "/Users/me/project", "settings": {"context": "colima"}}
        assert path == "/workspaces/project"

    @requires_posix
    def test_open_passes_the_current_context(self, monkeypatch):
        monkeypatch.setattr(launcher, "detect_platform", lambda: "macos")
        monkeypatch.setattr(launcher.shutil, "which", lambda _: "/opt/homebrew/bin/code")
        monkeypatch.setattr(launcher, "docker_context", lambda: "colima")
        calls = []
        monkeypatch.setattr(subprocess, "run", lambda cmd, **k: calls.append(cmd) or subprocess.CompletedProcess(cmd, 0))
        assert open_in_devcontainer("/Users/me/project")[0]
        assert decode_uri(calls[0][2])[0]["settings"] == {"context": "colima"}

    def test_unc_conversion(self, monkeypatch):
        monkeypatch.setenv("WSL_DISTRO_NAME", "Debian")
        assert wsl_path_to_unc("/") == "\\\\wsl.localhost\\Debian\\"
        monkeypatch.delenv("WSL_DISTRO_NAME")
        assert wsl_path_to_unc("/x").startswith("\\\\wsl.localhost\\Ubuntu\\")


class TestOpen:
    def test_no_code_command_gives_manual_instructions(self, monkeypatch):
        monkeypatch.setattr(launcher, "detect_platform", lambda: "linux")
        monkeypatch.setattr(launcher.shutil, "which", lambda _: None)
        ok, message = open_in_devcontainer("/home/u/p")
        assert not ok
        assert "code --folder-uri" in message
        assert "Reopen in Container" in message

    @requires_posix
    def test_runs_code_with_folder_uri(self, monkeypatch):
        monkeypatch.setattr(launcher, "detect_platform", lambda: "linux")
        monkeypatch.setattr(launcher.shutil, "which", lambda _: "/usr/bin/code")
        monkeypatch.setattr(launcher, "docker_context", lambda: None)
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        monkeypatch.setattr(subprocess, "run", fake_run)
        ok, _ = open_in_devcontainer("/home/u/p")
        assert ok
        assert calls[0][:2] == ["/usr/bin/code", "--folder-uri"]  # the resolved path: code.cmd on Windows
        assert decode_uri(calls[0][2])[0] == {"hostPath": "/home/u/p"}

    def test_code_failure_reports_stderr(self, monkeypatch):
        monkeypatch.setattr(launcher, "detect_platform", lambda: "linux")
        monkeypatch.setattr(launcher.shutil, "which", lambda _: "/usr/bin/code")
        monkeypatch.setattr(subprocess, "run", lambda cmd, **k: subprocess.CompletedProcess(cmd, 1, "", "no display"))
        ok, message = open_in_devcontainer("/home/u/p")
        assert not ok
        assert "no display" in message


class TestClose:
    def test_only_on_wsl(self, monkeypatch):
        monkeypatch.setattr(launcher, "detect_platform", lambda: "linux")
        assert close_vscode_window("/home/u/p") is False

    def test_powershell_matches_name_hash_and_dev_container(self, monkeypatch):
        monkeypatch.setattr(launcher, "detect_platform", lambda: "wsl")
        scripts = []

        def fake_run(cmd, **kwargs):
            assert cmd[:2] == ["powershell.exe", "-NoProfile"] and "-EncodedCommand" in cmd
            scripts.append(base64.b64decode(cmd[-1]).decode("utf-16-le"))
            return subprocess.CompletedProcess(cmd, 0, "closed\n", "")

        monkeypatch.setattr(subprocess, "run", fake_run)
        assert close_vscode_window("/home/u/it's mine", "abc123def456") is True
        script = scripts[0]
        assert "$name = 'it''s mine'" in script
        assert "$hash = 'abc123def456'" in script
        # Every top-level window is enumerated: MainWindowTitle sees one window per process.
        assert "EnumWindows" in script and "MainWindowTitle" not in script
        assert "Contains('Dev Container')" in script
        assert "'Code', 'Code - Insiders'" in script

    def test_nothing_closed(self, monkeypatch):
        monkeypatch.setattr(launcher, "detect_platform", lambda: "wsl")
        monkeypatch.setattr(subprocess, "run", lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, "", ""))
        assert close_vscode_window("/home/u/p") is False

    def test_powershell_failure(self, monkeypatch):
        monkeypatch.setattr(launcher, "detect_platform", lambda: "wsl")

        def fake_run(cmd, **kwargs):
            raise subprocess.TimeoutExpired(cmd, 30)

        monkeypatch.setattr(subprocess, "run", fake_run)
        assert close_vscode_window("/home/u/p") is False


class TestPowershellLiteral:
    """Workspace directory names reach a host PowerShell command."""

    def test_quotes_and_escapes(self):
        assert powershell_literal("my-project") == "'my-project'"
        assert powershell_literal("it's") == "'it''s'"
        assert powershell_literal("x'; Remove-Item C:\\") == "'x''; Remove-Item C:\\'"

    def test_strips_control_characters(self):
        assert "\n" not in powershell_literal("a\nb")
