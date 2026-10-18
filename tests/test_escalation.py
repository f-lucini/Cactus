"""Privilege-escalation guard levels (Optional O2)."""

import json

import pytest

from cactus.escalation import (
    ASSUME_ROLE_DENY,
    ASSUME_ROLE_DENY_SID,
    DENY_SID_PREFIX,
    LEVEL_BUDGETS,
    deny_chars,
    inline_deny_statements,
    level_costs,
    reserved_sid,
)
from cactus.policies import compose_inline


def sids(statements):
    return [s["Sid"] for s in statements]


def actions(level, enabled=True):
    return [a for s in inline_deny_statements(level, enabled) for a in s["Action"]]


class TestInlineDenyStatements:
    def test_disabled_is_the_assume_role_deny_alone(self):
        """Off: only the role-assumption deny, whatever the level says."""
        for level in ("low", "medium", "high"):
            assert inline_deny_statements(level, enabled=False) == [ASSUME_ROLE_DENY]
        # AssumeRole, WithSAML, WithWebIdentity; AssumeRoot has no "AssumeRole" in its name.
        assert ASSUME_ROLE_DENY["Action"] == ["sts:AssumeRole*", "sts:AssumeRoot"]

    def test_each_level_is_one_statement_that_includes_assume_role(self):
        for level in ("low", "medium", "high"):
            statements = inline_deny_statements(level, enabled=True)
            assert sids(statements) == [f"{DENY_SID_PREFIX}{level.capitalize()}"]
            assert "sts:AssumeRole*" in statements[0]["Action"]
            assert statements[0]["Effect"] == "Deny" and statements[0]["Resource"] == "*"

    def test_low_is_minting_and_audit_but_not_passrole_or_policy_edits(self):
        low = actions("low")
        assert "iam:CreateUser" in low and "iam:*AccessKey" in low and "iam:*Provider*" in low
        assert "cloudtrail:StopLogging" in low and "cloudtrail:DeleteTrail" in low
        for dual_use in ("iam:PassRole", "iam:CreateRole", "iam:Attach*", "iam:Put*"):
            assert dual_use not in low

    def test_medium_adds_passrole_and_policy_rewrite(self):
        medium = actions("medium")
        assert set(actions("low")) < set(medium)
        assert "iam:PassRole" in medium and "iam:CreateRole" in medium and "iam:AddUserToGroup" in medium
        assert "lambda:UpdateFunction*" not in medium

    def test_high_covers_code_as_existing_role(self):
        high = actions("high")
        assert set(actions("medium")) < set(high)
        for action in ("lambda:UpdateFunction*", "ssm:SendCommand", "cloudformation:*Stack", "ec2-instance-connect:Send*"):
            assert action in high

    def test_security_features_are_left_to_scps(self):
        """Only the two fundamental CloudTrail actions: GuardDuty, Config, Security Hub, EventBridge are SCP territory."""
        high = actions("high")
        assert not [a for a in high if a.split(":")[0] in ("guardduty", "config", "securityhub", "events")]
        assert [a for a in high if a.startswith("cloudtrail:")] == ["cloudtrail:StopLogging", "cloudtrail:DeleteTrail"]

    def test_unknown_level_falls_back_to_low(self):
        assert inline_deny_statements("bogus", enabled=True) == inline_deny_statements("low", enabled=True)

    def test_passrole_is_not_denied_inline_by_default(self):
        assert sids(inline_deny_statements("low", enabled=False)) == [ASSUME_ROLE_DENY_SID]
        assert "iam:PassRole" not in actions("low", enabled=False)


class TestBudgets:
    """Each level must leave most of AssumeRole's 2048 inline characters to the user's statements and grants."""

    @pytest.mark.parametrize("level", ["low", "medium", "high"])
    def test_level_fits_its_budget(self, level):
        statements = inline_deny_statements(level, enabled=True)
        cost = deny_chars(statements)
        assert cost <= LEVEL_BUDGETS[level], f"{level}: {cost} > {LEVEL_BUDGETS[level]}"
        # What is measured is exactly what compose_inline sends (compact JSON)
        assert cost == len(json.dumps(statements, separators=(",", ":")))

    def test_budgets_are_at_most_half_of_the_limit(self):
        assert LEVEL_BUDGETS == {"low": 256, "medium": 576, "high": 1024}

    def test_costs_are_reported(self):
        costs = level_costs()
        assert set(costs) == {"off", "low", "medium", "high"}
        assert costs["off"] < costs["low"] < costs["medium"] < costs["high"] <= 1024

    def test_high_leaves_room_for_grants(self):
        """high plus a realistic custom document plus several grants still fits."""
        custom = {"Version": "2012-10-17", "Statement": [
            {"Sid": "Custom", "Effect": "Allow", "Action": ["s3:GetObject", "s3:ListBucket"], "Resource": ["arn:aws:s3:::my-bucket", "arn:aws:s3:::my-bucket/*"]},
        ]}
        grants = [
            {"Sid": f"Grant{i}", "Effect": "Allow", "Action": ["lambda:InvokeFunction"], "Resource": [f"arn:aws:lambda:eu-west-1:123456789012:function:fn-{i}"]}
            for i in range(4)
        ]
        document, _ = compose_inline(custom, grants, inline_deny_statements("high", enabled=True))
        assert len(document) <= 2048
        assert sids(json.loads(document)["Statement"])[-1] == f"{DENY_SID_PREFIX}High"


class TestReservedSid:
    def test_recognises_the_deny_namespace(self):
        assert reserved_sid(ASSUME_ROLE_DENY_SID)
        assert reserved_sid(f"{DENY_SID_PREFIX}Anything")
        assert not reserved_sid("Grant123")
        assert not reserved_sid(None)


class TestBroadIamActions:
    ADMIN = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "*", "Resource": "*"}]}
    POWER_USER = {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "NotAction": ["iam:*", "organizations:*", "account:*"], "Resource": "*"},
        {"Effect": "Allow", "Action": ["iam:CreateServiceLinkedRole", "iam:ListRoles"], "Resource": "*"},
    ]}

    def test_admin_is_broad_power_user_is_not(self):
        from cactus.escalation import ESCALATION_ACTIONS, broad_iam_actions
        assert broad_iam_actions([self.ADMIN]) == list(ESCALATION_ACTIONS)
        assert broad_iam_actions([self.POWER_USER]) == []

    def test_an_unconditional_deny_takes_it_back(self):
        from cactus.escalation import broad_iam_actions
        medium = {"Statement": inline_deny_statements("medium", enabled=True)}
        assert broad_iam_actions([self.ADMIN, medium]) == []
        conditional = {"Statement": [{"Effect": "Deny", "Action": "iam:*", "Resource": "*",
                                      "Condition": {"Bool": {"aws:MultiFactorAuthPresent": "false"}}}]}
        assert broad_iam_actions([self.ADMIN, conditional])  # erring towards "allowed"

    def test_guard_level_is_read_back_from_the_statements(self):
        from cactus.escalation import guard_level
        assert guard_level([ASSUME_ROLE_DENY]) == "off"
        assert guard_level(inline_deny_statements("medium", enabled=True)) == "medium"
