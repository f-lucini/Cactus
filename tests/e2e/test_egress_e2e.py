"""
End-to-end: `egress: allowlist`.

The container sits on an internal Docker network whose only way out is the
session's proxy. Checked from inside, with curl: an allowed host answers, a
host off the list gets the proxy's 403, and a connection that bypasses the
proxy has no route at all. Needs the internet (pypi.org, example.com).

    CACTUS_E2E=1 pytest tests/e2e/test_egress_e2e.py -v -s

The AWS part (the CLI reaching STS through the proxy) runs only with a login
on CACTUS_E2E_PROFILE.
"""

import json

import pytest

from cactus.devcontainer import network_name
from cactus.egress import outbound_network, proxy_name

from .conftest import PROFILE, new_workspace, run, running_session, stop

pytestmark = [pytest.mark.e2e, pytest.mark.network]


def status(container, url: str, *curl_args: str) -> str:
    """curl's HTTP status for `url`, or its exit code as `exit <n>` when no response came back."""
    result = container.sh(f"curl -sS -o /dev/null -m 20 -w '%{{http_code}}' {' '.join(curl_args)} {url}", check=False)
    return result.stdout.strip() if result.returncode == 0 else f"exit {result.returncode}"


@pytest.fixture(scope="module")
def session(docker_env, tmp_path_factory):
    workspace = new_workspace(tmp_path_factory, "e2e-egress")
    config = ("profiles: []\nanalysis:\n  auto_minutes: 0\n"
              "egress:\n  mode: allowlist\n  allow: [example.com, github.com]\n")
    with running_session(docker_env, workspace, config) as state:
        yield state


class TestAllowlist:
    def test_the_network_is_internal_and_the_proxy_runs(self, session):
        network = json.loads(run(["docker", "network", "inspect", network_name(session["ws_hash"])]).stdout)[0]
        assert network["Internal"] is True
        proxy = json.loads(run(["docker", "inspect", proxy_name(session["ws_hash"])]).stdout)[0]
        assert proxy["State"]["Running"] and proxy["HostConfig"]["ReadonlyRootfs"]
        assert set(proxy["NetworkSettings"]["Networks"]) == {network_name(session["ws_hash"]),
                                                             outbound_network(session["ws_hash"])}

    def test_allowed_hosts_answer(self, session):
        container = session["container"]
        assert status(container, "https://pypi.org/simple/") == "200"  # egress.packages, on by default
        assert status(container, "https://example.com/") == "200"      # egress.allow

    def test_other_hosts_get_the_proxys_403(self, session):
        result = session["container"].sh("curl -sS -m 20 https://example.org/", check=False)
        assert result.returncode != 0 and "403" in result.stderr

    def test_bypassing_the_proxy_has_no_route(self, session):
        container = session["container"]
        assert status(container, "https://pypi.org/simple/", "--noproxy '*'").startswith("exit")
        assert status(container, "http://169.254.169.254/latest/meta-data/", "--noproxy '*'").startswith("exit")

    def test_names_outside_the_network_do_not_resolve(self, session):
        """A DNS query is a way out too (data in the name): only the proxy resolves, and only what it lets through."""
        container = session["container"]
        assert container.sh("getent hosts example.org", check=False).returncode != 0
        assert container.sh(f"getent hosts {proxy_name(session['ws_hash'])}", check=False).returncode == 0
        assert container.inspect()["HostConfig"]["Dns"] == ["192.0.2.1"]

    def test_plain_http_is_refused(self, session):
        assert status(session["container"], "http://example.com/") == "403"

    def test_refusals_are_logged_on_the_host(self, session):
        log = session["session_dir"] / "egress" / "log" / "egress.jsonl"
        entries = [json.loads(line) for line in log.read_text().splitlines()]
        assert any(e["decision"] == "denied" and e["host"] == "example.org" for e in entries)
        assert any(e["decision"] == "allowed" and e["host"] == "pypi.org" for e in entries)

class TestPreinstalledToolsUseTheProxy:
    """
    The tools a session starts with have to work through the proxy with no
    setup: the environment the container is given is the whole configuration.
    Each check proves the request reached the host, not that it succeeded.
    """

    def test_the_aws_cli_reaches_aws(self, session):
        """No credentials needed: AWS answering at all means the request went through the proxy."""
        result = session["container"].sh(
            "AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE AWS_SECRET_ACCESS_KEY=x AWS_DEFAULT_REGION=eu-west-1 "  # AWS's documented example key  # pragma: allowlist secret
            "aws sts get-caller-identity", check=False)
        assert "InvalidClientTokenId" in (result.stderr + result.stdout)

    def test_git_reaches_an_allowed_host(self, session):
        """github.com is on this session's allow list (the fixture's config)."""
        result = session["container"].sh("git ls-remote https://github.com/octocat/Hello-World.git HEAD",
                                         check=False)
        assert result.returncode == 0 and "HEAD" in result.stdout, result.stderr[-400:]

    def test_pip_installs_through_the_proxy(self, session):
        """pip is preinstalled; the system location is not writable, so it lands in ~/.local."""
        result = session["container"].sh("pip install --no-input --quiet six && python3 -c "
                                         "'import six; print(six.__file__)'", check=False)
        assert result.returncode == 0 and "/home/vscode/.local/" in result.stdout, result.stderr[-400:]

    def test_python_reaches_an_allowed_host(self, session):
        """Python's own HTTP client reads the same variables, so a script the agent writes works too."""
        result = session["container"].sh(
            "python3 -c \"import urllib.request as u; print(u.urlopen('https://pypi.org/simple/', timeout=20).status)\"",
            check=False)
        assert result.stdout.strip() == "200", (result.stdout, result.stderr[-400:])

    def test_terraform_reaches_the_registry(self, session):
        """egress.packages is on by default, so the provider registry is allowed."""
        result = session["container"].sh(
            "mkdir -p /tmp/tf && cd /tmp/tf && "
            "printf 'terraform {\\n required_providers {\\n null = { source = \"hashicorp/null\" }\\n }\\n}\\n' > main.tf && "
            "terraform init -input=false -no-color", check=False)
        assert result.returncode == 0, result.stdout[-600:] + result.stderr[-400:]

    def test_a_tool_reaching_a_host_off_the_list_is_refused_the_same_way(self, session):
        result = session["container"].sh(
            "python3 -c \"import urllib.request as u; u.urlopen('https://example.org/', timeout=20)\"", check=False)
        assert result.returncode != 0 and "403" in result.stderr


class TestStop:
    def test_stop_removes_the_proxy_and_its_networks(self, session):
        """Runs last: it stops the session the classes above share."""
        stop(session)
        for what in (["inspect", proxy_name(session["ws_hash"])],
                     ["network", "inspect", outbound_network(session["ws_hash"])],
                     ["network", "inspect", network_name(session["ws_hash"])]):
            assert run(["docker", *what], check=False).returncode != 0, what


@pytest.mark.aws
class TestAwsThroughTheProxy:
    @pytest.fixture(scope="class")
    def aws_session(self, aws_env, tmp_path_factory):
        workspace = new_workspace(tmp_path_factory, "e2e-egress-aws")
        default = "" if PROFILE == "default" else f"default_profile: {PROFILE}\n"
        config = (f"profiles: [{PROFILE}]\n{default}analysis:\n  auto_minutes: 0\n"
                  "egress: allowlist\n")
        with running_session(aws_env, workspace, config) as state:
            yield state

    def test_the_aws_cli_reaches_sts(self, aws_session):
        identity = json.loads(aws_session["container"].sh("aws sts get-caller-identity --output json").stdout)
        assert identity["Account"] == aws_session["host_identity"]["Account"]

    def test_the_managed_instructions_list_the_reachable_hosts(self, aws_session):
        text = aws_session["container"].sh("cat /etc/claude-code/CLAUDE.md").stdout
        assert "allowlisting proxy" in text and "`*.amazonaws.com`" in text
