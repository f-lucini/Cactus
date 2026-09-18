"""Privilege-escalation guard levels (Optional O2)."""

import json

import pytest

from claude_session.escalation import (
    ASSUME_ROLE_DENY,
    ASSUME_ROLE_DENY_SID,
    DENY_SID_PREFIX,
    inline_deny_statements,
    reserved_sid,
)
from claude_session.policies import PolicyError, compose_inline


def sids(statements):
    return [s["Sid"] for s in statements]


class TestInlineDenyStatements:
    def test_disabled_is_the_assume_role_deny_alone(self):
        """Default (inline off): only the historical role-assumption deny, whatever the level."""
        for level in ("low", "medium", "high"):
            assert inline_deny_statements(level, enabled=False) == [ASSUME_ROLE_DENY]

    def test_low_is_minting_and_audit_but_not_passrole_or_policy_edits(self):
        got = sids(inline_deny_statements("low", enabled=True))
        assert got == [
            ASSUME_ROLE_DENY_SID,
            f"{DENY_SID_PREFIX}IdentityMinting",
            f"{DENY_SID_PREFIX}AuditTampering",
        ]
        actions = [a for s in inline_deny_statements("low", enabled=True) for a in s["Action"]]
        assert "iam:PassRole" not in actions
        assert "iam:CreateRole" not in actions
        assert "iam:AttachRolePolicy" not in actions
        assert "iam:CreateAccessKey" in actions  # minting is still denied

    def test_medium_adds_passrole_and_policy_rewrite(self):
        got = sids(inline_deny_statements("medium", enabled=True))
        assert f"{DENY_SID_PREFIX}PassRole" in got
        assert f"{DENY_SID_PREFIX}PolicyRewrite" in got
        actions = [a for s in inline_deny_statements("medium", enabled=True) for a in s["Action"]]
        assert "iam:PassRole" in actions and "iam:CreateRole" in actions and "iam:AddUserToGroup" in actions

    def test_levels_are_monotonic(self):
        low = set(sids(inline_deny_statements("low", True)))
        medium = set(sids(inline_deny_statements("medium", True)))
        high = set(sids(inline_deny_statements("high", True)))
        assert low < medium < high

    def test_high_covers_code_as_existing_role_and_undetection(self):
        got = sids(inline_deny_statements("high", enabled=True))
        assert f"{DENY_SID_PREFIX}CodeAsExistingRole" in got
        assert f"{DENY_SID_PREFIX}Undetection" in got

    def test_unknown_level_falls_back_to_low(self):
        assert inline_deny_statements("bogus", enabled=True) == inline_deny_statements("low", enabled=True)

    def test_passrole_is_not_denied_inline_by_default(self):
        """The default (guard not applied inline) must not add any escalation deny beyond assume-role."""
        assert sids(inline_deny_statements("low", enabled=False)) == [ASSUME_ROLE_DENY_SID]
        actions = [a for s in inline_deny_statements("low", enabled=False) for a in s["Action"]]
        assert "iam:PassRole" not in actions


class TestReservedSid:
    def test_recognises_the_deny_namespace(self):
        assert reserved_sid(ASSUME_ROLE_DENY_SID)
        assert reserved_sid(f"{DENY_SID_PREFIX}Anything")
        assert not reserved_sid("Grant123")
        assert not reserved_sid(None)


class TestComposeWithLevels:
    def test_low_inline_fits_the_2048_limit_with_readonly(self):
        deny = inline_deny_statements("low", enabled=True)
        document, warnings = compose_inline(None, None, deny)
        assert len(document) <= 2048
        assert sids(json.loads(document)["Statement"]) == sids(deny)

    def test_medium_inline_fits_the_limit(self):
        deny = inline_deny_statements("medium", enabled=True)
        document, _ = compose_inline(None, None, deny)
        assert sids(json.loads(document)["Statement"]) == sids(deny)
        assert len(document) <= 2048

    def test_high_inline_alone_exceeds_the_limit(self):
        """high is role-level only: even by itself it does not fit the 2048-char inline Policy limit."""
        deny = inline_deny_statements("high", enabled=True)
        with pytest.raises(PolicyError, match="AssumeRole allows 2048"):
            compose_inline(None, None, deny)
