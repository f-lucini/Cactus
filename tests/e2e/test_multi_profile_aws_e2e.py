"""
End-to-end: one session with two host profiles, through the Web UI's API.

The second profile is the e2e profile under another name: its sections of
the AWS config and shared credentials files are copied into temporary files
the server is pointed at (AWS_CONFIG_FILE, AWS_SHARED_CREDENTIALS_FILE), so
~/.aws is never edited and any kind of profile works (SSO, a role, keys with
a session token). Both are in the same account and assume the same role;
`default_profile` names the second one.

AWS calls: sts:GetCallerIdentity and sts:AssumeRole for each profile,
iam:GetPolicy and iam:GetPolicyVersion (the start's escalation check,
read-only, allowed to fail), iam:GetRolePolicy (tidying revocations, allowed
to fail), and from the container EC2 calls with --dry-run, which create
nothing.

    CACTUS_E2E=1 pytest tests/e2e/test_multi_profile_aws_e2e.py -v -s
"""

import json
from pathlib import Path

import pytest

from cactus.credentials import AWS_MOUNT
from cactus.session import load_metadata, session_role_name

from .api_server import CREATE_VPC, READ_ONLY, allow, api_server, api_session, profile_copy, request_for
from .conftest import PROFILE, ROLE_NAME, new_workspace

pytestmark = [pytest.mark.e2e, pytest.mark.aws]

SECOND = f"{PROFILE}-second"


@pytest.fixture(scope="module")
def server(aws_env, tmp_path_factory):
    if PROFILE == "default":
        pytest.skip("needs a named profile in CACTUS_E2E_PROFILE: `default` is the container's alias for "
                    "default_profile here")
    files = profile_copy(tmp_path_factory.mktemp("aws-files"), SECOND)
    try:
        with api_server(files) as server:
            yield server
    finally:
        for path in files.values():  # a copy of the profile, maybe with a session token in it
            Path(path).unlink(missing_ok=True)


@pytest.fixture(scope="module")
def session(aws_env, server, tmp_path_factory):
    workspace = new_workspace(tmp_path_factory, "e2e-profiles")
    config = workspace.parent / "e2e-profiles.yaml"
    config.write_text(f"role_name: {ROLE_NAME}\ndefault_profile: {SECOND}\nanalysis:\n  auto_minutes: 0\n")
    with api_session(server, aws_env, workspace) as session:
        session.start(permissions=[f"{PROFILE}={READ_ONLY}", f"{SECOND}={READ_ONLY}"], ask_access=True,
                      config_path=str(config))
        yield session


class TestTwoProfiles:
    def test_both_profiles_are_delivered(self, session):
        detail = session.detail()
        assert [p["name"] for p in detail["profiles"]] == [PROFILE, SECOND]
        assert detail["permissions"] == [f"{PROFILE}=ReadOnlyAccess", f"{SECOND}=ReadOnlyAccess"]
        assert set(detail["credentials"]) == {PROFILE, SECOND}
        files = {"config", f"{PROFILE}.json", f"{SECOND}.json"}
        assert {p.name for p in session.aws_dir.iterdir()} == files
        assert set(session.container.sh(f"ls -A {AWS_MOUNT}").stdout.split()) == files
        assert set(session.container.sh("aws configure list-profiles").stdout.split()) == {"default", PROFILE, SECOND}

    def test_each_profile_is_the_session_role(self, session):
        account = session.detail()["profiles"][0]["account_id"]
        for profile in (PROFILE, SECOND):
            identity = session.identity(profile)
            assert identity["Account"] == account
            assert identity["Arn"].endswith(f":assumed-role/{ROLE_NAME}/{session_role_name(session.session_id)}")
        # Each profile has credentials of its own, the ones the host delivered.
        assert session.key_on_host(PROFILE) != session.key_on_host(SECOND)
        for profile in (PROFILE, SECOND):
            assert session.key_inside(profile) == session.key_on_host(profile)

    def test_the_default_profile_is_the_configured_one(self, session):
        exported = json.loads(session.container.sh("aws configure export-credentials --format process").stdout)
        assert exported["AccessKeyId"] == session.key_on_host(SECOND)

    def test_a_grant_widens_only_its_profile(self, session):
        first, second = session.key_on_host(PROFILE), session.key_on_host(SECOND)
        request_id, answer = session.grant([allow("ec2:CreateVpc")], "approve", profile=SECOND)
        assert answer["status"] == "approved" and f"(profile {SECOND})" in answer["message"], answer
        assert session.key_on_host(PROFILE) == first and session.key_on_host(SECOND) != second
        assert session.dry_run(SECOND, CREATE_VPC) == "allowed"
        assert session.dry_run(PROFILE, CREATE_VPC) == "refused"
        assert session.granted_permissions()[request_id]["profile"] == SECOND

    def test_a_request_must_name_its_profile(self, session):
        """With two profiles there is no implicit one: the request goes back to the agent, nothing is asked."""
        request_id = session.send(request_for([allow("ec2:CreateVpc")]))  # no "profile"
        answer = session.answer_of(request_id)
        assert answer["status"] == "rejected", answer
        assert "'profile' must be one of the session profiles" in answer["message"]

    def test_stop_ends_both(self, session):
        """Runs last."""
        session_id = session.session_id
        detail = session.stop()
        assert detail["status"] == "stopped" and detail["error"] is None, detail
        session.assert_torn_down(session_id)
        meta = load_metadata(session.layout.session_dir(session_id))
        assert set(meta.roles) == {PROFILE, SECOND}
        assert all(arn.endswith(f":role/{ROLE_NAME}") for arn in meta.roles.values())
        assert set(meta.access_keys) == {PROFILE, SECOND}
