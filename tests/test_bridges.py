"""What the Dev Containers extensions forward from this computer (src/bridges.py)."""

import json
import shutil
from pathlib import Path

import pytest

from cactus import bridges
from cactus.host import LINUX, WSL
from cactus.launcher import KIRO, VSCODE, attached, editor_named

VSCODE_DC = attached(VSCODE, "dev-container")
CURSOR_DC = editor_named("cursor", "dev-container")


@pytest.fixture
def linux(monkeypatch):
    monkeypatch.setattr(bridges, "detect_platform", lambda: LINUX)


def executable(path: Path, body: str) -> Path:
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return path


class TestAgent:
    def test_the_keys_are_listed_by_type_and_comment(self, monkeypatch, linux):
        monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/agent.sock")  # a path in the environment  # nosec B108
        monkeypatch.setattr(bridges.shutil, "which", lambda name: "/usr/bin/ssh-add")
        monkeypatch.setattr(bridges, "_output", lambda command, **k: (
            "256 SHA256:abc jane@laptop (ED25519)\n3072 SHA256:def  (RSA)\n"))
        assert bridges.agent_keys() == [("this computer", "ED25519 jane@laptop"), ("this computer", "RSA")]

    def test_no_agent_or_no_key_is_nothing(self, monkeypatch, linux):
        monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
        assert bridges.agent_keys() == []
        monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/agent.sock")  # a path in the environment  # nosec B108
        monkeypatch.setattr(bridges.shutil, "which", lambda name: "/usr/bin/ssh-add")
        monkeypatch.setattr(bridges, "_output", lambda command, **k: None)  # "The agent has no identities": exit 1
        assert bridges.agent_keys() == []

    def test_on_wsl_the_windows_agent_is_asked_too(self, monkeypatch):
        """The editor runs on Windows, and its Dev Containers forwards Windows' OpenSSH agent."""
        monkeypatch.setattr(bridges, "detect_platform", lambda: WSL)
        monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
        monkeypatch.setattr(bridges, "_windows_program", lambda name, system_dir="": f"/mnt/c/Windows/System32/OpenSSH/{name}")
        asked = []
        monkeypatch.setattr(bridges, "_output", lambda command, **k: asked.append((command, k.get("cwd"))) or
                            "256 SHA256:abc work (ED25519)\r\n".replace("\r\n", "\n"))
        assert bridges.agent_keys() == [("Windows", "ED25519 work")]
        assert asked == [(["/mnt/c/Windows/System32/OpenSSH/ssh-add.exe", "-l"], "/mnt/c")]


class TestGit:
    @pytest.mark.parametrize("url, host", [
        ("https://github.com/acme/app.git", "github.com"),
        ("https://jane@dev.azure.com/acme/app/_git/app", "dev.azure.com"),
        ("ssh://git@GitLab.example.com:2222/acme/app.git", "gitlab.example.com"),
        ("git@bitbucket.org:acme/app.git", "bitbucket.org"),
        ("/srv/repos/app.git", ""),
        ("file:///srv/repos/app.git", ""),
    ])
    def test_the_host_of_a_remote(self, url, host):
        assert bridges.url_host(url) == host

    def test_the_hosts_asked(self, tmp_path):
        if shutil.which("git") is None:
            pytest.skip("needs git")
        (tmp_path / ".git").mkdir()
        (tmp_path / ".git" / "config").write_text(
            '[remote "origin"]\n\turl = git@git.acme.example:team/app.git\n'
            '[remote "up"]\n\turl = https://github.com/acme/app\n')
        hosts = bridges.hosts_to_ask(tmp_path, ["registry.acme.example"])
        assert hosts == ["github.com", "gitlab.com", "bitbucket.org", "dev.azure.com", "git.acme.example",
                         "registry.acme.example"]

    def test_a_host_is_one_line_of_the_credential_protocol(self, tmp_path):
        hosts = bridges.hosts_to_ask(tmp_path, ["git.acme.example:8443", "evil\nprotocol=http", "", "a b"])
        assert hosts[-1] == "git.acme.example:8443" and len(hosts) == 5

    def test_a_linked_git_config_is_not_read(self, tmp_path):
        (tmp_path / "elsewhere").write_text('[remote "origin"]\n\turl = https://secret.example/x\n')
        (tmp_path / ".git").mkdir()
        (tmp_path / ".git" / "config").symlink_to(tmp_path / "elsewhere")
        assert bridges.remote_hosts(tmp_path) == []

    def test_a_helper_that_answers_gives_its_user_name_never_the_secret(self, monkeypatch, tmp_path, linux):
        """Real git, with a helper that answers for one host and an editor's askpass in the environment."""
        if shutil.which("git") is None:
            pytest.skip("needs git")
        helper = executable(tmp_path / "helper", 'while read l; do case "$l" in host=github.com) h=1;; esac; done\n'
                                                 '[ -n "$h" ] && { echo username=jane; echo password=s3cret; }\nexit 0\n')
        (tmp_path / "gitconfig").write_text(f"[credential]\n\thelper = {helper}\n")
        askpass = executable(tmp_path / "askpass", f"touch {tmp_path}/askpass-ran; echo from-the-editor\n")
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
        monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
        monkeypatch.setenv("GIT_ASKPASS", str(askpass))
        found = bridges.git_credentials(["github.com", "gitlab.com"])
        assert found == [("github.com", "jane", "")]
        assert not (tmp_path / "askpass-ran").exists()  # never the editor's sign-in, never a prompt
        assert "s3cret" not in repr(found)

    def test_on_wsl_windows_git_is_asked_too(self, monkeypatch):
        monkeypatch.setattr(bridges, "detect_platform", lambda: WSL)
        monkeypatch.setattr(bridges.shutil, "which", lambda name: "/usr/bin/git")
        monkeypatch.setattr(bridges, "_windows_program", lambda name, system_dir="": "/mnt/c/Program Files/Git/cmd/git.exe")
        calls = []

        def fake(command, stdin="", env=None, cwd=None):
            calls.append((command[0], cwd, env))
            return "protocol=https\nhost=github.com\nusername=jane\npassword=x\n" if command[0].endswith(".exe") else None

        monkeypatch.setattr(bridges, "_output", fake)
        assert bridges.git_credentials(["github.com"]) == [("github.com", "jane", "Windows")]
        windows = [c for c in calls if c[0].endswith(".exe")][0]
        # Git Credential Manager is told not to open a window, across WSL's boundary.
        assert windows[1] == "/mnt/c" and "GCM_INTERACTIVE" in windows[2]["WSLENV"].split(":")
        assert windows[2]["GCM_INTERACTIVE"] == "never" and windows[2]["GIT_TERMINAL_PROMPT"] == "0"


class TestDocker:
    def test_saved_stored_and_helped_credentials(self, monkeypatch, tmp_path, linux):
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        executable(bin_dir / "docker-credential-pass", "echo '{\"https://index.docker.io/v1/\": \"jane\"}'\n")
        monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
        monkeypatch.setenv("DOCKER_CONFIG", str(tmp_path))
        (tmp_path / "config.json").write_text(json.dumps({
            "auths": {"registry.acme.example": {"auth": "amFuZTpwdw=="}, "empty.example": {}},
            "credsStore": "pass",
            "credHelpers": {"123456789012.dkr.ecr.eu-west-1.amazonaws.com": "ecr-login"},
        }))
        found = bridges.docker_credentials()
        assert [r for r, _ in found] == ["registry.acme.example", "https://index.docker.io/v1/",
                                         "123456789012.dkr.ecr.eu-west-1.amazonaws.com"]
        assert "ECR tokens" in found[2][1] and "amFuZTpwdw" not in repr(found)

    def test_a_store_that_cannot_be_listed_is_still_named(self, monkeypatch, tmp_path, linux):
        monkeypatch.setenv("PATH", "/nonexistent")
        monkeypatch.setenv("DOCKER_CONFIG", str(tmp_path))
        (tmp_path / "config.json").write_text(json.dumps({"credsStore": "desktop"}))
        assert bridges.docker_credentials() == [
            ("every registry you sign in to", "in docker-credential-desktop, which could not be listed")]

    @pytest.mark.parametrize("content", ["not json", "[]", '{"auths": "x", "credHelpers": 3}'])
    def test_a_broken_config_is_nothing(self, monkeypatch, tmp_path, linux, content):
        monkeypatch.setenv("DOCKER_CONFIG", str(tmp_path))
        (tmp_path / "config.json").write_text(content)
        assert bridges.docker_credentials() == []

    def test_a_linked_config_is_not_read(self, monkeypatch, tmp_path, linux):
        (tmp_path / "real.json").write_text(json.dumps({"auths": {"r.example": {"auth": "eA=="}}}))
        (tmp_path / "d").mkdir()
        (tmp_path / "d" / "config.json").symlink_to(tmp_path / "real.json")
        monkeypatch.setenv("DOCKER_CONFIG", str(tmp_path / "d"))
        assert bridges.docker_credentials() == []


class TestWarning:
    def test_only_what_the_editor_forwards_is_looked_at(self, monkeypatch, tmp_path):
        asked = []
        monkeypatch.setattr(bridges, "agent_keys", lambda: asked.append("agent") or [])
        monkeypatch.setattr(bridges, "git_credentials", lambda hosts: asked.append("git") or [])
        monkeypatch.setattr(bridges, "docker_credentials", lambda: asked.append("docker") or [])
        bridges.exposure(CURSOR_DC, tmp_path, [])
        assert asked == ["agent"]  # Cursor's Dev Containers has no credential bridge
        asked.clear()
        bridges.exposure(VSCODE_DC, tmp_path, [])
        assert sorted(asked) == ["agent", "docker", "git"]
        asked.clear()
        bridges.exposure(KIRO, tmp_path, [])
        assert asked == []

    def test_nothing_found_still_says_what_is_forwarded(self):
        text = bridges.warning(VSCODE_DC, bridges.Exposure(git_hosts=["github.com"]))
        assert "SSH agent, git credential helpers and Docker credential helpers" in text
        assert "no setting turns them off" in text and "for github.com now" in text

    def test_what_is_found_is_listed_with_the_way_out(self):
        found = bridges.Exposure(agent_keys=[("Windows", "ED25519 jane@laptop")],
                                 git=[("github.com", "jane", ""), ("dev.azure.com", "", "Windows")],
                                 docker=[("registry.acme.example", "saved in config.json")])
        text = bridges.warning(VSCODE_DC, found)
        assert "SSH agent (Windows): ED25519 jane@laptop" in text
        assert "git credential for github.com (jane)" in text and "dev.azure.com, from Windows" in text
        assert "Docker credential for registry.acme.example" in text
        assert "attach: ssh" in text and "Git in the container does not use them" in text
        # The notification may leave the computer (the channel): hosts and counts only.
        summary = found.summary()
        assert summary == ["SSH agent (Windows): 1 key", "Git credentials: github.com, dev.azure.com",
                           "Docker credentials: registry.acme.example"]
        assert "jane" not in " ".join(summary)

    def test_cursor_names_its_setting(self):
        text = bridges.warning(CURSOR_DC, bridges.Exposure(agent_keys=[("this computer", "RSA")]))
        assert '"dev.containers.enableSSHAgentForwarding": false' in text and "no setting" not in text


def test_a_helper_never_waits_on_a_terminal(tmp_path):
    """The check's commands get no terminal: one that would prompt fails instead of hanging the start."""
    script = executable(tmp_path / "prompt", "read answer < /dev/tty && echo got-$answer\n")
    assert bridges._output([str(script)]) is None
