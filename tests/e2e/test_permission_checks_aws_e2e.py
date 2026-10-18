"""
End-to-end: what stands between an approved request and AWS, evaluated by
AWS itself: the escalation guard (IAM), IAM Access Analyzer's checks on a
request, and the revocation of a session's credentials.

One session through the Web UI's API (api_server.py), ReadOnlyAccess, the
escalation guard at `low`. The request checks run only when the analysis is
on (`analysis.auto_minutes`), which also turns on the AI review of each
request and schedules a report after the stop. Neither may reach a model
here: the analysis runs on `bedrock` with a profile that does not exist, so
the review fails before any call and says so next to the findings (it is
advice; its failure never blocks the request), and the scheduled report is
ended at teardown, before its delay is up.

AWS calls: sts:GetCallerIdentity and sts:AssumeRole; IAM Access Analyzer
ValidatePolicy (free) and CheckAccessNotGranted (billed per call, two calls)
on the host profile; from the container, iam:CreateAccessKey and
iam:ListAccessKeys on a user that does not exist (nothing can be created: the
first is refused, the second only reads), and EC2 describe calls. Revoking
the credentials writes an inline policy on the cactus role (revoke.py): that
scenario is `aws_write`, skipped unless CACTUS_E2E_AWS_WRITE=1, and its entry
is removed afterwards.

    CACTUS_E2E=1 pytest tests/e2e/test_permission_checks_aws_e2e.py -v -s
"""

import secrets

import pytest

from cactus.credentials import AWS_MOUNT
from cactus.session import load_metadata

from .api_server import READ_ONLY, allow, api_server, api_session, aws_write, granted, request_for
from .conftest import PROFILE, ROLE_NAME, new_workspace, wait_for

pytestmark = [pytest.mark.e2e, pytest.mark.aws]

# A user name that cannot exist: an escalation that got through would meet
# NoSuchEntity, never create anything.
NO_SUCH_USER = f"cactus-e2e-nonexistent-{secrets.token_hex(4)}"

CONFIG = """\
role_name: {role}
analysis:
  auto_minutes: 240
  engine: bedrock
  profile: cactus-e2e-no-such-profile
policy_validation:
  validate: true
  auto_fix: true
  check_access_not_granted: true
  critical_actions: [iam:PassRole, iam:CreateAccessKey]
"""


@pytest.fixture(scope="module")
def server(aws_env):
    with api_server() as server:
        yield server


@pytest.fixture(scope="module")
def session(aws_env, server, tmp_path_factory):
    workspace = new_workspace(tmp_path_factory, "e2e-checks")
    config = workspace.parent / "e2e-checks.yaml"
    config.write_text(CONFIG.format(role=ROLE_NAME))
    with api_session(server, aws_env, workspace) as session:
        session.start(permissions=[f"{PROFILE}={READ_ONLY}"], escalation_guard="low", ask_access=True,
                      config_path=str(config))
        yield session


class TestEscalationGuard:
    def test_an_approved_escalation_is_still_denied(self, session):
        """
        The user approves iam:CreateAccessKey; the guard's deny sits in the
        same session policy and wins. IAM says so: an explicit deny in a
        session policy, never NoSuchEntity (which would mean the call got
        through to the user lookup).
        """
        call = f"iam create-access-key --user-name {NO_SUCH_USER}"
        request_id, answer = session.grant([allow("iam:CreateAccessKey")], "approve")
        assert answer["status"] == "approved", answer

        inline = load_metadata(session.layout.session_dir(session.session_id)).session_policies[PROFILE]["inline"]
        sids = [statement["Sid"] for statement in inline["Statement"]]
        # After the grant: the guard's deny (and, in an account that runs remote instances, the denies that keep
        # the agent off them).
        assert f"Grant{request_id}" in sids and sids.index("CactusDenyLow") > sids.index(f"Grant{request_id}"), sids
        assert "iam:*AccessKey" in inline["Statement"][sids.index("CactusDenyLow")]["Action"]

        result = session.aws(PROFILE, call)
        assert result.returncode != 0
        assert "NoSuchEntity" not in result.stderr, f"the call got past authorisation:\n{result.stderr}"
        # With PowerUserAccess as the role's ceiling (the platform tests' role) IAM names the role's own
        # refusal instead; the guard's deny is then the one in the session policy checked above.
        assert "AccessDenied" in result.stderr and ("explicit deny in a session policy" in result.stderr
                                                    or "no identity-based policy allows" in result.stderr), result.stderr

    def test_an_iam_action_the_guard_does_not_list_is_not_denied_by_it(self, session):
        """
        The control: a read on the same user (allowed by ReadOnlyAccess) is
        not refused by the session's deny. With a role that allows it the
        answer is NoSuchEntity; with PowerUserAccess as the role's ceiling it
        is the role's own refusal, never an explicit deny.
        """
        result = session.aws(PROFILE, f"iam list-access-keys --user-name {NO_SUCH_USER}")
        assert result.returncode != 0
        assert "explicit deny" not in result.stderr, result.stderr
        assert "NoSuchEntity" in result.stderr or "AccessDenied" in result.stderr, result.stderr


class TestAccessAnalyzer:
    def test_a_broad_request_gets_the_real_findings(self, session):
        """
        iam:PassRole on every resource and an action that does not exist:
        ValidatePolicy's SECURITY_WARNING and ERROR, CheckAccessNotGranted's
        FAIL, and the fix (the invalid action removed), on the API's request
        object and its WebSocket event, then recorded with the answer.
        """
        statements = [allow("iam:PassRole"),
                      {"Effect": "Allow", "Action": ["ec2:DescribeVpcs", "ec2:DescribeNoSuchThing"], "Resource": "*"}]
        with session.server.events() as events:
            request_id = session.send(request_for(statements))
            event = events.wait("permission_analysis", lambda data: data.get("id") == request_id, timeout=240)
        analysis = event["data"]["analysis"]
        lines = analysis["lines"]
        assert analysis["status"] == "done" and analysis["clean"] is False, analysis
        assert any(line.startswith("SECURITY_WARNING PASS_ROLE_WITH_STAR_IN_RESOURCE") for line in lines), lines
        assert any(line.startswith("ERROR INVALID_ACTION") for line in lines), lines
        assert any(line.startswith("CheckAccessNotGranted: FAIL") for line in lines), lines
        # No model was asked: the review failed before any call, and says so.
        assert any(line.startswith("check could not run: AI review") for line in lines), lines
        assert analysis["fixed_statements"] == [
            granted(request_id, "iam:PassRole"),
            {"Sid": f"Grant{request_id}S1", "Effect": "Allow", "Action": ["ec2:DescribeVpcs"], "Resource": ["*"]},
        ]
        assert session.pending(request_id)["analysis"] == analysis  # what GET /permissions shows

        session.respond(request_id, "deny")
        assert session.answer_of(request_id)["status"] == "denied"
        check = session.log_entry(request_id)["policy_check"]
        assert {"INVALID_ACTION", "PASS_ROLE_WITH_STAR_IN_RESOURCE"} <= {f["issue_code"] for f in check["findings"]}
        assert check["access_check"]["passed"] is False


class TestRevoke:
    @aws_write
    def test_revoked_credentials_are_refused_by_aws(self, session):
        """
        Runs last. POST /revoke-credentials: the container loses its
        credential file at once, and the credentials it held are refused by
        AWS once IAM applies the role's new deny; no request is granted after.
        """
        region_call = "ec2 describe-regions"
        held = session.save_credentials(PROFILE)
        assert session.aws_saved(held, PROFILE, region_call).returncode == 0  # the control: they work now

        session.wrote_iam = True
        with session.server.events() as events:
            result = session.server.call("POST", f"/sessions/{session.session_id}/revoke-credentials")
            events.wait("credentials_revoked")
        assert result == {"warnings": []}, result  # a warning here: the host profile could not write the deny
        assert session.detail()["credentials_revoked"] is True
        assert not (session.aws_dir / f"{PROFILE}.json").exists()
        assert session.container.sh(f"test ! -e {AWS_MOUNT}/{PROFILE}.json && echo gone").stdout.strip() == "gone"
        assert session.aws(PROFILE, region_call).returncode != 0

        def refused() -> bool:
            answer = session.aws_saved(held, PROFILE, region_call)
            assert "ExpiredToken" not in answer.stderr, answer.stderr  # expiry would prove nothing
            return answer.returncode != 0 and ("UnauthorizedOperation" in answer.stderr or "AccessDenied" in answer.stderr)

        wait_for(refused, timeout=180, interval=10, what="IAM to refuse the revoked credentials")

        request_id = session.send(request_for([allow("ec2:CreateVpc")]))
        answer = session.answer_of(request_id)
        assert answer["status"] == "rejected" and "revoked" in answer["message"], answer
