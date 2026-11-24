"""The machine the tool runs on: platform, WSL helpers, time zone (src/host.py)."""

import os
from pathlib import Path

import pytest

from cactus import devcontainer, host
from cactus.devcontainer import generate_devcontainer_json


class TestHostTimezone:
    def test_tz_variable_wins(self, monkeypatch):
        monkeypatch.setenv("TZ", ":Europe/Rome")
        assert host.host_timezone() == "Europe/Rome"

    def test_localtime_symlink(self, monkeypatch):
        monkeypatch.delenv("TZ", raising=False)
        monkeypatch.setattr(host.Path, "read_text", lambda self, encoding=None: (_ for _ in ()).throw(OSError()))
        monkeypatch.setattr(host.os, "readlink", lambda path: "/var/db/timezone/zoneinfo/America/New_York")
        assert host.host_timezone() == "America/New_York"

    def test_anything_else_is_ignored(self, monkeypatch):
        monkeypatch.setenv("TZ", "../../etc/passwd")
        monkeypatch.setattr(host.Path, "read_text", lambda self, encoding=None: "-rf /")
        monkeypatch.setattr(host.os, "readlink", lambda path: (_ for _ in ()).throw(OSError()))
        assert host.host_timezone() is None

    def test_container_gets_the_host_zone(self, monkeypatch, tmp_path):
        monkeypatch.setattr(devcontainer, "host_timezone", lambda: "Europe/Rome")
        assert generate_devcontainer_json(tmp_path, "h", "s")["containerEnv"]["TZ"] == "Europe/Rome"
        monkeypatch.setattr(devcontainer, "host_timezone", lambda: None)
        assert "TZ" not in generate_devcontainer_json(tmp_path, "h", "s")["containerEnv"]


class TestWindowsHome:
    def test_none_outside_wsl(self, monkeypatch):
        monkeypatch.setattr(host, "detect_platform", lambda: host.LINUX)
        assert host.windows_home() is None

    def test_userprofile_converted_with_wslpath(self, monkeypatch):
        monkeypatch.setattr(host, "detect_platform", lambda: host.WSL)
        monkeypatch.setenv("USERPROFILE", "C:\\Users\\me")
        monkeypatch.setattr(host, "_run", lambda cmd, cwd=None: "/mnt/c/Users/me" if cmd[0] == "wslpath" else "")
        assert host.windows_home() == Path("/mnt/c/Users/me")

    def test_windows_is_asked_without_userprofile_or_wslvar(self, monkeypatch):
        """No USERPROFILE in WSL, no wslu: cmd.exe says it, with no Claude login to guess from."""
        monkeypatch.setattr(host, "detect_platform", lambda: host.WSL)
        monkeypatch.delenv("USERPROFILE", raising=False)
        answers = {"wslvar": "", "cmd.exe": "C:\\Users\\tester", "wslpath": "/mnt/c/Users/tester"}
        seen = []
        monkeypatch.setattr(host, "_run", lambda cmd, cwd=None: seen.append((cmd[0], cwd)) or answers[cmd[0]])
        assert host.windows_home() == Path("/mnt/c/Users/tester")
        assert ("cmd.exe", "/mnt/c") in seen
        seen.clear()
        assert host.windows_home() == Path("/mnt/c/Users/tester") and seen == []  # asked once per process
        host._windows_profile.cache_clear()
        answers["cmd.exe"] = "%USERPROFILE%"  # cmd.exe leaves an unset variable as it is
        monkeypatch.setattr(host, "Path", lambda p: Path("/nonexistent"))
        assert host.windows_home() is None


class TestUnsupported:
    def test_native_windows_is_refused_with_the_way_out(self, monkeypatch):
        assert host.unsupported_platform() is None
        monkeypatch.setattr(host.os, "name", "nt")
        assert "WSL" in host.unsupported_platform()


class TestProcesses:
    def test_a_running_process_is_alive_and_a_finished_one_is_not(self):
        import subprocess
        import sys
        assert host.process_alive(os.getpid())
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        child.wait()
        assert not host.process_alive(child.pid)
        assert not host.process_alive(0) and not host.process_alive(-1)

    def test_a_detached_child_leaves_the_terminal(self):
        assert host.detached() == {"start_new_session": True}


@pytest.mark.skipif(not hasattr(__import__("socket"), "AF_UNIX"), reason="Unix sockets only")
class TestWslInterop:
    """A detached server keeps the WSL_INTEROP of a session that ended: Windows programs then fail to start."""

    @staticmethod
    def _listen(path: Path):
        import socket
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(path))
        server.listen(1)
        return server

    def test_a_gone_server_is_replaced_by_one_that_answers(self, monkeypatch, socket_dir):
        monkeypatch.setattr(host, "detect_platform", lambda: host.WSL)
        monkeypatch.setattr(host, "WSL_INTEROP_DIR", socket_dir)
        live = socket_dir / "42_interop"
        server = self._listen(live)
        try:
            env = {"WSL_INTEROP": str(socket_dir / "7_interop")}
            host.ensure_wsl_interop(env)
            assert env["WSL_INTEROP"] == str(live)
        finally:
            server.close()

    def test_one_that_answers_is_kept(self, monkeypatch, socket_dir):
        monkeypatch.setattr(host, "detect_platform", lambda: host.WSL)
        monkeypatch.setattr(host, "WSL_INTEROP_DIR", socket_dir)
        current = socket_dir / "7_interop"
        servers = [self._listen(current), self._listen(socket_dir / "42_interop")]
        try:
            env = {"WSL_INTEROP": str(current)}
            host.ensure_wsl_interop(env)
            assert env["WSL_INTEROP"] == str(current)
        finally:
            for server in servers:
                server.close()

    def test_nothing_changes_outside_wsl(self, monkeypatch, tmp_path):
        monkeypatch.setattr(host, "detect_platform", lambda: host.LINUX)
        env = {"WSL_INTEROP": str(tmp_path / "7_interop")}
        host.ensure_wsl_interop(env)
        assert env == {"WSL_INTEROP": str(tmp_path / "7_interop")}
