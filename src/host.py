"""
What the tool needs to know about the machine it runs on.

Everything platform-specific lives here, so adding a platform means adding a
branch in this module rather than hunting through the others. Supported:
WSL (Docker Engine inside WSL, VS Code on Windows), native Linux, macOS
(colima, Docker Desktop) and native Windows (a Docker-compatible engine
reached with the docker CLI, VS Code on Windows).
"""

import os
import platform
import re
import socket
import subprocess
from pathlib import Path
from typing import Optional

# `detect_platform()` values.
LINUX, WSL, MACOS, WINDOWS, OTHER = "linux", "wsl", "macos", "windows", "other"


def detect_platform() -> str:
    """'wsl', 'linux', 'macos', 'windows' or 'other'."""
    system = platform.system().lower()
    if system == "linux":
        if "microsoft" in platform.release().lower() or "microsoft" in _proc_version():
            return WSL
        return LINUX
    if system == "darwin":
        return MACOS
    if system == "windows":
        return WINDOWS
    return OTHER


# --- processes ----------------------------------------------------------------


def process_alive(pid: int) -> bool:
    """
    Whether a process with this pid runs. Never signals it: on Windows
    os.kill(pid, 0) is TerminateProcess, so there the process is opened and
    its exit code read instead.
    """
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED: it exists, another user's
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def detached() -> dict:
    """Popen arguments for a child that outlives this process and its terminal."""
    if os.name == "nt":
        # A new process group, no console: Ctrl+C in the terminal and closing it
        # do not reach it (start_new_session means nothing on Windows).
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS}
    return {"start_new_session": True}


def _proc_version() -> str:
    try:
        with open("/proc/version", "r", encoding="utf-8", errors="replace") as f:
            return f.read().lower()
    except OSError:
        return ""


# --- WSL ----------------------------------------------------------------------


def wsl_distro() -> str:
    """The WSL distribution this runs in (Windows names it in WSL_DISTRO_NAME)."""
    return os.environ.get("WSL_DISTRO_NAME", "Ubuntu")


def wsl_path_to_unc(wsl_path: str) -> str:
    """/home/user/project -> \\\\wsl.localhost\\<distro>\\home\\user\\project"""
    return f"\\\\wsl.localhost\\{wsl_distro()}" + wsl_path.replace("/", "\\")


# Where WSL's per-session interop servers listen: Windows programs started
# from WSL (code, powershell.exe, cmd.exe) reach Windows through the one
# named in WSL_INTEROP.
WSL_INTEROP_DIR = Path("/run/WSL")


def ensure_wsl_interop(environ=None) -> None:
    """
    Point WSL_INTEROP at an interop server that answers. A process inherits
    the variable from the WSL session that started it, and that session's
    server goes when it ends: the Web UI's server, detached from the terminal
    or the Desktop shortcut's wsl.exe that started it, then fails to start
    any Windows program, the editor first. The newest server that answers is
    taken instead; outside WSL, or when the current one answers, nothing
    changes. `environ` defaults to this process's own environment, so its
    children inherit the repair.
    """
    if detect_platform() != WSL:
        return
    env = os.environ if environ is None else environ
    current = env.get("WSL_INTEROP")
    if current and unix_socket_answers(current):
        return
    try:
        servers = sorted(WSL_INTEROP_DIR.glob("*_interop"), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return
    for server in servers:
        if str(server) != current and unix_socket_answers(str(server)):
            env["WSL_INTEROP"] = str(server)
            return


# --- container resource limits ------------------------------------------------

# What an engine that cannot apply cgroup limits answers: a Podman machine on
# WSL without systemd delegates no controller to its containers
# (/sys/fs/cgroup/non-systemd/...), so --memory, --pids-limit and --cpus each
# make crun refuse to start the container.
_LIMITS_REFUSED = re.compile(r"memory\.max|controller `\w+` is not available|cgroup.*(not supported|no such file)", re.I)
_limits = {"enabled": True}


def resource_limits(pids: int, memory: str, cpus: int) -> list[str]:
    """`docker run` flags that cap a helper container (the egress proxy, the analysis sandbox), or none where the engine refused them."""
    if not _limits["enabled"]:
        return []
    return ["--pids-limit", str(pids), "--memory", memory, "--cpus", str(cpus)]


def limits_refused(output: str) -> bool:
    """
    True when `output` (a failed `docker run`'s) says the engine cannot apply
    the limits: they are then left out for the rest of this process, with a
    warning, and the caller starts the container again. They only bound what
    a runaway helper can use; the isolation (no capabilities, read-only root,
    its own network) does not depend on them.
    """
    if not _limits["enabled"] or not _LIMITS_REFUSED.search(output or ""):
        return False
    _limits["enabled"] = False
    print("Warning: this container engine cannot limit the memory, processes and CPU of a container "
          "(no cgroup controller delegated, e.g. a Podman machine without systemd): Cactus's helper "
          "containers run without those limits.")
    return True


def unix_socket_answers(path: str) -> bool:
    """Whether something accepts connections on a Unix socket (True where there are none to check)."""
    if not hasattr(socket, "AF_UNIX"):
        return True
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(2)
            probe.connect(path)
        return True
    except OSError:
        return False


def windows_home() -> Optional[Path]:
    """
    The Windows user's home, seen from WSL (e.g. /mnt/c/Users/me), or None
    outside WSL or when it cannot be found. Read-only uses only: the tool looks
    for a Claude login there, it never writes to it.
    """
    if detect_platform() != WSL:
        return None
    profile = os.environ.get("USERPROFILE", "").strip() or _run(["wslvar", "USERPROFILE"])
    if profile:
        converted = _run(["wslpath", "-u", profile])
        if converted:
            return Path(converted)
    # Last resort: the one Windows user with a Claude login. Several candidates
    # mean several people on this machine, and guessing would be wrong.
    users = Path("/mnt/c/Users")
    try:
        found = [d for d in users.iterdir() if d.is_dir() and not d.is_symlink()
                 and not d.name.startswith(("Default", "Public", "All Users")) and (d / ".claude").is_dir()]
    except OSError:
        return None
    return found[0] if len(found) == 1 else None


def _run(command: list[str]) -> str:
    """stdout of a short helper command, or "" when it is missing or fails."""
    ensure_wsl_interop()
    try:
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5)
    except (subprocess.SubprocessError, OSError):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


# --- time zone ------------------------------------------------------------------


def host_timezone() -> Optional[str]:
    """
    The host's IANA time zone (e.g. Europe/Rome), so the container shows the
    same local time as the host - containers otherwise run on UTC. None when it
    cannot be told, and the container stays on UTC.

    Checked in order: $TZ, /etc/timezone (Debian/Ubuntu, WSL), then the
    /etc/localtime symlink, which points into a zoneinfo directory on Linux and
    macOS alike. Windows names its zones differently ("W. Europe Standard
    Time"): there the ICU library that ships with Windows gives the IANA name.
    """
    candidates = [os.environ.get("TZ", "").lstrip(":")]
    if os.name == "nt":
        candidates.append(_windows_timezone() or "")
    try:
        candidates.append(Path("/etc/timezone").read_text(encoding="utf-8").strip())
    except OSError:
        pass
    try:
        target = os.readlink("/etc/localtime")
        if "zoneinfo/" in target:
            candidates.append(target.split("zoneinfo/", 1)[1])
    except OSError:
        pass
    for name in candidates:
        if _is_zone_name(name):
            return name
    return None


def _windows_timezone() -> Optional[str]:
    """The IANA name of Windows' current time zone, from icu.dll (Windows 10 1903 and later)."""
    try:
        import ctypes

        icu = ctypes.WinDLL("icu.dll")
        buffer = ctypes.create_unicode_buffer(128)
        status = ctypes.c_int(0)
        length = icu.ucal_getDefaultTimeZone(buffer, len(buffer), ctypes.byref(status))
    except (OSError, AttributeError):
        return None
    return buffer.value[:length] if status.value <= 0 and 0 < length < len(buffer) else None


def _is_zone_name(name: str) -> bool:
    """An IANA zone name (Area/City, or UTC): nothing that could smuggle a path or an option."""
    if not name or len(name) > 64 or name.startswith(("/", ".")) or ".." in name:
        return False
    return all(c.isalnum() or c in "/_+-" for c in name)
