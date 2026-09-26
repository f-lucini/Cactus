"""
Opening and closing the editor on the session's devcontainer.

One mechanism for every platform: `code --folder-uri vscode-remote://dev-container+<hex>/...`
attaches VS Code straight to the container, no "Reopen in Container" needed. On
WSL the host path in the URI is the Windows UNC form of the workspace, because
the editor runs on Windows.

The editor is an `Editor` record: VS Code is the only one today. A VS Code
fork with the Dev Containers remote (Cursor, for example) would be another
record with its own command and process names.
"""

import base64
import json
import shutil
import subprocess
import urllib.parse
from pathlib import Path
from dataclasses import dataclass
from typing import Optional

from .devcontainer import docker_context
from .host import WSL, detect_platform, wsl_path_to_unc


@dataclass(frozen=True)
class Editor:
    """An editor that attaches to the devcontainer from the host."""

    name: str
    # The CLI on the host that opens a folder URI.
    command: str
    # The remote URI scheme of its Dev Containers support.
    remote_scheme: str
    # Its Windows process names: how its window is found to close it on WSL.
    windows_processes: tuple[str, ...]


VSCODE = Editor(name="VS Code", command="code", remote_scheme="vscode-remote",
                windows_processes=("Code", "Code - Insiders"))


def devcontainer_uri(workspace_path: str, editor: Editor = VSCODE, context: Optional[str] = None) -> str:
    """
    vscode-remote://dev-container+<hex(json)>/workspaces/<name>

    The JSON has hostPath and, when the docker CLI uses a context other than
    the default one (colima), that context: without it Dev Containers talks to
    /var/run/docker.sock, where nothing answers. No configFile entry: VS Code
    finds .devcontainer/devcontainer.json itself, and one breaks path
    conversion on WSL.
    """
    workspace = Path(workspace_path)
    host_path = wsl_path_to_unc(str(workspace)) if detect_platform() == WSL else str(workspace)
    authority: dict = {"hostPath": host_path}
    if context:
        authority["settings"] = {"context": context}
    encoded = json.dumps(authority, separators=(",", ":")).encode("utf-8").hex()
    # Percent-encoded, as VS Code decodes it: a # or ? in the folder name would
    # end the path, and on Windows code.cmd runs through cmd.exe, where an & or
    # a ^ in it would split or change the command line.
    name = urllib.parse.quote(workspace.name, safe="")
    return f"{editor.remote_scheme}://dev-container+{encoded}/workspaces/{name}"


def open_in_devcontainer(workspace_path: str, editor: Editor = VSCODE) -> tuple[bool, str]:
    """Open the editor on the container. Returns (ok, message); the message on failure is the manual recipe."""
    uri = devcontainer_uri(workspace_path, editor, docker_context())

    # The full path: on Windows the command is code.cmd, which CreateProcess
    # finds only when named with its extension.
    command = shutil.which(editor.command)
    if command is None:
        return False, _manual_instructions(uri, reason=f"'{editor.command}' command not found")

    try:
        result = subprocess.run([command, "--folder-uri", uri], capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=30)
    except (subprocess.TimeoutExpired, OSError) as e:
        return False, _manual_instructions(uri, reason=str(e))

    if result.returncode != 0:
        return False, _manual_instructions(uri, reason=result.stderr.strip() or f"{editor.command} exited with an error")
    return True, f"{editor.name} opened in the devcontainer."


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


# Every VS Code window belongs to the one main process, and .NET's
# MainWindowTitle reports only the first of them. EnumWindows lists them all,
# so the window of this session's container is found even when the session
# was started from a terminal in another VS Code window.
_ENUM_WINDOWS_TYPE = """
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public static class CactusWin {
    delegate bool EnumProc(IntPtr hWnd, IntPtr lParam);
    [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc cb, IntPtr lParam);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr hWnd);
    [DllImport("user32.dll")] static extern int GetWindowTextLength(IntPtr hWnd);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowText(IntPtr hWnd, StringBuilder text, int count);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);
    [DllImport("user32.dll")] static extern bool PostMessage(IntPtr hWnd, uint msg, IntPtr wParam, IntPtr lParam);
    const uint WM_CLOSE = 0x0010;
    public static List<string> List() {
        var rows = new List<string>();
        EnumWindows((h, l) => {
            if (!IsWindowVisible(h)) return true;
            int n = GetWindowTextLength(h);
            if (n == 0) return true;
            var sb = new StringBuilder(n + 1);
            GetWindowText(h, sb, sb.Capacity);
            uint pid; GetWindowThreadProcessId(h, out pid);
            rows.Add(pid + "\\t" + h.ToInt64() + "\\t" + sb);
            return true;
        }, IntPtr.Zero);
        return rows;
    }
    public static bool Close(long hWnd) { return PostMessage(new IntPtr(hWnd), WM_CLOSE, IntPtr.Zero, IntPtr.Zero); }
}
"""


def close_vscode_window(workspace_path: str, ws_hash: Optional[str] = None, editor: Editor = VSCODE) -> bool:
    """
    Close the VS Code window attached to this workspace's container, and only that one.

    A fallback: on every platform the session window's extension in the
    container closes the window before the container goes (session.py,
    teardown_container). This one, through PowerShell on the Windows side, is
    for WSL only, where a window that outlived its container is still found. A window
    qualifies when it belongs to VS Code and its title carries "Dev Container"
    plus the workspace name; when the devcontainer name (which holds `ws_hash`)
    shows up in a title, that is preferred, so two workspaces with the same
    directory name are told apart. Elsewhere VS Code just shows a
    "disconnected" dialog if the extension did not close it.
    """
    if detect_platform() != WSL:
        return False

    script = (
        f"Add-Type -TypeDefinition @'\n{_ENUM_WINDOWS_TYPE}\n'@\n"
        f"$name = {powershell_literal(Path(workspace_path).name)}\n"
        f"$hash = {powershell_literal(ws_hash or '')}\n"
        f"$codePids = @(Get-Process -Name {', '.join(powershell_literal(p) for p in editor.windows_processes)} "
        "-ErrorAction SilentlyContinue | ForEach-Object { $_.Id })\n"
        "$windows = @([CactusWin]::List() | ForEach-Object {\n"
        "  $parts = $_ -split \"`t\", 3\n"
        "  if ($codePids -contains [int]$parts[0] -and $parts[2].Contains('Dev Container') -and $parts[2].Contains($name)) {\n"
        "    [pscustomobject]@{ Handle = [long]$parts[1]; Title = $parts[2] }\n"
        "  }\n"
        "})\n"
        "if ($hash) { $exact = @($windows | Where-Object { $_.Title.Contains($hash) }); if ($exact) { $windows = $exact } }\n"
        "foreach ($w in $windows) { if ([CactusWin]::Close($w.Handle)) { 'closed' } }\n"
    )
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encode_powershell(script)],
            capture_output=True,
            text=True,
            timeout=30,  # Add-Type compiles the helper on every call: a few seconds
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    return "closed" in result.stdout


def encode_powershell(script: str) -> str:
    """-EncodedCommand form: base64 of UTF-16LE, so the script crosses the WSL/Windows boundary intact."""
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def powershell_literal(value: str) -> str:
    """
    Quote a string as a PowerShell single-quoted literal.

    Workspace directory names reach the host shell, and a repository can be
    cloned into a directory whose name was chosen by someone else.
    """
    cleaned = "".join(ch for ch in value if ch.isprintable())
    return "'" + cleaned.replace("'", "''") + "'"
