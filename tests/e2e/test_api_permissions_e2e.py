"""
End-to-end: permission requests answered through the Web UI's API, with AWS.

The real server (`cactus-ui`, api/) starts a session on a temporary workspace
with ReadOnlyAccess and the escalation guard at `low`, as the Web UI's Start
form would, without an editor; the container comes up with the Dev Containers
CLI (api_server.py). The agent asks with `cactus-perm` in the container, the
user answers with the calls the Web UI makes (and sees the request on the
WebSocket), and what the session may do is checked with the AWS CLI in the
container. The scenarios run in order on one workspace: the last ones stop
the session, start it again and stop it for good.

AWS calls: sts:GetCallerIdentity and sts:AssumeRole (again for every answer
that changes the session policy, and at the restart), iam:GetRolePolicy at
each start (tidying the role's revocations, allowed to fail), and from the
container EC2 calls with --dry-run only, which create nothing. Taking a grant
back also revokes the credentials issued before it, with an inline policy on
the cactus role (revoke.py): that scenario is `aws_write`, skipped unless
CACTUS_E2E_AWS_WRITE=1, and the entry it writes is removed afterwards.

    CACTUS_E2E=1 pytest tests/e2e/test_api_permissions_e2e.py -v -s

The first run builds the tools image; allow a few minutes.
"""

import json

import pytest

from cactus.session import load_metadata, session_role_name

from .api_server import (
    ALLOCATE_ADDRESS,
    CREATE_DHCP_OPTIONS,
    CREATE_INTERNET_GATEWAY,
    CREATE_KEY_PAIR,
    CREATE_VPC,
    READ_ONLY,
    allow,
    api_server,
    api_session,
    aws_write,
    granted,
    request_for,
)
from .conftest import PROFILE, ROLE_NAME, new_workspace, wait_for

pytestmark = [pytest.mark.e2e, pytest.mark.aws]


@pytest.fixture(scope="module")
def server(aws_env):
    with api_server() as server:
        yield server


@pytest.fixture(scope="module")
def session(aws_env, server, tmp_path_factory):
    """
    One session for the module, started through the API. Its own config file
    (no organization): the role, and no automatic report (CloudTrail delay, a
    model); requests are therefore not checked by Access Analyzer here
    (test_permission_checks_aws_e2e.py does that).
    """
    workspace = new_workspace(tmp_path_factory, "e2e-api")
    config = workspace.parent / "e2e-api.yaml"
    config.write_text(f"role_name: {ROLE_NAME}\nanalysis:\n  auto_minutes: 0\n")
    with api_session(server, aws_env, workspace) as session:
        session.start(permissions=[f"{PROFILE}={READ_ONLY}"], escalation_guard="low", ask_access=True,
                      config_path=str(config))
        yield session


class TestStartedThroughTheApi:
    def test_session_runs_with_the_requested_policy(self, session):
        detail = session.detail()
        assert detail["status"] == "running"
        assert detail["permissions"] == [f"{PROFILE}=ReadOnlyAccess"]
        assert [p["name"] for p in detail["profiles"]] == [PROFILE]
        assert detail["profiles"][0]["role_arn"].endswith(f":role/{ROLE_NAME}")
        assert detail["credentials"][PROFILE]["status"] == "active"
        assert detail["start_options"]["escalation_guard"] == "low"
        assert detail["pending_permissions"] == [] and detail["granted_permissions"] == []
        listed = {s["session_id"]: s for s in session.server.call("GET", "/sessions")}
        assert listed[session.session_id]["status"] == "running"

    def test_identity_is_the_session_role(self, session):
        identity = session.identity(PROFILE)
        assert identity["Arn"].endswith(f":assumed-role/{ROLE_NAME}/{session_role_name(session.session_id)}")

    def test_a_call_outside_the_policy_is_refused(self, session):
        assert session.dry_run(PROFILE, CREATE_VPC) == "refused"


class TestAnsweredThroughTheApi:
    def test_a_request_is_listed_broadcast_and_denied(self, session):
        """The request reaches the list and the WebSocket; a deny through the API reaches `cactus-perm wait`."""
        with session.server.events() as events:
            request_id = session.send(request_for([allow("ec2:CreateVpc")]))
            event = events.wait("permission_request", lambda data: data.get("id") == request_id)
            assert event["session_id"] == session.session_id
            assert event["data"]["statements"] == [granted(request_id, "ec2:CreateVpc")]

            info = session.pending(request_id)
            assert info["profile"] == PROFILE and info["reason"].startswith("cactus e2e")
            assert info["analysis"] == {"status": "off"}  # no analysis configured
            assert "statement 1: Resource * without a condition" in info["warnings"]
            listed = {s["session_id"]: s for s in session.server.call("GET", "/sessions")}
            assert listed[session.session_id]["has_pending_permissions"]

            session.respond(request_id, "deny")
            events.wait("permission_responded",
                        lambda data: data.get("request_id") == request_id and data.get("action") == "deny")

        answer = session.answer_of(request_id)
        assert answer["status"] == "denied" and answer["message"].startswith("denied by the user"), answer
        assert session.detail()["pending_permissions"] == []
        assert session.dry_run(PROFILE, CREATE_VPC) == "refused"
        entry = session.log_entry(request_id)
        assert entry["status"] == "denied" and entry["answer"] == "deny"

    def test_approval_delivers_credentials_that_can(self, session):
        before = session.key_on_host(PROFILE)
        with session.server.events() as events:
            request_id, answer = session.grant([allow("ec2:CreateVpc")], "approve")
            events.wait("credentials_renewed", lambda data: data.get("profile") == PROFILE)
        assert answer["status"] == "approved", answer
        assert answer["message"].startswith(f"approved for this session (profile {PROFILE})")
        assert answer["edited"] is False

        after = session.key_on_host(PROFILE)
        assert after != before  # the role was assumed again, with the grant in the session policy
        wait_for(lambda: session.key_inside(PROFILE) == after, timeout=30, what="the new key in the container")
        assert session.dry_run(PROFILE, CREATE_VPC) == "allowed"

        grant = session.granted_permissions()[request_id]
        assert grant["scope"] == "session" and grant["statements"] == [granted(request_id, "ec2:CreateVpc")]
        meta = load_metadata(session.layout.session_dir(session.session_id))
        assert f"Grant{request_id}" in meta.session_policies[PROFILE]["grants"]

    def test_edited_statements_are_what_is_granted(self, session):
        """The user grants something else than asked: the agent is told, and only the edit applies."""
        request_id, answer = session.grant([allow("ec2:CreateInternetGateway")], "approve",
                                           edited=[allow("ec2:CreateKeyPair")])
        assert answer["status"] == "approved" and answer["edited"] is True, answer
        assert answer["statements"] == [granted(request_id, "ec2:CreateKeyPair")]
        assert "ec2:CreateKeyPair" in answer["diff"] and "ec2:CreateInternetGateway" in answer["diff"]

        assert session.dry_run(PROFILE, CREATE_INTERNET_GATEWAY) == "refused"
        assert session.dry_run(PROFILE, CREATE_KEY_PAIR) == "allowed"
        assert session.granted_permissions()[request_id]["statements"] == [granted(request_id, "ec2:CreateKeyPair")]
        entry = session.log_entry(request_id)
        assert entry["edited"] and entry["changed_by"] == "user"
        assert entry["request"]["statements"] == [granted(request_id, "ec2:CreateInternetGateway")]

    @aws_write
    def test_taking_a_grant_back_narrows_the_credentials(self, session):
        """
        DELETE /grants/{id}: new credentials without it at once, and the ones
        issued before it are revoked in AWS (a deny on the role, which IAM
        applies within a minute or two).
        """
        request_id, answer = session.grant([allow("ec2:CreateDhcpOptions")], "approve")
        assert answer["status"] == "approved", answer
        assert session.dry_run(PROFILE, CREATE_DHCP_OPTIONS) == "allowed"
        earlier = session.save_credentials(PROFILE)

        session.wrote_iam = True
        result = session.server.call("DELETE", f"/sessions/{session.session_id}/grants/{request_id}")
        assert result == {"warnings": []}, result  # a warning here: the host profile could not write the deny
        assert request_id not in session.granted_permissions()
        wait_for(lambda: session.key_inside(PROFILE) == session.key_on_host(PROFILE), timeout=30,
                 what="the new key in the container")
        assert session.dry_run(PROFILE, CREATE_DHCP_OPTIONS) == "refused"

        wait_for(lambda: session.dry_run(PROFILE, CREATE_DHCP_OPTIONS, saved=earlier) == "refused",
                 timeout=180, interval=10, what="IAM to refuse the credentials issued before the grant was taken back")
        assert session.log_entry(request_id)["status"] == "revoked"


class TestAlwaysAndRestart:
    def test_always_saves_the_grant_for_the_workspace(self, session):
        request_id, answer = session.grant([allow("ec2:AllocateAddress")], "always")
        assert answer["status"] == "approved", answer
        assert "every future session on this workspace" in answer["message"]
        assert session.dry_run(PROFILE, ALLOCATE_ADDRESS) == "allowed"
        assert session.granted_permissions()[request_id]["scope"] == "workspace"
        saved = session.grants_file(PROFILE)
        assert granted(request_id, "ec2:AllocateAddress") in json.loads(saved.read_text())["Statement"]

    def test_stop_removes_the_container_and_keeps_the_saved_grant(self, session):
        stopped = session.session_id
        detail = session.stop()
        assert detail["status"] == "stopped" and detail["error"] is None, detail
        session.assert_torn_down(stopped)
        assert session.grants_file(PROFILE).is_file()

    def test_restart_brings_back_the_saved_grant_only(self, session):
        before = session.session_id
        answer = session.restart()
        assert answer["restarted_from"] == before and answer["reconstructed"] is False
        assert session.session_id != before
        detail = session.detail()
        assert detail["start_options"]["escalation_guard"] == "low"
        assert detail["permissions"] == [f"{PROFILE}=ReadOnlyAccess"]

        saved = session.granted_permissions()[f"saved-{PROFILE}"]
        assert saved["scope"] == "workspace"
        assert [st["Action"] for st in saved["statements"]] == [["ec2:AllocateAddress"]]
        assert session.dry_run(PROFILE, ALLOCATE_ADDRESS) == "allowed"
        assert session.dry_run(PROFILE, CREATE_VPC) == "refused"  # approved for the earlier session only

    def test_delete_stops_the_session_and_removes_the_container(self, session):
        """Runs last: after this the module's sessions are gone."""
        session_id = session.session_id
        detail = session.stop()
        assert detail["status"] == "stopped" and detail["error"] is None, detail
        assert detail["end_time"]
        session.assert_torn_down(session_id)
        session.server.call("DELETE", f"/sessions/{session_id}", expect=(404,))  # nothing left to stop
        meta = load_metadata(session.layout.session_dir(session_id))
        assert meta.end_time is not None
        assert meta.roles[PROFILE].endswith(f":role/{ROLE_NAME}")
