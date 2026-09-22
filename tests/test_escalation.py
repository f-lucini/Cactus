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
        assert ASSUME_ROLE_DENY["Action"] == ["sts:AssumeRole*"]  # AssumeRole, WithSAML, WithWebIdentity, AssumeRoot

    def test_each_level_is_one_statement_that_includes_assume_role(self):
        for level in ("low", "medium", "high"):
            statements = inline_deny_statements(level, enabled=True)
            assert sids(statements) == [f"{DENY_SID_PREFIX}{level.capitalize()}"]
            assert "sts:AssumeRole*" in statements[0]["Action"]
            assert statements[0]["Effect"] == "Deny" and statements[0]["Resource"] == "*"

    def test_low_is_minting_and_audit_but_not_passrole_or_policy_edits(self):
        low = actions("low")
        assert "iam:CreateUser" in low and "iam:*AccessKey" in low and "cloudtrail:Stop*" in low
        for dual_use in ("iam:PassRole", "iam:CreateRole", "iam:Attach*", "iam:Put*"):
            assert dual_use not in low

    def test_medium_adds_passrole_and_policy_rewrite(self):
        medium = actions("medium")
        assert set(actions("low")) < set(medium)
        assert "iam:PassRole" in medium and "iam:CreateRole" in medium and "iam:AddUserToGroup" in medium
        assert "lambda:UpdateFunction*" not in medium

    def test_high_covers_code_as_existing_role_and_undetection(self):
        high = actions("high")
        assert set(actions("medium")) < set(high)
        for action in ("lambda:UpdateFunction*", "ssm:SendCommand", "cloudformation:*Stack", "events:DisableRule", "securityhub:*Disable*"):
            assert action in high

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
        assert LEVEL_BUDGETS == {"low": 256, "medium": 512, "high": 1024}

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
