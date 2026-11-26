"""
End-to-end: what a running session changes without a restart, and the guards fitted to its policy.

The real server (api/) starts a session with Cactus's `readonly` and the destructive guard `on`, as the
Web UI's Start form would; the container comes up with the Dev Containers CLI (api_server.py). Then:

- the guard's denies are left out of `readonly`'s layers (it never deletes), and STS takes the session
  layer alone; `readonly`'s ec2:Search* is allowed;
- a grant of ec2:DeleteVpc is named as denied by the guard before the answer, and once approved the
  guard's deny is back: the grant's ec2:CreateVpc works, its ec2:DeleteVpc stays refused;
- the session's git changes while it runs (POST /sessions/{id}/reconfigure): a token git in the
  container hands out at once, an SSH key with its ssh command, then the token taken away again;
- the agent is told: the next hook answer `cactus-record` gives Claude Code carries the notice.

AWS calls: sts:GetCallerIdentity and sts:GetScopedCredentials, and from the container EC2 calls with
--dry-run only, which create nothing. Nothing is written in IAM. No git host is contacted.

    CACTUS_E2E=1 pytest tests/e2e/test_live_changes_aws_e2e.py -v -s
"""

import json

import pytest

from cactus.config import Layout

from .api_server import CREATE_VPC, allow, api_server, api_session
from .conftest import CONTAINER_USER, PROFILE, new_workspace, run

pytestmark = [pytest.mark.e2e, pytest.mark.aws]

TOKEN = "e2eLiveTokenNotReal0000"
DELETE_VPC = "ec2 delete-vpc --vpc-id vpc-0123456789abcdef0"
SEARCH_ROUTES = ("ec2 search-transit-gateway-routes --transit-gateway-route-table-id tgw-rtb-0123456789abcdef0 "
                 "--filters Name=state,Values=active")
# A key in the OpenSSH format, made up: nothing accepts it (the e2e never connects).
KEY = "-----BEGIN OPENSSH PRIVATE KEY-----\ne2e\n-----END OPENSSH PRIVATE KEY-----\n"  # pragma: allowlist secret  gitleaks:allow


@pytest.fixture(scope="module")
def server(aws_env):
    with api_server() as server:
        yield server


@pytest.fixture(scope="module")
def session(aws_env, server, tmp_path_factory):
    workspace = new_workspace(tmp_path_factory, "e2e-live")
    run(["git", "-C", str(workspace), "remote", "add", "origin", "git@github.com:acme/app.git"])
    config = workspace.parent / "e2e-live.yaml"
    config.write_text("analysis:\n  auto_minutes: 0\n")
    token = workspace.parent / "e2e-live-token"
    token.write_text(TOKEN + "\n")
    token.chmod(0o600)
    key = workspace.parent / "e2e-live-key"
    key.write_text(KEY)
    key.chmod(0o600)
    with api_session(server, aws_env, workspace) as session:
        session.fields = {"permissions": [f"{PROFILE}=readonly"], "settings": ["destructive_guard=on"],
                          "ask_access": True, "config_path": str(config)}
        session.start(**session.fields)
        session.token, session.key = token, key
        yield session


def reconfigure(session, **changes) -> dict:
    body = {"workspace": str(session.workspace), "launch_ide": False, "attach": "dev-container", "org": "",
            **session.fields, **changes}
    return session.server.call("POST", f"/sessions/{session.session_id}/reconfigure", body)


def fill(session) -> str:
    """`git credential fill` in the container for https://example.com/acme/app, never prompting."""
    result = session.container.sh("printf 'protocol=https\\nhost=example.com\\npath=acme/app\\n\\n' | "
                                  "GIT_TERMINAL_PROMPT=0 git credential fill", check=False)
    return result.stdout


def hook(session, event: str = "PreToolUse") -> str:
    """What `cactus-record` prints to Claude Code for one tool call (the agent's own hook, run by hand)."""
    record = {"hook_event_name": event, "tool_name": "Bash", "tool_input": {"command": "true"},
              "session_id": "e2e", "transcript_path": "/home/vscode/.claude/projects/-e2e/e2e.jsonl"}
    result = run(["docker", "exec", "-i", "-u", CONTAINER_USER, session.container.id, "cactus-record"],
                 input=json.dumps(record), timeout=60)
    return result.stdout


class TestGuardsFittedToThePolicy:
    def test_readonly_carries_none_of_the_destructive_denies(self, session):
        policy = Layout().session_dir(session.session_id) / "meta.json"
        meta = json.loads(policy.read_text())["session_policies"][PROFILE]
        # Other denies may stay (a remote instance's in its account: readonly reads EC2 and S3), never the
        # destructive guard's, which readonly cannot meet; what is left is what STS took.
        layers = json.dumps(meta["guard"]) + json.dumps(meta["inline"])
        assert "DenyDestroy" not in layers and "Delete*" not in layers, meta
        assert session.identity(PROFILE)["Arn"].startswith("arn:aws")

    def test_readonly_searches_transit_gateway_routes(self, session):
        result = session.aws(PROFILE, f"{SEARCH_ROUTES} --dry-run")
        assert "UnauthorizedOperation" not in result.stderr, result.stderr

    def test_a_granted_delete_brings_the_guard_s_deny_back(self, session):
        request_id = session.send({"profile": PROFILE, "reason": "cactus e2e: the guard comes back",
                                   "statements": [allow("ec2:CreateVpc"), allow("ec2:DeleteVpc")],
                                   "expected_calls": ["aws ec2 create-vpc --dry-run"]})
        info = session.pending(request_id)
        assert any("denied by this session's guards" in w and "ec2:DeleteVpc" in w for w in info["warnings"]), info
        session.respond(request_id, "approve")
        assert session.answer_of(request_id)["status"] == "approved"
        assert session.dry_run(PROFILE, CREATE_VPC) == "allowed"
        assert session.dry_run(PROFILE, DELETE_VPC) == "refused"
        meta = json.loads((Layout().session_dir(session.session_id) / "meta.json").read_text())
        guard = json.dumps(meta["session_policies"][PROFILE]["guard"])
        assert "DenyDestroyAll" in guard and "ec2:Delete*" in guard and "s3:Delete*" not in guard


class TestChangedWhileRunning:
    def test_a_git_token_reaches_git_at_once_and_the_agent_is_told(self, session):
        assert "password=" not in fill(session)
        result = reconfigure(session, git_tokens=[{"host": "example.com", "token_file": str(session.token),
                                                   "remotes": ["acme/*"]}])
        assert result["changed"] and any("example.com" in w for w in result["warnings"]), result
        assert f"password={TOKEN}" in fill(session)
        told = json.loads(hook(session))
        context = told["hookSpecificOutput"]["additionalContext"]
        assert told["hookSpecificOutput"]["hookEventName"] == "PreToolUse" and "example.com" in context
        assert hook(session) == ""  # told once

    def test_an_ssh_key_comes_with_this_computer_s_host_keys(self, session):
        reconfigure(session, git_tokens=[{"host": "example.com", "token_file": str(session.token),
                                          "remotes": ["acme/*"]}], git_ssh_key_file=str(session.key))
        command = session.container.sh("git config core.sshCommand").stdout
        assert "-i /run/cactus/git/ssh-key" in command and "StrictHostKeyChecking=accept-new" in command
        assert session.container.sh("test -r /run/cactus/git/known_hosts && echo ok").stdout.strip() == "ok"
        assert session.container.sh("cat /run/cactus/git/ssh-key").stdout == KEY

    def test_taken_away_again(self, session):
        reconfigure(session)
        assert "password=" not in fill(session)
        assert session.container.sh("test -e /run/cactus/git/ssh-key", check=False).returncode != 0
