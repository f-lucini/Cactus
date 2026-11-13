"""
Cactus against an emulated AWS (Moto, see conftest.py): `cactus setup`
deploying its stacks, then a session on the role it made, from its start to
its stop, with the real boto3 calls in between.
"""

import json
from datetime import datetime, timezone

import boto3

from cactus import deploy
from cactus.config import Config

from .conftest import ACCOUNT, CALLER_ARN, REGION


class TestSetup:
    def test_the_role_stack_is_created_then_left_as_it_is(self, cactus_role, capsys):
        iam = boto3.client("iam")
        role = iam.get_role(RoleName="CactusAgentRole")["Role"]
        trust = role["AssumeRolePolicyDocument"]
        # Moto leaves a statement that AWS::NoValue drops as null, where IAM drops it.
        statements = {s["Sid"]: s for s in trust["Statement"] if s}
        # Only the deploying caller, and only sessions named the way cactus names them.
        assert statements["AllowAssumeFromSSO"]["Condition"]["ArnLike"]["aws:PrincipalArn"] == CALLER_ARN
        assert statements["AllowAssumeFromSSO"]["Condition"]["StringLike"]["sts:RoleSessionName"] == "session-*"
        assert "AllowSetSourceIdentity" in statements
        attached = [p["PolicyName"] for p in iam.list_attached_role_policies(RoleName="CactusAgentRole")["AttachedPolicies"]]
        assert "CactusAgentRole-DenyPrivilegeEscalation" in attached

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
    """A session on the deployed role: credentials delivered, renewed, revoked."""

    def test_start_renew_revoke(self, cactus_role, quiet_host, layout, workspace):
        from cactus.session import Session, load_metadata

        session = Session(Config(region=REGION), str(workspace), layout=layout, launch_ide=False, assume_yes=True)
        session.start()

        creds = json.loads((session.aws_dir / "default.json").read_text())
        meta = load_metadata(session.session_dir)
        assert meta.accounts == [ACCOUNT]
        assert meta.access_key_ids == [creds["AccessKeyId"]]
        # The credentials work: STS says who they are, the role's session named after the session.
        who = boto3.client("sts", aws_access_key_id=creds["AccessKeyId"], aws_secret_access_key=creds["SecretAccessKey"],
                           aws_session_token=creds["SessionToken"]).get_caller_identity()
        assert who["Arn"] == (f"arn:aws:sts::{ACCOUNT}:assumed-role/CactusAgentRole/"
                              f"session-{session.session_id.removeprefix('cactus-')}")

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

    def test_an_approved_request_gets_new_credentials_with_the_grant(self, cactus_role, quiet_host, layout, workspace):
        from cactus.session import Session, load_metadata

        from ..test_session import REQUEST, drop_request, perm_config, read_response

        config = perm_config()
        config.region = REGION
        session = Session(config, str(workspace), layout=layout, launch_ide=False, assume_yes=True)
        session.start()
        try:
            before = json.loads((session.aws_dir / "default.json").read_text())["AccessKeyId"]
            drop_request(session, "100", {**REQUEST, "profile": "default"})
            assert session.handle_requests(prompt_input=lambda _: "y") == 1
            assert read_response(session, "100")["status"] == "approved"
            after = json.loads((session.aws_dir / "default.json").read_text())["AccessKeyId"]
            assert after != before
            assert load_metadata(session.session_dir).session_policies["default"]["grants"] == ["Grant100"]
            assert "s3:PutObject" in session._states[0].params.inline_policy
        finally:
            session.stop()
