"""
Cactus against AWS Emulator (see conftest.py): `cactus setup` deploying its
stacks, then sessions on the role it made, from their start to their stop,
with the real boto3 calls in between.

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


class TestSetup:
    def test_the_role_stack_is_created_then_left_as_it_is(self, cactus_role, capsys):
        iam = boto3.client("iam")
        role = iam.get_role(RoleName="CactusAgentRole")["Role"]
        statements = {s["Sid"]: s for s in role["AssumeRolePolicyDocument"]["Statement"]}
        # Only the deploying caller, and only sessions named the way cactus names them.
        assert statements["AllowAssumeFromSSO"]["Condition"]["ArnLike"]["aws:PrincipalArn"] == CALLER_ARN
        assert statements["AllowAssumeFromSSO"]["Condition"]["StringLike"]["sts:RoleSessionName"] == "session-*"
        assert "AllowSetSourceIdentity" in statements
        attached = {p["PolicyName"] for p in iam.list_attached_role_policies(RoleName="CactusAgentRole")["AttachedPolicies"]}
        assert attached == {"CactusAgentRole-DenyPrivilegeEscalation", "PowerUserAccess"}  # the ceiling, and the guard

        deploy.deploy(cactus_role, boto3.Session, sleep=lambda _seconds: None)  # setup run again
        assert "cactus-CactusAgentRole: already up to date." in capsys.readouterr().out

    def test_setup_finds_what_it_deployed(self, cactus_role):
        found, notes = deploy.find_roles(boto3.Session(profile_name="default"), "default")
        assert [(r.kind, r.name, r.role) for r in found] == [("stack", "cactus-CactusAgentRole", "CactusAgentRole")]
        assert notes == []

    def test_remote_sessions_role_way_comes_first_and_is_trusted(self, emulated_aws):
        plan, _notes = deploy.plan_from_flags(boto3.Session, permission="default=arn:aws:iam::aws:policy/ReadOnlyAccess",
                                              trust=CALLER_ARN, remote="remote")
        deploy.deploy(plan, boto3.Session, sleep=lambda _seconds: None)
        outputs = deploy.remote_host_outputs(boto3.client("cloudformation"))
        assert outputs["InstanceRoleArn"].endswith(":role/CactusRemoteHost")
        trust = boto3.client("iam").get_role(RoleName="CactusAgentRole")["Role"]["AssumeRolePolicyDocument"]
        assert outputs["InstanceRoleArn"] in json.dumps(trust)


class TestSession:
    """Sessions on the deployed role: credentials delivered, held to their policy, renewed, widened, revoked."""

    def test_start_renew_revoke(self, cactus_role, quiet_host, layout, workspace):
        from cactus.session import load_metadata

        session = start(Config(region=REGION), workspace, layout)
        creds = json.loads((session.aws_dir / "default.json").read_text())
        meta = load_metadata(session.session_dir)
        assert meta.accounts == [ACCOUNT]
        assert meta.access_key_ids == [creds["AccessKeyId"]]
        # An IAM user's aws:userid has no ":name" for the trust's SetSourceIdentity condition: refused, as on AWS,
        # and the session goes on without a source identity instead of failing.
        assert not meta.source_identities.get("default")
        agent = agent_session(session)
        assert agent.client("sts").get_caller_identity()["Arn"] == (
            f"arn:aws:sts::{ACCOUNT}:assumed-role/CactusAgentRole/session-{session.session_id.removeprefix('cactus-')}")
        # The session policy (ReadOnlyAccess), not the role's wider ceiling.
        agent.client("s3").list_buckets()
        assert denied(lambda: agent.client("s3").create_bucket(Bucket="acme-not-allowed"))

        # Renewal, the rotator's tick driven by hand: new keys, recorded, in the same file.
        session._states[0].credentials.expiration = datetime.now(timezone.utc)
        session._renew_credentials()
        renewed = json.loads((session.aws_dir / "default.json").read_text())
        assert renewed["AccessKeyId"] != creds["AccessKeyId"]
        assert load_metadata(session.session_dir).access_key_ids == [creds["AccessKeyId"], renewed["AccessKeyId"]]

        # Revoke (the phone's, the budget's enforce): the files go, and the role denies what was issued so far.
        assert session.revoke_credentials() == []
        assert not (session.aws_dir / "default.json").exists()
        session.stop()
        iam = boto3.client("iam")
        names = iam.list_role_policies(RoleName="CactusAgentRole")["PolicyNames"]
        documents = [iam.get_role_policy(RoleName="CactusAgentRole", PolicyName=n)["PolicyDocument"] for n in names]
        assert any("aws:TokenIssueTime" in json.dumps(d) for d in documents), documents

    def test_an_approved_request_widens_the_session(self, cactus_role, quiet_host, layout, workspace):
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

    def test_a_scan_finds_the_session_s_calls_in_cloudtrail(self, cactus_role, quiet_host, layout, workspace):
        """What `cactus scan` reads: the session's own write calls (refused ones too), by its keys, nobody else's."""
        from cactus.report import collect_cloudtrail
        from cactus.session import load_metadata

        # The emulator's CloudTrail records IAM, STS and CloudFormation calls (not S3's): an IAM write, refused.
        session = start(Config(region=REGION), workspace, layout)
        try:
            assert denied(lambda: agent_session(session).client("iam").create_user(UserName="acme-agent-tried"))
            boto3.client("iam").create_user(UserName="acme-someone-else")  # the host's own keys: not the session
        finally:
            session.stop()

        events, warnings, _window = collect_cloudtrail(load_metadata(session.session_dir), sleep=lambda _s: None)
        texts = [json.dumps(e, default=str) for e in events]
        found = [e for e, text in zip(events, texts, strict=True) if e["name"] == "CreateUser" and "acme-agent-tried" in text]
        if not found:
            pytest.fail(f"the session's refused CreateUser is not in the scan: {texts} {warnings}")
        assert found[0]["error_code"] == "AccessDenied" and found[0]["is_session_event"]
        assert found[0]["session_name"] == f"session-{session.session_id.removeprefix('cactus-')}"
        assert not any("acme-someone-else" in text for text in texts)
