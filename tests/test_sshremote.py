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
        assert "  UserKnownHostsFile NUL" in entry and "\\" not in entry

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
        assert command[-6:] == ["f" * 40, KIRO.server_download, ".kiro-server", "kiro-server",
                                '{"git.terminalAuthentication": false}', "anthropic.claude-code"]
        assert "bad id; rm -rf /" not in command  # not an extension id: dropped
        assert "1 extension(s) installed" in line

    def test_no_version_no_server(self, monkeypatch):
        monkeypatch.setattr(sshremote, "editor_version", lambda editor: (None, None))
        with pytest.raises(sshremote.SSHRemoteError, match="cannot read the version"):
            sshremote.prepare_editor_server("abc123", KIRO, [])

    def test_the_editors_ssh_extension(self, monkeypatch):
        """The build cactus ships, or a later one; the upstream 0.3.1 is not enough."""
        self.run_returning(monkeypatch, "jeanp413.open-remote-ssh@0.3.3\nother.ext@1.0.0\n")
        assert sshremote.editor_has_extension(KIRO) is True
        self.run_returning(monkeypatch, "jeanp413.open-remote-ssh@0.4.0\n")
        assert sshremote.editor_has_extension(KIRO) is True
        self.run_returning(monkeypatch, "jeanp413.open-remote-ssh@0.3.1\n")
        assert sshremote.editor_has_extension(KIRO) is False
        self.run_returning(monkeypatch, "jeanp413.open-remote-ssh@0.3.2\n")  # the earlier cactus build
        assert sshremote.editor_has_extension(KIRO) is False
        self.run_returning(monkeypatch, "other.ext@1.0.0\n")
        assert sshremote.editor_has_extension(KIRO) is False
        # The same build under cactus's own id (Kiro then needs it in argv.json's enable-proposed-api).
        self.run_returning(monkeypatch, "jeanp413.open-remote-ssh@0.3.1\ncactus.open-remote-ssh@0.3.3\n")
        assert sshremote.editor_has_extension(KIRO) is True

    def test_the_install_command_names_the_shipped_file(self, monkeypatch):
        from cactus import launcher
        monkeypatch.setattr(launcher, "detect_platform", lambda: "linux")
        command = launcher.install_extension_command(KIRO)
        assert command.startswith("kiro --install-extension ") and command.endswith('open-remote-ssh-0.3.3.vsix"')
        assert (launcher.EDITOR_EXTENSIONS_DIR / KIRO.remote_extension_vsix).is_file()
        monkeypatch.setattr(launcher, "detect_platform", lambda: "wsl")
        from cactus import host
        monkeypatch.setattr(host, "wsl_distro", lambda: "Ubuntu")
        assert '"\\\\wsl.localhost\\Ubuntu\\' in launcher.install_extension_command(KIRO)
        assert launcher.install_extension_command(launcher.VSCODE) == \
            "code --install-extension ms-vscode-remote.remote-containers"
