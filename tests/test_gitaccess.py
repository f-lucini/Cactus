"""Git inside the container: the `git:` config, the session's git directory and the credential helper."""

import os
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from cactus import gitaccess
from cactus.config import Config, GitConfig, GitCredential
from cactus.gitaccess import (
    CREDENTIALS_FILE,
    GITCONFIG_FILE,
    HELPER,
    HELPER_SOURCE,
    GitAccessError,
    prepare,
    read_token,
    remove_tokens,
    render_gitconfig,
)


def token_file(tmp_path, content="ghp_example123", mode=0o600, name="token"):
    path = tmp_path / name
    path.write_text(content + "\n")
    path.chmod(mode)
    return path


class TestConfig:
    @pytest.mark.parametrize("value, identity", [("none", "none"), (None, "none"), (False, "none"), ("host", "host")])
    def test_identity_keywords(self, value, identity):
        assert Config._from_dict({"git": {"identity": value}}).git.identity == identity

    def test_explicit_identity(self):
        git = Config._from_dict({"git": {"identity": {"name": "Jane Doe", "email": "jane@example.com"}}}).git
        assert (git.identity, git.name, git.email) == ("set", "Jane Doe", "jane@example.com")

    @pytest.mark.parametrize("identity", [
        {"name": "Jane"}, {"name": "Jane", "email": "not an email"}, {"name": "a\nb", "email": "j@x.io"}, "someone",
    ])
    def test_bad_identity_is_refused(self, identity):
        with pytest.raises(ValueError, match="git.identity"):
            Config._from_dict({"git": {"identity": identity}})

    def test_credentials(self, tmp_path):
        git = Config._from_dict({"git": {"credentials": [
            {"host": "GitHub.com", "token_file": str(tmp_path / "t"), "remotes": ["acme/*", "acme/tool.git"]},
            {"host": "gitlab.example.com:8443", "token_file": "~/t", "username": "oauth2"},
        ]}}).git
        first, second = git.credentials
        assert (first.host, first.username, first.remotes) == ("github.com", "x-access-token", ["acme/*", "acme/tool"])
        assert (second.remotes, second.username) == (["*"], "oauth2")
        assert git.hosts == ["github.com", "gitlab.example.com:8443"]

    @pytest.mark.parametrize("entry, message", [
        ({"host": "https://github.com", "token_file": "t"}, "host"),
        ({"host": "github.com"}, "token_file"),
        ({"host": "github.com", "token_file": "t", "remotes": ["acme repo"]}, "remotes"),
        ({"host": "github.com", "token_file": "t", "username": "a b"}, "username"),
        ({"host": "github.com", "token_file": "t", "password": "x"}, "unknown"),
    ])
    def test_bad_credentials_are_refused(self, entry, message):
        with pytest.raises(ValueError, match=message):
            Config._from_dict({"git": {"credentials": [entry]}})


class TestFromHost:
    """git.credentials from_host: the host's own git asked, through whatever helper it has, never interactively."""

    def git_with(self, monkeypatch, tmp_path, helper):
        config = tmp_path / "gitconfig"
        if helper:
            script = tmp_path / "git-credential-test"
            script.write_text(f"#!/bin/sh\n{helper} \"$@\"\n")
            script.chmod(0o700)
        config.write_text(f"[credential]\n\thelper = {script}\n" if helper else "")
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
        monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setattr(gitaccess, "windows_credential_commands", list)  # the Windows side, on WSL: not here

    def test_parsed(self):
        entry = Config._from_dict({"git": {"credentials": [{"host": "github.com", "from_host": True,
                                                            "remotes": ["acme/*"]}]}}).git.credentials[0]
        assert (entry.from_host, entry.token_file, entry.username, entry.remotes) == (True, None, "", ["acme/*"])
        with pytest.raises(ValueError, match="not both"):
            Config._from_dict({"git": {"credentials": [{"host": "github.com", "from_host": True, "token_file": "t"}]}})
        with pytest.raises(ValueError, match="from_host: true"):
            Config._from_dict({"git": {"credentials": [{"host": "github.com", "from_host": False}]}})

    def test_the_hosts_helper_answers(self, monkeypatch, tmp_path):
        # Asked for this host only: the helper sees which one.
        self.git_with(monkeypatch, tmp_path, "f() { test \"$1\" = get || exit 0; while read -r l && [ -n \"$l\" ]; "
                                             "do case $l in host=*) h=${l#host=};; esac; done; "
                                             "test \"$h\" = github.com && echo username=jane && echo password=gho_abc; }; f")
        assert gitaccess.host_credential("github.com") == ("jane", "gho_abc")
        setup = prepare(GitConfig(identity="none", credentials=[GitCredential(host="github.com", from_host=True,
                                                                               username="", remotes=["acme/*"])]),
                        tmp_path / "git")
        assert (tmp_path / "git" / CREDENTIALS_FILE).read_text() == "github.com\tjane\tgho_abc\tacme/*\n"
        assert "your own git credential" in setup.describe() and setup.from_host == ["github.com"]
        with pytest.raises(GitAccessError, match="no credential for gitlab.com"):
            gitaccess.host_credential("gitlab.com")

    def test_never_a_prompt(self, monkeypatch, tmp_path):
        """No helper, no terminal: git would ask for a user name; it fails instead, at once."""
        self.git_with(monkeypatch, tmp_path, None)
        monkeypatch.setenv("GIT_ASKPASS", "/bin/false-askpass-that-must-not-run")
        with pytest.raises(GitAccessError, match="gives without asking"):
            gitaccess.host_credential("github.com")

    def test_on_wsl_the_windows_side_is_asked_when_wsls_git_has_nothing(self, monkeypatch, tmp_path):
        self.git_with(monkeypatch, tmp_path, None)
        asked = []

        def run(command, **kwargs):
            asked.append((command, kwargs))
            if command[0] == "git":
                return subprocess.CompletedProcess(command, 128, stdout="", stderr="")
            return subprocess.CompletedProcess(command, 0, stderr="",
                                               stdout="protocol=https\nhost=github.com\nusername=jane\npassword=gho_win\n")

        windows = [["git.exe", "credential", "fill"], [str(tmp_path / "git-credential-manager.exe"), "get"]]
        assert gitaccess.host_credential("github.com", run, windows=windows) == ("jane", "gho_win")
        assert [command for command, _ in asked] == [["git", "credential", "fill"], ["git.exe", "credential", "fill"]]
        env = asked[1][1]["env"]  # a Windows program gets only what WSLENV names: told not to open a window
        assert env["GCM_INTERACTIVE"] == "never"
        assert set(env["WSLENV"].split(":")) >= {"GCM_INTERACTIVE", "GIT_TERMINAL_PROMPT", "GIT_ASKPASS"}
        with pytest.raises(GitAccessError, match="gives without asking"):
            gitaccess.host_credential("github.com", windows=[])

    def test_the_windows_ways_exist_on_wsl_only(self, monkeypatch, tmp_path):
        monkeypatch.setattr(gitaccess, "detect_platform", lambda: "linux")
        assert gitaccess.windows_credential_commands() == []
        monkeypatch.setattr(gitaccess, "detect_platform", lambda: gitaccess.WSL)
        monkeypatch.setattr(gitaccess.shutil, "which", lambda name: "/mnt/c/Git/cmd/git.exe" if name == "git.exe" else None)
        gcm = tmp_path / gitaccess.WINDOWS_GCM_IN_HOME
        gcm.parent.mkdir(parents=True)
        gcm.write_text("")
        monkeypatch.setattr(gitaccess, "windows_home", lambda: tmp_path)
        commands = gitaccess.windows_credential_commands()
        assert commands[0] == ["git.exe", "credential", "fill"] and [str(gcm), "get"] in commands


class TestToken:
    def test_reads_one_token(self, tmp_path):
        assert read_token(token_file(tmp_path)) == "ghp_example123"

    def test_readable_by_others_is_refused(self, tmp_path):
        with pytest.raises(GitAccessError, match="chmod 600"):
            read_token(token_file(tmp_path, mode=0o644))

    @pytest.mark.parametrize("content", ["", "two tokens", "a\tb"])
    def test_not_one_token_is_refused(self, tmp_path, content):
        with pytest.raises(GitAccessError, match="single token"):
            read_token(token_file(tmp_path, content))

    def test_symlink_and_missing_are_refused(self, tmp_path):
        (tmp_path / "link").symlink_to(token_file(tmp_path))
        with pytest.raises(GitAccessError, match="regular file"):
            read_token(tmp_path / "link")
        with pytest.raises(GitAccessError, match="cannot be read"):
            read_token(tmp_path / "missing")


class TestGitDirectory:
    def test_config_without_tokens(self):
        text = render_gitconfig('Jane "JD" Doe', "jane@example.com", [])
        assert 'name = "Jane \\"JD\\" Doe"' in text and 'email = "jane@example.com"' in text
        assert "IdentityAgent=none" in text  # a forwarded SSH agent is not used by git
        # No token, but still no inherited helper: a prompt must not reach the host's git or VS Code.
        assert "[credential]\n\thelper =\n" in text and HELPER not in text
        assert " -i " not in text  # git.ssh_key is off

    def test_an_ssh_key_is_the_only_identity_git_may_use(self, tmp_path):
        from cactus.config import GitConfig

        key = tmp_path / "id_deploy"
        key.write_text("-----BEGIN OPENSSH PRIVATE KEY-----\nx\n-----END OPENSSH PRIVATE KEY-----")  # a placeholder key  # pragma: allowlist secret  gitleaks:allow
        setup = gitaccess.prepare(GitConfig(identity="none", ssh_key=key), tmp_path / "git")
        text = (tmp_path / "git" / gitaccess.GITCONFIG_FILE).read_text()
        assert setup.ssh_key is True and "ssh_key" in setup.to_dict()
        assert f"-i {gitaccess.GIT_MOUNT}/{gitaccess.SSH_KEY_FILE}" in text and "IdentitiesOnly=yes" in text
        copied = tmp_path / "git" / gitaccess.SSH_KEY_FILE
        assert copied.read_text().endswith("KEY-----\n") and copied.stat().st_mode & 0o077 == 0
        # Revoking a session takes the key away with the tokens.
        assert gitaccess.remove_tokens(tmp_path / "git") is True and not copied.exists()

    def test_with_a_key_the_host_keys_this_computer_trusts_are_pinned(self, tmp_path):
        """
        The workspace's SSH remotes get this computer's known_hosts entries; a host never seen is trusted on
        first use (no terminal answers ssh's question for the agent); git reads the command back whole.
        """
        repo = tmp_path / "repo"
        (repo / ".git").mkdir(parents=True)
        (repo / ".git" / "config").write_text(
            '[remote "origin"]\n\turl = git@bitbucket.org:acme/app.git\n'
            '[remote "gl"]\n\turl = ssh://git@gitlab.example.com:2222/acme/app.git\n'
            '[remote "web"]\n\turl = https://github.com/acme/app.git\n\tpushurl = git@github.com:acme/app.git\n'
            '[remote "local"]\n\turl = /srv/repos/app.git\n')
        hosts = gitaccess.ssh_remote_hosts(repo)
        assert hosts == ["bitbucket.org", "[gitlab.example.com]:2222", "github.com"]

        known = tmp_path / "known_hosts"
        known.write_text("bitbucket.org ssh-ed25519 AAAAexample\n")
        asked = []

        def fake_run(cmd, **kwargs):
            asked.append(cmd)
            found = "# Host bitbucket.org found: line 1\nbitbucket.org ssh-ed25519 AAAAexample\n" if cmd[2] == "bitbucket.org" else ""
            return SimpleNamespace(returncode=0 if found else 1, stdout=found, stderr="")
        assert gitaccess.known_host_lines(hosts, fake_run, known) == ["bitbucket.org ssh-ed25519 AAAAexample"]
        assert [c[:3] for c in asked] == [["ssh-keygen", "-F", h] for h in hosts]

        key = tmp_path / "id_deploy"
        key.write_text("-----BEGIN OPENSSH PRIVATE KEY-----\nx\n-----END OPENSSH PRIVATE KEY-----")  # a placeholder key  # pragma: allowlist secret  gitleaks:allow
        monkey_known = lambda hs, run: ["bitbucket.org ssh-ed25519 AAAAexample"] if hs else []  # noqa: E731
        original, gitaccess.known_host_lines = gitaccess.known_host_lines, monkey_known
        try:
            gitaccess.prepare(GitConfig(identity="none", ssh_key=key), tmp_path / "git", ssh_hosts=hosts)
        finally:
            gitaccess.known_host_lines = original
        assert (tmp_path / "git" / gitaccess.KNOWN_HOSTS_FILE).read_text() == "bitbucket.org ssh-ed25519 AAAAexample\n"
        command = subprocess.run(["git", "config", "-f", str(tmp_path / "git" / gitaccess.GITCONFIG_FILE),
                                  "core.sshCommand"], capture_output=True, text=True, check=True).stdout.strip()
        assert command == (f"ssh -o IdentityAgent=none -o IdentitiesOnly=yes -i {gitaccess.GIT_MOUNT}/ssh-key "
                           f"-o StrictHostKeyChecking=accept-new "
                           f'-o "UserKnownHostsFile=~/.ssh/known_hosts {gitaccess.GIT_MOUNT}/known_hosts"')
        assert gitaccess.remove_tokens(tmp_path / "git") and not (tmp_path / "git" / gitaccess.KNOWN_HOSTS_FILE).exists()

    def test_only_public_services_and_named_hosts_are_looked_up(self, tmp_path):
        """
        The remotes are the container's to write: asking known_hosts about any of them would tell the agent
        which servers the user reaches. Public git services and the hosts of git.credentials only.
        """
        hosts = ["bitbucket.org", "[gitlab.example.com]:2222", "GitHub.com", "intranet-git.corp", "[ssh.github.com]:443"]
        assert gitaccess.pinnable_hosts(hosts, []) == ["bitbucket.org", "GitHub.com", "[ssh.github.com]:443"]
        assert gitaccess.pinnable_hosts(hosts, ["gitlab.example.com:8443"]) == [
            "bitbucket.org", "[gitlab.example.com]:2222", "GitHub.com", "[ssh.github.com]:443"]

        key = tmp_path / "id_deploy"
        key.write_text("-----BEGIN OPENSSH PRIVATE KEY-----\nx\n-----END OPENSSH PRIVATE KEY-----")  # a placeholder key  # pragma: allowlist secret  gitleaks:allow
        asked: list[list[str]] = []
        original = gitaccess.known_host_lines
        gitaccess.known_host_lines = lambda hs, run: asked.append(list(hs)) or []
        try:
            gitaccess.prepare(GitConfig(identity="none", ssh_key=key), tmp_path / "git", ssh_hosts=hosts)
        finally:
            gitaccess.known_host_lines = original
        assert asked == [["bitbucket.org", "GitHub.com", "[ssh.github.com]:443"]]

    def test_a_remote_that_is_a_link_or_too_large_is_not_read(self, tmp_path):
        repo = tmp_path / "repo"
        (repo / ".git").mkdir(parents=True)
        target = tmp_path / "elsewhere"
        target.write_text('[remote "o"]\n\turl = git@example.com:a/b.git\n')
        (repo / ".git" / "config").symlink_to(target)
        assert gitaccess.ssh_remote_hosts(repo) == [] and gitaccess.ssh_remote_hosts(tmp_path / "none") == []

    def test_chosen_settings_are_carried_from_the_host_config(self, tmp_path):
        """git.host_config: the settings the user works with, as real git sections."""
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            values = {"user.name": "Jane", "user.email": "jane@example.com",
                      "pull.rebase": "true", "core.autocrlf": "input\n"}
            key = cmd[-1]
            return SimpleNamespace(returncode=0 if key in values else 1, stdout=values.get(key, ""))

        git = Config._from_dict({"git": {"host_config": ["pull.rebase", "core.autocrlf", "fetch.prune"]}}).git
        setup = gitaccess.prepare(git, tmp_path / "git", run=fake_run)
        text = (tmp_path / "git" / gitaccess.GITCONFIG_FILE).read_text()
        assert "[pull]\n\trebase = \"true\"" in text and "[core]\n\tautocrlf = \"input\"" in text
        assert "fetch" not in text  # not set on the host: left out, not written empty
        assert setup.host_config == ["pull.rebase", "core.autocrlf"]
        assert "2 setting(s) from your git config" in setup.describe()
        # The session's own values come after, so they win over anything carried over.
        assert text.index("IdentityAgent=none") > text.index("autocrlf")
        assert ["git", "config", "--global", "--get-all", "pull.rebase"] in calls
        # And real git reads the file: a key outside a section header would be a fatal error.
        if shutil.which("git"):
            read = subprocess.run(["git", "config", "-f", str(tmp_path / "git" / gitaccess.GITCONFIG_FILE),
                                   "--get", "pull.rebase"], capture_output=True, text=True)
            assert read.returncode == 0 and read.stdout.strip() == "true"

    @pytest.mark.parametrize("key", ["credential.helper", "core.sshCommand", "alias.st", "include.path",
                                     "url.https://x/.insteadOf", "core.pager", "not a key"])
    def test_settings_that_would_run_a_command_or_hand_out_credentials_are_refused(self, key):
        with pytest.raises(ValueError, match="git.host_config"):
            Config._from_dict({"git": {"host_config": [key]}})

    def test_a_public_key_or_an_unreadable_one_stops_the_session(self, tmp_path):
        from cactus.config import GitConfig

        pub = tmp_path / "id.pub"
        pub.write_text("ssh-ed25519 AAAA...")
        with pytest.raises(gitaccess.GitAccessError, match="private key"):
            gitaccess.prepare(GitConfig(ssh_key=pub), tmp_path / "git")
        with pytest.raises(gitaccess.GitAccessError, match="cannot read"):
            gitaccess.prepare(GitConfig(ssh_key=tmp_path / "absent"), tmp_path / "git")

    def test_config_with_tokens_rewrites_ssh_remotes(self):
        text = render_gitconfig(None, None, ["github.com", "git.example.com:8443"])
        assert "[user]" not in text
        assert f"helper = {gitaccess.GIT_MOUNT}/{HELPER}" in text and "useHttpPath = true" in text
        assert "insteadOf = git@github.com:" in text
        assert "git@git.example.com:8443" not in text  # a custom port has no derivable SSH form

    def test_prepare_writes_config_tokens_and_helper(self, tmp_path):
        git = GitConfig(identity="set", name="Jane", email="j@example.com", credentials=[
            GitCredential(host="github.com", token_file=token_file(tmp_path), remotes=["acme/*"]),
        ])
        setup = prepare(git, tmp_path / "git")
        assert (tmp_path / "git" / CREDENTIALS_FILE).read_text() == "github.com\tx-access-token\tghp_example123\tacme/*\n"
        assert os.access(tmp_path / "git" / HELPER, os.X_OK)
        assert setup.remotes == {"github.com": ["acme/*"]}
        assert "ghp_" not in str(setup.to_dict()) and "ghp_" not in setup.describe()
        assert remove_tokens(tmp_path / "git") and not (tmp_path / "git" / CREDENTIALS_FILE).exists()
        assert (tmp_path / "git" / GITCONFIG_FILE).exists()

    def test_a_broken_token_file_stops_before_writing(self, tmp_path):
        git = GitConfig(credentials=[GitCredential(host="github.com", token_file=tmp_path / "missing")])
        with pytest.raises(GitAccessError):
            prepare(git, tmp_path / "git")
        assert not (tmp_path / "git").exists()

    def test_host_identity_reads_only_name_and_email(self, monkeypatch):
        monkeypatch.undo()  # the autouse fixture replaces it
        asked = []

        def run(cmd, **kwargs):
            asked.append(cmd[-1])
            return subprocess.CompletedProcess(cmd, 0, {"user.name": "Jane\n", "user.email": "j@x.io\n"}[cmd[-1]], "")

        assert gitaccess.host_identity(run) == ("Jane", "j@x.io")
        assert asked == ["user.name", "user.email"]


def _bash_major() -> int:
    """The major version of the bash on PATH, 0 when there is none."""
    if shutil.which("bash") is None:
        return 0
    out = subprocess.run(["bash", "-c", "echo ${BASH_VERSINFO[0]}"], capture_output=True, text=True, timeout=10)
    return int(out.stdout.strip() or 0)


# The helper runs in the Linux container, with its bash 5. macOS ships bash
# 3.2, where ${var,,} fails: every "gets nothing" test would pass for the wrong reason.
@pytest.mark.skipif(_bash_major() < 4, reason="needs bash 4 or later, as in the container")
class TestHelperScript:
    """The helper as the container runs it: git's credential protocol on stdin."""

    @pytest.fixture
    def credentials(self, tmp_path):
        path = tmp_path / "credentials"
        path.write_text("github.com\tx-access-token\tTOKEN1\tacme/* tools/cli\n"
                        "gitlab.com\toauth2\tTOKEN2\t*\n")
        return path

    def ask(self, credentials, *lines, action="get"):
        return subprocess.run(["bash", str(HELPER_SOURCE), action], input="\n".join(lines) + "\n\n",
                              capture_output=True, text=True, timeout=10,
                              env={**os.environ, "CACTUS_GIT_CREDENTIALS": str(credentials)})

    @pytest.mark.parametrize("path", ["acme/app.git", "acme/app", "tools/cli.git"])
    def test_allowed_remote_gets_the_token(self, credentials, path):
        out = self.ask(credentials, "protocol=https", "host=GitHub.com", f"path={path}")
        assert out.stdout == "username=x-access-token\npassword=TOKEN1\n"

    def test_other_remote_gets_nothing_and_is_told_why(self, credentials):
        out = self.ask(credentials, "protocol=https", "host=github.com", "path=evil/app.git")
        assert out.stdout == "" and "not one of this session's allowed remotes" in out.stderr

    def test_other_host_plain_http_and_store_get_nothing(self, credentials):
        assert self.ask(credentials, "protocol=https", "host=example.com", "path=a/b").stdout == ""
        assert self.ask(credentials, "protocol=http", "host=gitlab.com", "path=a/b").stdout == ""
        assert self.ask(credentials, "protocol=https", "host=gitlab.com", action="store").stdout == ""

    def test_a_glob_never_expands_against_files(self, credentials, tmp_path, monkeypatch):
        (tmp_path / "acme").mkdir()
        monkeypatch.chdir(tmp_path)
        out = self.ask(credentials, "protocol=https", "host=gitlab.com", "path=any/repo")
        assert out.stdout == "username=oauth2\npassword=TOKEN2\n"
