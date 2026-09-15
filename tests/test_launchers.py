"""Tests for IDE launchers."""

from unittest.mock import patch, MagicMock
import pytest

from claude_session.launchers import detect_platform, launch_devcontainer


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
