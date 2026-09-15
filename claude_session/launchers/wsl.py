"""
VS Code launcher for WSL (Windows Subsystem for Linux).

Opens VS Code on Windows host and tells it to reopen in devcontainer.
"""

import os
import subprocess
import time
from pathlib import Path
from typing import Tuple


def launch(workspace_path: str) -> Tuple[bool, str]:
    """
    Launch VS Code from WSL with the workspace in a devcontainer.
    
    Uses the `code` command which is typically available in WSL when VS Code
    is installed on Windows with the "Add to PATH" option.
    
    Args:
        workspace_path: Absolute path to the workspace directory (WSL path).
        
    Returns:
        Tuple of (success: bool, message: str).
    """
    # Check if 'code' command is available
    if not _is_code_available():
        return False, _get_manual_instructions(workspace_path)
    
    # Method 1: Try using devcontainer CLI if available
    success, msg = _try_devcontainer_cli(workspace_path)
    if success:
        return True, msg
    
    # Method 2: Open folder and instruct user to reopen in container
    # VS Code's "code" command from WSL opens the Windows VS Code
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
    """
    Try to use the devcontainer CLI to open directly in container.
    
    The devcontainer CLI can open VS Code directly in a devcontainer.
    It's installed separately: npm install -g @devcontainers/cli
    """
    try:
        # Check if devcontainer CLI is available
        result = subprocess.run(
            ["which", "devcontainer"],
            capture_output=True,
            timeout=5,
        )
        if result.returncode != 0:
            return False, ""
        
        # Use devcontainer CLI to open in VS Code
        # This builds the container if needed and opens VS Code attached to it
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
    """
    Open VS Code with the folder and use Remote-Containers extension.
    
    Uses VS Code's URI scheme to open directly in devcontainer.
    """
    try:
        # Convert WSL path to a format VS Code understands
        # VS Code on Windows can handle WSL paths via the Remote-WSL extension
        # But for devcontainer, we need a different approach
        
        # Option 1: Use vscode:// URI scheme with dev-container
        # Format: vscode://ms-vscode-remote.remote-containers/cloneInVolume?url=<path>
        # This doesn't work for local folders, only git URLs
        
        # Option 2: Open folder normally, then rely on VS Code to prompt
        # "Reopen in Container"
        
        # First, just open the folder
        result = subprocess.run(
            ["code", workspace_path],
            capture_output=True,
            text=True,
            timeout=30,
        )
        
        if result.returncode != 0:
            return False, ""
        
        # Give VS Code a moment to start
        time.sleep(2)
        
        # Try to trigger "Reopen in Container" via command
        # VS Code CLI supports --goto but not direct commands
        # The best we can do is open the folder; VS Code will prompt to reopen
        
        return True, """VS Code opened with workspace.
When prompted, click 'Reopen in Container'.
Or use Command Palette (Ctrl+Shift+P): 'Dev Containers: Reopen in Container'"""
        
    except (subprocess.TimeoutExpired, FileNotFoundError) as e:
        return False, ""


def _get_manual_instructions(workspace_path: str) -> str:
    """Get manual instructions for WSL users."""
    return f"""
Could not auto-open VS Code. To open manually:

  1. From WSL terminal, run:
     code {workspace_path}

  2. When VS Code opens, you'll see a prompt:
     "Folder contains a Dev Container configuration file."
     Click 'Reopen in Container'

  Or use Command Palette (Ctrl+Shift+P):
     'Dev Containers: Reopen in Container'

If 'code' command is not found:
  - Open VS Code on Windows
  - Press Ctrl+Shift+P
  - Run 'Shell Command: Install code command in PATH'
  - Restart your WSL terminal
"""
