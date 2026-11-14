"""
End-to-end without AWS: a `-p none` session, and git inside it.

Needs Docker and the Dev Containers CLI only - no AWS login, no internet
beyond the image builds - so it is the scenario to run first on a new
machine or platform:

    CACTUS_E2E=1 pytest tests/e2e/test_no_aws_git_e2e.py -v -s

It checks what does not depend on AWS: the confinement, and that git in the
container reads only the session's config - identity, a token served only for
the allowed repositories, SSH remotes rewritten - whatever a process in the
container writes to ~/.gitconfig (which is where VS Code copies the host's
and installs its forwarding credential helper).
"""

import pytest

from cactus.config import Layout

from .conftest import ALLOWED_CAPABILITIES, new_workspace, running_session, stop

pytestmark = pytest.mark.e2e

TOKEN = "ghp_e2eTokenNotReal0000"


@pytest.fixture(scope="module")
def session(docker_env, tmp_path_factory):
    workspace = new_workspace(tmp_path_factory, "e2e-no-aws")
    token = workspace.parent / "e2e-git-token"
    token.write_text(TOKEN + "\n")
    token.chmod(0o600)
    docs = workspace.parent / "e2e-shared-docs"
    docs.mkdir(exist_ok=True)
    (docs / "guide.md").write_text("how to\n")
    config = (
        f"profiles: []\nread_only_folders: [{docs}]\nanalysis:\n  auto_minutes: 0\n"
        "git:\n  identity: {name: E2E Tester, email: e2e@example.com}\n"
        f"  credentials:\n    - host: github.com\n      token_file: {token}\n      remotes: [\"acme/*\"]\n"
    )
    with running_session(docker_env, workspace, config) as state:
        yield state


def fill(container, path: str):
    """`git credential fill` for https://github.com/<path>, never prompting."""
    return container.sh(
        f"printf 'protocol=https\\nhost=github.com\\npath={path}\\n\\n' | GIT_TERMINAL_PROMPT=0 git credential fill",
        check=False)


class TestWithoutAws:
    def test_no_aws_files_and_no_permission_channel(self, session):
        container = session["container"]
        assert container.sh("test ! -e ~/.aws/config && echo ok").stdout.strip() == "ok"
        assert container.sh("command -v cactus-perm", check=False).returncode != 0
        # The instructions say where the read-only folder is, and nothing of AWS.
        told = container.sh("cat /etc/claude-code/CLAUDE.md").stdout
        assert "/read-only/e2e-shared-docs" in told and "cactus-perm" not in told and "## AWS" not in told

    def test_still_confined(self, session):
        container = session["container"]
        assert container.sh("sudo -n true", check=False).returncode != 0
        assert container.confinement() == (ALLOWED_CAPABILITIES, True)
        workspace = f"/workspaces/{session['workspace'].name}"
        assert container.sh(f"touch {workspace}/.devcontainer/x", check=False).returncode != 0

    def test_a_read_only_folder_stays_read_only(self, session):
        """read_only_folders: at /read-only/<name>, readable, and no write reaches the folder on the host."""
        container = session["container"]
        assert container.sh("cat /read-only/e2e-shared-docs/guide.md").stdout.strip() == "how to"
        assert container.sh("touch /read-only/e2e-shared-docs/x", check=False).returncode != 0
        assert container.sh("rm /read-only/e2e-shared-docs/guide.md", check=False).returncode != 0
        assert sorted(p.name for p in (session["workspace"].parent / "e2e-shared-docs").iterdir()) == ["guide.md"]

    def test_vscode_can_install_its_server(self, session):
        """VS Code puts its server in ~/.vscode-server: the container user must own it on every host."""
        container = session["container"]
        assert container.sh("mkdir -p ~/.vscode-server/bin ~/.vscode-server/data && echo ok").stdout.strip() == "ok"


class TestGit:
    def test_identity_comes_from_the_session_config(self, session):
        container = session["container"]
        assert container.sh("git config --get user.name").stdout.strip() == "E2E Tester"
        assert container.sh("git config --get user.email").stdout.strip() == "e2e@example.com"

    def test_the_session_config_is_read_only(self, session):
        container = session["container"]
        assert container.sh("git config --global user.name other", check=False).returncode != 0
        workspace = f"/workspaces/{session['workspace'].name}"
        assert container.sh(f"git -C {workspace} config core.pager cat", check=False).returncode != 0

    def test_the_token_is_served_for_allowed_repositories_only(self, session):
        container = session["container"]
        allowed = fill(container, "acme/app.git")
        assert allowed.returncode == 0 and f"password={TOKEN}" in allowed.stdout
        other = fill(container, "someone-else/app.git")
        assert other.returncode != 0 and TOKEN not in other.stdout
        assert "not one of this session's allowed remotes" in other.stderr

    def test_ssh_remotes_on_the_token_host_become_https(self, session):
        url = session["container"].sh("git ls-remote --get-url git@github.com:acme/app.git").stdout.strip()
        assert url == "https://github.com/acme/app.git"

    def test_a_planted_gitconfig_is_ignored(self, session):
        """What VS Code (or the agent) writes to ~/.gitconfig: an identity and a credential helper."""
        container = session["container"]
        container.sh("printf '[user]\\n\\tname = Injected\\n[credential]\\n\\thelper = \"!echo password=leaked; :\"\\n'"
                     " >> ~/.gitconfig")
        assert container.sh("git config --get user.name").stdout.strip() == "E2E Tester"
        assert "leaked" not in fill(container, "someone-else/app.git").stdout


class TestStop:
    def test_stop_deletes_the_token_and_keeps_the_record(self, session):
        """Runs last."""
        stop(session)
        git_dir = Layout().git_dir(session["session_id"])
        assert not (git_dir / "credentials").exists()
        meta = (session["session_dir"] / "meta.json").read_text()
        assert TOKEN not in meta and '"acme/*"' in meta
