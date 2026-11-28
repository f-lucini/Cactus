"""
Cactus against AWS Emulator (see conftest.py): `cactus setup` deploying its
Athena stack, then sessions from their start to their stop, with the real
boto3 calls in between.

Sessions scope the profile's own credentials with sts:GetScopedCredentials.
The emulator's caller is an IAM user, so a session scopes a session token of
its keys (sts:GetSessionToken), as it does for any IAM user. Older AWS
Emulator releases do not implement GetScopedCredentials (1.0.545: "unknown
action"; 1.0.815 does): the session tests ask the emulator first and are
skipped, saying so, on those.

The emulator applies the session's policies to its calls, which these tests
use to see a grant take effect; it does not promise to evaluate them as AWS
does, so a passing test here is no proof of a security property.
"""

import json
from datetime import datetime, timezone

import boto3
import pytest
from botocore.exceptions import ClientError

from cactus import deploy
from cactus.config import Config

from .conftest import ACCOUNT, CALLER_ARN, REGION


def agent_session(session) -> boto3.Session:
    """What the agent in the container signs with: the session's credential file."""
    creds = json.loads((session.aws_dir / "default.json").read_text())
    return boto3.Session(aws_access_key_id=creds["AccessKeyId"], aws_secret_access_key=creds["SecretAccessKey"],
                         aws_session_token=creds["SessionToken"], region_name=REGION)


def denied(call) -> bool:
    try:
        call()
    except ClientError as e:
        return e.response["Error"]["Code"] in ("AccessDenied", "AccessDeniedException")
    return False


def start(config, workspace, layout):
    from cactus.session import Session

    session = Session(config, str(workspace), layout=layout, launch_ide=False, assume_yes=True)
    session.start()
    return session


@pytest.fixture
def scoping(emulated_aws):
    """The emulator, if it implements sts:GetScopedCredentials; else the test is skipped, saying which version."""
    token = boto3.client("sts", region_name=REGION).get_session_token(DurationSeconds=900)["Credentials"]
    sts = boto3.client("sts", region_name=REGION, aws_access_key_id=token["AccessKeyId"],
                       aws_secret_access_key=token["SecretAccessKey"], aws_session_token=token["SessionToken"])
    try:
        sts.get_scoped_credentials(DurationSeconds=300)
    except ClientError as e:
        if e.response["Error"]["Code"] in ("InvalidAction", "UnknownOperationException", "NotImplemented"):
            pytest.skip(f"this AWS Emulator does not implement sts:GetScopedCredentials yet ({e})")
        raise
    return emulated_aws


class TestSetup:
    PLAN = {"profile": "default", "region": REGION,
            "athena": {"profile": "default", "cloudtrail_bucket": "acme-org-trail", "organization_id": "o-abcdefghij"}}

    def test_the_athena_stack_is_created_then_left_as_it_is(self, emulated_aws, capsys):
        plan = deploy.parse_setup(self.PLAN)
        deploy.deploy(plan, boto3.Session, sleep=lambda _seconds: None)
        stack = boto3.client("cloudformation", region_name=REGION).describe_stacks(
            StackName=plan.athena.stack_name)["Stacks"][0]
        assert stack["StackStatus"] in ("CREATE_COMPLETE", "UPDATE_COMPLETE"), stack["StackStatus"]
        capsys.readouterr()
        deploy.deploy(plan, boto3.Session, sleep=lambda _seconds: None)  # setup run again
        assert "already up to date" in capsys.readouterr().out


class TestSession:
    """Sessions on the IAM user's own credentials: delivered, held to their policy, renewed, widened, revoked."""

    def test_start_renew_revoke(self, scoping, quiet_host, layout, workspace):
        from cactus.session import load_metadata

        session = start(Config(region=REGION), workspace, layout)
        creds = json.loads((session.aws_dir / "default.json").read_text())
        meta = load_metadata(session.session_dir)
        assert meta.accounts == [ACCOUNT] and meta.caller_arns["default"] == CALLER_ARN
        assert meta.access_key_ids == [creds["AccessKeyId"]]
        assert session._states[0].iam_user  # scoped from a session token of the keys
        agent = agent_session(session)
        assert agent.client("sts").get_caller_identity()["Arn"] == CALLER_ARN  # the same identity, scoped
        # The session policy (`readonly`), not the user's wider permissions.
        agent.client("s3").list_buckets()
        assert denied(lambda: agent.client("s3").create_bucket(Bucket="acme-not-allowed"))

        # Renewal, the rotator's tick driven by hand: new keys, recorded, in the same file.
        session._states[0].credentials.expiration = datetime.now(timezone.utc)
        session._renew_credentials()
        renewed = json.loads((session.aws_dir / "default.json").read_text())
        assert renewed["AccessKeyId"] != creds["AccessKeyId"]
        assert load_metadata(session.session_dir).access_key_ids == [creds["AccessKeyId"], renewed["AccessKeyId"]]

        # Revoke (the phone's, the budget's enforce): the files go; what was issued lapses by itself.
        session.revoke_credentials()
        assert not (session.aws_dir / "default.json").exists()
        session.stop()

    def test_an_approved_request_widens_the_session(self, scoping, quiet_host, layout, workspace):
        from cactus.session import load_metadata

        from ..test_session import REQUEST, drop_request, perm_config, read_response

        boto3.client("s3", region_name=REGION).create_bucket(Bucket="bucket")
        config = perm_config()
        config.region = REGION
        session = start(config, workspace, layout)
        try:
            put = lambda: agent_session(session).client("s3").put_object(  # noqa: E731
                Bucket="bucket", Key="reports/r.json", Body=b"{}")
            assert denied(put)
            drop_request(session, "100", {**REQUEST, "profile": "default"})
            assert session.handle_requests(prompt_input=lambda _: "y") == 1
            assert read_response(session, "100")["status"] == "approved"
            assert load_metadata(session.session_dir).session_policies["default"]["grants"] == ["Grant100"]
            put()  # the new credentials carry the grant
            assert denied(lambda: agent_session(session).client("s3").put_object(
                Bucket="bucket", Key="elsewhere.json", Body=b"{}"))  # and only it
        finally:
            session.stop()

    def test_a_scan_finds_the_session_s_calls_in_cloudtrail(self, scoping, quiet_host, layout, workspace):
        """What `cactus scan` reads: the session's own write calls (refused ones too), by its keys, nobody else's."""
        from cactus.report import collect_cloudtrail
        from cactus.session import load_metadata

        # The emulator's CloudTrail records IAM, STS and CloudFormation calls (not S3's): an AssumeRole, refused by
        # the session's own deny (sts:AssumeRo*). Not IAM: the session token of an IAM user's keys, without MFA,
        # cannot call IAM at all (InvalidClientTokenId, as on AWS), so such a call never reaches the policy; and the
        # emulator does not hold CloudFormation calls to session policies.
        session = start(Config(region=REGION), workspace, layout)
        try:
            assert denied(lambda: agent_session(session).client("sts").assume_role(
                RoleArn=f"arn:aws:iam::{ACCOUNT}:role/acme-agent-tried", RoleSessionName="acme-agent-tried"))
            boto3.client("iam").create_user(UserName="acme-someone-else")  # the host's own keys: not the session
        finally:
            session.stop()

        meta = load_metadata(session.session_dir)
        events, warnings, _window = collect_cloudtrail(meta, sleep=lambda _s: None)
        texts = [json.dumps(e, default=str) for e in events]
        found = [e for e, text in zip(events, texts, strict=True) if e["name"] == "AssumeRole" and "acme-agent-tried" in text]
        if not found:
            pytest.fail(f"the session's refused AssumeRole is not in the scan: {texts} {warnings}")
        assert found[0]["error_code"] == "AccessDenied" and found[0]["access_key_id"] in meta.access_key_ids
        assert not any("acme-someone-else" in text for text in texts)
