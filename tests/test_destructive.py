"""The destructive guard (destructive.py) and the ceiling (policies.py), as the guard layers carry them."""

import json

import pytest

from cactus.config import Config, PolicySpec
from cactus.destructive import (DESTRUCTIVE_ACTIONS, TAG_KEY, destructive_costs, destructive_deny, destructive_level,
                                destructive_lines, marker, parse_tag)
from cactus.escalation import inline_deny_statements, statement_matches
from cactus.exfiltration import exfiltration_deny
from cactus.policies import (INLINE_POLICY_MAX_CHARS, MCP_ONLY_DENY, PolicyError, compose_role_inline,
                             describe_inline, fit_denies, guard_layers, pack_layers, readonly_statements,
                             resolve_ceiling, resolve_policy)
from cactus.remote import instance_deny_statements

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

    def test_indirect_deletes_are_denied_at_both_levels(self):
        """Lifecycle and retention rules delete as surely as a Delete call; puts and reads stay allowed."""
        [deny] = destructive_deny("on", "ws")
        own = destructive_deny("own", "abc123def456")
        for action in ("ecr:PutLifecyclePolicy", "logs:PutRetentionPolicy", "kinesis:DecreaseStreamRetentionPeriod",
                       "ecr:BatchDeleteImage", "cloudformation:ImportStacksToStackSet"):
            assert statement_matches(deny, action) or action.startswith("cloudformation:"), action
            assert any(statement_matches(s, action) for s in own), action
        for action in ("logs:PutLogEvents", "logs:PutResourcePolicy", "dynamodb:BatchWriteItem", "ecr:PutImage",
                       "kinesis:PutRecord"):
            assert not statement_matches(deny, action), action

    def test_on_also_denies_what_own_has_no_room_for(self):
        [deny] = destructive_deny("on", "ws")
        own = destructive_deny("own", "abc123def456")
        for action in ("dynamodb:PartiQLDelete", "backup:UpdateRecoveryPointLifecycle"):
            assert statement_matches(deny, action), action
            assert not any(statement_matches(s, action) for s in own), action
        # On a role the denies have room of their own: `own` takes them too, its exceptions unchanged.
        on_role = destructive_deny("own", "abc123def456", role=True)
        for action in ("dynamodb:PartiQLDelete", "backup:UpdateRecoveryPointLifecycle"):
            assert statement_matches(on_role[0], action), action
        assert on_role[0]["NotResource"] == own[0]["NotResource"] and on_role[2:] == own[2:]
        # Reads and writes through PartiQL stay allowed.
        for action in ("dynamodb:PartiQLSelect", "dynamodb:PartiQLInsert", "dynamodb:PartiQLUpdate"):
            assert not statement_matches(deny, action), action

    ROOMY = ("glue:DeleteTable", "glue:BatchDeleteTable", "athena:DeleteWorkGroup", "sagemaker:DeleteEndpoint",
             "codebuild:DeleteProject", "codepipeline:DeletePipeline", "firehose:DeleteDeliveryStream",
             "es:DeleteDomain", "es:ESHttpDelete", "elasticbeanstalk:TerminateEnvironment",
             "batch:DeleteJobQueue", "scheduler:DeleteSchedule", "pipes:DeletePipe", "cloudwatch:DeleteAlarms",
             "glacier:DeleteArchive", "timestream:DeleteTable", "dax:DeleteCluster", "kafka:DeleteCluster",
             "mq:DeleteBroker", "apprunner:DeleteService", "redshift:DeleteCluster", "codecommit:DeleteRepository")

    def test_more_services_on_a_role_only(self):
        """On a role both levels cover more services; on scoped credentials they would take the grants' room."""
        [on_role] = destructive_deny("on", "ws", role=True)
        own_role = destructive_deny("own", "abc123def456", role=True)
        [on] = destructive_deny("on", "ws")
        own = destructive_deny("own", "abc123def456")
        for action in self.ROOMY:
            assert statement_matches(on_role, action) and any(statement_matches(s, action) for s in own_role), action
            assert not statement_matches(on, action) and not any(statement_matches(s, action) for s in own), action
        # By name on a role: what carries the marker stays the agent's; Redshift and CodeCommit, which rename,
        # only through CloudFormation.
        named, renamed = own_role[0], own_role[1]
        assert statement_matches(named, "glue:DeleteTable") and not statement_matches(renamed, "glue:DeleteTable")
        assert statement_matches(renamed, "redshift:DeleteCluster") and not statement_matches(named, "redshift:DeleteCluster")
        for action in ("glue:GetTable", "sagemaker:InvokeEndpoint", "es:ESHttpGet", "es:ESHttpPost", "cloudwatch:PutMetricAlarm"):
            assert not statement_matches(on_role, action), action

    def test_on_on_a_role_covers_about_fifty_more_services(self):
        """No marker to rely on: `on` on a role denies them whatever their ARNs hold; never on scoped credentials."""
        [on_role] = destructive_deny("on", "ws", role=True)
        [on] = destructive_deny("on", "ws")
        own_role = destructive_deny("own", "abc123def456", role=True)
        for action in ("cognito-idp:DeleteUserPool", "appsync:DeleteGraphqlApi", "s3express:DeleteBucket",
                       "s3tables:DeleteTableBucket", "route53domains:DeleteDomain", "elasticmapreduce:TerminateJobFlows",
                       "workspaces:TerminateWorkspaces", "bedrock:DeleteKnowledgeBase", "guardduty:DeleteDetector",
                       "cloudtrail:DeleteEventDataStore", "cassandra:Drop", "aoss:DeleteCollection", "iot:DeleteThing"):
            assert statement_matches(on_role, action), action
            assert not statement_matches(on, action), action
            assert not any(statement_matches(s, action) for s in own_role), action
        for action in ("cognito-idp:AdminCreateUser", "appsync:GraphQL", "bedrock:InvokeModel", "s3express:CreateSession",
                       "cassandra:Select", "iot:Publish"):
            assert not statement_matches(on_role, action), action

    def test_the_grants_room_is_left(self):
        """
        With every guard on: on scoped credentials the guard layers hold `on` and the session layer keeps the
        room it had for the grants; on a role the grants go in AssumeRole's policy, and the guard layers keep
        a margin.
        """
        base = [*inline_deny_statements("high", True), *exfiltration_deny(ACCOUNT, "org"), MCP_ONLY_DENY,
                *instance_deny_statements()]
        session_layer = pack_layers([*base, *destructive_deny("off", "ws")], None, readonly_statements())[-1]
        assert pack_layers([*base, *destructive_deny("on", "ws")], None, readonly_statements())[-1] == session_layer
        for level in ("on", "own"):
            inline = compose_role_inline([*base, *destructive_deny(level, "abc123def456", role=True)])
            assert len(inline.document) < 200
            assert sum(INLINE_POLICY_MAX_CHARS - len(layer) for layer in inline.layers) > 300

    def test_own_lets_through_what_is_named_with_the_marker_or_deleted_by_cloudformation(self):
        own, renamed, tagged, retag, aliases, imports, refactor = destructive_deny("own", "abc123def456")
        cfn = {"StringNotEquals": {"aws:CalledViaFirst": "cloudformation.amazonaws.com"}}
        assert own["NotResource"] == f"arn:*:*:*:*:*{marker('abc123def456')}*" and own["Condition"] == cfn
        assert marker("abc123def456") == "workspace-abc123de"
        for action in ("s3:DeleteBucket", "lambda:DeleteFunction", "sqs:PurgeQueue", "cloudformation:DeleteStack",
                       "cloudformation:ExecuteChangeSet", "cloudformation:DeleteStackSet",
                       "cloudformation:ImportStacksToStackSet"):
            assert statement_matches(own, action), action
        # Renamed after creation: never by name, only through CloudFormation.
        assert {a.split(":")[0] for a in renamed["Action"]} == {"rds", "iam"} and renamed["Condition"] == cfn
        assert set(own["Action"]) | set(renamed["Action"]) | set(tagged["Action"]) >= set(DESTRUCTIVE_ACTIONS)
        # The two ARNs where the agent's name sits on someone else's resource.
        assert aliases["Resource"] == ["arn:*:s3:*:*:accesspoint/*", "arn:*:lambda:*:*:function:*:*"]
        assert imports["Condition"] == {"Null": {"cloudformation:ImportResourceTypes": "false"}}
        assert statement_matches(refactor, "cloudformation:CreateStackRefactor")
        assert destructive_level([own]) == "own"

    def test_own_lets_direct_deletes_of_ids_through_only_where_a_tag_proves_creation(self):
        """
        EC2, ELB, EFS and VPC Lattice have ids in their ARNs and a CreateAction key on their tagging action:
        there a tag can be held to creation. Measured live: a direct ec2:CreateTags carries ec2:CreateAction too
        (its own name), so the condition must refuse that name as well as a missing key.
        """
        _, _, tagged, retag, *_ = destructive_deny("own", "abc123def456")
        assert {a.split(":")[0] for a in tagged["Action"]} == {"ec2", "elasticloadbalancing", "elasticfilesystem",
                                                               "vpc-lattice"}
        assert "vpc-lattice:TagResource" in retag["Action"]
        assert retag["Condition"]["StringEqualsIfExists"]["vpc-lattice:CreateAction"] == ["TagResource"]
        assert tagged["Condition"] == {"StringNotEquals": {"aws:CalledViaFirst": "cloudformation.amazonaws.com",
                                                           f"aws:ResourceTag/{TAG_KEY}": "workspace-abc123de"}}
        assert "ec2:CreateTags" in retag["Action"] and "elasticloadbalancing:AddTags" in retag["Action"]
        assert retag["Condition"]["ForAnyValue:StringEquals"] == {"aws:TagKeys": [TAG_KEY]}
        assert retag["Condition"]["StringEqualsIfExists"]["ec2:CreateAction"] == ["CreateTags"]

    def test_a_tag_of_the_user_s_choosing(self):
        _, _, tagged, retag, *_ = destructive_deny("own", "abc123def456", "owner=agent one")
        assert tagged["Condition"]["StringNotEquals"]["aws:ResourceTag/owner"] == "agent one"
        assert retag["Condition"]["ForAnyValue:StringEquals"] == {"aws:TagKeys": ["owner"]}
        assert "`owner=agent one`" in destructive_lines("own", "abc123def456", "owner=agent one")[0]
        for bad in ("aws:x=y", "cactus:remote=1", "novalue", "=v"):
            with pytest.raises(ValueError, match="destructive_tag"):
                parse_tag(bad, "abc123def456")

    def test_unknown_level(self):
        with pytest.raises(ValueError):
            destructive_deny("maybe", "ws")

    def test_tagged_from_0_2_0_reads_as_own(self):
        assert destructive_deny("tagged", "ws") == destructive_deny("own", "ws")

    def test_every_combination_fits_three_layers(self):
        """
        With the start form's largest choices and a remote host's denies, nothing is refused, whatever the
        session policy: on one that allows everything the denies are all there (fit_denies keeps them), and
        the session layer keeps room for the grants.
        """
        assert destructive_costs()["on"] < 1300
        for level in ("on", "own"):
            denies = [*inline_deny_statements("high", True), *exfiltration_deny(ACCOUNT, "org"), MCP_ONLY_DENY,
                      *instance_deny_statements(), *destructive_deny(level, "abc123def456")]
            for session in (readonly_statements(), [{"Effect": "Allow", "Action": "*", "Resource": "*"}],
                            [{"Effect": "Allow", "NotAction": ["iam:*", "organizations:*", "account:*"], "Resource": "*"}]):
                layers = pack_layers(fit_denies(denies, session), None, session)
                assert len(layers) <= 3 and all(len(layer) <= INLINE_POLICY_MAX_CHARS for layer in layers)
                assert INLINE_POLICY_MAX_CHARS - len(layers[-1]) > 600, (level, session)
        denies = [*inline_deny_statements("high", True), *exfiltration_deny(ACCOUNT, "org"), MCP_ONLY_DENY,
                  *instance_deny_statements(), *destructive_deny("own", "abc123def456")]
        layers = pack_layers(denies, None, [{"Effect": "Allow", "Action": "*", "Resource": "*"}])
        packed = [s for layer in layers for s in json.loads(layer)["Statement"]]
        for action in ("iam:PassRole", "s3:PutBucketPolicy", "ec2:TerminateInstances", "rds:DeleteDBInstance",
                       "s3:GetObject", "ec2:DisableTransitGatewayRouteTablePropagation", "ec2:ReleaseAddress",
                       "kms:DisableKey", "events:RemoveTargets", "lambda:RemovePermission"):
            assert any(statement_matches(s, action) for s in packed), action
        # On a cactus role, what does not fit its inline policy is scoped onto its session; `own` there
        # also denies what has no room on scoped credentials.
        on_role = [*denies[:-len(destructive_deny("own", "abc123def456"))],
                   *destructive_deny("own", "abc123def456", role=True)]
        inline = compose_role_inline(on_role)
        assert inline.layers and len(inline.layers) <= 3
        assert json.loads(inline.layers[-1])["Statement"][-1]["Sid"] == "DenyRescope"
        assert "sts:GetScopedCredentials" in inline.document

    def test_the_agent_is_told(self):
        assert destructive_lines("off", "ws") == []
        assert "denied" in destructive_lines("on", "ws")[0]
        own = destructive_lines("own", "abc123def456")[0]
        assert "`workspace-abc123de`" in own and f"`{TAG_KEY}=workspace-abc123de`" in own

    def test_the_policy_table_names_it(self):
        policy = resolve_policy(PolicySpec(managed=["readonly"]), ACCOUNT, None,
                                deny_statements=destructive_deny("own", "ws"))
        assert "destructive guard own" in describe_inline(policy)

    @pytest.mark.parametrize("value, level", [("on", "on"), (True, "on"), (False, "off"), ("own", "own"),
                                              ("tagged", "own")])
    def test_config(self, tmp_path, value, level):
        path = tmp_path / "c.yaml"
        path.write_text(f"destructive_guard: {json.dumps(value)}\ndestructive_tag: owner=agent\n")
        config = Config.load(config_path=path)
        assert config.destructive_guard == level and config.destructive_tag == "owner=agent"

    def test_config_refuses_others(self, tmp_path):
        path = tmp_path / "c.yaml"
        path.write_text("destructive_guard: some\n")
        with pytest.raises(ValueError, match="destructive_guard must be one of"):
            Config.load(config_path=path)
        path.write_text("destructive_tag: aws:x=y\n")
        with pytest.raises(ValueError, match="destructive_tag"):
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
