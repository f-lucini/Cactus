"""
`cactus start`'s flags on a real start (cli.py), each checked where it takes
effect: inside the container, in what the host wrote for it, or through the
egress proxy. One session carries them all, so the extra tools image is
built once:

    -p none
    --agent claude-code,codex
    -w tool=hello,tool=-terraform,ext=redhat.vscode-yaml,ext=-ms-vscode.live-server
    --egress allowlist,allow=example.com,deny=api.openai.com,packages=false
    --git 'token=github.com,identity=Flag Tester <flag@example.com>,ssh_key=false,host_config=pull.rebase'

The config file the flags lay over has two git tokens (github.com and
gitlab.com), an SSH key and no identity: the flags must narrow and replace
them. The first run builds a tools image with the `hello` package and
without Terraform (a few minutes). Only the checks that reach hosts through
the proxy need the internet (`network`).

    CACTUS_E2E=1 pytest tests/e2e/test_cli_flags_e2e.py -v -s
"""

import json

import pytest

from cactus.agents import CLAUDE_CODE, CODEX
from cactus.devcontainer import devcontainer_image, network_name
from cactus.egress import PACKAGE_HOSTS, proxy_name
from cactus.session import load_metadata

from .conftest import new_workspace, run, running_session, stop
from .session_helpers import http_status, refused_by_proxy

pytestmark = pytest.mark.e2e

GITHUB_TOKEN = "ghp_e2eFlagsTokenNotReal000"
GITLAB_TOKEN = "glpat-e2eFlagsTokenNotReal"  # not a real token  # pragma: allowlist secret  gitleaks:allow
TOOLS = ["hello", "-terraform"]
FLAGS = (
    "-p", "none",
    "--agent", "claude-code,codex",
    "-w", "tool=hello,tool=-terraform,ext=redhat.vscode-yaml,ext=-ms-vscode.live-server",
    "--egress", "allowlist,allow=example.com,deny=api.openai.com,packages=false",
    "--git", "token=github.com,identity=Flag Tester <flag@example.com>,ssh_key=false,host_config=pull.rebase",
)


def private_file(path, text: str):
    path.write_text(text)
    path.chmod(0o600)  # what cactus asks of a token file on POSIX
    return path


@pytest.fixture(scope="module")
def session(docker_env, tmp_path_factory):
    workspace = new_workspace(tmp_path_factory, "e2e-flags")
    here = workspace.parent
    github = private_file(here / "flags-github-token", GITHUB_TOKEN + "\n")
    gitlab = private_file(here / "flags-gitlab-token", GITLAB_TOKEN + "\n")
    key = private_file(here / "flags-ssh-key",
                       "-----BEGIN OPENSSH PRIVATE KEY-----\nnot-a-key\n-----END OPENSSH PRIVATE KEY-----\n")  # a placeholder key  # pragma: allowlist secret
    # host_config=pull.rebase copies the key from the host's global git config:
    # this file, for the cactus process only (GIT_CONFIG_GLOBAL is read when it starts).
    host_gitconfig = here / "flags-host-gitconfig"
    host_gitconfig.write_text("[pull]\n\trebase = true\n")
    config = (
        "analysis:\n  auto_minutes: 0\n"
        "git:\n  identity: none\n"
        f"  ssh_key: {json.dumps(str(key))}\n"
        "  credentials:\n"
        f"    - {{host: github.com, token_file: {json.dumps(str(github))}, remotes: [\"acme/*\"]}}\n"
        f"    - {{host: gitlab.com, token_file: {json.dumps(str(gitlab))}}}\n"
    )
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("GIT_CONFIG_GLOBAL", str(host_gitconfig))
        with running_session(docker_env, workspace, config, *FLAGS) as state:
            patch.undo()  # the session's process has its copy; nothing else here should read that file
            yield state


def devcontainer_json(session) -> dict:
    """What the host wrote for the editor and the Dev Containers CLI."""
    return json.loads((session["workspace"] / ".devcontainer" / "devcontainer.json").read_text(encoding="utf-8"))


def egress_policy(session) -> dict:
    """The allowlist the proxy was started with (host only, mounted read-only into the proxy)."""
    return json.loads((session["session_dir"] / "egress" / "config" / "egress.json").read_text(encoding="utf-8"))


def fill(container, host: str, path: str):
    """`git credential fill` for https://<host>/<path>, never prompting."""
    return container.sh(
        f"printf 'protocol=https\\nhost={host}\\npath={path}\\n\\n' | GIT_TERMINAL_PROMPT=0 git credential fill",
        check=False)


class TestAgents:
    """--agent claude-code,codex: both agents (with their CLIs: --ide none runs them from there)."""

    def test_both_agents_get_their_home_and_managed_files(self, session):
        container = session["container"]
        assert container.sh("echo $CLAUDE_CONFIG_DIR $CODEX_HOME").stdout.split() == [CLAUDE_CODE.home, CODEX.home]
        assert "cli_auth_credentials_store" in container.sh("cat /etc/codex/requirements.toml").stdout
        assert set(json.loads(container.sh("cat /etc/claude-code/managed-settings.json").stdout)["hooks"]) == \
            {"UserPromptSubmit", "PreToolUse"}
        assert load_metadata(session["session_dir"]).agents == ["claude-code", "codex"]

    def test_no_aws_with_dash_p_none(self, session):
        container = session["container"]
        assert container.sh("test ! -e ~/.aws/config && echo none").stdout.strip() == "none"
        assert load_metadata(session["session_dir"]).profiles == []


class TestWith:
    """-w tool= and ext=: one added, one built-in left out, of each."""

    def test_the_tools_image_has_the_package_and_not_the_tool_left_out(self, session):
        container = session["container"]
        # The session starts with --ide none (running_session): the agents run from their CLIs, which the image gets.
        image = devcontainer_image(True, TOOLS, (CLAUDE_CODE, CODEX))
        assert devcontainer_json(session)["image"] == image
        assert run(["docker", "image", "inspect", image], check=False).returncode == 0
        assert container.sh("hello").stdout.strip() == "Hello, world!"
        assert container.sh("command -v terraform", check=False).returncode != 0
        assert container.sh("aws --version").returncode == 0  # the other built-in tools stay

    def test_the_extensions_are_added_and_left_out(self, session):
        extensions = devcontainer_json(session)["customizations"]["vscode"]["extensions"]
        assert {CLAUDE_CODE.vscode_extension, CODEX.vscode_extension, "redhat.vscode-yaml"} <= set(extensions)
        assert "ms-vscode.live-server" not in extensions


class TestEgress:
    """--egress allowlist,allow=,deny=,packages=false (and --git token=, which keeps gitlab.com reachable)."""

    def test_the_container_is_behind_the_proxy(self, session):
        network = json.loads(run(["docker", "network", "inspect", network_name(session["ws_hash"])]).stdout)[0]
        assert network["Internal"] is True
        proxy = json.loads(run(["docker", "inspect", proxy_name(session["ws_hash"])]).stdout)[0]
        assert proxy["State"]["Running"]

    def test_the_allowlist_follows_the_flags(self, session):
        policy = egress_policy(session)
        assert {"example.com", "github.com", "gitlab.com"} <= set(policy["allow"])
        assert not set(PACKAGE_HOSTS) & set(policy["allow"])            # packages=false
        assert "api.anthropic.com" in policy["allow"]                     # each agent's own hosts...
        assert "api.openai.com" in policy["deny"]                         # ...but the one denied
        assert set(policy["allow_private"]) == {"example.com", "gitlab.com", "github.com"}

    @pytest.mark.network
    def test_hosts_are_reached_or_refused_as_the_flags_say(self, session):
        container = session["container"]
        assert http_status(container, "https://example.com/") == "200"
        assert not http_status(container, "https://api.anthropic.com/").startswith("exit")
        assert refused_by_proxy(container, "https://pypi.org/simple/")
        assert refused_by_proxy(container, "https://api.openai.com/")
        log = session["session_dir"] / "egress" / "log" / "egress.jsonl"
        denied = {e["host"] for e in map(json.loads, log.read_text().splitlines()) if e["decision"] == "denied"}
        assert {"pypi.org", "api.openai.com"} <= denied


class TestGit:
    """--git token=,identity=,ssh_key=false,host_config=."""

    def test_the_identity_is_the_flags(self, session):
        container = session["container"]
        assert container.sh("git config --get user.name").stdout.strip() == "Flag Tester"
        assert container.sh("git config --get user.email").stdout.strip() == "flag@example.com"

    def test_the_host_config_key_is_carried_over(self, session):
        assert session["container"].sh("git config --get pull.rebase").stdout.strip() == "true"

    def test_only_the_named_hosts_token_is_served(self, session):
        container = session["container"]
        github = fill(container, "github.com", "acme/app.git")
        assert github.returncode == 0 and f"password={GITHUB_TOKEN}" in github.stdout
        gitlab = fill(container, "gitlab.com", "acme/app.git")
        assert gitlab.returncode != 0 and GITLAB_TOKEN not in gitlab.stdout
        credentials = (session["layout"].git_dir(session["session_id"]) / "credentials").read_text()
        assert GITLAB_TOKEN not in credentials

    def test_the_configured_ssh_key_is_left_out(self, session):
        container = session["container"]
        assert container.sh("test ! -e /run/cactus/git/ssh-key && echo absent").stdout.strip() == "absent"
        assert "-i /run/cactus/git/ssh-key" not in container.sh("git config --get core.sshCommand").stdout


class TestStop:
    def test_the_flags_are_recorded_and_the_token_deleted(self, session):
        """Runs last: it stops the session the classes above share."""
        stop(session)
        options = load_metadata(session["session_dir"]).start_options
        assert options["no_aws"] is True and options["tools"] == TOOLS and options["egress"] == "allowlist"
        assert options["agent"] == ["claude-code", "codex"]
        assert options["egress_allow"] == ["example.com"] and options["egress_deny"] == ["api.openai.com"]
        assert options["egress_packages"] is False and options["git_credentials"] == ["github.com"]
        assert options["git_identity"] == {"name": "Flag Tester", "email": "flag@example.com"}
        assert options["git_host_config"] == ["pull.rebase"] and options["git_ssh_key"] is False
        assert not (session["layout"].git_dir(session["session_id"]) / "credentials").exists()
