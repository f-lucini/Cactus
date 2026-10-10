"""
Zero-terminal launcher for Cactus UI.

Starts the FastAPI backend in the background (no visible terminal)
and opens the browser to the Web UI.
"""

import argparse
import hashlib
import os
import platform
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path
from typing import Optional

from cactus.host import detached, process_alive, unsupported_platform


DEFAULT_PORT = 8420
PID_FILE = Path.home() / ".cactus" / "api.pid"

# Cactus icon for desktop shortcuts (.ico for the .lnk made from WSL, .png for .desktop)
ASSETS_DIR = Path(__file__).parent / "assets"
ICON_ICO = ASSETS_DIR / "cactus.ico"
ICON_PNG = ASSETS_DIR / "cactus.png"
SHORTCUT_NAME = "Cactus UI"

# What the background server is started as; `--stop` only signals a pid whose
# command line still looks like this, so a reused pid is never killed.
SERVER_MODULE = "api.main"


# =============================================================================
# Core utilities (platform-independent)
# =============================================================================

def is_port_in_use(port: int) -> bool:
    """Check if a port is already in use."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def _is_our_server(pid: int) -> bool:
    """
    True if `pid` is alive and (where it can be checked) is our uvicorn.

    Pids are reused: a stale pid file must not make `--stop` kill an
    unrelated process. Linux exposes the command line in /proc; on other
    Unixes `ps` is asked; if neither answers, being alive is all we know.
    """
    try:
        os.kill(pid, 0)  # Doesn't kill, just checks
    except ProcessLookupError:
        return False
    except PermissionError:
        return False  # not ours

    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
    except OSError:
        try:
            result = subprocess.run(["ps", "-o", "command=", "-p", str(pid)],
                                    capture_output=True, text=True, timeout=5)
            cmdline = result.stdout
        except (OSError, subprocess.SubprocessError):
            return True
    return SERVER_MODULE in cmdline


def get_running_pid() -> Optional[int]:
    """Get the PID of a running server, or None (a stale pid file is removed)."""
    if not PID_FILE.exists():
        return None
    try:
        pid = int(PID_FILE.read_text().strip())
        if _is_our_server(pid):
            return pid
    except (OSError, ValueError):
        pass
    PID_FILE.unlink(missing_ok=True)
    return None


def adopt_running_server(port: int) -> Optional[int]:
    """
    The pid of the Cactus server on `port` when the pid file has lost it, written
    back; None when what answers there is not this user's Cactus.

    A server can outlive its pid file: started slowly (the first start after
    WSL boots), it may answer only after an earlier launcher gave up on it.
    Without this, every later start would take it for another program on the port.
    """
    token = verified_token(port)
    ui = _api(port, "GET", "/ui", token) if token else None
    pid = ui.get("pid") if isinstance(ui, dict) else None
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 or not _is_our_server(pid):
        return None
    try:
        PID_FILE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        PID_FILE.write_text(str(pid))
    except OSError:
        pass
    return pid


def running_pid(port: int) -> Optional[int]:
    """The running server's pid: from the pid file, or from the server on `port` itself."""
    return get_running_pid() or (adopt_running_server(port) if is_port_in_use(port) else None)


def open_browser(url: str) -> bool:
    """
    Open `url` in the user's browser.

    Under WSL there is usually no Linux browser: the Windows one is reached
    through wslview (wslu) or, failing that, cmd.exe. `webbrowser` is the
    fallback everywhere.

    The WSL helpers are waited for (they return as soon as the browser is
    told to open): when the launcher is run from the Desktop shortcut, its
    wsl.exe session ends the moment Python exits and takes a still-starting
    interop child down with it, so a fire-and-forget Popen opens nothing.
    """
    if _is_wsl():
        if shutil.which("wslview"):
            try:
                subprocess.run(["wslview", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
                return True
            except (OSError, subprocess.SubprocessError):
                pass
        # `start` treats the first quoted argument as the window title; the
        # URL is safe to pass as-is (loopback host and a port, nothing user-supplied).
        # cwd: cmd.exe cannot start in a WSL (UNC) directory.
        try:
            subprocess.run(["cmd.exe", "/c", "start", "", url], cwd="/mnt/c/" if os.path.isdir("/mnt/c/") else None,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
            return True
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        return webbrowser.open(url)
    except Exception:
        return False


def _loopback_open(request, timeout: float = 5):
    """
    urlopen for the server on this machine, never through a proxy. urlopen
    honours HTTP_PROXY: with a proxy set and 127.0.0.1 missing from NO_PROXY,
    the call would go to the proxy, whose own loopback is not this one, and
    fail (`--url`, `--stop`, which then ends the server by force).
    """
    import urllib.request

    return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=timeout)


def verified_token(port: int) -> Optional[str]:
    """
    The API token, once the server on `port` has proved it holds it (a random
    challenge, answered with its HMAC under the token: auth.server_proof).
    None when it does not: whatever answers there is not this user's Cactus,
    and must not be handed the token.
    """
    import hmac
    import json
    import secrets
    from .auth import load_token, server_proof

    token, challenge = load_token(), secrets.token_hex(16)
    try:
        with _loopback_open(f"http://127.0.0.1:{port}/api/health?challenge={challenge}") as r:
            proof = json.loads(r.read().decode("utf-8")).get("proof")
    except (OSError, ValueError, AttributeError):
        return None
    # isascii: compare_digest raises on other text, and whatever answers may send anything.
    return token if (isinstance(proof, str) and proof.isascii()
                     and hmac.compare_digest(proof, server_proof(token, challenge))) else None


def _api(port: int, method: str, path: str, token: str) -> Optional[dict]:
    """One call to the API with the token; None when it fails."""
    import json
    import urllib.request

    request = urllib.request.Request(f"http://127.0.0.1:{port}/api{path}", method=method,
                                     data=b"" if method == "POST" else None,
                                     headers={"Authorization": f"Bearer {token}"})
    try:
        with _loopback_open(request) as response:
            return json.loads(response.read().decode("utf-8") or "{}")
    except (OSError, ValueError):
        return None


def signed_in_url(port: int) -> Optional[str]:
    """
    The Web UI's address this time (its port changes at every start) with a
    fresh one-time login code (auth.py), so the browser is signed in without
    asking. The code sits in the fragment, which the browser never sends in
    a request, and expires in a few minutes. None when the server on `port`
    cannot prove it is Cactus.
    """
    from .auth import mint_login_code

    token = verified_token(port)
    ui = _api(port, "GET", "/ui", token) if token else None
    url = ui.get("url") if isinstance(ui, dict) else None
    if not isinstance(url, str) or not url.startswith("http://127.0.0.1:"):
        return None
    return f"{url}/#/?login={mint_login_code(token)}"


def open_ui(port: int) -> bool:
    """Open the Web UI signed in, or say why not."""
    url = signed_in_url(port)
    if url is None:
        print(f"The server on port {port} did not prove it is Cactus: not opening the browser on it.",
              file=sys.stderr)
        return False
    return open_browser(url)


def wait_for_server(port: int, timeout: float = 10.0, pid: Optional[int] = None) -> bool:
    """Wait for the server to become available; give up at once if `pid` died (an import error, say)."""
    start = time.time()
    while time.time() - start < timeout:
        if is_port_in_use(port):
            return True
        if pid is not None and not _is_our_server(pid):
            return False
        time.sleep(0.2)
    return False


def log_tail(lines: int = 15) -> str:
    """The end of the background server's log, to show why it did not start."""
    try:
        return "\n".join((PID_FILE.parent / "api.log").read_text(errors="replace").splitlines()[-lines:])
    except OSError:
        return ""


# =============================================================================
# Server management
# =============================================================================

def start_server_background(port: int, ui_port: int = 0) -> int:
    """
    Start the API server as a background process, the Web UI on `ui_port`
    (0: a free one, new at every start).
    
    Returns the PID of the background process.
    """
    python = sys.executable
    command = [python, "-m", SERVER_MODULE, "--port", str(port), "--ui-port", str(ui_port)]

    # Ensure PID file directory exists (private, like the rest of ~/.cactus)
    PID_FILE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)

    # Detached from this terminal: setsid() on Unix (a preexec_fn calling
    # setpgrp() on top of that fails: a session leader cannot change its
    # process group). The log is where a failed start is explained.
    log_file = PID_FILE.parent / "api.log"
    with open(log_file, "w", encoding="utf-8") as log:
        process = subprocess.Popen(
            command,
            stdout=log,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            **detached(),
        )
    pid = process.pid

    # Save PID
    PID_FILE.write_text(str(pid))

    return pid


# How long a starting server gets before the launcher stops waiting for it.
START_TIMEOUT = 60.0

# How long a stopping server gets before it is ended by force: its open
# connections (main.CONNECTIONS_GRACE, 10 s), then the sessions it runs, which
# stop in parallel (session_manager.STOP_ALL_TIMEOUT, 45 s; each removes a
# container and its network), and room for the rest. Ended earlier, a session
# cut off mid-teardown leaves its container behind. Not imported from there:
# they load the whole server, and `cactus-ui --url` must stay quick.
STOP_TIMEOUT = 90.0


def stop_server(port: int = DEFAULT_PORT) -> bool:
    """
    Stop a running server, gracefully: it is asked through the API, or sent
    SIGTERM, and stops the sessions it runs on its way out. Only a server
    still running after STOP_TIMEOUT is ended by force.
    """
    pid = running_pid(port)
    if pid is None:
        return False

    asked = _request_shutdown(port)
    try:
        if not asked:
            os.kill(pid, signal.SIGTERM)
        deadline = time.time() + STOP_TIMEOUT
        while process_alive(pid) and time.time() < deadline:
            time.sleep(0.5)
        if process_alive(pid):
            os.kill(pid, signal.SIGKILL)
    except OSError:
        pass

    PID_FILE.unlink(missing_ok=True)
    return True


def _request_shutdown(port: int) -> bool:
    """POST /api/shutdown with the API token, to a server that proved it is Cactus; False otherwise."""
    token = verified_token(port)
    return token is not None and _api(port, "POST", "/shutdown", token) is not None


# =============================================================================
# WSL-specific utilities (isolated from other platforms)
# =============================================================================

def _is_wsl() -> bool:
    """Detect if running inside WSL."""
    if platform.system() != "Linux":
        return False
    try:
        with open("/proc/version", "r") as f:
            return "microsoft" in f.read().lower()
    except (OSError, IOError):
        return False


def _get_windows_desktop_from_wsl() -> Optional[Path]:
    """Get the Windows Desktop path when running in WSL."""
    try:
        # Get Windows username via cmd.exe
        result = subprocess.run(
            ["cmd.exe", "/c", "echo", "%USERNAME%"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        win_user = result.stdout.strip()
        if not win_user or win_user == "%USERNAME%":
            # Fallback: try wslvar
            result = subprocess.run(
                ["wslvar", "USERNAME"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            win_user = result.stdout.strip()
        
        if win_user:
            desktop = Path(f"/mnt/c/Users/{win_user}/Desktop")
            if desktop.exists():
                return desktop
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        pass
    
    # Last resort: try common paths
    try:
        for user_dir in Path("/mnt/c/Users").iterdir():
            if user_dir.name.lower() not in ("public", "default", "default user", "all users"):
                desktop = user_dir / "Desktop"
                if desktop.exists():
                    return desktop
    except (OSError, PermissionError):
        pass
    
    return None


def _wsl_to_windows_path(path: Path) -> str:
    """`/mnt/c/Users/x` -> `C:\\Users\\x` (wslpath), for fields Windows reads."""
    result = subprocess.run(["wslpath", "-w", str(path)], capture_output=True, text=True, timeout=5)
    if result.returncode != 0 or not result.stdout.strip():
        raise RuntimeError(f"wslpath could not translate {path}")
    return result.stdout.strip()


def _ico_name() -> str:
    """
    The name of the icon's copy next to the `.bat`: cactus-<hash>.ico, a new
    name whenever the icon changes. Explorer caches a shortcut's icon by the
    icon file's path, so a new image under the same name could stay unseen.
    """
    return f"cactus-{hashlib.sha256(ICON_ICO.read_bytes()).hexdigest()[:8]}.ico"


def _create_shortcut_wsl(port: int) -> str:
    """
    Create the Windows Desktop shortcut from WSL.

    The `.bat` does the work (wsl.exe -> this venv's launcher) and lives next
    to a copy of the icon under %LOCALAPPDATA%\\cactus; the Desktop gets a
    `.lnk` to it with the Cactus icon. If the `.lnk` cannot be made (no
    PowerShell interop), the `.bat` goes on the Desktop as before.
    """
    desktop = _get_windows_desktop_from_wsl()
    if desktop is None:
        raise RuntimeError("Could not find Windows Desktop from WSL")

    python = shlex.quote(sys.executable)  # the part after the distro is parsed by the Linux shell

    # Use wsl.exe with the current distro. The name is NOT quoted: from a batch
    # file, `wsl.exe -d "Ubuntu-24.04"` fails with WSL_E_DISTRO_NOT_FOUND (the
    # quotes reach wsl.exe), while the bare name works; distro names cannot
    # contain spaces anyway.
    distro = os.environ.get("WSL_DISTRO_NAME", "")
    wsl_cmd = f"wsl.exe -d {distro}" if distro else "wsl.exe"

    # CRLF: cmd.exe reads batch files line by line and misparses LF-only ones.
    # On failure the console waits for a key: the shortcut would otherwise
    # close it before the reason could be read.
    bat_content = (f"@echo off\r\n{wsl_cmd} {python} -m api.launcher --port {port}\r\n"
                   f"if errorlevel 1 pause\r\n")

    try:
        app_dir = desktop.parent / "AppData" / "Local" / "cactus"
        app_dir.mkdir(parents=True, exist_ok=True)
        bat_path = app_dir / "cactus-ui.bat"
        bat_path.write_text(bat_content, newline="")
        ico_path = app_dir / _ico_name()
        shutil.copyfile(ICON_ICO, ico_path)
        for old in app_dir.glob("cactus*.ico"):
            if old != ico_path:
                old.unlink(missing_ok=True)
        lnk_path = desktop / f"{SHORTCUT_NAME}.lnk"
        _write_lnk(
            lnk_path=_wsl_to_windows_path(lnk_path),
            target=_wsl_to_windows_path(bat_path),
            arguments="",
            workdir=_wsl_to_windows_path(app_dir),
            icon=_wsl_to_windows_path(ico_path),
        )
        (desktop / "cactus-ui.bat").unlink(missing_ok=True)  # older layout
        return str(lnk_path)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        bat_path = desktop / "cactus-ui.bat"
        bat_path.write_text(bat_content, newline="")
        return str(bat_path)


def _refresh_shortcut_wsl() -> Optional[str]:
    """
    Make the shortcut again, on the port it had, when its icon is not this
    version's (a shortcut an older Cactus made); None when nothing changed.
    The fallback `.bat` on the Desktop has no icon to refresh.
    """
    desktop = _get_windows_desktop_from_wsl()
    if desktop is None or not (desktop / f"{SHORTCUT_NAME}.lnk").exists():
        return None
    app_dir = desktop.parent / "AppData" / "Local" / "cactus"
    if (app_dir / _ico_name()).exists():
        return None
    try:
        match = re.search(r"--port (\d+)", (app_dir / "cactus-ui.bat").read_text(errors="replace"))
    except OSError:
        return None
    return _create_shortcut_wsl(int(match.group(1))) if match else None


def _shortcut_exists_wsl() -> bool:
    """Check if WSL shortcut exists on Windows Desktop."""
    desktop = _get_windows_desktop_from_wsl()
    if desktop:
        return (desktop / f"{SHORTCUT_NAME}.lnk").exists() or (desktop / "cactus-ui.bat").exists()
    return False


def _ps_quote(value: str) -> str:
    """Single-quoted PowerShell string literal."""
    return "'" + value.replace("'", "''") + "'"


def _write_lnk(*, lnk_path: str, target: str, arguments: str, workdir: str, icon: str) -> None:
    """
    Write a Windows `.lnk` through PowerShell's WScript.Shell COM object.

    All paths are Windows paths, reached from WSL through interop, so no
    pywin32 is needed. The window is started minimized (7): the launcher's
    console only lives until the server is up.
    """
    script = (
        f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut({_ps_quote(lnk_path)}); "
        f"$s.TargetPath = {_ps_quote(target)}; "
        f"$s.Arguments = {_ps_quote(arguments)}; "
        f"$s.WorkingDirectory = {_ps_quote(workdir)}; "
        f"$s.IconLocation = {_ps_quote(icon + ',0')}; "
        f"$s.Description = 'Cactus Web UI'; "
        f"$s.WindowStyle = 7; "
        f"$s.Save()"
    )
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
        capture_output=True, text=True, timeout=30,
    )
    if result.returncode != 0:
        raise RuntimeError(f"PowerShell could not create the shortcut: {result.stderr.strip() or result.stdout.strip()}")


# =============================================================================
# Native Linux shortcut utilities
# =============================================================================

def _create_shortcut_linux(port: int) -> str:
    """
    An application entry (menu, launcher search) and the same file on the
    desktop, where the desktop has a folder (xdg-user-dir; ~/Desktop when it
    exists). GNOME runs a desktop file only once it is marked trusted, which
    `gio` does for the user's own file.
    """
    applications_dir = Path.home() / ".local" / "share" / "applications"
    applications_dir.mkdir(parents=True, exist_ok=True)
    entry = _linux_desktop_entry(port)

    desktop_path = applications_dir / "cactus-ui.desktop"
    desktop_path.write_text(entry)
    desktop_path.chmod(0o755)

    desktop_dir = _linux_desktop_dir()
    if desktop_dir is None:
        return str(desktop_path)
    on_desktop = desktop_dir / "cactus-ui.desktop"
    on_desktop.write_text(entry)
    on_desktop.chmod(0o755)
    if shutil.which("gio"):
        try:
            subprocess.run(["gio", "set", str(on_desktop), "metadata::trusted", "true"],
                           capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass
    return str(on_desktop)


def _linux_desktop_entry(port: int) -> str:
    # Exec quoting is the desktop-entry spec's (double quotes), not a shell's.
    python = sys.executable.replace("\\", "\\\\").replace('"', '\\"')
    return f"""[Desktop Entry]
Version=1.0
Type=Application
Name={SHORTCUT_NAME}
Comment=Web UI for Cactus
Exec="{python}" -m api.launcher --port {port}
Icon={ICON_PNG}
Terminal=false
Categories=Development;
StartupNotify=true
"""


def _linux_desktop_dir() -> Optional[Path]:
    """The desktop folder (localized names included), or None when the desktop has none."""
    name = ""
    if shutil.which("xdg-user-dir"):
        try:
            name = subprocess.run(["xdg-user-dir", "DESKTOP"], capture_output=True, text=True, timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            name = ""
    # xdg-user-dir answers $HOME itself when no desktop folder is configured.
    home = Path.home()
    candidate = Path(name) if name and Path(name) != home else home / "Desktop"
    return candidate if candidate.is_dir() and candidate.is_relative_to(home) else None


def _shortcut_exists_linux() -> bool:
    """Check if .desktop file exists on Linux."""
    return (Path.home() / ".local" / "share" / "applications" / "cactus-ui.desktop").exists()


# =============================================================================
# macOS shortcut utilities
# =============================================================================

def _create_shortcut_macos(port: int) -> str:
    """
    `~/Applications/Cactus UI.app` (Launchpad, Spotlight, the Dock) with the
    Cactus icon, and an alias of it on the Desktop.

    The app runs the launcher through a login shell: an app started from the
    Finder gets only the system PATH, without Homebrew's, so docker, colima
    and VS Code's `code` would not be found. The executable is that script,
    which has no CPU type: without LSArchitecturePriority the system takes it
    for Intel code and, on Apple silicon without Rosetta, refuses to open the
    app (LaunchServices error -10669).
    """
    app = Path.home() / "Applications" / f"{SHORTCUT_NAME}.app"
    contents = app / "Contents"
    (contents / "MacOS").mkdir(parents=True, exist_ok=True)
    (contents / "Resources").mkdir(parents=True, exist_ok=True)
    (contents / "Info.plist").write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>{SHORTCUT_NAME}</string>
  <key>CFBundleIdentifier</key><string>dev.cactus.ui</string>
  <key>CFBundleExecutable</key><string>cactus-ui</string>
  <key>CFBundleIconFile</key><string>cactus</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSArchitecturePriority</key><array><string>arm64</string><string>x86_64</string></array>
  <key>LSUIElement</key><true/>
</dict>
</plist>
""")
    script = contents / "MacOS" / "cactus-ui"
    command = f"{shlex.quote(sys.executable)} -m api.launcher --port {port}"
    script.write_text(f"#!/bin/zsh\nexec /bin/zsh -lc {shlex.quote(command)}\n")
    script.chmod(0o755)
    icns = contents / "Resources" / "cactus.icns"
    if not icns.exists() and shutil.which("sips"):
        try:
            subprocess.run(["sips", "-s", "format", "icns", str(ICON_PNG), "--out", str(icns)],
                           capture_output=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            pass  # the app keeps the generic icon

    alias = Path.home() / "Desktop" / SHORTCUT_NAME
    if alias.parent.is_dir() and not alias.exists() and not alias.is_symlink():
        try:
            alias.symlink_to(app)
        except OSError:
            pass
    return str(app)


def _refresh_shortcut_macos() -> Optional[str]:
    """
    The app's icon made again when the shipped one is newer (an app an older
    Cactus made); None when nothing changed. Touching the app makes the Finder
    read its icon again.
    """
    app = Path.home() / "Applications" / f"{SHORTCUT_NAME}.app"
    icns = app / "Contents" / "Resources" / "cactus.icns"
    if not icns.exists() or icns.stat().st_mtime >= ICON_PNG.stat().st_mtime or not shutil.which("sips"):
        return None
    subprocess.run(["sips", "-s", "format", "icns", str(ICON_PNG), "--out", str(icns)],
                   capture_output=True, timeout=30)
    os.utime(app)
    return str(app)


def _shortcut_exists_macos() -> bool:
    """Check if the app exists on macOS."""
    return (Path.home() / "Applications" / f"{SHORTCUT_NAME}.app" / "Contents" / "MacOS" / "cactus-ui").exists()


# =============================================================================
# Unified shortcut API (dispatches to platform-specific implementations)
# =============================================================================

def create_shortcut(port: int) -> str:
    """
    Create a desktop shortcut/launcher for the UI.
    
    Automatically detects platform and creates appropriate shortcut type.
    
    Returns the path to the created shortcut.
    """
    # WSL check first (before generic Linux)
    if _is_wsl():
        return _create_shortcut_wsl(port)
    
    system = platform.system()
    
    if system == "Linux":
        return _create_shortcut_linux(port)
    elif system == "Darwin":
        return _create_shortcut_macos(port)
    
    raise RuntimeError(f"Unsupported platform: {system}")


def shortcut_exists() -> bool:
    """Check if the desktop shortcut already exists."""
    # WSL check first (before generic Linux)
    if _is_wsl():
        return _shortcut_exists_wsl()
    
    system = platform.system()
    
    if system == "Linux":
        return _shortcut_exists_linux()
    elif system == "Darwin":
        return _shortcut_exists_macos()
    
    return False


def refresh_shortcut() -> Optional[str]:
    """
    Bring an existing shortcut's icon up to date: the copies an older Cactus
    made (Windows, macOS) keep its icon otherwise. Linux's desktop entry
    names the shipped icon itself.
    """
    if _is_wsl():
        return _refresh_shortcut_wsl()
    if platform.system() == "Darwin":
        return _refresh_shortcut_macos()
    return None


def ensure_shortcut(port: int) -> Optional[str]:
    """
    Create shortcut if it doesn't exist (first-run auto-setup), or bring its
    icon up to date if it does.

    Returns path if created or updated, None if nothing changed or it failed.
    """
    try:
        if shortcut_exists():
            return refresh_shortcut()
        return create_shortcut(port)
    except Exception:
        # Silently fail - shortcut creation is best-effort
        return None


# =============================================================================
# Main entry point
# =============================================================================

def main(argv: Optional[list[str]] = None) -> int:
    """Main entry point for the launcher."""
    parser = argparse.ArgumentParser(
        prog="cactus-ui",
        description="Start the Cactus Web UI (no terminal required).",
    )
    parser.add_argument(
        "--port", "-p",
        type=int,
        default=DEFAULT_PORT,
        help=f"Port to run the server on (default: {DEFAULT_PORT})",
    )
    parser.add_argument(
        "--ui-port",
        type=int,
        default=0,
        help="Web UI port (default: a free one, new at every start, so nothing a browser kept for an earlier "
             "server on that address is used with this one)",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Don't open the browser automatically",
    )
    parser.add_argument(
        "--stop",
        action="store_true",
        help="Stop a running server",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Check if the server is running",
    )
    parser.add_argument(
        "--url",
        action="store_true",
        help="Print an address that opens the Web UI signed in (a one-time code, valid for five minutes)",
    )
    parser.add_argument(
        "--create-shortcut",
        action="store_true",
        help="Create a desktop shortcut/launcher",
    )
    parser.add_argument(
        "--no-auto-shortcut",
        action="store_true",
        help="Don't automatically create desktop shortcut on first run",
    )
    parser.add_argument(
        "--foreground",
        action="store_true",
        help="Run server in foreground (for debugging)",
    )
    
    args = parser.parse_args(argv)
    if reason := unsupported_platform():
        print(f"Error: {reason}", file=sys.stderr)
        return 1
    if args.ui_port and args.ui_port == args.port:
        parser.error("--ui-port must differ from --port: the API port turns browsers away")
    
    # Handle commands
    if args.status:
        pid = running_pid(args.port)
        if pid and is_port_in_use(args.port):
            print(f"Server running (PID {pid}) on http://127.0.0.1:{args.port}")
            return 0
        elif pid:
            print(f"PID file exists ({pid}) but server not responding")
            return 1
        else:
            print("Server not running")
            return 1
    
    if args.stop:
        if stop_server(args.port):
            print("Server stopped")
            return 0
        else:
            print("Server was not running")
            return 1
    
    if args.url:
        url = signed_in_url(args.port)
        if url is None:
            print(f"No Cactus server answers on port {args.port} (start it with cactus-ui).", file=sys.stderr)
            return 1
        print(url)
        return 0

    if args.create_shortcut:
        try:
            path = create_shortcut(args.port)
            print(f"Created shortcut: {path}")
            return 0
        except Exception as e:
            print(f"Failed to create shortcut: {e}", file=sys.stderr)
            return 1
    
    # Auto-create shortcut on first run (unless disabled)
    if not args.no_auto_shortcut:
        shortcut_path = ensure_shortcut(args.port)
        if shortcut_path:
            print(f"Desktop shortcut created or updated: {shortcut_path}")
    
    # Check if already running
    if is_port_in_use(args.port):
        existing_pid = running_pid(args.port)
        if existing_pid:
            print(f"Server already running (PID {existing_pid})")
            if not args.no_browser:
                open_ui(args.port)
            return 0
        # Something else owns the port: opening the browser on it would
        # show whatever that is, not this UI.
        print(f"Port {args.port} is in use by another program; pick one with --port", file=sys.stderr)
        return 1

    # Start server
    if args.foreground:
        # Run in foreground for debugging
        from .main import run
        if not args.no_browser:
            # Open the browser once the server is up
            import threading
            def open_later():  # once it answers: the proof needs the token it writes at start
                if wait_for_server(args.port, timeout=30.0):
                    open_ui(args.port)
            threading.Thread(target=open_later, daemon=True).start()
        run(port=args.port, ui_port=args.ui_port)
        return 0

    # Start in background
    print(f"Starting Cactus UI (API on 127.0.0.1:{args.port})")
    pid = start_server_background(args.port, args.ui_port)

    # Wait for server to be ready. Generous: the wait ends at once if the
    # process dies, and the first start after WSL boots can take a while.
    if not wait_for_server(args.port, timeout=START_TIMEOUT, pid=pid):
        if _is_our_server(pid):
            # Still starting: its pid file stays, so the next start finds it.
            print(f"The server (PID {pid}) is still starting: open the shortcut again in a moment.",
                  file=sys.stderr)
            return 1
        print(f"The server did not start. End of {PID_FILE.parent / 'api.log'}:\n{log_tail()}", file=sys.stderr)
        if "No module named 'cactus'" in log_tail():
            print("\nThe package is not installed in this Python (or was installed from an older layout): "
                  "run `pip install -e '.[ui]'` in the cactus checkout.", file=sys.stderr)
        PID_FILE.unlink(missing_ok=True)
        return 1

    print(f"Server started (PID {pid})")

    if not args.no_browser:
        open_ui(args.port)

    return 0


if __name__ == "__main__":
    sys.exit(main())
