"""
IDE launchers for opening workspaces in devcontainers.

Each platform has its own module with a `launch()` function.
"""

import os
import platform
import subprocess
import sys
from pathlib import Path
from typing import Optional, Tuple


def detect_platform() -> str:
    """
    Detect the current platform/environment.
    
    Returns:
        Platform identifier: 'wsl', 'linux', 'macos', 'windows', or 'unknown'
    """
    system = platform.system().lower()
    
    # Check for WSL
    if system == "linux":
        # WSL sets specific environment variables and has /proc/version mentioning Microsoft
        if "microsoft" in platform.release().lower():
            return "wsl"
        if os.path.exists("/proc/version"):
            try:
                with open("/proc/version", "r") as f:
                    if "microsoft" in f.read().lower():
                        return "wsl"
            except (IOError, PermissionError):
                pass
        return "linux"
    
    if system == "darwin":
        return "macos"
    
    if system == "windows":
        return "windows"
    
    return "unknown"


def launch_devcontainer(workspace_path: str) -> Tuple[bool, str]:
    """
    Launch VS Code with the workspace in a devcontainer.
    
    Uses platform-specific launcher scripts.
    
    Args:
        workspace_path: Absolute path to the workspace directory.
        
    Returns:
        Tuple of (success: bool, message: str).
        If success is False, message contains manual instructions.
    """
    platform_id = detect_platform()
    
    # Try platform-specific launcher
    if platform_id == "wsl":
        from . import wsl
        return wsl.launch(workspace_path)
    
    elif platform_id == "linux":
        from . import linux
        return linux.launch(workspace_path)
    
    elif platform_id == "macos":
        from . import macos
        return macos.launch(workspace_path)
    
    elif platform_id == "windows":
        from . import windows
        return windows.launch(workspace_path)
    
    else:
        return False, _get_manual_instructions(workspace_path)


def _get_manual_instructions(workspace_path: str) -> str:
    """Get manual instructions for opening VS Code in devcontainer."""
    return f"""
To open VS Code in the devcontainer:
  1. Open VS Code
  2. Open the folder: {workspace_path}
  3. When prompted, click 'Reopen in Container'
     Or use Command Palette (Ctrl+Shift+P): 'Dev Containers: Reopen in Container'
"""
