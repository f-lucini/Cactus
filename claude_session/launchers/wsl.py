"""
VS Code launcher for WSL (Windows Subsystem for Linux).

Opens VS Code on Windows host directly in a devcontainer using the
vscode-remote://dev-container+ URI scheme.
"""

import json
import os
import subprocess
from pathlib import Path
from typing import Tuple


def launch(workspace_path: str) -> Tuple[bool, str]:
    """
    Launch VS Code from WSL directly in a devcontainer.
    
    Uses `code --folder-uri vscode-remote://dev-container+<hex>/path` to open
    VS Code directly attached to the devcontainer, no "Reopen in Container" needed.
    
    Args:
        workspace_path: Absolute path to the workspace directory (WSL path).
        
    Returns:
        Tuple of (success: bool, message: str).
    """
    # Check if 'code' command is available
    if not _is_code_available():
        return False, _get_manual_instructions(workspace_path)
    
    # Build and launch with devcontainer URI
    success, msg = _try_devcontainer_uri(workspace_path)
    if success:
        return True, msg
    
    # Fallback: Try devcontainer CLI if available
    success, msg = _try_devcontainer_cli(workspace_path)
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


def _get_wsl_distro() -> str:
    """Get the current WSL distribution name."""
    # WSL_DISTRO_NAME is set by WSL automatically
    return os.environ.get("WSL_DISTRO_NAME", "Ubuntu")


def _wsl_path_to_unc(wsl_path: str) -> str:
    """
    Convert a WSL path to Windows UNC path format.
    
    Example: /home/user/project -> \\\\wsl.localhost\\Ubuntu\\home\\user\\project
    """
    distro = _get_wsl_distro()
    # Normalize path and convert forward slashes to backslashes
    normalized = wsl_path.replace("/", "\\")
    return f"\\\\wsl.localhost\\{distro}{normalized}"


def _build_devcontainer_uri(workspace_path: str) -> str:
    """
    Build the vscode-remote://dev-container+ URI for direct devcontainer opening.
    
    The URI format is:
    vscode-remote://dev-container+<hex-encoded-json>/workspaces/<folder-name>
    
    Where the hex-encoded JSON contains:
    {
        "hostPath": "<windows-unc-path-to-workspace>"
    }
    
    Note: We only include hostPath. The configFile field causes issues with wslpath
    when VS Code tries to convert paths. VS Code will find devcontainer.json
    automatically from the hostPath.
    """
    workspace = Path(workspace_path).resolve()
    folder_name = workspace.name
    
    # Convert WSL path to Windows UNC format for hostPath
    host_path = _wsl_path_to_unc(str(workspace))
    
    # Build the configuration JSON - only hostPath is needed
    # VS Code will find .devcontainer/devcontainer.json automatically
    config = {
        "hostPath": host_path
    }
    
    # Hex-encode the JSON (UTF-8 bytes -> hex string)
    config_json = json.dumps(config, separators=(',', ':'))  # compact JSON
    config_hex = config_json.encode('utf-8').hex()
    
    # Build the full URI
    # The path after the hex is the workspace folder inside the container
    # By default, VS Code mounts to /workspaces/<folder-name>
    uri = f"vscode-remote://dev-container+{config_hex}/workspaces/{folder_name}"
    
    return uri


def _try_devcontainer_uri(workspace_path: str) -> Tuple[bool, str]:
    """
    Open VS Code directly in devcontainer using the vscode-remote URI scheme.
    
    This is the preferred method as it opens directly in the container
    without requiring "Reopen in Container".
    """
    try:
        uri = _build_devcontainer_uri(workspace_path)
        
        result = subprocess.run(
            ["code", "--folder-uri", uri],
            capture_output=True,
            text=True,
            timeout=30,
        )
        
        if result.returncode == 0:
            return True, "VS Code opened directly in devcontainer."
        
        # If it failed, return the error for debugging
        error_msg = result.stderr.strip() if result.stderr else "Unknown error"
        return False, f"Failed to open with URI: {error_msg}"
        
    except subprocess.TimeoutExpired:
        return False, "Timeout waiting for VS Code to open"
    except Exception as e:
        return False, f"Error: {e}"


def _try_devcontainer_cli(workspace_path: str) -> Tuple[bool, str]:
    """
    Fallback: Try to use the devcontainer CLI to open directly in container.
    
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


def _get_manual_instructions(workspace_path: str) -> str:
    """Get manual instructions for WSL users (only shown on error)."""
    uri = _build_devcontainer_uri(workspace_path)
    return f"""Could not auto-open VS Code in devcontainer.

To open manually, run from WSL terminal:

  code --folder-uri "{uri}"

Or from Windows PowerShell/CMD:

  code --folder-uri "{uri}"

If 'code' command is not found in WSL:
  1. Open VS Code on Windows
  2. Press Ctrl+Shift+P
  3. Run 'Shell Command: Install code command in PATH'
  4. Restart your WSL terminal
"""
