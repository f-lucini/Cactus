"""Editors that attach over SSH (src/sshremote.py): the key, the SSH entry, the container and the editor's server."""

import json
import shutil
import subprocess
from pathlib import Path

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
        assert json.loads(cursor.read_text()) == {"remote.SSH.remotePlatform": {"cactus-0123456789ab": "linux"},
                                                  "remote.SSH.connectTimeout": 60}

    def test_the_first_connection_gets_time_to_start(self, monkeypatch, tmp_path):
        """A connect timeout under a minute (the extension's 15 seconds) is raised; a longer one of the user's is kept."""
        from cactus.launcher import VSCODE
        monkeypatch.setattr(sshremote, "detect_platform", lambda: WSL)
        code = tmp_path / "AppData" / "Roaming" / "Code" / "User" / "settings.json"
        code.parent.mkdir(parents=True)
        code.write_text('{"remote.SSH.remotePlatform": {"cactus-*": "linux"}, "remote.SSH.connectTimeout": 15}')
        assert sshremote.ensure_remote_platform(VSCODE, "cactus-0123456789ab", tmp_path) == [
            f'added "remote.SSH.connectTimeout": 60, so the first connection has time to start (in {code})']
        code.write_text('{"remote.SSH.remotePlatform": {"cactus-*": "linux"}, "remote.SSH.connectTimeout": 120}')
        assert sshremote.ensure_remote_platform(VSCODE, "cactus-0123456789ab", tmp_path) == []
        assert json.loads(code.read_text())["remote.SSH.connectTimeout"] == 120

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
        # An SSH session's devcontainer.json is on the host, outside the workspace.
        config = tmp_path / "session" / "devcontainer.json"
        sshremote.start_container(tmp_path / "ws", config)
        assert calls[1] == ["/usr/bin/devcontainer", "up", "--workspace-folder", str(tmp_path / "ws"),
                            "--config", str(config)]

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
                               KIRO.server_download, "bin/${commit}", "", "", "", "anthropic.claude-code"]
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
        # The fake server writes no extensions.json: asked for its list, which makes it.
        assert (home / "installed").read_text() == "--install-extension acme.tool\n--list-extensions\n"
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


def run_script(home, args):
    """PREPARE_SCRIPT run here with bash, as the container user whose home is `home`."""
    return subprocess.run(["bash", "-c", sshremote.PREPARE_SCRIPT, "cactus-prepare", *args], capture_output=True,
                          text=True, env={"HOME": str(home), "PATH": "/usr/bin:/bin"})


class TestPrepareScript:
    """The script the container's run and the editor's image share."""

    @pytest.fixture
    def archives(self, tmp_path):
        if shutil.which("bash") is None or shutil.which("curl") is None:
            pytest.skip("needs bash and curl")
        archives = tmp_path / "archives"
        server = archives / "top" / "bin"
        server.mkdir(parents=True)
        (server / "code-server").write_text('#!/bin/sh\necho "$@" >> "$HOME/installed"\n')
        (server / "code-server").chmod(0o755)
        subprocess.run(["tar", "-czf", str(archives / "server.tgz"), "-C", str(archives), "top"], check=True)
        return archives

    def args(self, archives, commit, latest="", extensions=()):
        return [commit, ".vscode-server", "code-server", "{}", f"file://{archives}/server-${{commit}}.tgz",
                "cli/servers/Stable-${commit}/server", "", "", latest, *extensions]

    def test_the_latest_release_is_installed_beside_the_editors(self, archives, tmp_path):
        """VS Code's agent host starts the latest server: the image holds it when it is another release."""
        for commit in ("a" * 40, "b" * 40):
            shutil.copy(archives / "server.tgz", archives / f"server-{commit}.tgz")
        (archives / "latest.json").write_text(json.dumps({"name": "1.143.0", "version": "b" * 40}))
        home = tmp_path / "home"
        home.mkdir()
        result = run_script(home, self.args(archives, "a" * 40, f"file://{archives}/latest.json"))
        assert result.returncode == 0, result.stderr
        servers = home / ".vscode-server" / "cli" / "servers"
        assert sorted(p.name for p in servers.iterdir()) == [f"Stable-{'a' * 40}", f"Stable-{'b' * 40}"]

    def test_the_latest_release_is_best_effort(self, archives, tmp_path):
        """No answer, or a release that cannot be downloaded: the editor's own server is enough."""
        shutil.copy(archives / "server.tgz", archives / f"server-{'a' * 40}.tgz")
        (archives / "latest.json").write_text(json.dumps({"version": "b" * 40}))  # no server-bbb.tgz
        home = tmp_path / "home"
        home.mkdir()
        for latest in (f"file://{archives}/latest.json", f"file://{archives}/missing.json"):
            result = run_script(home, self.args(archives, "a" * 40, latest))
            assert result.returncode == 0, result.stderr
            servers = home / ".vscode-server" / "cli" / "servers"
            assert [p.name for p in servers.iterdir()] == [f"Stable-{'a' * 40}"]

    def test_extensions_the_list_holds_are_not_installed_again(self, archives, tmp_path):
        shutil.copy(archives / "server.tgz", archives / f"server-{'a' * 40}.tgz")
        home = tmp_path / "home"
        listed = home / ".vscode-server" / "extensions"
        listed.mkdir(parents=True)
        (listed / "extensions.json").write_text(json.dumps([{"identifier": {"id": "anthropic.claude-code"}}],
                                                           separators=(",", ":")))
        result = run_script(home, self.args(archives, "a" * 40, extensions=["Anthropic.claude-code", "acme.tool"]))
        assert result.returncode == 0, result.stderr
        assert "cactus: Anthropic.claude-code already installed" in result.stdout
        assert (home / "installed").read_text() == "--install-extension acme.tool\n"

    def test_a_server_that_cannot_be_downloaded_fails(self, archives, tmp_path):
        home = tmp_path / "home"
        home.mkdir()
        assert run_script(home, self.args(archives, "c" * 40)).returncode != 0


class FakeDocker:
    """devcontainer._docker for the editor's image: inspect, build, ls and rm, recorded."""

    def __init__(self, labels=None, created="2026-10-21T10:00:00.123456789Z", build_rc=0, build_err=""):
        self.calls = []
        self.dockerfiles = []
        self.image = {"labels": labels, "created": created} if labels is not None else None
        self.build_rc, self.build_err = build_rc, build_err
        self.others = ["sha256:old-child", "sha256:old"]
        self.in_use = set()

    def __call__(self, *args, timeout=0):
        self.calls.append(list(args))
        done = lambda out="", rc=0, err="": subprocess.CompletedProcess(args, rc, stdout=out, stderr=err)  # noqa: E731
        if args[:2] == ("image", "inspect"):
            if args[-1] == "cactus-devcontainer":
                return done("sha256:tools amd64 \n")
            if self.image is None:
                return done(rc=1, err="No such image")
            if args[3] == "{{.Id}}":
                return done("sha256:new\n")
            return done(f"{self.image['labels']} {self.image['created']}\n")
        if args[0] == "build":
            context = Path(args[-1])
            self.dockerfiles.append((context / "Dockerfile").read_text())
            assert (context / "prepare.sh").read_text() == sshremote.PREPARE_SCRIPT
            if "--output" in args and self.build_err:
                return done(rc=1, err=self.build_err)
            if self.build_rc:
                return done(rc=self.build_rc, err="curl: (6) Could not resolve host")
            self.image = {"labels": "built", "created": "now"}
            return done()
        if args[:2] == ("image", "ls"):
            return done("\n".join(["sha256:new", *self.others]) + "\n")
        if args[:2] == ("image", "rm"):
            # A parent goes only once its child has: the first pass fails it.
            if args[2] in self.in_use or (args[2] == "sha256:old" and "sha256:old-child" in self.others):
                return done(rc=1, err="conflict")
            self.others.remove(args[2])
            return done()
        return done(rc=1)


class TestEditorImage:
    @pytest.fixture(autouse=True)
    def editor_here(self, monkeypatch):
        monkeypatch.setattr(sshremote, "editor_version", lambda editor: ("1.142.0", "c" * 40))

    def fake(self, monkeypatch, **kwargs):
        from cactus import devcontainer
        docker = FakeDocker(**kwargs)
        monkeypatch.setattr(devcontainer, "_docker", docker)
        return docker

    def key(self, docker, monkeypatch):
        """The key a build of the default arguments carries."""
        build = next(c for c in docker.calls if c[0] == "build")
        return next(a for a in build if a.startswith(f"--label={sshremote.EDITOR_KEY_LABEL}=")).split("=", 2)[2]

    def test_built_once_with_the_server_and_extensions(self, monkeypatch):
        from cactus.launcher import VSCODE
        docker = self.fake(monkeypatch)
        image, message = sshremote.ensure_editor_image("cactus-devcontainer", VSCODE,
                                                       ["anthropic.claude-code", "bad id", "acme.tool"])
        assert image == "cactus-devcontainer-vscode"
        assert "built in" in message and "2 older image(s) removed" in message
        build = next(c for c in docker.calls if c[0] == "build")
        assert "--no-cache" in build  # a refresh must download again
        assert build[build.index("--output") + 1] == "type=image,name=cactus-devcontainer-vscode,compression=uncompressed"
        labels = dict(a.removeprefix("--label=").split("=", 1) for a in build if a.startswith("--label="))
        assert labels["cactus.editor"] == "vscode" and labels["cactus.editor-commit"] == "c" * 40
        assert labels["cactus.tools-image-id"] == "sha256:tools" and labels["cactus.arch"] == "amd64"
        assert labels["cactus.extensions"] == "acme.tool anthropic.claude-code"  # sorted, valid ids only
        assert labels[sshremote.EDITOR_IMAGE_LABEL] == "cactus-devcontainer-vscode"
        dockerfile = docker.dockerfiles[0]
        assert dockerfile.splitlines()[1] == "FROM cactus-devcontainer"
        run = next(line for line in dockerfile.splitlines() if line.startswith("RUN "))
        args = json.loads(run[4:])
        assert args[:5] == ["bash", "-c", 'bash "$0" "$@" && rm -f "$0"', "/tmp/cactus-prepare.sh", "c" * 40]  # expected argv  # nosec B108
        assert args[-3:] == [VSCODE.latest_server, "acme.tool", "anthropic.claude-code"]
        assert "USER vscode" in dockerfile and dockerfile.rstrip().endswith("USER root")
        assert docker.others == []  # the older image and the Dev Containers CLI's child of it

    def test_reused_while_its_key_matches_and_it_is_recent(self, monkeypatch):
        from datetime import datetime, timedelta, timezone

        from cactus.launcher import VSCODE
        first = self.fake(monkeypatch)
        sshremote.ensure_editor_image("cactus-devcontainer", VSCODE, ["acme.tool"])
        key = self.key(first, monkeypatch)
        recent = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")
        docker = self.fake(monkeypatch, labels=key, created=recent)
        image, message = sshremote.ensure_editor_image("cactus-devcontainer", VSCODE, ["acme.tool"])
        assert image == "cactus-devcontainer-vscode" and "ready" in message
        assert not any(c[0] == "build" for c in docker.calls)

    @pytest.mark.parametrize("why", ["old", "other key"])
    def test_rebuilt_when_a_week_old_or_keyed_otherwise(self, monkeypatch, why):
        from cactus.launcher import VSCODE
        first = self.fake(monkeypatch)
        sshremote.ensure_editor_image("cactus-devcontainer", VSCODE, ["acme.tool"])
        key = self.key(first, monkeypatch)
        if why == "old":
            docker = self.fake(monkeypatch, labels=key, created="2026-01-01T00:00:00Z")
        else:  # another editor release, tools image or extension set
            docker = self.fake(monkeypatch, labels="0" * 64, created="2099-01-01T00:00:00Z")
        image, _message = sshremote.ensure_editor_image("cactus-devcontainer", VSCODE, ["acme.tool"])
        assert image and any(c[0] == "build" for c in docker.calls)

    def test_a_new_editor_release_changes_the_key(self, monkeypatch):
        from cactus.launcher import VSCODE
        first = self.fake(monkeypatch)
        sshremote.ensure_editor_image("cactus-devcontainer", VSCODE, [])
        monkeypatch.setattr(sshremote, "editor_version", lambda editor: ("1.143.0", "d" * 40))
        second = self.fake(monkeypatch)
        sshremote.ensure_editor_image("cactus-devcontainer", VSCODE, [])
        assert self.key(first, monkeypatch) != self.key(second, monkeypatch)

    def test_an_engine_without_buildkit_gets_a_plain_build(self, monkeypatch):
        docker = self.fake(monkeypatch, build_err='unknown flag: --output')
        image, _message = sshremote.ensure_editor_image("cactus-devcontainer", KIRO, [])
        builds = [c for c in docker.calls if c[0] == "build"]
        assert image and len(builds) == 2 and builds[1][-3:-1] == ["-t", "cactus-devcontainer-kiro"]

    def test_a_failed_build_leaves_the_tools_image(self, monkeypatch):
        docker = self.fake(monkeypatch, build_rc=1)
        image, message = sshremote.ensure_editor_image("cactus-devcontainer", KIRO, [])
        assert image is None and message.startswith("Warning:") and "Could not resolve host" in message
        assert not any(c[:2] == ["image", "rm"] for c in docker.calls)

    def test_images_in_use_stay(self, monkeypatch):
        docker = self.fake(monkeypatch)
        docker.in_use = {"sha256:old-child"}
        image, message = sshremote.ensure_editor_image("cactus-devcontainer", KIRO, [])
        assert image and "removed" not in message and docker.others == ["sha256:old-child", "sha256:old"]

    def test_no_editor_no_image(self, monkeypatch):
        monkeypatch.setattr(sshremote, "editor_version", lambda editor: (None, None))
        docker = self.fake(monkeypatch)
        assert sshremote.ensure_editor_image("cactus-devcontainer", KIRO, [])[0] is None
        assert docker.calls == []

    def test_docker_dates(self):
        assert sshremote._age_seconds("not a date") is None
        assert sshremote._age_seconds("2026-10-21T10:00:00+02:00") == pytest.approx(
            sshremote._age_seconds("2026-10-21T08:00:00.5Z"), abs=1)


class TestLock:
    def test_the_extensions_folder_is_made_roots_and_read_only(self, monkeypatch):
        calls = []
        monkeypatch.setattr(sshremote.subprocess, "run", lambda cmd, **k: calls.append(cmd) or
                            subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""))
        assert "locked" in sshremote.lock_extensions("abc123", KIRO)
        command = calls[0]
        assert command[:5] == ["docker", "exec", "-u", "root", "abc123"]
        assert command[-3:] == ["cactus-lock", "vscode", ".kiro-server"]
        assert "chown -R root:root" in command[7] and "chmod -R a-w,a+rX" in command[7]

    def test_a_lock_that_fails_stops_the_start(self, monkeypatch):
        monkeypatch.setattr(sshremote.subprocess, "run", lambda cmd, **k:
                            subprocess.CompletedProcess(cmd, 1, stdout="", stderr="chown: Operation not permitted"))
        with pytest.raises(sshremote.SSHRemoteError, match="Operation not permitted"):
            sshremote.lock_extensions("abc123", KIRO)
