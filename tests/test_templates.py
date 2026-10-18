"""
Guards on the CloudFormation templates that a reader cannot be expected to
remember, and that no amount of reviewing the YAML would catch.
"""

from pathlib import Path

import pytest
import yaml


TEMPLATES = Path(__file__).resolve().parent.parent / "templates"
AGENT_ROLE = TEMPLATES / "cactus-agent-role.yaml"
ATHENA_AUDIT = TEMPLATES / "cactus-athena-audit.yaml"


class CfnLoader(yaml.SafeLoader):
    """yaml.safe_load, but tolerant of CloudFormation's short-form intrinsics."""


def _intrinsic(loader, tag_suffix, node):
    name = f"Fn::{tag_suffix}" if tag_suffix != "Ref" else "Ref"
    if isinstance(node, yaml.ScalarNode):
        return {name: loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {name: loader.construct_sequence(node, deep=True)}
    return {name: loader.construct_mapping(node, deep=True)}


CfnLoader.add_multi_constructor("!", _intrinsic)


def load(path):
    return yaml.load(path.read_text(encoding="utf-8"), Loader=CfnLoader)


def statements(template, remote=False):
    """
    The trust policy's statements; an optional one (`!If [Condition, statement,
    !Ref AWS::NoValue]`, the remote instances' role) as the statement it is
    when its condition holds. `remote=False` leaves those out.
    """
    role = template["Resources"]["CactusAgentRole"]["Properties"]
    found = []
    for item in role["AssumeRolePolicyDocument"]["Statement"]:
        if isinstance(item, dict) and "Fn::If" in item:
            if remote:
                found.append(item["Fn::If"][1])
        else:
            found.append(item)
    return found


def actions_of(statement):
    action = statement["Action"]
    return [action] if isinstance(action, str) else list(action)


def conditions_of(statement):
    """Every condition mapping a statement can end up with, !If branches included."""
    condition = statement.get("Condition")
    if condition is None:
        return []
    if isinstance(condition, dict) and "Fn::If" in condition:
        return [branch for branch in condition["Fn::If"][1:] if isinstance(branch, dict)]
    return [condition]


@pytest.fixture(scope="module")
def agent_role():
    return load(AGENT_ROLE)


class TestAgentRoleTrustPolicy:
    def test_set_source_identity_is_never_conditioned_on_the_role_session_name(self, agent_role):
        """
        The trap this template exists to avoid.

        `sts:RoleSessionName` is not in the request context when AWS authorises
        `sts:SetSourceIdentity` or `sts:TagSession`, so a StringLike on it
        evaluates to false and the statement silently stops granting them -
        while it keeps granting `sts:AssumeRole`, for which the key IS present.
        Merging these statements back together "to tidy up" would reintroduce an
        AccessDenied that looks like a missing permission and is not one.
        See docs/aws-setup.md.
        """
        for statement in statements(agent_role):
            granted = set(actions_of(statement))
            if not granted & {"sts:SetSourceIdentity", "sts:TagSession"}:
                continue
            for condition in conditions_of(statement):
                assert "sts:RoleSessionName" not in str(condition), (
                    f"statement {statement.get('Sid')!r} grants {sorted(granted)} under a "
                    "sts:RoleSessionName condition, which silently denies it"
                )

    def test_assume_role_still_constrains_the_session_name_and_the_principal(self, agent_role):
        """Splitting the statements must not have loosened the session itself."""
        [assume] = [s for s in statements(agent_role) if actions_of(s) == ["sts:AssumeRole"]]
        for condition in conditions_of(assume):
            assert "sts:RoleSessionName" in str(condition)
            assert "aws:PrincipalArn" in str(condition)

    def test_every_statement_constrains_the_principal(self, agent_role):
        """`Principal: root` delegates to the account, so the ArnLike is the real gate."""
        for statement in statements(agent_role):
            assert statement["Principal"] == {"AWS": {"Fn::Sub": "arn:aws:iam::${AWS::AccountId}:root"}}
            conditions = conditions_of(statement)
            assert conditions, f"statement {statement.get('Sid')!r} has no condition at all"
            for condition in conditions:
                assert "aws:PrincipalArn" in str(condition)

    def test_the_declared_source_identity_is_bound_to_the_caller_by_default(self, agent_role):
        """
        Requiring *a* source identity does not stop anyone declaring a
        colleague's. `aws:userid` of a role session is
        "<role unique id>:<session name>", and for an Identity Center session
        the session name is the SSO user name, so comparing it against the
        `${sts:SourceIdentity}` policy variable checks the claim against the
        caller. Measured: the caller's own name is accepted, someone else's and
        even a prefix of the caller's own are refused.
        """
        parameter = agent_role["Parameters"]["BindSourceIdentityToCaller"]
        assert parameter["Default"] == "true", "an unbound source identity is only a claim"

        [setter] = [s for s in statements(agent_role) if "sts:SetSourceIdentity" in actions_of(s)]
        bound, unbound = conditions_of(setter)
        assert bound["StringLike"]["aws:userid"] == "*:${sts:SourceIdentity}"
        assert "StringLike" not in unbound

    def test_the_binding_is_not_wrapped_in_sub(self, agent_role):
        """
        `${sts:SourceIdentity}` is an IAM policy variable, not a CloudFormation
        one. Inside !Sub, CloudFormation would try to resolve it at deploy time
        and fail - or worse, resolve it to something else.
        """
        [setter] = [s for s in statements(agent_role) if "sts:SetSourceIdentity" in actions_of(s)]
        for condition in conditions_of(setter):
            value = condition.get("StringLike", {}).get("aws:userid")
            assert not isinstance(value, dict), "aws:userid must be a literal string, never a !Sub"

    def test_source_identity_can_be_made_mandatory_and_is_not_by_default(self, agent_role):
        """
        Requiring one turns a degraded session into a failed one, so it is opt-in.
        """
        parameter = agent_role["Parameters"]["RequireSourceIdentity"]
        assert parameter["Default"] == "false"
        assert sorted(parameter["AllowedValues"]) == ["false", "true"]

        [assume] = [s for s in statements(agent_role) if actions_of(s) == ["sts:AssumeRole"]]
        branches = conditions_of(assume)
        assert len(branches) == 2, "the AssumeRole condition should have a with/without branch"
        required, plain = branches
        # YAML would read a bare `Null` key as the null value, so it must be quoted.
        assert required.get("Null") == {"sts:SourceIdentity": "false"}
        assert "Null" not in plain

    def test_the_role_cannot_outlive_a_chained_session(self, agent_role):
        assert agent_role["Resources"]["CactusAgentRole"]["Properties"]["MaxSessionDuration"] == 3600


class TestAgentRoleCeiling:
    """
    The users' permission set (on the host, not this role) gets iam:PutRolePolicy
    on this role to revoke sessions; that must never let them widen it.
    """

    def test_the_role_policy_is_also_the_permissions_boundary(self, agent_role):
        role = agent_role["Resources"]["CactusAgentRole"]["Properties"]
        ceiling = {"Fn::If": ["CustomCeiling", {"Ref": "CeilingPolicy"}, {"Ref": "RolePolicyArn"}]}
        assert role["PermissionsBoundary"] == ceiling
        assert role["ManagedPolicyArns"] == [ceiling]

    def test_a_ceiling_from_a_file_is_a_managed_policy_of_its_own(self, agent_role):
        """Only a managed policy can be a boundary; it is not attached through Roles, so it is the ceiling only."""
        ceiling = agent_role["Resources"]["CeilingPolicy"]
        assert ceiling["Type"] == "AWS::IAM::ManagedPolicy" and ceiling["Condition"] == "CustomCeiling"
        assert ceiling["Properties"]["PolicyDocument"] == {"Ref": "CeilingPolicyDocument"}
        assert "Roles" not in ceiling["Properties"]

    def test_the_escalation_denies_cannot_be_overwritten_with_put_role_policy(self, agent_role):
        """PutRolePolicy replaces an inline policy of the same name; a managed policy it cannot touch."""
        resources = agent_role["Resources"]
        assert not [n for n, r in resources.items() if r["Type"] == "AWS::IAM::Policy"]
        denies = {n: r for n, r in resources.items() if r["Type"] == "AWS::IAM::ManagedPolicy" and n != "CeilingPolicy"}
        assert set(denies) == {"DenyPrivilegeEscalationPolicy"}
        for resource in denies.values():
            properties = resource["Properties"]
            assert properties["Roles"] == [{"Ref": "CactusAgentRole"}]
            # One name per role, so several cactus roles fit in one account.
            assert "${RoleName}" in properties["ManagedPolicyName"]["Fn::Sub"]
            assert all(st["Effect"] == "Deny" for st in properties["PolicyDocument"]["Statement"])

    def test_the_role_denies_role_assumption_and_changes_to_itself_always(self, agent_role):
        """
        No escalation level on the role: the rest is per session, so PassRole
        stays possible. Changes to the role itself are denied on its ARN only,
        with the actions the session's own protection names (escalation.py).
        """
        from cactus.escalation import ROLE_POLICY_CHANGE_CHECKED, ROLE_PROTECTION_ACTIONS
        assert "EscalationGuardLevel" not in agent_role["Parameters"]
        policy = agent_role["Resources"]["DenyPrivilegeEscalationPolicy"]
        assert "Condition" not in policy
        assume, itself, policies = policy["Properties"]["PolicyDocument"]["Statement"]
        assert assume["Action"] == ["sts:AssumeRole*", "sts:AssumeRoot", "sts:GetFederationToken"]
        assert assume["Resource"] == "*"
        assert itself["Action"] == [a for a in ROLE_PROTECTION_ACTIONS if a != "iam:*PolicyVersion"]
        assert itself["Resource"] == {"Fn::GetAtt": "CactusAgentRole.Arn"}
        # New versions of this policy or of the ceiling would rewrite them; the policy is named as
        # role_policies_arn names it (escalation.py).
        assert policies["Action"] == ROLE_POLICY_CHANGE_CHECKED
        assert policies["Resource"] == [
            {"Fn::Sub": "arn:${AWS::Partition}:iam::${AWS::AccountId}:policy/${RoleName}-DenyPrivilegeEscalation"},
            {"Fn::If": ["CustomCeiling", {"Ref": "CeilingPolicy"}, {"Ref": "RolePolicyArn"}]}]
        assert policy["Properties"]["ManagedPolicyName"] == {"Fn::Sub": "${RoleName}-DenyPrivilegeEscalation"}

    def test_the_manual_role_denies_what_the_template_does(self, agent_role):
        """examples/manual-role is the same role without CloudFormation (docs/aws-setup.md)."""
        import json
        manual = json.loads((TEMPLATES.parent / "examples" / "manual-role" / "deny-privilege-escalation.json").read_text())
        template = agent_role["Resources"]["DenyPrivilegeEscalationPolicy"]["Properties"]["PolicyDocument"]
        assert [(st["Sid"], st["Action"]) for st in manual["Statement"]] == \
            [(st["Sid"], st["Action"]) for st in template["Statement"]]


class TestAthenaAuditTemplate:
    def test_the_table_carries_source_identity(self):
        """
        Without it the report cannot read the strongest evidence of who a
        session belonged to, and the query that selects it fails to compile.
        """
        template = load(ATHENA_AUDIT)
        columns = template["Resources"]["GlueTable"]["Properties"]["TableInput"]["StorageDescriptor"]["Columns"]
        [user_identity] = [c for c in columns if c["Name"] == "useridentity"]
        assert user_identity["Type"].count("sourceIdentity") == 2, (
            "useridentity needs sourceIdentity both at the top level (the AssumeRole call) "
            "and under sessionContext (the events the session then makes)"
        )

    def test_the_account_partition_is_injected_so_queries_must_filter_on_it(self):
        template = load(ATHENA_AUDIT)
        parameters = template["Resources"]["GlueTable"]["Properties"]["TableInput"]["Parameters"]
        assert parameters["projection.enabled"] == "true"
        assert parameters["projection.account_id.type"] == "injected"

    def test_the_stack_can_be_deleted_after_use_and_created_again_after_a_failure(self):
        """A workgroup that ran a query fails to delete without the option; a bucket kept by a failed create blocks the next."""
        resources = load(ATHENA_AUDIT)["Resources"]
        assert resources["AthenaWorkgroup"]["Properties"]["RecursiveDeleteOption"] is True
        assert resources["ResultsBucket"]["DeletionPolicy"] == "RetainExceptOnCreate"

    def test_query_results_expire(self):
        """They hold excerpts of CloudTrail records."""
        bucket = load(ATHENA_AUDIT)["Resources"]["ResultsBucket"]["Properties"]
        [rule] = bucket["LifecycleConfiguration"]["Rules"]
        assert rule["Status"] == "Enabled"


class TestRemoteTrust:
    """The role way of remote sessions: optional statements for the remote instances' role (docs/remote.md)."""

    def test_absent_unless_a_role_is_given(self, agent_role):
        raw = agent_role["Resources"]["CactusAgentRole"]["Properties"]["AssumeRolePolicyDocument"]["Statement"]
        optional = [item for item in raw if isinstance(item, dict) and "Fn::If" in item]
        assert len(optional) == 2
        assert all(item["Fn::If"][0] == "TrustsRemoteRole" and item["Fn::If"][2] == {"Ref": "AWS::NoValue"}
                   for item in optional)
        assert agent_role["Parameters"]["RemoteTrustedRoleArn"]["Default"] == ""

    def test_a_session_only_with_a_source_identity(self, agent_role):
        remote = [st for st in statements(agent_role, remote=True) if st.get("Sid", "").endswith("RemoteInstances")]
        assume = next(st for st in remote if st["Action"] == "sts:AssumeRole")
        assert assume["Principal"] == {"AWS": {"Ref": "RemoteTrustedRoleArn"}}
        assert assume["Condition"]["StringLike"] == {"sts:RoleSessionName": "session-*"}
        assert assume["Condition"]["Null"] == {"sts:SourceIdentity": "false"}
        identity = next(st for st in remote if st["Action"] == "sts:SetSourceIdentity")
        assert "Condition" not in identity  # never on RoleSessionName (see the test above)

    def test_the_instance_role_may_assume_only_the_cactus_role(self):
        host = load(AGENT_ROLE.parent / "cactus-remote-host.yaml")
        role = host["Resources"]["InstanceRole"]["Properties"]
        statement = role["Policies"][0]["PolicyDocument"]["Statement"][0]
        assert statement["Action"] == ["sts:AssumeRole", "sts:SetSourceIdentity"]
        assert statement["Resource"] == {"Ref": "CactusRoleArns"}  # cactus setup keeps the list (deploy_remote_host)
        assert host["Parameters"]["CactusRoleArns"]["Type"] == "CommaDelimitedList"
        assert role["RoleName"] == {"Ref": "RoleName"}  # the name --remote PROFILE=ROLE gives
        assert host["Resources"]["InstanceProfile"]["Properties"]["InstanceProfileName"] == {"Ref": "RoleName"}
        assert "Vpc" not in host["Resources"] and "SecurityGroup" not in host["Resources"]


class TestCompanionHosting:
    """templates/cactus-companion.yaml: the companion's page, private, read by CloudFront only."""

    def test_the_bucket_is_private_and_read_by_its_distribution_only(self):
        companion = load(AGENT_ROLE.parent / "cactus-companion.yaml")
        resources = companion["Resources"]
        bucket = resources["Bucket"]["Properties"]
        assert all(bucket["PublicAccessBlockConfiguration"].values())
        assert bucket["VersioningConfiguration"] == {"Status": "Enabled"}
        allow, tls, access_points = resources["BucketPolicy"]["Properties"]["PolicyDocument"]["Statement"]
        assert allow["Principal"] == {"Service": "cloudfront.amazonaws.com"} and allow["Action"] == "s3:GetObject"
        assert "AWS:SourceArn" in allow["Condition"]["StringEquals"]
        assert tls["Effect"] == "Deny" and tls["Condition"] == {"Bool": {"aws:SecureTransport": "false"}}
        # The sessions' denies name the bucket: no access point is a way around them.
        assert access_points["Effect"] == "Deny" and access_points["Action"] == "s3:*"
        assert access_points["Condition"] == {"Null": {"s3:DataAccessPointArn": "false"}}
        behavior = resources["Distribution"]["Properties"]["DistributionConfig"]["DefaultCacheBehavior"]
        assert behavior["ViewerProtocolPolicy"] == "https-only" and behavior["AllowedMethods"] == ["GET", "HEAD"]

    def test_its_header_policy_leaves_the_page_its_own(self):
        companion = load(AGENT_ROLE.parent / "cactus-companion.yaml")
        header = companion["Resources"]["Headers"]["Properties"]["ResponseHeadersPolicyConfig"][
            "SecurityHeadersConfig"]["ContentSecurityPolicy"]["ContentSecurityPolicy"]
        # The page's meta tag allows its inline script by hash: a script-src here would block it.
        assert "frame-ancestors" in header and "script-src" not in header and "default-src" not in header
