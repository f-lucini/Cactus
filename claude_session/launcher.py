"""
Opening and closing VS Code on the session's devcontainer.

One mechanism for every platform: `code --folder-uri vscode-remote://dev-container+<hex>/...`
attaches VS Code straight to the container, no "Reopen in Container" needed. On
WSL the host path in the URI is the Windows UNC form of the workspace, because
the editor runs on Windows.
"""

import json
import os
import platform
import shutil
import subprocess
from pathlib import Path


def detect_platform() -> str:
    """'wsl', 'linux', 'macos' or 'other'."""
    system = platform.system().lower()
    if system == "linux":
        if "microsoft" in platform.release().lower() or "microsoft" in _proc_version():
            return "wsl"
        return "linux"
    if system == "darwin":
        return "macos"
    return "other"


def _proc_version() -> str:
    try:
        with open("/proc/version", "r", encoding="utf-8", errors="replace") as f:
            return f.read().lower()
    except OSError:
        return ""


def wsl_path_to_unc(wsl_path: str) -> str:
    """/home/user/project -> \\\\wsl.localhost\\<distro>\\home\\user\\project"""
    distro = os.environ.get("WSL_DISTRO_NAME", "Ubuntu")
    return f"\\\\wsl.localhost\\{distro}" + wsl_path.replace("/", "\\")


def devcontainer_uri(workspace_path: str) -> str:
    """
    vscode-remote://dev-container+<hex(json)>/workspaces/<name>

    Only hostPath goes into the JSON: VS Code finds .devcontainer/devcontainer.json
    itself, and a configFile entry breaks path conversion on WSL.
    """
    workspace = Path(workspace_path)
    host_path = wsl_path_to_unc(str(workspace)) if detect_platform() == "wsl" else str(workspace)
    encoded = json.dumps({"hostPath": host_path}, separators=(",", ":")).encode("utf-8").hex()
    return f"vscode-remote://dev-container+{encoded}/workspaces/{workspace.name}"


def open_in_devcontainer(workspace_path: str) -> tuple[bool, str]:
    """Open VS Code on the container. Returns (ok, message); the message on failure is the manual recipe."""
    uri = devcontainer_uri(workspace_path)

    if shutil.which("code") is None:
        return False, _manual_instructions(uri, reason="'code' command not found")

    try:
        result = subprocess.run(["code", "--folder-uri", uri], capture_output=True, text=True, timeout=30)
    except (subprocess.TimeoutExpired, OSError) as e:
        return False, _manual_instructions(uri, reason=str(e))

    if result.returncode != 0:
        return False, _manual_instructions(uri, reason=result.stderr.strip() or "code exited with an error")
    return True, "VS Code opened in the devcontainer."


def _manual_instructions(uri: str, reason: str) -> str:
    return (
        f"Could not open VS Code automatically ({reason}).\n"
        f"\n"
        f"Open it yourself with:\n"
        f'  code --folder-uri "{uri}"\n'
        f"\n"
        f"or open the workspace folder in VS Code and run\n"
        f"  'Dev Containers: Reopen in Container' from the command palette.\n"
        f"\n"
        f"If 'code' is missing, run 'Shell Command: Install code command in PATH'\n"
        f"from the VS Code command palette and open a new terminal."
    )


def close_vscode_window(workspace_path: str) -> bool:
    """
    Close the VS Code window attached to this workspace's container.

    Implemented on WSL only, through PowerShell on the Windows side; the title
    must contain both the workspace name and "Dev Container" so other windows
    are left alone. Elsewhere VS Code just shows a "disconnected" dialog.
    """
    if detect_platform() != "wsl":
        return False

    script = (
        f"$name = {powershell_literal(Path(workspace_path).name)}\n"
        "$windows = Get-Process Code -ErrorAction SilentlyContinue | Where-Object {"
        ' $_.MainWindowTitle -like "*$name*" -and $_.MainWindowTitle -like "*Dev Container*" }\n'
        "if ($windows) { $windows | ForEach-Object { $_.CloseMainWindow() | Out-Null }; 'closed' }"
    )
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    return "closed" in result.stdout


def powershell_literal(value: str) -> str:
    """
    Quote a string as a PowerShell single-quoted literal.

    Workspace directory names reach the host shell, and a repository can be
    cloned into a directory whose name was chosen by someone else.
    """
    cleaned = "".join(ch for ch in value if ch.isprintable())
    return "'" + cleaned.replace("'", "''") + "'"
