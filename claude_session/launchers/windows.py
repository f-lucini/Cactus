"""
VS Code launcher for Windows (native, not WSL).
"""

import subprocess
import time
from typing import Tuple


def launch(workspace_path: str) -> Tuple[bool, str]:
    """
    Launch VS Code on Windows with the workspace in a devcontainer.
    
    Args:
        workspace_path: Absolute path to the workspace directory.
        
    Returns:
        Tuple of (success: bool, message: str).
    """
    # On Windows, try 'code.cmd' which is the VS Code CLI
    if not _is_code_available():
        return False, _get_manual_instructions(workspace_path)
    
    # Try opening folder
    success, msg = _try_code_folder(workspace_path)
    if success:
        return True, msg
    
    return False, _get_manual_instructions(workspace_path)


def _is_code_available() -> bool:
    """Check if VS Code is available."""
    try:
        # On Windows, 'code' might be 'code.cmd'
        result = subprocess.run(
            ["where", "code"],
            capture_output=True,
            timeout=5,
            shell=True,
        )
        return result.returncode == 0
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return False


def _try_code_folder(workspace_path: str) -> Tuple[bool, str]:
    """Open VS Code with the folder."""
    try:
        # On Windows, use shell=True for the code command
        result = subprocess.run(
            f'code "{workspace_path}"',
            capture_output=True,
            text=True,
            timeout=30,
            shell=True,
        )
        
        if result.returncode != 0:
            return False, ""
        
        time.sleep(2)
        
        return True, """VS Code opened with workspace.
When prompted, click 'Reopen in Container'.
Or use Command Palette (Ctrl+Shift+P): 'Dev Containers: Reopen in Container'"""
        
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return False, ""


def _get_manual_instructions(workspace_path: str) -> str:
    """Get manual instructions for Windows users."""
    return f"""
Could not auto-open VS Code. To open manually:

  1. Open VS Code
  2. File -> Open Folder -> {workspace_path}

  3. When prompted, click 'Reopen in Container'
     Or use Command Palette (Ctrl+Shift+P):
     'Dev Containers: Reopen in Container'
"""
