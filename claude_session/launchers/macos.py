"""
VS Code launcher for macOS.
"""

import subprocess
import time
from typing import Tuple


def launch(workspace_path: str) -> Tuple[bool, str]:
    """
    Launch VS Code on macOS with the workspace in a devcontainer.
    
    Args:
        workspace_path: Absolute path to the workspace directory.
        
    Returns:
        Tuple of (success: bool, message: str).
    """
    # Check if 'code' command is available
    if not _is_code_available():
        return False, _get_manual_instructions(workspace_path)
    
    # Try devcontainer CLI first
    success, msg = _try_devcontainer_cli(workspace_path)
    if success:
        return True, msg
    
    # Fall back to opening folder
    success, msg = _try_code_folder(workspace_path)
    if success:
        return True, msg
    
    return False, _get_manual_instructions(workspace_path)


def _is_code_available() -> bool:
    """Check if the 'code' command is available."""
    try:
        result = subprocess.run(
            ["which", "code"],
            capture_output=True,
            timeout=5,
        )
        return result.returncode == 0
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return False


def _try_devcontainer_cli(workspace_path: str) -> Tuple[bool, str]:
    """Try to use the devcontainer CLI."""
    try:
        result = subprocess.run(
            ["which", "devcontainer"],
            capture_output=True,
            timeout=5,
        )
        if result.returncode != 0:
            return False, ""
        
        result = subprocess.run(
            ["devcontainer", "open", workspace_path],
            capture_output=True,
            text=True,
            timeout=60,
        )
        
        if result.returncode == 0:
            return True, "VS Code opened in devcontainer via devcontainer CLI."
        
        return False, ""
        
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return False, ""


def _try_code_folder(workspace_path: str) -> Tuple[bool, str]:
    """Open VS Code with the folder."""
    try:
        result = subprocess.run(
            ["code", workspace_path],
            capture_output=True,
            text=True,
            timeout=30,
        )
        
        if result.returncode != 0:
            return False, ""
        
        time.sleep(2)
        
        return True, """VS Code opened with workspace.
When prompted, click 'Reopen in Container'.
Or use Command Palette (Cmd+Shift+P): 'Dev Containers: Reopen in Container'"""
        
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return False, ""


def _get_manual_instructions(workspace_path: str) -> str:
    """Get manual instructions for macOS users."""
    return f"""
Could not auto-open VS Code. To open manually:

  1. Run: code {workspace_path}

  2. When prompted, click 'Reopen in Container'
     Or use Command Palette (Cmd+Shift+P):
     'Dev Containers: Reopen in Container'

If 'code' command is not found:
  - Open VS Code
  - Press Cmd+Shift+P
  - Run 'Shell Command: Install code command in PATH'
"""
