"""The destructive guard (destructive.py) and the ceiling (policies.py), as the guard layers carry them."""

import json

import pytest

from cactus.config import Config, PolicySpec
from cactus.destructive import (DESTRUCTIVE_ACTIONS, TAG_KEY, destructive_costs, destructive_deny, destructive_level,
                                destructive_lines)
from cactus.escalation import inline_deny_statements, statement_matches
from cactus.exfiltration import exfiltration_deny
from cactus.policies import (INLINE_POLICY_MAX_CHARS, MAX_GUARD_LAYERS, PolicyError, describe_inline, guard_layers,
                             readonly_statements, resolve_ceiling, resolve_policy)

ACCOUNT = "123456789012"


class TestLevels:
    def test_off_adds_nothing(self):
        assert destructive_deny("off", "ws") == [] and destructive_level([]) == "off"

    def test_on_denies_deleting_everywhere_cloudformation_included(self):
        [deny] = destructive_deny("on", "ws")
        assert deny["Effect"] == "Deny" and "Condition" not in deny
        for action in ("ec2:TerminateInstances", "s3:DeleteObject", "s3:PutLifecycleConfiguration",
                       "dynamodb:UpdateTimeToLive", "kms:ScheduleKeyDeletion", "sqs:PurgeQueue",
                       "cloudformation:DeleteStack"):
            assert statement_matches(deny, action), action
        assert not statement_matches(deny, "s3:PutObject") and destructive_level([deny]) == "on"

    def test_tagged_lets_cloudformation_delete_only_for_the_workspace_s_stacks(self):
        direct, owned, stacks, retag, imports, role, refactor = destructive_deny("tagged", "abc123")
        assert direct["Condition"] == {"StringNotEquals": {"aws:CalledViaFirst": "cloudformation.amazonaws.com"}}
        assert set(direct["Action"]) | set(owned["Action"]) == set(DESTRUCTIVE_ACTIONS)
        assert stacks["Condition"] == {"StringNotEquals": {f"aws:ResourceTag/{TAG_KEY}": "abc123"}}
        for action in ("cloudformation:DeleteStack", "cloudformation:UpdateStack", "cloudformation:ExecuteChangeSet"):
            assert statement_matches(stacks, action)
        assert retag["Condition"]["ForAnyValue:StringEquals"] == {"aws:TagKeys": [TAG_KEY]}
        assert imports["Condition"] == {"Null": {"cloudformation:ImportResourceTypes": "false"}}
        assert role["Condition"] == {"Null": {"cloudformation:RoleArn": "false"}}
        assert statement_matches(refactor, "cloudformation:CreateStackRefactor")
        assert destructive_level([direct]) == "tagged"

    def test_tagged_lets_direct_deletes_through_only_where_a_tag_proves_creation(self):
        """
        EC2, ECS, ELB and EFS have a CreateAction key on their tagging action: there a tag can be held to
        creation, so a direct delete may follow it. Measured live: a direct ec2:CreateTags carries
        ec2:CreateAction too (its own name), so the condition must refuse that name as well as a missing key.
        """
        _, owned, _, retag, *_ = destructive_deny("tagged", "abc123")
        assert {a.split(":")[0] for a in owned["Action"]} == {"ec2", "ecs", "elasticloadbalancing", "elasticfilesystem"}
        assert owned["Condition"] == {"StringNotEquals": {"aws:CalledViaFirst": "cloudformation.amazonaws.com",
                                                          f"aws:ResourceTag/{TAG_KEY}": "abc123"}}
        assert "ec2:CreateTags" in retag["Action"] and "ecs:TagResource" in retag["Action"]
        assert retag["Condition"]["StringEqualsIfExists"]["ec2:CreateAction"] == ["CreateTags"]
        # Services whose tagging action is also how a new resource gets its tags stay CloudFormation-only.
        assert not any(a.startswith(("lambda:", "s3:", "sqs:", "rds:")) for a in owned["Action"])

    def test_unknown_level(self):
        with pytest.raises(ValueError):
            destructive_deny("maybe", "ws")

    def test_it_fits_the_guard_layers_beside_the_other_guards(self):
        costs = destructive_costs()
        assert costs["on"] < 900
        # tagged spreads over the two guard layers: each statement alone fits one.
        assert all(len(json.dumps(s, separators=(",", ":"))) < INLINE_POLICY_MAX_CHARS - 100
                   for s in destructive_deny("tagged", "ws"))
        denies = [*inline_deny_statements("medium", True), *exfiltration_deny(ACCOUNT, "account"),
                  *destructive_deny("tagged", "ws")]
        assert len(guard_layers(denies)) <= MAX_GUARD_LAYERS

    def test_the_agent_is_told(self):
        assert destructive_lines("off", "ws") == []
        assert "denied" in destructive_lines("on", "ws")[0]
        tagged = destructive_lines("tagged", "ws")[0]
        assert f"{TAG_KEY}=ws" in tagged and "--method=direct" in tagged

    def test_the_policy_table_names_it(self):
        policy = resolve_policy(PolicySpec(managed=["readonly"]), ACCOUNT, None,
                                deny_statements=destructive_deny("tagged", "ws"))
        assert "destructive guard tagged" in describe_inline(policy)

    @pytest.mark.parametrize("value, level", [("on", "on"), (True, "on"), (False, "off"), ("tagged", "tagged")])
    def test_config(self, tmp_path, value, level):
        path = tmp_path / "c.yaml"
        path.write_text(f"destructive_guard: {json.dumps(value)}\n")
        assert Config.load(config_path=path).destructive_guard == level

    def test_config_refuses_others(self, tmp_path):
        path = tmp_path / "c.yaml"
        path.write_text("destructive_guard: some\n")
        with pytest.raises(ValueError, match="destructive_guard must be one of"):
            Config.load(config_path=path)


class TestCeiling:
    def test_the_first_guard_layer_allows_only_the_ceiling_and_the_next_layer_s_call(self):
        first = json.loads(guard_layers([], readonly_statements())[0])["Statement"]
        assert first[0]["Action"] == readonly_statements()[0]["Action"]
        assert first[-1]["Action"] == "sts:GetScopedCredentials"
        assert not any(s.get("Action") == "*" for s in first)

    def test_requests_outside_it_are_named(self):
        policy = resolve_policy(PolicySpec(managed=["readonly"]), ACCOUNT, None, ceiling=readonly_statements())
        assert policy.outside_ceiling(["s3:GetObject", "s3:PutObject", "iam:CreateRole"]) == ["s3:PutObject",
                                                                                             "iam:CreateRole"]
        assert policy.to_dict()["ceiling"] is True and "ceiling" in describe_inline(policy)
        assert resolve_policy(PolicySpec(managed=["readonly"]), ACCOUNT, None).outside_ceiling(["s3:PutObject"]) == []

    def test_from_a_name_or_a_file(self, tmp_path):
        assert resolve_ceiling("readonly", ACCOUNT, None) == readonly_statements()
        path = tmp_path / "ceiling.json"
        path.write_text(json.dumps({"Version": "2012-10-17", "Statement": [
            {"Sid": "X", "Effect": "Allow", "NotAction": ["iam:*"], "Resource": "*"}]}))
        assert resolve_ceiling(str(path), ACCOUNT, None) == [{"Effect": "Allow", "NotAction": ["iam:*"], "Resource": "*"}]

    def test_a_ceiling_too_large_is_refused(self):
        huge = [{"Effect": "Allow", "Action": [f"svc{i}:Get*" for i in range(300)], "Resource": "*"}]
        with pytest.raises(PolicyError, match="the ceiling is"):
            guard_layers([], huge)

    def test_on_a_role_it_is_not_applied(self):
        policy = resolve_policy(PolicySpec(managed=["readonly"]), ACCOUNT, None, role=True,
                                ceiling=readonly_statements())
        assert not policy.ceiling and any("not applied on a cactus role" in w for w in policy.warnings)

    def test_config(self, tmp_path):
        path = tmp_path / "c.yaml"
        path.write_text("ceiling: poweruser\n")
        assert Config.load(config_path=path).ceiling == "poweruser"
        path.write_text("ceiling: [x]\n")
        with pytest.raises(ValueError, match="ceiling must be"):
            Config.load(config_path=path)
