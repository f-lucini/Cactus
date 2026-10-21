"""Editors that attach over SSH (src/sshremote.py): the key, the SSH entry, the container and the editor's server."""

import json
import shutil
import subprocess

import pytest

from cactus import sshremote
from cactus.host import LINUX, WSL
from cactus.launcher import KIRO


class TestEntry:
    def test_linux_entry(self, monkeypatch, tmp_path):
        monkeypatch.setattr(sshremote, "detect_platform", lambda: LINUX)
        entry = sshremote.host_entry(tmp_path / "id_ed25519")
        assert "Host cactus-????????????" in entry  # a workspace hash, not any cactus-* host
        assert "  ProxyCommand docker exec -i -u vscode %n /etc/cactus/sshd" in entry
        assert f"  IdentityFile {(tmp_path / 'id_ed25519').as_posix()}" in entry
        for line in ("IdentitiesOnly yes", "IdentityAgent none", "ForwardAgent no", "UserKnownHostsFile /dev/null"):
            assert f"  {line}" in entry

    def test_wsl_entry_is_for_the_editor_on_windows(self, monkeypatch):
        from pathlib import Path
        monkeypatch.setattr(sshremote, "detect_platform", lambda: WSL)
        monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu-24.04")
        entry = sshremote.host_entry(Path("/home/me/.cactus/ssh/id_ed25519"))
        # Forward slashes: the editor splits the line as OpenSSH does, backslashes are escapes there.
        monkeypatch.setattr(sshremote.getpass, "getuser", lambda: "me")
        entry = sshremote.host_entry(Path("/home/me/.cactus/ssh/id_ed25519"))
        assert "  ProxyCommand C:/Windows/System32/wsl.exe -d Ubuntu-24.04 -u me -e docker exec -i -u vscode %n " in entry
        assert "  IdentityFile //wsl.localhost/Ubuntu-24.04/home/me/.cactus/ssh/id_ed25519" in entry
        # The copy Windows' OpenSSH accepts (editor_key), in its Windows form.
        assert "  IdentityFile C:/Users/me/.ssh/cactus_ed25519\n" in sshremote.host_entry(Path("/mnt/c/Users/me/.ssh/cactus_ed25519"))
        assert "  UserKnownHostsFile NUL" in entry and "\\" not in entry

    def test_on_wsl_the_key_is_copied_beside_the_windows_ssh_config(self, monkeypatch, tmp_path):
        """Windows' OpenSSH refuses a key under \\\\wsl.localhost (its permissions look open): a copy in ~/.ssh."""
        monkeypatch.setattr(sshremote, "detect_platform", lambda: WSL)
        monkeypatch.setattr(sshremote, "windows_permissions", lambda ssh_dir: [])
        monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu-24.04")
        key = tmp_path / "id_ed25519"
        key.write_text("PRIVATE\n")
        ssh = tmp_path / "winhome" / ".ssh"
        ssh.mkdir(parents=True)
        sshremote.ensure_ssh_config(key, ssh)
        assert (ssh / "cactus_ed25519").read_text() == "PRIVATE\n"
        assert f"IdentityFile //wsl.localhost/Ubuntu-24.04{(ssh / 'cactus_ed25519').as_posix()}" in (ssh / "cactus.conf").read_text()
        key.write_text("NEW\n")  # a new key replaces the copy
        sshremote.ensure_ssh_config(key, ssh)
        assert (ssh / "cactus_ed25519").read_text() == "NEW\n"
        monkeypatch.setattr(sshremote, "detect_platform", lambda: LINUX)
        assert sshremote.editor_key(key, ssh) == key  # elsewhere, the key itself

    def test_on_wsl_files_windows_openssh_refuses_are_kept_to_the_user(self, monkeypatch, tmp_path):
        """A profile that lets another account in: ssh.exe refuses the config and the key until icacls restricts them."""
        ssh = tmp_path / ".ssh"
        ssh.mkdir()
        for name in ("config", "cactus.conf", "cactus_ed25519"):
            (ssh / name).write_text("x")
        restricted, calls = set(), []

        def run(command, **kwargs):
            calls.append(command)
            out = ""
            if command[0] == "wslpath":
                out = "C:\\Users\\me\\.ssh\\" + command[-1].rsplit("/", 1)[-1]
            elif command[0] == "whoami.exe":
                out = '"acme\\jane.doe","S-1-5-21-1-2-3-1001"\r\n'
            elif command[0] == "icacls.exe":
                restricted.add(command[1])
            elif len(restricted) < 3:
                out = "Bad owner or permissions on C:\\Users\\me/.ssh/config"
            return subprocess.CompletedProcess(command, 0, out, "")

        monkeypatch.setattr(sshremote.shutil, "which", lambda name, path=None: name)
        monkeypatch.setattr(sshremote.subprocess, "run", run)
        changes = sshremote.windows_permissions(ssh)
        assert len(changes) == 1 and "Bad owner or permissions" in changes[0]
        icacls = [c for c in calls if c[0] == "icacls.exe"]
        assert len(icacls) == 3
        assert icacls[0][2:] == ["/inheritance:r", "/grant:r", "*S-1-5-18:F", "*S-1-5-32-544:F", "*S-1-5-21-1-2-3-1001:F"]
        calls.clear()
        assert sshremote.windows_permissions(ssh) == []  # accepted: nothing changed
        assert not [c for c in calls if c[0] == "icacls.exe"]

    def test_on_wsl_files_still_refused_stop_the_start(self, monkeypatch, tmp_path):
        def run(command, **kwargs):
            out = '"acme\\jane.doe","S-1-5-21-1-2-3-1001"' if command[0] == "whoami.exe" else "Bad permissions. x"
            return subprocess.CompletedProcess(command, 0, out, "")

        monkeypatch.setattr(sshremote.shutil, "which", lambda name, path=None: name)
        monkeypatch.setattr(sshremote.subprocess, "run", run)
        with pytest.raises(sshremote.SSHRemoteError, match="refuses your SSH files"):
            sshremote.windows_permissions(tmp_path)

    def test_on_wsl_the_editor_is_told_the_hosts_are_linux(self, monkeypatch, tmp_path):
        """Remote - SSH on Windows asks a new host's platform: one cactus-* entry for VS Code, the host for Cursor."""
        from cactus.launcher import CURSOR, VSCODE
        monkeypatch.setattr(sshremote, "detect_platform", lambda: WSL)
        code = tmp_path / "AppData" / "Roaming" / "Code" / "User" / "settings.json"
        code.parent.mkdir(parents=True)
        code.write_text('{"window.restoreWindows": "none", "remote.SSH.remotePlatform": {"box": "windows"}}')
        assert "added" in sshremote.ensure_remote_platform(VSCODE, "cactus-0123456789ab", tmp_path)[0]
        settings = json.loads(code.read_text())
        assert settings["window.restoreWindows"] == "none"
        assert settings["remote.SSH.remotePlatform"] == {"box": "windows", "cactus-*": "linux"}
        assert sshremote.ensure_remote_platform(VSCODE, "cactus-ba9876543210", tmp_path) == []  # once
        sshremote.ensure_remote_platform(CURSOR, "cactus-0123456789ab", tmp_path)  # a new file
        cursor = tmp_path / "AppData" / "Roaming" / "Cursor" / "User" / "settings.json"
        assert json.loads(cursor.read_text()) == {"remote.SSH.remotePlatform": {"cactus-0123456789ab": "linux"}}

    def test_settings_with_comments_are_left_to_the_user(self, monkeypatch, tmp_path):
        from cactus.launcher import KIRO, VSCODE
        monkeypatch.setattr(sshremote, "detect_platform", lambda: WSL)
        code = tmp_path / "AppData" / "Roaming" / "Code" / "User" / "settings.json"
        code.parent.mkdir(parents=True)
        code.write_text('{\n  // mine\n  "a": 1\n}')
        assert "choose Linux" in sshremote.ensure_remote_platform(VSCODE, "cactus-0123456789ab", tmp_path)[0]
        assert "// mine" in code.read_text()
        assert sshremote.ensure_remote_platform(KIRO, "cactus-0123456789ab", tmp_path) == []
        monkeypatch.setattr(sshremote, "detect_platform", lambda: LINUX)
        assert sshremote.ensure_remote_platform(VSCODE, "cactus-0123456789ab", tmp_path) == []

    def test_a_path_with_a_space_is_quoted(self, monkeypatch):
        from pathlib import Path
        monkeypatch.setattr(sshremote, "detect_platform", lambda: LINUX)
        entry = sshremote.host_entry(Path("/Users/John Smith/.cactus/ssh/id_ed25519"))
        assert '  IdentityFile "/Users/John Smith/.cactus/ssh/id_ed25519"' in entry

    def test_the_include_goes_first_and_is_written_once(self, monkeypatch, tmp_path):
        monkeypatch.setattr(sshremote, "detect_platform", lambda: LINUX)
        ssh = tmp_path / ".ssh"
        ssh.mkdir()
        (ssh / "config").write_text("Host *\n  ForwardAgent yes\n")
        changes = sshremote.ensure_ssh_config(tmp_path / "key", ssh)
        assert len(changes) == 2
        lines = (ssh / "config").read_text().splitlines()
        assert lines[1] == "Include cactus.conf" and lines[-2:] == ["Host *", "  ForwardAgent yes"]
        assert (ssh / "cactus.conf").read_text() == sshremote.host_entry(tmp_path / "key")
        assert sshremote.ensure_ssh_config(tmp_path / "key", ssh) == []  # idempotent

    def test_a_symlinked_config_is_written_where_it_points_and_keeps_its_mode(self, monkeypatch, tmp_path):
        monkeypatch.setattr(sshremote, "detect_platform", lambda: LINUX)
        ssh = tmp_path / ".ssh"
        ssh.mkdir()
        real = tmp_path / "dotfiles-ssh-config"
        real.write_text("Host x\n")
        real.chmod(0o640)
        (ssh / "config").symlink_to(real)
        sshremote.ensure_ssh_config(tmp_path / "key", ssh)
        assert (ssh / "config").is_symlink() and real.read_text().splitlines()[1] == "Include cactus.conf"
        assert real.stat().st_mode & 0o777 == 0o640

    def test_a_new_config(self, monkeypatch, tmp_path):
        monkeypatch.setattr(sshremote, "detect_platform", lambda: LINUX)
        sshremote.ensure_ssh_config(tmp_path / "key", tmp_path / ".ssh")
        assert "Include cactus.conf" in (tmp_path / ".ssh" / "config").read_text()


@pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="needs ssh-keygen")
class TestKey:
    def test_made_once_and_its_public_half_mounted(self, tmp_path):
        key = sshremote.client_key(tmp_path)
        assert key == tmp_path / "ssh" / "id_ed25519" and key.with_suffix(".pub").exists()
        before = key.read_bytes()
        assert sshremote.client_key(tmp_path).read_bytes() == before
        sshremote.write_authorized_key(key, tmp_path / "session" / "ssh")
        authorized = (tmp_path / "session" / "ssh" / "authorized_keys").read_text()
        assert authorized.startswith("ssh-ed25519 ") and authorized.strip() == key.with_suffix(".pub").read_text().strip()


class TestContainer:
    def run_returning(self, monkeypatch, stdout, returncode=0, stderr=""):
        calls = []
        monkeypatch.setattr(sshremote.shutil, "which", lambda name, path=None: f"/usr/bin/{name}")
        monkeypatch.setattr(sshremote.subprocess, "run", lambda cmd, **k: calls.append(cmd) or
                            subprocess.CompletedProcess(cmd, returncode, stdout=stdout, stderr=stderr))
        return calls

    def test_devcontainer_up(self, monkeypatch, tmp_path):
        calls = self.run_returning(monkeypatch, "[1 ms] Start: Run\n" + json.dumps(
            {"outcome": "success", "containerId": "abc123", "remoteUser": "vscode"}) + "\n")
        assert sshremote.start_container(tmp_path) == "abc123"
        assert calls[0] == ["/usr/bin/devcontainer", "up", "--workspace-folder", str(tmp_path)]

    def test_devcontainer_up_failure(self, monkeypatch, tmp_path):
        self.run_returning(monkeypatch, json.dumps({"outcome": "error", "message": "image not found"}), 1)
        with pytest.raises(sshremote.SSHRemoteError, match="image not found"):
            sshremote.start_container(tmp_path)

    def test_npx_when_the_cli_is_missing(self, monkeypatch):
        monkeypatch.setattr(sshremote.shutil, "which", lambda name, path=None: "/usr/bin/npx" if name == "npx" else None)
        assert sshremote.devcontainer_cli() == ["/usr/bin/npx", "-y", sshremote.DEVCONTAINER_CLI]
        monkeypatch.setattr(sshremote.shutil, "which", lambda name, path=None: None)
        with pytest.raises(sshremote.SSHRemoteError, match="Node.js"):
            sshremote.devcontainer_cli()

    def test_the_server_is_prepared_with_arguments_not_pasted_text(self, monkeypatch):
        monkeypatch.setattr(sshremote, "editor_version", lambda editor: ("1.1.14", "f" * 40))
        calls = self.run_returning(monkeypatch, "Extension 'anthropic.claude-code' v2 was successfully installed.\n")
        line = sshremote.prepare_editor_server("abc123", KIRO, ["anthropic.claude-code", "bad id; rm -rf /"],
                                               {"git.terminalAuthentication": False})
        command = calls[0]
        assert command[:5] == ["docker", "exec", "-u", "vscode", "abc123"]
        assert command[8:] == ["cactus-prepare", "f" * 40, ".kiro-server", "kiro-server", '{"git.terminalAuthentication": false}',
                               KIRO.server_download, "bin/${commit}", "", "", "anthropic.claude-code"]
        assert "bad id; rm -rf /" not in command  # not an extension id: dropped
        assert "1 extension(s) installed" in line

    @pytest.mark.parametrize("editor_key", ["vscode", "cursor", "kiro"])
    def test_the_server_lands_where_the_editors_ssh_extension_looks(self, monkeypatch, tmp_path, editor_key):
        """
        The script itself, run here with bash instead of in a container: the
        server unpacked under its extension's path, VS Code's CLI beside it,
        the machine settings written, the extensions installed with the
        server's own command, and nothing downloaded twice.
        """
        from dataclasses import replace

        from cactus import launcher
        if shutil.which("bash") is None or shutil.which("curl") is None:
            pytest.skip("needs bash and curl")
        editor = launcher.EDITORS[editor_key]
        commit = "c" * 40
        archives = tmp_path / "archives"
        server = archives / "top" / "bin"
        server.mkdir(parents=True)
        (server / editor.server_command).write_text('#!/bin/sh\necho "$@" >> "$HOME/installed"\n')
        (server / editor.server_command).chmod(0o755)
        subprocess.run(["tar", "-czf", str(archives / "server.tgz"), "-C", str(archives), "top"], check=True)
        (archives / "code").write_text("cli")
        (archives / "code").chmod(0o755)
        subprocess.run(["tar", "-czf", str(archives / "cli.tgz"), "-C", str(archives), "code"], check=True)
        editor = replace(editor, server_download=f"file://{archives}/server.tgz",
                         cli_download=f"file://{archives}/cli.tgz" if editor.cli_download else "")
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setattr(sshremote, "editor_version", lambda e: ("1.0", commit))
        real_run = subprocess.run
        runs = []

        def in_bash(command, **kwargs):  # the docker exec, run here instead
            runs.append(command)
            return real_run(command[5:], env={"HOME": str(home), "PATH": "/usr/bin:/bin"}, **kwargs)

        monkeypatch.setattr(sshremote.subprocess, "run", in_bash)
        sshremote.prepare_editor_server("c1", editor, ["acme.tool"], {"remote.autoForwardPorts": False})
        data = home / editor.server_dir
        import platform
        arch = "arm64" if platform.machine() in ("aarch64", "arm64") else "x64"
        path = editor.server_path.replace("${commit}", commit).replace("${os}", "linux").replace("${arch}", arch)
        assert (data / path / "bin" / editor.server_command).is_file()
        assert json.loads((data / "data" / "Machine" / "settings.json").read_text()) == {"remote.autoForwardPorts": False}
        assert (home / "installed").read_text() == "--install-extension acme.tool\n"
        if editor_key == "vscode":
            assert (data / f"code-{commit}").read_text() == "cli"
            assert path == f"cli/servers/Stable-{commit}/server"
        (archives / "server.tgz").unlink()  # a second start finds the server: nothing to download
        sshremote.prepare_editor_server("c1", editor, [], {})
        assert len(runs) == 2

    def test_no_version_no_server(self, monkeypatch):
        monkeypatch.setattr(sshremote, "editor_version", lambda editor: (None, None))
        with pytest.raises(sshremote.SSHRemoteError, match="cannot read the version"):
            sshremote.prepare_editor_server("abc123", KIRO, [])

    def test_the_editors_ssh_extension(self, monkeypatch):
        """0.4.0 or later, by its id in any case; an earlier release is not enough."""
        self.run_returning(monkeypatch, "jeanp413.open-remote-ssh@0.4.0\nother.ext@1.0.0\n")
        assert sshremote.editor_has_extension(KIRO) is True
        self.run_returning(monkeypatch, "Jeanp413.Open-Remote-SSH@0.5.1\n")
        assert sshremote.editor_has_extension(KIRO) is True
        self.run_returning(monkeypatch, "jeanp413.open-remote-ssh@0.3.3\n")
        assert sshremote.editor_has_extension(KIRO) is False
        self.run_returning(monkeypatch, "other.ext@1.0.0\n")
        assert sshremote.editor_has_extension(KIRO) is False
        # Another id providing the same remote does not count.
        self.run_returning(monkeypatch, "acme.open-remote-ssh@1.0.0\n")
        assert sshremote.editor_has_extension(KIRO) is False

    def test_the_install_command_takes_the_marketplace_id(self):
        from cactus import launcher
        # --force: an earlier release already installed is updated, not kept.
        assert launcher.install_extension_command(KIRO) == "kiro --install-extension jeanp413.open-remote-ssh --force"
        assert launcher.install_extension_command(launcher.VSCODE) == \
            "code --install-extension ms-vscode-remote.remote-ssh"
        assert launcher.install_extension_command(launcher.attached(launcher.VSCODE, "dev-container")) == \
            "code --install-extension ms-vscode-remote.remote-containers"
