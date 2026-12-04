"""Privilege-escalation guard levels (Optional O2)."""

import json

import pytest

from cactus.escalation import (
    ASSUME_ROLE_DENY,
    ASSUME_ROLE_DENY_SID,
    DENY_SID_PREFIX,
    ESCALATION_SID_PREFIX,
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
        # AssumeRole, WithSAML, WithWebIdentity, and AssumeRoot: new role credentials carry none of the layers;
        # Sign-In's tokens made from the session's credentials outlive it.
        assert ASSUME_ROLE_DENY["Action"] == ["sts:AssumeRo*", "signin:Create*"]
        assert ASSUME_ROLE_DENY_SID == "DenyNewCredentials"

    def test_the_always_on_deny_takes_the_service_authorization_references_names(self):
        """Every name exists (checked against the Service Reference, December 2026) and nothing else is caught."""
        import fnmatch
        signin = ["Authenticate", "AuthorizeOAuth2Access", "BatchRevokeSessions", "CreateAccount", "CreateBearerToken",
                  "CreateOAuth2PublicClient", "CreateOAuth2Token", "CreateTrustedIdentityPropagationApplicationForConsole",
                  "GetSession", "IntrospectOAuth2Token", "ListSessions", "PutResourcePermissionStatement",
                  "RevokeOAuth2Token"]
        denied = [a for a in signin if fnmatch.fnmatchcase(f"signin:{a}", "signin:Create*")]
        assert denied == ["CreateAccount", "CreateBearerToken", "CreateOAuth2PublicClient", "CreateOAuth2Token",
                          "CreateTrustedIdentityPropagationApplicationForConsole"]
        # CodeArtifact's login needs a service bearer token: never denied, at any level.
        assert not [a for a in actions("high") if fnmatch.fnmatchcase("sts:GetServiceBearerToken", a)]

    def test_tokens_and_keys_are_low_passing_a_workload_identity_is_medium(self):
        import fnmatch

        from cactus.config import DEFAULT_CRITICAL_ACTIONS

        def denied(action, level):
            return any(fnmatch.fnmatchcase(action.lower(), a.lower()) for a in actions(level))

        # Credential Broker's tokens and keys; API keys of Bedrock and Claude Platform on AWS
        # (iam:CreateServiceSpecificCredential); a workload identity provider.
        for action in ("credentialbroker:GetOAuthToken", "credentialbroker:GetApiKey",
                       "iam:CreateServiceSpecificCredential", "iam:CreateWorkloadIdentityProvider"):
            assert denied(action, "low"), action
        for action in ("iam:PassWorkloadIdentityTemplate", "iam:CreateWorkloadIdentityTemplate",
                       "iam:AssociateWorkloadIdentityTemplate"):
            assert denied(action, "medium") and not denied(action, "low"), action
        # Claude Platform's inference and Credential Broker's setup stay: building with them is work.
        for action in ("aws-external-anthropic:CreateInference", "credentialbroker:CreateCredentialProvider"):
            assert not denied(action, "high"), action
        # The rarer ones, without room in the guard layers, are critical actions (flagged in a request).
        for action in ("sts:GetDelegatedAccessToken", "iam:AcceptDelegationRequest", "sts:GetWebIdentityToken",
                       "aws-external-anthropic:CreateUserProfileEnrollmentUrl", "signin:PutResourcePermissionStatement"):
            assert not denied(action, "high") and action in DEFAULT_CRITICAL_ACTIONS, action

    def test_each_level_is_one_statement_that_includes_assume_role(self):
        for level in ("low", "medium", "high"):
            statements = inline_deny_statements(level, enabled=True)
            assert sids(statements) == [f"{ESCALATION_SID_PREFIX}{level.capitalize()}"]
            assert "sts:AssumeRo*" in statements[0]["Action"]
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


class TestCosts:
    """The levels live in the guard layer, apart from the user's statements and grants."""

    @pytest.mark.parametrize("level", ["low", "medium", "high"])
    def test_level_fits_the_guard_layer(self, level):
        from cactus.policies import guard_layers
        statements = inline_deny_statements(level, enabled=True)
        assert len(guard_layers(statements)) == 1
        # What is measured is exactly what is sent (compact JSON)
        assert deny_chars(statements) == len(json.dumps(statements, separators=(",", ":")))

    def test_costs_are_reported(self):
        costs = level_costs()
        assert set(costs) == {"off", "low", "medium", "high"}
        assert costs["off"] < costs["low"] < costs["medium"] < costs["high"] <= 1024

    def test_the_guard_costs_the_session_policy_nothing(self):
        """The session layer holds the custom document and the grants alone, whatever the level."""
        custom = {"Version": "2012-10-17", "Statement": [
            {"Sid": "Custom", "Effect": "Allow", "Action": ["s3:GetObject", "s3:ListBucket"], "Resource": ["arn:aws:s3:::my-bucket", "arn:aws:s3:::my-bucket/*"]},
        ]}
        grants = [
            {"Sid": f"Grant{i}", "Effect": "Allow", "Action": ["lambda:InvokeFunction"], "Resource": [f"arn:aws:lambda:eu-west-1:123456789012:function:fn-{i}"]}
            for i in range(4)
        ]
        document, _ = compose_inline(custom, grants)
        assert len(document) <= 2048
        # The guards are elsewhere; only the agent's own re-scoping is denied here, last.
        assert sids(json.loads(document)["Statement"]) == ["Custom", "Grant0", "Grant1", "Grant2", "Grant3",
                                                           "DenyRescope"]


class TestReservedSid:
    def test_reserves_the_tools_own_sids_by_name(self):
        import cactus.policies  # noqa: F401  (these register the guards' Sids, as at any start)
        import cactus.remote  # noqa: F401

        for sid in (ASSUME_ROLE_DENY_SID, f"{ESCALATION_SID_PREFIX}Medium", "DenyRescope", "AllowScope",
                    "DenyOutsideMcp", "DenyDestroyOwn", "DenyExfilWrite", "DenyRemoteHost"):
            assert reserved_sid(sid), sid
        assert not reserved_sid(f"{DENY_SID_PREFIX}Anything")  # a user's own DenySomething stays theirs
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
