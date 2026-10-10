"""
The Permissions page. Without AWS: its empty state. With AWS (marker `aws`):
a real session from the Web UI, permission requests dropped where
`cactus-perm` in the container drops them, and answered from their cards:
AWS statements, a host for the egress allowlist, and a branch pushed back
from clone mode.
A request is only shown for a session with AWS credentials (its profile must
be one of the session's), so that part cannot run without a login.
"""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from .conftest import docker_cleanup, launch_tab, open_advanced, open_session_form, pick_profile, read_json, serve, wait_for

pytestmark = pytest.mark.ui

START_TIMEOUT = 1800  # the first start on a machine builds the tools image


def test_permissions_page_without_sessions(page, sign_in, expect):
    sign_in(page, "permissions")
    expect(page.get_by_text("✓ No pending requests")).to_be_visible()
    expect(page.get_by_text("No running sessions.")).to_be_visible()
    expect(page.get_by_test_id("permission-request")).to_have_count(0)


@pytest.fixture(scope="module")
def aws_server(docker, artifacts):
    """
    A server on the real home: the AWS login (~/.aws and its SSO cache) is
    there. Like tests/e2e, the session it starts writes to the real
    ~/.cactus, and the test removes what it leaves. Starting it writes a new
    ~/.cactus/api-token, so it runs only when no other server does.
    """
    from api.launcher import get_running_pid
    from tests.e2e.conftest import PROFILE, ROLE_NAME

    if get_running_pid() is not None:
        # A second server on this home would replace the token the first signs its pages in with.
        pytest.skip("a Cactus server already runs on this machine's ~/.cactus: stop it first (cactus-ui --stop)")
    if shutil.which("aws") is None:
        pytest.skip("the AWS CLI is not installed")
    identity = subprocess.run(["aws", "sts", "get-caller-identity", "--profile", PROFILE, "--output", "json"],
                              capture_output=True, text=True, timeout=120)
    if identity.returncode != 0:
        pytest.skip(f"profile {PROFILE} has no valid session (run `aws sso login`): {identity.stderr.strip()}")
    with serve(Path.home(), artifacts, "aws", isolated=False) as started:
        yield started, PROFILE, ROLE_NAME


def send_request(requests_dir: Path, request_id: str, body: dict) -> None:
    """What cactus-perm does in the container: a temporary file, renamed into place."""
    temporary = requests_dir / f"req-{request_id}.json.tmp"
    temporary.write_text(json.dumps(body), encoding="utf-8")
    os.replace(temporary, requests_dir / f"req-{request_id}.json")


@pytest.mark.e2e
@pytest.mark.aws
def test_permission_requests_answered_from_the_ui(page, aws_server, sign_in, expect, tmp_path_factory):
    from cactus.devcontainer import workspace_hash

    server, profile, role = aws_server
    workspace = tmp_path_factory.mktemp("ui-perm-workspace")
    subprocess.run(["git", "init", "-q", "-b", "main", str(workspace)], capture_output=True)
    (workspace / "README.md").write_text("ui test\n", encoding="utf-8")
    git = ["git", "-C", str(workspace), "-c", "user.name=UI test", "-c", "user.email=ui@example.com"]
    subprocess.run([*git, "add", "."], capture_output=True)
    subprocess.run([*git, "commit", "-q", "-m", "init"], capture_output=True)
    # The session's own config (-c): the role, requests on, no analysis (no model call, no billed check),
    # the allowlist and clone mode for the network and push requests.
    config = workspace.parent / f"{workspace.name}.yaml"
    config.write_text(yaml.safe_dump({"role_name": role, "ask_access": True,
                                      "analysis": {"auto_minutes": 0, "monitor_minutes": 0},
                                      "egress": {"mode": "allowlist"}, "git": {"clone": True}}), encoding="utf-8")
    sign_in(page, via=server)

    session_id = ws_hash = None
    try:
        open_session_form(page, expect)
        if server.api("GET", "/config/orgs")[1]["orgs"]:
            page.get_by_label("Configuration (--org)", exact=True).select_option(label="Main config only")
        page.get_by_label("Workspace directory", exact=True).fill(str(workspace))
        pick_profile(page, profile)
        command = open_advanced(page)
        launch_tab(page, "Container")
        page.get_by_role("checkbox", name=re.compile(r"^Do not open the editor")).check()
        launch_tab(page, "More")
        page.get_by_label("Config file (-c)", exact=True).fill(str(config))
        expect(command).to_contain_text(f"-p {profile}")
        page.get_by_role("button", name="Start session").click()

        session = wait_for(lambda: next((s for s in server.api("GET", "/sessions")[1]
                                         if Path(s["workspace"] or "").name == workspace.name), None), 30, "the session")
        session_id, ws_hash = session["session_id"], workspace_hash(session["workspace"])
        status = wait_for(lambda: (now := server.session_status(session_id)) not in ("starting", None) and now,
                          START_TIMEOUT, "the session to come up", interval=5)
        assert status == "running", f"{server.api('GET', f'/sessions/{session_id}')[1]}\n{server.log()}"
        requests = server.layout.requests_dir(session_id)
        responses = server.layout.responses_dir(session_id)

        # A request the agent sends: shown at once, with the count in the navigation.
        send_request(requests, "101", {
            "profile": profile, "reason": "List the buckets for the UI test",
            "statements": [{"Effect": "Allow", "Action": ["s3:ListAllMyBuckets"], "Resource": "*"}],
            "expected_calls": ["aws s3 ls"]})
        nav = page.locator("nav.app-nav")
        nav.get_by_role("link", name=re.compile(r"^Permissions")).click()
        card = page.get_by_test_id("permission-request").filter(has_text="Request #101")
        expect(card).to_be_visible(timeout=60_000)
        expect(card).to_contain_text(f"profile {profile}")
        expect(card).to_contain_text("List the buckets for the UI test")
        expect(card).to_contain_text("aws s3 ls")
        expect(card).to_contain_text('"s3:ListAllMyBuckets"')
        expect(nav.get_by_role("link", name=re.compile(r"^Permissions"))).to_contain_text("1")

        # An edit that is not JSON is refused in the page; nothing is sent.
        card.get_by_role("button", name="Edit before approving (e)").click()
        card.get_by_role("textbox", name="Statements (JSON)").fill("[not json")
        card.get_by_role("button", name="Approve edited (this session)").click()
        expect(card.get_by_text(re.compile(r"^Not valid JSON"))).to_be_visible()
        assert read_json(responses / "req-101.json") is None
        card.get_by_role("button", name="Cancel edit").click()

        # Approved for this session: the role is assumed again with it, and the agent is told.
        card.get_by_role("button", name="Approve (this session)").click()
        expect(card).to_have_count(0, timeout=120_000)
        answer = wait_for(lambda: read_json(responses / "req-101.json"), 60, "the answer to request 101")
        assert answer["status"] == "approved", answer
        expect(page.get_by_text("request #101")).to_be_visible()
        expect(page.get_by_text("s3:ListAllMyBuckets → *")).to_be_visible()

        # A second one, with the tool's warning on it, denied.
        send_request(requests, "102", {
            "profile": profile, "reason": "Decrypt the build secrets",
            "statements": [{"Effect": "Allow", "Action": ["kms:Decrypt"], "Resource": "*"}]})
        card = page.get_by_test_id("permission-request").filter(has_text="Request #102")
        expect(card).to_be_visible(timeout=60_000)
        expect(card).to_contain_text("KMS action")
        card.get_by_role("button", name="Deny").click()
        expect(card).to_have_count(0, timeout=60_000)
        answer = wait_for(lambda: read_json(responses / "req-102.json"), 60, "the answer to request 102")
        assert answer["status"] == "denied", answer
        expect(page.get_by_text("✓ No pending requests")).to_be_visible()

        logged = [json.loads(line)["status"] for line in
                  server.layout.permission_log(session_id).read_text(encoding="utf-8").splitlines() if line.strip()]
        assert logged[:2] == ["approved", "denied"], logged

        # A host for the allowlist: its own card, approved for this session.
        send_request(requests, "103", {"type": "network", "reason": "Fetch the UI test's fixture",
                                       "hosts": ["example.org"]})
        card = page.get_by_test_id("permission-request").filter(has_text="Network request #103")
        expect(card).to_be_visible(timeout=60_000)
        expect(card).to_contain_text("egress allowlist")
        expect(card).to_contain_text("example.org")
        card.get_by_role("button", name="Approve (this session)").click()
        expect(card).to_have_count(0, timeout=60_000)
        answer = wait_for(lambda: read_json(responses / "req-103.json"), 60, "the answer to request 103")
        assert answer["status"] == "approved", answer

        # Clone mode: the agent commits on a branch of its copy and asks; the card shows the commit and
        # the diff, and its button moves that branch in the user's repository, nothing else. With no
        # editor the container is not started, so the test commits in the copy as the agent would.
        copy = server.layout.clones / f"{ws_hash}-{session_id}" / workspace.name
        agent_git = ["git", "-C", str(copy), "-c", "user.name=Agent", "-c", "user.email=agent@example.com"]
        subprocess.run([*agent_git, "checkout", "-q", "-b", "agent/ui-test"], check=True, timeout=60)
        (copy / "agent.txt").write_text("from the agent\n", encoding="utf-8")
        subprocess.run([*agent_git, "add", "agent.txt"], check=True, timeout=60)
        subprocess.run([*agent_git, "commit", "-q", "-m", "Add the UI test file"], check=True, timeout=60)
        commit = subprocess.run([*agent_git, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=60)
        send_request(requests, "104", {"type": "git-push", "branch": "agent/ui-test", "reason": "The UI test's change"})
        card = page.get_by_test_id("permission-request").filter(has_text="Push request #104")
        expect(card).to_be_visible(timeout=120_000)
        expect(card).to_contain_text("branch agent/ui-test → your repository")
        expect(card).to_contain_text("Add the UI test file")
        expect(card).to_contain_text("from the agent")
        card.get_by_role("button", name="Push agent/ui-test").click()
        expect(card).to_have_count(0, timeout=120_000)
        answer = wait_for(lambda: read_json(responses / "req-104.json"), 60, "the answer to request 104")
        assert answer["status"] == "approved", answer
        moved = subprocess.run(["git", "-C", str(workspace), "rev-parse", "refs/heads/agent/ui-test"],
                               capture_output=True, text=True, timeout=60).stdout.strip()
        assert moved == commit.stdout.strip().splitlines()[-1]
        assert not (workspace / "agent.txt").exists()  # the user's working tree is untouched
    finally:
        if session_id and server.session_status(session_id) in ("starting", "running"):
            server.api("DELETE", f"/sessions/{session_id}")
            wait_for(lambda: server.session_status(session_id) not in ("starting", "running", "stopping"), 180,
                     "the session to stop")
        if ws_hash:
            docker_cleanup(ws_hash)
            shutil.rmtree(server.layout.workspace_dir(ws_hash), ignore_errors=True)
        if session_id:  # keep the real ~/.cactus free of test sessions
            shutil.rmtree(server.layout.session_dir(session_id), ignore_errors=True)
        config.unlink(missing_ok=True)
