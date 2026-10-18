"""
End-to-end: what cactus assumes about the host platform, checked on the real one.

Each test is a premise a session relies on, run with plain `docker run` (no
session, no AWS), so a platform that breaks one fails here with a clear name
rather than somewhere inside a session:

- bind-mounting a read-only file over a socket path stops a relay from
  binding it (how VS Code's gpg-agent and X11 forwarding are blocked);
- an internal Docker network has no route out (what egress control rests on);
- a 0600 file of the host user, bind-mounted, is readable by a container that
  runs as the host user (credential, git token and proxy config files);
- the host's time zone exists in a container;
- a directory bound onto itself cannot be renamed or removed, and the
  read-only binds inside it stay on top whatever their order (how .git's
  hooks and config are kept from being swapped);
- on WSL: the Windows side cactus talks to (UNC paths, PowerShell for closing
  the editor window); elsewhere: nothing Windows-side is attempted.

    CACTUS_E2E=1 pytest tests/e2e/test_platform_e2e.py -v -s
"""

import os
import shutil
import subprocess
import sys

import pytest

from cactus.host import LINUX, MACOS, WSL, detect_platform, host_timezone, wsl_path_to_unc
from cactus.launcher import close_editor_window

from .conftest import PLATFORM, run

pytestmark = pytest.mark.e2e

IMAGE = "python:3.12-slim"  # the egress proxy's base image: pulled by an allowlist session anyway


@pytest.fixture(scope="module")
def docker(docker_env):
    if run(["docker", "image", "inspect", IMAGE], check=False).returncode != 0:
        run(["docker", "pull", IMAGE], timeout=600)
    return docker_env


def python_in_container(code: str, *docker_args: str, check: bool = False) -> subprocess.CompletedProcess:
    return run(["docker", "run", "--rm", *docker_args, IMAGE, "python3", "-c", code], timeout=120, check=check)


def test_the_platform_is_detected_as_what_it_is():
    expected = {"darwin": MACOS}.get(sys.platform)
    if sys.platform.startswith("linux"):
        with open("/proc/version", encoding="utf-8", errors="replace") as f:
            expected = WSL if "microsoft" in f.read().lower() else LINUX
    assert detect_platform() == expected


def test_a_read_only_file_blocks_a_socket_path(docker, tmp_path):
    block = tmp_path / "blocked-socket"
    block.touch(mode=0o400)
    code = ("import socket, sys\ns = socket.socket(socket.AF_UNIX)\n"
            "try:\n    s.bind('/tmp/.X11-unix/X0')\nexcept OSError:\n    sys.exit(0)\nsys.exit(1)")
    result = python_in_container(code, "-v", f"{block}:/tmp/.X11-unix/X0:ro")
    assert result.returncode == 0, "a relay could bind the socket path despite the read-only file over it"


def test_an_internal_network_has_no_route_out(docker):
    network = f"cactus-e2e-internal-{os.getpid()}"
    run(["docker", "network", "create", "--internal", network])
    try:
        code = ("import socket, sys\ntry:\n    socket.create_connection(('1.1.1.1', 443), 5)\n"
                "except OSError:\n    sys.exit(0)\nsys.exit(1)")
        assert python_in_container(code, "--network", network).returncode == 0, "an internal network reached 1.1.1.1"
    finally:
        run(["docker", "network", "rm", network], check=False)


def test_a_private_host_file_is_readable_by_the_host_user_in_a_container(docker, tmp_path):
    secret = tmp_path / "token"
    secret.write_text("token\n")
    secret.chmod(0o600)
    result = python_in_container("print(open('/run/t').read().strip())", "--user", f"{os.getuid()}:{os.getgid()}",
                                 "-v", f"{secret}:/run/t:ro", check=True)
    assert result.stdout.strip() == "token"


def test_the_host_time_zone_exists_in_a_container(docker):
    zone = host_timezone()
    if zone is None:
        pytest.skip("the host's time zone cannot be told (the container then stays on UTC)")
    python_in_container(f"import zoneinfo; zoneinfo.ZoneInfo({zone!r})", "-e", f"TZ={zone}", check=True)


def test_a_self_bound_git_directory_cannot_be_moved_aside(docker, tmp_path):
    workspace = tmp_path / "ws"
    (workspace / ".git" / "hooks").mkdir(parents=True)
    (workspace / ".git" / "config").write_text("[core]\n")
    (workspace / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    git = "/workspaces/ws/.git"
    # Listed children first, as no engine needs them: the engine must still mount the parents first.
    mounts = [f"{workspace}/.git/hooks:{git}/hooks:ro", f"{workspace}/.git/config:{git}/config:ro",
              f"{workspace}/.git:{git}", f"{workspace}:/workspaces/ws"]
    code = ("import os, sys\n"
            "def refused(call, *args):\n"
            "    try:\n        call(*args)\n    except OSError:\n        return True\n    return False\n"
            f"g = {git!r}\n"
            "open(g + '/HEAD', 'w').write('x')\n"  # git still writes inside it
            "assert refused(os.rename, g, g + '-old'), 'renamed'\n"
            "assert refused(os.rmdir, g), 'removed'\n"
            "assert refused(open, g + '/config', 'a'), 'config written'\n"
            "assert refused(open, g + '/hooks/pre-commit', 'w'), 'hook written'\n")
    args = [arg for m in mounts for arg in ("-v", m)]
    result = python_in_container(code, "--user", f"{os.getuid()}:{os.getgid()}", "--cap-drop=ALL", *args)
    assert result.returncode == 0, result.stderr
    assert (workspace / ".git" / "HEAD").read_text() == "x"


@pytest.mark.wsl
class TestWsl:
    def test_the_unc_path_matches_wslpath(self):
        if shutil.which("wslpath") is None:
            pytest.skip("wslpath is not available")
        home = os.path.expanduser("~")
        windows = run(["wslpath", "-w", home]).stdout.strip()
        ours = wsl_path_to_unc(home)
        # wslpath may answer with the older \\wsl$\ prefix; the distro and the path must match.
        assert windows.lower().split("\\", 3)[3] == ours.lower().split("\\", 3)[3]

    def test_powershell_is_reachable_for_closing_the_editor_window(self):
        if shutil.which("powershell.exe") is None:
            pytest.skip("powershell.exe is not on PATH (interop off?): the editor window will not be closed at stop")
        result = run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", "$PSVersionTable.PSVersion.Major"],
                     timeout=60)
        assert result.stdout.strip().isdigit()


@pytest.mark.skipif(PLATFORM == WSL, reason="on WSL the window is closed through PowerShell")
def test_outside_wsl_no_window_is_closed(tmp_path):
    assert close_editor_window(str(tmp_path), "0123456789ab") is False
