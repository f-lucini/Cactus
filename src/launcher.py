"""
Opening and closing the editor on the session's devcontainer.

The editor is an `Editor` record (`ide:` in the config, `--ide`): VS Code (the
default), Cursor or Kiro. They attach in one of two ways:

- `dev-container`: the editor's own Dev Containers extension builds and
  starts the container from the generated devcontainer.json and attaches to
  it, opened straight from the command line with
  `<command> --folder-uri vscode-remote://dev-container+<hex>/...`. VS Code
  and Cursor, each with its own spelling of the authority: VS Code takes the
  host path (the Windows UNC form on WSL, because the editor runs on
  Windows), Cursor its own JSON and, on WSL, `@wsl+<distro>` so the
  container is resolved where Docker runs.
- `ssh`: for an editor without Dev Containers support (Kiro: Microsoft's
  extension is licensed to VS Code only, and Kiro has no equivalent).
  cactus starts the container itself with the Dev Containers CLI, the same
  reference implementation the extensions use, and the editor attaches with
  Open Remote - SSH (jeanp413.open-remote-ssh, MIT, on Open VSX) through a
  ProxyCommand that runs sshd on the container's stdin and stdout
  (`docker exec -i ... sshd -i`): no port is opened anywhere (sshremote.py).
"""

import base64
import json
import os
import shutil
import socket
import subprocess
import time
import urllib.parse
from pathlib import Path
from dataclasses import dataclass
from typing import Optional

from .host import WSL, detect_platform, ensure_wsl_interop, unix_socket_answers, wsl_distro, wsl_path_to_unc

# How an editor reaches the container.
ATTACH_DEV_CONTAINER = "dev-container"
ATTACH_SSH = "ssh"
# What WSL prints when a Windows program it starts does not connect back in time.
WSL_INTEROP_TIMEOUT = "UtilAcceptVsock"


@dataclass(frozen=True)
class Editor:
    """An editor that attaches to the devcontainer from the host."""

    key: str
    name: str
    # The CLI on the host that opens a folder URI.
    command: str
    # The remote URI scheme of its remote development support.
    remote_scheme: str
    attach: str
    # Where its server lives in the container (the session window's extension is baked there).
    server_dir: str
    # Its Windows process names, and what its title shows for a session
    # window: how its window is found to close it on WSL.
    windows_processes: tuple[str, ...]
    window_marker: str
    # The extension on the host that attaches it, for the instructions.
    remote_extension: str
    # What its server downloads inside the container (egress: allowlist):
    # the server itself and the extensions of devcontainer.json.
    hosts: tuple[str, ...]
    # ssh: where its remote server is published, by commit (${commit}, ${os},
    # ${arch}), and the server's command inside the downloaded tree.
    server_download: str = ""
    server_command: str = ""
    # Not every feature and platform is checked with it (docs/agents-and-editors.md).
    experimental: bool = False
    # It brings an AI of its own: a session then needs no agent of cactus's,
    # and gets none unless one is chosen (agents.py, editor_ai_files).
    own_ai: bool = False
    # It brings the container up again from devcontainer.json when it is removed
    # under a window still closing: the stop then removes that one too.
    recreates_container: bool = False
    # The attach extension ships with cactus (editor-extensions/): its file,
    # and the lowest version of remote_extension that is that build; and the
    # other ids the same build may be installed under (editor-extensions/README.md).
    remote_extension_vsix: str = ""
    remote_extension_min: str = ""
    remote_extension_aliases: tuple[str, ...] = ()


VSCODE = Editor(
    key="vscode", name="VS Code", command="code", remote_scheme="vscode-remote", attach=ATTACH_DEV_CONTAINER,
    server_dir=".vscode-server", windows_processes=("Code", "Code - Insiders"), window_marker="Dev Container",
    remote_extension="ms-vscode-remote.remote-containers",
    hosts=("update.code.visualstudio.com", "vscode.download.prss.microsoft.com", "*.vscode-cdn.net",
           "marketplace.visualstudio.com", "*.gallery.vsassets.io", "*.gallerycdn.vsassets.io",
           "*.vscode-unpkg.net", "vscode.blob.core.windows.net", "az764295.vo.msecnd.net"),
)
CURSOR = Editor(
    key="cursor", name="Cursor", command="cursor", remote_scheme="vscode-remote", attach=ATTACH_DEV_CONTAINER,
    # "[Dev Container]" while it connects, "[Container <name> (<id>)]" once attached.
    server_dir=".cursor-server", windows_processes=("Cursor",), window_marker="Container",
    remote_extension="anysphere.remote-containers",
    hosts=("downloads.cursor.com", "cursor.blob.core.windows.net", "marketplace.cursorapi.com",
           "*.cursorapi.com", "open-vsx.org", "openvsxorg.blob.core.windows.net"),
    experimental=True,
    own_ai=True,
    recreates_container=True,
)
KIRO = Editor(
    key="kiro", name="Kiro", command="kiro", remote_scheme="vscode-remote", attach=ATTACH_SSH,
    server_dir=".kiro-server", windows_processes=("Kiro",), window_marker="SSH:",
    # Open Remote - SSH with hardening fixes (editor-extensions/README.md),
    # under the upstream id, the one Kiro lets use the remote resolver API.
    remote_extension="jeanp413.open-remote-ssh",
    remote_extension_vsix="open-remote-ssh-0.3.3.vsix",
    remote_extension_min="0.3.3",
    remote_extension_aliases=("cactus.open-remote-ssh",),
    # Its server and extensions; and Kiro's own AI, which runs in the container:
    # its service (runtime.<region>.kiro.dev) and the social sign-in's token
    # service (an IAM Identity Center one refreshes on oidc.<region>.amazonaws.com).
    hosts=("prod.download.desktop.kiro.dev", "open-vsx.org", "openvsxorg.blob.core.windows.net",
           "runtime.*.kiro.dev", "prod.us-east-1.auth.desktop.kiro.dev"),
    server_download="https://prod.download.desktop.kiro.dev/releases/remotes/${commit}/kiro-reh-${os}-${arch}.tar.gz",
    server_command="kiro-server",
    experimental=True,
    own_ai=True,
)

EDITORS = {editor.key: editor for editor in (VSCODE, CURSOR, KIRO)}
DEFAULT_EDITOR = VSCODE.key


def editor_named(key: Optional[str]) -> Editor:
    """The record for a configured `ide` (None: the default)."""
    try:
        return EDITORS[key or DEFAULT_EDITOR]
    except KeyError:
        raise ValueError(f"ide must be one of {', '.join(EDITORS)}") from None


def ssh_host(ws_hash: str) -> str:
    """The SSH host name (and container name) of a workspace's session, for editors that attach over SSH."""
    return f"cactus-{ws_hash}"


def docker_context() -> Optional[str]:
    """The docker CLI's context when it is not the default one (devcontainer.py), for the folder URI."""
    from .devcontainer import docker_context as current  # devcontainer.py imports this module

    return current()


def devcontainer_uri(workspace_path: str, editor: Editor = VSCODE, ws_hash: Optional[str] = None,
                     context: Optional[str] = None) -> str:
    """
    The folder URI that opens `editor` in the session's container.

    VS Code: vscode-remote://dev-container+<hex(json)>/workspaces/<name>. The
    JSON has hostPath and, when the docker CLI uses a context other than the
    default one (colima), that context: without it Dev Containers talks to
    /var/run/docker.sock, where nothing answers. No configFile entry: VS Code
    finds .devcontainer/devcontainer.json itself, and one breaks path
    conversion on WSL. Cursor takes the same context as `dockerContext` in
    its own form; an editor that attaches over SSH needs none (cactus runs
    docker itself, with the CLI's own context).
    """
    workspace = Path(workspace_path)
    # Percent-encoded, as the editor decodes it: a # or ? in the folder name
    # would end the path, and an & or a ^ could split or change a command
    # line that cmd.exe parses on the way to the editor on Windows.
    folder = "/workspaces/" + urllib.parse.quote(workspace.name, safe="")
    if editor.attach == ATTACH_SSH:
        if not ws_hash:
            raise ValueError(f"{editor.name} attaches over SSH: the workspace hash names the host")
        return f"{editor.remote_scheme}://ssh-remote+{ssh_host(ws_hash)}{folder}"
    wsl = detect_platform() == WSL
    if editor is CURSOR:
        # Cursor's own form. On WSL the paths are the Linux ones and the
        # container is resolved inside WSL, where the docker CLI is.
        setting: dict = {"settingType": "config", "workspacePath": str(workspace),
                         "devcontainerPath": str(workspace / ".devcontainer" / "devcontainer.json")}
        if context:
            setting["dockerContext"] = context
        suffix = f"@wsl+{wsl_distro()}" if wsl else ""
        encoded = json.dumps(setting, separators=(",", ":")).encode("utf-8").hex()
        return f"{editor.remote_scheme}://dev-container+{encoded}{suffix}{folder}"
    host_path = wsl_path_to_unc(str(workspace)) if wsl else str(workspace)
    authority: dict = {"hostPath": host_path}
    if context:
        authority["settings"] = {"context": context}
    encoded = json.dumps(authority, separators=(",", ":")).encode("utf-8").hex()
    return f"{editor.remote_scheme}://dev-container+{encoded}{folder}"


# Set in a VS Code (or Cursor, Kiro) remote terminal: the socket the remote
# `code` command talks to, which opens windows in that editor.
IPC_HOOK_ENV = "VSCODE_IPC_HOOK_CLI"


def editor_cli_env(environ: Optional[dict[str, str]] = None) -> dict[str, str]:
    """
    The environment the editor's command runs in. A shell in an editor's
    remote window (WSL, SSH, a container) puts that editor's remote `code`
    first on the PATH, and it opens windows through the window's socket. A
    process started there outlives the window (the Web UI's server does), and
    once the window is gone the socket refuses every connection: then the
    socket and the remote commands are dropped, so the host's own command
    (on WSL, the Windows one) is found instead. The remote commands go too
    without a socket (they cannot open anything then) and when the server
    they belong to has lost its node binary (an update or a clean-up removes
    it, and the command then fails with "node: not found"). On WSL the
    Windows command also needs an interop server that still runs
    (host.ensure_wsl_interop).
    """
    if environ is None:
        ensure_wsl_interop()
    env = dict(os.environ if environ is None else environ)
    hook = env.get(IPC_HOOK_ENV)
    window = bool(hook) and unix_socket_answers(hook)
    entries = env.get("PATH", "").split(os.pathsep)
    kept = [p for p in entries if not _is_remote_cli(p) or (window and _remote_cli_works(p))]
    if not window:
        env.pop(IPC_HOOK_ENV, None)
    if len(kept) < len(entries):
        env["PATH"] = os.pathsep.join(kept)
    return env


def _is_remote_cli(path_entry: str) -> bool:
    return "/remote-cli" in path_entry.replace("\\", "/")


def _remote_cli_works(path_entry: str) -> bool:
    """Whether the remote command's server still has the node binary the command runs on (<server>/bin/remote-cli -> <server>/node)."""
    return (Path(path_entry).parent.parent / "node").is_file()


def editor_command(editor: Editor, env: dict[str, str]) -> Optional[str]:
    """The editor's command on the PATH of `env`, in full."""
    return shutil.which(editor.command, path=env.get("PATH"))


def open_in_devcontainer(workspace_path: str, editor: Editor = VSCODE, ws_hash: Optional[str] = None) -> tuple[bool, str]:
    """Open the editor on the container. Returns (ok, message); the message on failure is the manual recipe."""
    context = docker_context() if editor.attach != ATTACH_SSH else None
    uri = devcontainer_uri(workspace_path, editor, ws_hash, context)

    env = editor_cli_env()
    command = editor_command(editor, env)
    if command is None:
        return False, _manual_instructions(uri, editor, reason=f"'{editor.command}' command not found")

    for attempt in range(2):
        try:
            result = subprocess.run([command, "--folder-uri", uri], capture_output=True, text=True,
                                    encoding="utf-8", errors="replace", timeout=30, env=env)
        except (subprocess.TimeoutExpired, OSError) as e:
            return False, _manual_instructions(uri, editor, reason=str(e))
        # WSL could not start the Windows program in time (a busy machine):
        # nothing was opened, so once more is safe.
        if result.returncode == 0 or WSL_INTEROP_TIMEOUT not in result.stderr or attempt:
            break
        time.sleep(2)

    if result.returncode != 0:
        return False, _manual_instructions(uri, editor,
                                           reason=result.stderr.strip() or f"{editor.command} exited with an error")
    return True, f"{editor.name} opened in the devcontainer."


def editor_version(editor: Editor) -> tuple[Optional[str], Optional[str]]:
    """(version, commit) of the editor on the host, from `<command> --version`; (None, None) if it cannot run."""
    env = editor_cli_env()
    command = editor_command(editor, env)
    if command is None:
        return None, None
    try:
        result = subprocess.run([command, "--version"], capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=60, env=env)
    except (subprocess.TimeoutExpired, OSError):
        return None, None
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if result.returncode != 0 or len(lines) < 2:
        return None, None
    commit = lines[1] if len(lines[1]) == 40 and all(c in "0123456789abcdef" for c in lines[1]) else None
    return lines[0], commit


EDITOR_EXTENSIONS_DIR = Path(__file__).parent / "editor-extensions"


def install_extension_command(editor: Editor) -> str:
    """
    The command that installs the editor's attach extension: from the file
    cactus ships when there is one (on WSL, the Windows editor reads it
    through \\\\wsl.localhost), otherwise from the editor's marketplace.
    """
    if not editor.remote_extension_vsix:
        return f"{editor.command} --install-extension {editor.remote_extension}"
    path = str(EDITOR_EXTENSIONS_DIR / editor.remote_extension_vsix)
    if detect_platform() == WSL:
        path = wsl_path_to_unc(path)
    return f'{editor.command} --install-extension "{path}"'


def _manual_instructions(uri: str, editor: Editor, reason: str) -> str:
    lines = [
        f"Could not open {editor.name} automatically ({reason}).",
        "",
        "Open it yourself with:",
        f'  {editor.command} --folder-uri "{uri}"',
        "",
    ]
    if editor.attach == ATTACH_SSH:
        lines += [
            f"{editor.name} attaches over SSH: it needs the {editor.remote_extension} extension",
            f"({install_extension_command(editor)}), and the host",
            f"{uri.split('+', 1)[1].split('/', 1)[0]} is in ~/.ssh/cactus.conf, included from ~/.ssh/config.",
        ]
    else:
        lines += [
            f"or open the workspace folder in {editor.name} and run",
            "  'Dev Containers: Reopen in Container' from the command palette",
            f"({editor.remote_extension}).",
        ]
    if editor is VSCODE:
        lines += ["", "If 'code' is missing, run 'Shell Command: Install code command in PATH'",
                  "from the VS Code command palette and open a new terminal."]
    return "\n".join(lines)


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


def close_editor_window(workspace_path: str, ws_hash: Optional[str] = None, editor: Editor = VSCODE) -> bool:
    """
    Close the editor window attached to this workspace's container, and only that one.

    A fallback: on every platform the session window's extension in the
    container closes the window before the container goes (session.py,
    teardown_container). This one, through PowerShell on the Windows side, is
    for WSL only, where a window that outlived its container is still found. A window
    qualifies when it belongs to the editor and its title carries the editor's
    marker ("Dev Container"; "Container" for Cursor; "SSH:" for Kiro) plus the workspace name; when
    `ws_hash` (in the devcontainer name, or in the SSH host) shows up in a
    title, that is preferred, so two workspaces with the same directory name
    are told apart. Elsewhere the editor just shows a "disconnected" dialog if
    the extension did not close it.
    """
    if detect_platform() != WSL:
        return False
    ensure_wsl_interop()

    script = (
        f"Add-Type -TypeDefinition @'\n{_ENUM_WINDOWS_TYPE}\n'@\n"
        f"$name = {powershell_literal(Path(workspace_path).name)}\n"
        f"$hash = {powershell_literal(ws_hash or '')}\n"
        f"$marker = {powershell_literal(editor.window_marker)}\n"
        f"$codePids = @(Get-Process -Name {', '.join(powershell_literal(p) for p in editor.windows_processes)} "
        "-ErrorAction SilentlyContinue | ForEach-Object { $_.Id })\n"
        "$windows = @([CactusWin]::List() | ForEach-Object {\n"
        "  $parts = $_ -split \"`t\", 3\n"
        "  if ($codePids -contains [int]$parts[0] -and $parts[2].Contains($marker) -and $parts[2].Contains($name)) {\n"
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
