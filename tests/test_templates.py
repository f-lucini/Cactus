"""
Guards on the CloudFormation templates that a reader cannot be expected to
remember, and that no amount of reviewing the YAML would catch.
"""

from pathlib import Path

import yaml


TEMPLATES = Path(__file__).resolve().parent.parent / "templates"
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
    return yaml.load(path.read_text(encoding="utf-8"), Loader=CfnLoader)  # CfnLoader is a SafeLoader  # nosec B506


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


class TestCompanionHosting:
    """templates/cactus-companion.yaml: the companion's page, private, read by CloudFront only."""

    def test_the_bucket_is_private_and_read_by_its_distribution_only(self):
        companion = load(TEMPLATES / "cactus-companion.yaml")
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
        companion = load(TEMPLATES / "cactus-companion.yaml")
        header = companion["Resources"]["Headers"]["Properties"]["ResponseHeadersPolicyConfig"][
            "SecurityHeadersConfig"]["ContentSecurityPolicy"]["ContentSecurityPolicy"]
        # The page's meta tag allows its inline script by hash: a script-src here would block it.
        assert "frame-ancestors" in header and "script-src" not in header and "default-src" not in header


class TestCactusRoleTemplate:
    """templates/cactus-agent-role.yaml: the optional cactus role (role_name, roles)."""

    def role(self):
        return load(TEMPLATES / "cactus-agent-role.yaml")["Resources"]

    def test_set_source_identity_has_a_statement_of_its_own(self):
        """sts:RoleSessionName is absent when AWS authorises SetSourceIdentity: a shared statement never grants it."""
        assume, source = self.role()["CactusAgentRole"]["Properties"]["AssumeRolePolicyDocument"]["Statement"]
        assert assume["Action"] == "sts:AssumeRole" and source["Action"] == "sts:SetSourceIdentity"
        assert "sts:RoleSessionName" not in str(source["Condition"])
        assert "'sts:RoleSessionName': 'session-*'" in str(assume["Condition"])  # what revoke.py matches

    def test_the_ceiling_is_also_the_boundary_and_the_role_cannot_change_itself(self):
        resources = self.role()
        properties = resources["CactusAgentRole"]["Properties"]
        assert properties["PermissionsBoundary"] == properties["ManagedPolicyArns"][0]
        statements = {s["Sid"]: s for s in resources["DenyPrivilegeEscalationPolicy"]["Properties"]["PolicyDocument"]["Statement"]}
        assert "sts:AssumeRole*" in statements["DenyAssumeRole"]["Action"]
        # As escalation.ASSUME_ROLE_ACTIONS: Sign-In's tokens would outlive the session and its revocation.
        assert "signin:Create*" in statements["DenyAssumeRole"]["Action"]
        assert "iam:*RolePolicy" in statements["DenyChangingThisRole"]["Action"]
