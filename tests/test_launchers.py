"""Tests for IDE launchers."""

import json
from unittest.mock import patch, MagicMock
import pytest

from claude_session.launchers import detect_platform, launch_devcontainer
from claude_session.launchers.wsl import (
    _get_wsl_distro,
    _wsl_path_to_unc,
    _build_devcontainer_uri,
)


class TestWSLHelpers:
    """Test WSL-specific helper functions."""

    def test_get_wsl_distro_from_env(self):
        """Should get distro name from WSL_DISTRO_NAME env var."""
        with patch.dict("os.environ", {"WSL_DISTRO_NAME": "Ubuntu-24.04"}):
            result = _get_wsl_distro()
        assert result == "Ubuntu-24.04"

    def test_get_wsl_distro_default(self):
        """Should return Ubuntu as default when env var not set."""
        with patch.dict("os.environ", {}, clear=True):
            result = _get_wsl_distro()
        assert result == "Ubuntu"

    def test_wsl_path_to_unc(self):
        """Should convert WSL path to Windows UNC format."""
        with patch.dict("os.environ", {"WSL_DISTRO_NAME": "Ubuntu-24.04"}):
            result = _wsl_path_to_unc("/home/user/project")
        assert result == "\\\\wsl.localhost\\Ubuntu-24.04\\home\\user\\project"

    def test_wsl_path_to_unc_root(self):
        """Should handle root path."""
        with patch.dict("os.environ", {"WSL_DISTRO_NAME": "Debian"}):
            result = _wsl_path_to_unc("/")
        assert result == "\\\\wsl.localhost\\Debian\\"

    def test_build_devcontainer_uri_format(self, tmp_path):
        """Should build valid vscode-remote URI."""
        workspace = str(tmp_path)
        folder_name = tmp_path.name
        
        with patch.dict("os.environ", {"WSL_DISTRO_NAME": "Ubuntu-24.04"}):
            uri = _build_devcontainer_uri(workspace)
        
        # Check URI format
        assert uri.startswith("vscode-remote://dev-container+")
        assert uri.endswith(f"/workspaces/{folder_name}")
        
        # Extract and decode hex part
        hex_part = uri.split("+")[1].split("/")[0]
        decoded = json.loads(bytes.fromhex(hex_part).decode("utf-8"))
        
        # Verify JSON structure
        assert "hostPath" in decoded
        assert "\\\\wsl.localhost\\Ubuntu-24.04\\" in decoded["hostPath"]

    def test_build_devcontainer_uri_no_configfile(self, tmp_path):
        """Should not include configFile in JSON (causes wslpath issues)."""
        workspace = str(tmp_path)
        
        # Create devcontainer.json
        devcontainer_dir = tmp_path / ".devcontainer"
        devcontainer_dir.mkdir()
        (devcontainer_dir / "devcontainer.json").write_text("{}")
        
        with patch.dict("os.environ", {"WSL_DISTRO_NAME": "Ubuntu"}):
            uri = _build_devcontainer_uri(workspace)
        
        # Extract and decode hex part
        hex_part = uri.split("+")[1].split("/")[0]
        decoded = json.loads(bytes.fromhex(hex_part).decode("utf-8"))
        
        # configFile should NOT be present (causes wslpath errors)
        assert "configFile" not in decoded


class TestDetectPlatform:
    """Test platform detection."""

    def test_detect_linux(self):
        """Should detect native Linux."""
        with patch("platform.system", return_value="Linux"):
            with patch("platform.release", return_value="5.15.0-generic"):
                with patch("builtins.open", MagicMock(side_effect=FileNotFoundError)):
                    result = detect_platform()
        assert result == "linux"

    def test_detect_macos(self):
        """Should detect macOS."""
        with patch("platform.system", return_value="Darwin"):
            result = detect_platform()
        assert result == "macos"

    def test_detect_windows(self):
        """Should detect Windows."""
        with patch("platform.system", return_value="Windows"):
            result = detect_platform()
        assert result == "windows"

    def test_detect_wsl_from_release(self):
        """Should detect WSL from kernel release."""
        with patch("platform.system", return_value="Linux"):
            with patch("platform.release", return_value="5.15.146.1-microsoft-standard-WSL2"):
                result = detect_platform()
        assert result == "wsl"

    def test_detect_unknown(self):
        """Should return unknown for unrecognized platforms."""
        with patch("platform.system", return_value="SomeOtherOS"):
            result = detect_platform()
        assert result == "unknown"


class TestLaunchDevcontainer:
    """Test the launch_devcontainer dispatcher."""

    def test_returns_tuple(self, tmp_path):
        """Should return a tuple of (bool, str)."""
        workspace = str(tmp_path)
        
        # Mock the platform detection and launcher
        with patch("claude_session.launchers.detect_platform", return_value="linux"):
            with patch("claude_session.launchers.linux.launch", return_value=(False, "test")):
                result = launch_devcontainer(workspace)
        
        assert isinstance(result, tuple)
        assert len(result) == 2
        assert isinstance(result[0], bool)
        assert isinstance(result[1], str)

    def test_calls_wsl_launcher(self, tmp_path):
        """Should call WSL launcher when platform is WSL."""
        workspace = str(tmp_path)
        
        with patch("claude_session.launchers.detect_platform", return_value="wsl"):
            with patch("claude_session.launchers.wsl.launch", return_value=(True, "ok")) as mock:
                result = launch_devcontainer(workspace)
        
        mock.assert_called_once_with(workspace)
        assert result == (True, "ok")

    def test_calls_linux_launcher(self, tmp_path):
        """Should call Linux launcher when platform is Linux."""
        workspace = str(tmp_path)
        
        with patch("claude_session.launchers.detect_platform", return_value="linux"):
            with patch("claude_session.launchers.linux.launch", return_value=(True, "ok")) as mock:
                result = launch_devcontainer(workspace)
        
        mock.assert_called_once_with(workspace)

    def test_calls_macos_launcher(self, tmp_path):
        """Should call macOS launcher when platform is macOS."""
        workspace = str(tmp_path)
        
        with patch("claude_session.launchers.detect_platform", return_value="macos"):
            with patch("claude_session.launchers.macos.launch", return_value=(True, "ok")) as mock:
                result = launch_devcontainer(workspace)
        
        mock.assert_called_once_with(workspace)

    def test_unknown_platform_returns_instructions(self, tmp_path):
        """Should return manual instructions for unknown platform."""
        workspace = str(tmp_path)
        
        with patch("claude_session.launchers.detect_platform", return_value="unknown"):
            success, message = launch_devcontainer(workspace)
        
        assert success is False
        assert "Reopen in Container" in message
        assert workspace in message
