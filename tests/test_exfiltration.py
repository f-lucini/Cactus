"""Exfiltration guard: the denies against moving data out of an account through AWS."""

import fnmatch
import json
import re

import pytest

from cactus.escalation import DENY_SID_PREFIX, deny_chars, guard_level, inline_deny_statements, reserved_sid
from cactus.exfiltration import (
    EXFILTRATION_SID_PREFIX,
    exfiltration_cost,
    exfiltration_costs,
    exfiltration_deny,
    exfiltration_level,
    has_exfiltration_deny,
)
from cactus.policies import INLINE_POLICY_MAX_CHARS, ResolvedPolicy, describe_inline, guard_layers

ACCOUNT = "123456789012"


def actions(statement):
    value = statement["Action"]
    return [value] if isinstance(value, str) else value


def denied(action, account=ACCOUNT):
    """The statements whose Action pattern matches `action` (IAM matching ignores case), by their part's name."""
    names = [f"{EXFILTRATION_SID_PREFIX}{n}" for n in ("Write", "Share", "Fn")]
    return [names[i] for i, s in enumerate(exfiltration_deny(account))
            if any(fnmatch.fnmatchcase(action.lower(), p.lower()) for p in actions(s))]


class TestStatements:
    def test_valid_deny_statements_in_the_reserved_namespace(self):
        statements = json.loads(json.dumps(exfiltration_deny(ACCOUNT)))
        # Only the first names the guard: Sids cost characters of the shared layers.
        assert [s.get("Sid") for s in statements] == [f"{EXFILTRATION_SID_PREFIX}Write", None, None]
        assert reserved_sid(statements[0]["Sid"]) and statements[0]["Sid"].startswith(DENY_SID_PREFIX)
        for statement in statements:
            assert statement["Effect"] == "Deny" and statement["Resource"] == "*"
            for action in actions(statement):
                assert re.fullmatch(r"[a-z0-9-]+:[A-Za-z*]+", action), action
        # The guard layer takes them as they are.
        guard_layers(statements)

    def test_writes_are_denied_outside_the_profiles_own_account(self):
        write = exfiltration_deny("210987654321")[0]
        assert write["Condition"] == {"StringNotEquals": {"aws:ResourceAccount": "210987654321"}}
        assert ACCOUNT not in json.dumps(exfiltration_deny("210987654321"))

    def test_org_also_lets_writes_through_within_the_callers_organization(self):
        """Both keys in one operator, so ANDed: denied only outside the account and outside the organization."""
        write = exfiltration_deny("210987654321", "org")[0]
        assert write["Condition"] == {"StringNotEquals": {"aws:ResourceAccount": "210987654321",
                                                          "aws:ResourceOrgID": "${aws:PrincipalOrgID}"}}
        # Sharing and Lambda permissions: the same at both levels.
        assert exfiltration_deny(ACCOUNT, "org")[1:] == exfiltration_deny(ACCOUNT, "account")[1:]

    def test_off_and_unknown_levels(self):
        assert exfiltration_deny(ACCOUNT, "off") == []
        with pytest.raises(ValueError, match="off, org, account"):
            exfiltration_deny(ACCOUNT, "on")

    def test_lambda_permissions_stay_open_to_aws_services(self):
        fn = exfiltration_deny(ACCOUNT)[2]
        assert fn["Condition"] == {"StringNotLike": {"lambda:Principal": "*.amazonaws.com"}}

    def test_what_is_denied(self):
        for action in ("s3:PutObject", "s3:PutObjectAcl", "sqs:SendMessage", "sns:Publish", "kinesis:PutRecords",
                       "lambda:InvokeFunction", "lambda:InvokeFunctionUrl", "ecr:InitiateLayerUpload"):
            assert f"{EXFILTRATION_SID_PREFIX}Write" in denied(action), action
        # An object's ACL is a write too: denied in other accounts, and shared nowhere.
        assert denied("s3:PutObjectVersionAcl") == [f"{EXFILTRATION_SID_PREFIX}Write", f"{EXFILTRATION_SID_PREFIX}Share"]
        for action in ("s3:PutBucketPolicy", "s3:PutAccessPointPolicy", "s3:PutBucketAcl",
                       "s3:PutReplicationConfiguration", "ec2:ModifyImageAttribute", "ec2:ModifySnapshotAttribute",
                       "rds:ModifyDBSnapshotAttribute", "rds:ModifyDBClusterSnapshotAttribute",
                       "ecr:SetRepositoryPolicy", "ecr:PutReplicationConfiguration", "ram:CreateResourceShare",
                       "ram:AssociateResourceShare"):
            assert denied(action) == [f"{EXFILTRATION_SID_PREFIX}Share"], action
        for action in ("lambda:AddPermission", "lambda:AddLayerVersionPermission"):
            assert denied(action) == [f"{EXFILTRATION_SID_PREFIX}Fn"], action

    def test_the_wildcards_catch_no_read_and_no_everyday_write(self):
        """Pulling images (AWS's own included), reading and configuring stay allowed in every account."""
        for action in ("s3:GetObject", "s3:ListBucket", "s3:GetBucketPolicy", "s3:PutBucketTagging",
                       "s3:PutBucketVersioning", "s3:PutLifecycleConfiguration", "s3:PutBucketPublicAccessBlock",
                       "sqs:ReceiveMessage", "kinesis:PutResourcePolicy", "kinesis:GetRecords",
                       "lambda:GetFunction", "lambda:UpdateFunctionCode", "lambda:RemovePermission",
                       "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "ecr:BatchCheckLayerAvailability",
                       "ecr:UploadLayerPart", "ec2:DescribeSnapshotAttribute", "ec2:ModifyInstanceAttribute",
                       "rds:DescribeDBSnapshotAttributes", "ram:GetResourceShares", "ram:AcceptResourceShareInvitation"):
            assert denied(action) == [], action


class TestCost:
    def test_costs_whatever_the_account(self):
        assert exfiltration_cost() == deny_chars(exfiltration_deny("999999999999"))
        assert exfiltration_costs() == {"off": 0, "org": exfiltration_cost("org"), "account": exfiltration_cost()}

    @pytest.mark.parametrize("level", ["account", "org"])
    def test_both_guards_at_their_largest_fit_one_guard_layer(self, level):
        """High escalation and exfiltration guards: one guard layer, the session policy untouched."""
        deny = inline_deny_statements("high", enabled=True) + exfiltration_deny(ACCOUNT, level)
        [layer] = guard_layers(deny)
        assert len(layer) <= INLINE_POLICY_MAX_CHARS


class TestRecognised:
    def test_policy_table_and_guard_level(self):
        deny = inline_deny_statements("low", enabled=False) + exfiltration_deny(ACCOUNT)
        assert has_exfiltration_deny(deny) and not has_exfiltration_deny(deny[:1])
        assert guard_level(deny) == "off"  # not taken for an escalation level
        policy = ResolvedPolicy(managed_arns=[], inline_document="", deny_statements=deny)
        assert describe_inline(policy) == "exfiltration guard account"
        assert exfiltration_level(deny) == "account" and exfiltration_level(deny[:1]) == "off"
        high = ResolvedPolicy(managed_arns=[], inline_document="",
                              deny_statements=inline_deny_statements("high", enabled=True) + exfiltration_deny(ACCOUNT, "org"))
        assert describe_inline(high) == "escalation guard high + exfiltration guard org"
