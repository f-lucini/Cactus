"""Profile expansion, rule selection, name resolution and inline composition."""

import json
import os
import re

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import Stubber

from cactus.config import DEFAULT_SESSION_POLICY, PoliciesConfig, PolicyRule, PolicySpec
from cactus.policies import (
    ASSUME_ROLE_DENY,
    ASSUME_ROLE_DENY_SID,
    INLINE_POLICY_MAX_CHARS,
    READONLY,
    PolicyError,
    compose_inline,
    describe_inline,
    describe_managed,
    escalation_actions,
    expand_profiles,
    guard_layers,
    load_grants,
    load_inline_file,
    managed_statements,
    pack_layers,
    readonly_statements,
    resolve_managed,
    resolve_policy,
    save_grant,
    select_spec,
)

ACCOUNT = "123456789012"
RO = "arn:aws:iam::aws:policy/ReadOnlyAccess"


def stubbed_iam(*responses):
    """(arn, exists) pairs, in the order iam:GetPolicy is expected to be called."""
    iam = boto3.client("iam", region_name="us-east-1")
    stubber = Stubber(iam)
    for arn, exists in responses:
        if exists:
            stubber.add_response(
                "get_policy",
                {"Policy": {"PolicyName": arn.rsplit("/", 1)[-1], "Arn": arn}},
                {"PolicyArn": arn},
            )
        else:
            stubber.add_client_error("get_policy", service_error_code="NoSuchEntity", expected_params={"PolicyArn": arn})
    stubber.activate()
    return iam, stubber


def add_list_policies(stubber, scope, names, account="aws"):
    """One iam:ListPolicies page for `scope`; a name may carry a path (job-function/ViewOnlyAccess)."""
    policies = []
    for full in names:
        path, _, name = full.rpartition("/")
        policies.append({
            "PolicyName": name,
            "Path": f"/{path}/" if path else "/",
            "Arn": f"arn:aws:iam::{account}:policy/{full}",
            "PolicyId": "ANPA" + name[:10].upper().ljust(17, "X"),
        })
    stubber.add_response(
        "list_policies", {"Policies": policies, "IsTruncated": False}, {"Scope": scope},
    )


def allow_doc(*actions, sid=None):
    statement = {"Effect": "Allow", "Action": list(actions), "Resource": "*"}
    if sid:
        statement["Sid"] = sid
    return {"Version": "2012-10-17", "Statement": [statement]}


class TestExpandProfiles:
    AVAILABLE = ["default", "dev-payments", "dev-orders", "prod-payments"]

    def test_plain_names_need_not_exist(self):
        assert expand_profiles(["default", "other"], self.AVAILABLE) == ["default", "other"]

    def test_globs_expand_sorted_and_deduplicated(self):
        assert expand_profiles(["dev-*", "dev-orders", "*-payments"], self.AVAILABLE) == [
            "dev-orders", "dev-payments", "prod-payments",
        ]

    def test_glob_without_match_fails(self):
        with pytest.raises(PolicyError, match="matches no host profile"):
            expand_profiles(["staging-*"], self.AVAILABLE)

    def test_matched_name_must_be_usable_as_filename(self):
        with pytest.raises(PolicyError, match="not usable as a container profile"):
            expand_profiles(["*"], ["ok", "bad name"])


class TestSelectSpec:
    POLICIES = PoliciesConfig(
        default=PolicySpec(managed=["Default"]),
        rules=[
            PolicyRule(match=["prod-*"], spec=PolicySpec(managed=["Prod"])),
            PolicyRule(match=["prod-payments", "dev-*"], spec=PolicySpec(managed=["Second"])),
        ],
    )

    def test_first_match_wins(self):
        assert select_spec("prod-payments", self.POLICIES).managed == ["Prod"]
        assert select_spec("dev-x", self.POLICIES).managed == ["Second"]

    def test_default_is_the_fallback(self):
        assert select_spec("sandbox", self.POLICIES).managed == ["Default"]

    def test_no_match_and_no_default_fails_closed(self):
        policies = PoliciesConfig(default=None, rules=self.POLICIES.rules)
        with pytest.raises(PolicyError, match="no policy rule matches"):
            select_spec("sandbox", policies)

    def test_builtin_default(self):
        assert select_spec("anything", PoliciesConfig()).managed == [DEFAULT_SESSION_POLICY]

    def test_inline_override_is_laid_over_the_selected_spec(self, tmp_path):
        """--policy-file replaces the inline file of whatever rule or default the profile gets."""
        policies = PoliciesConfig(
            default=PolicySpec(managed=["Default"], inline_file=tmp_path / "from-config.json"),
            rules=self.POLICIES.rules,
            inline_overrides={"prod-*": tmp_path / "prod.json", "*": tmp_path / "all.json"},
        )
        assert select_spec("prod-x", policies) == PolicySpec(managed=["Prod"], inline_file=tmp_path / "prod.json")
        assert select_spec("dev-x", policies) == PolicySpec(managed=["Second"], inline_file=tmp_path / "all.json")
        assert select_spec("sandbox", policies) == PolicySpec(managed=["Default"], inline_file=tmp_path / "all.json")
        assert policies.default.inline_file == tmp_path / "from-config.json"  # the config object is untouched


class TestResolveManaged:
    def test_arns_pass_through_without_lookup(self):
        iam, stubber = stubbed_iam()
        assert resolve_managed([RO, "arn:aws:iam::123456789012:policy/Mine"], ACCOUNT, iam) == [
            RO, "arn:aws:iam::123456789012:policy/Mine",
        ]
        stubber.assert_no_pending_responses()

    def test_aws_managed_name(self):
        iam, stubber = stubbed_iam(("arn:aws:iam::aws:policy/job-function/ViewOnlyAccess", True))
        assert resolve_managed(["job-function/ViewOnlyAccess"], ACCOUNT, iam) == [
            "arn:aws:iam::aws:policy/job-function/ViewOnlyAccess",
        ]
        stubber.assert_no_pending_responses()

    def test_customer_managed_name_after_aws_miss(self):
        iam, stubber = stubbed_iam(
            ("arn:aws:iam::aws:policy/TeamPolicy", False),
            (f"arn:aws:iam::{ACCOUNT}:policy/TeamPolicy", True),
        )
        assert resolve_managed(["TeamPolicy"], ACCOUNT, iam) == [f"arn:aws:iam::{ACCOUNT}:policy/TeamPolicy"]
        stubber.assert_no_pending_responses()

    def test_unknown_name_fails_closed(self):
        iam, stubber = stubbed_iam(("arn:aws:iam::aws:policy/Nope", False), (f"arn:aws:iam::{ACCOUNT}:policy/Nope", False))
        add_list_policies(stubber, "AWS", ["ReadOnlyAccess"])
        add_list_policies(stubber, "Local", ["TeamPolicy"])
        with pytest.raises(PolicyError, match="neither an AWS managed policy nor.*short form"):
            resolve_managed(["Nope"], ACCOUNT, iam)
        stubber.assert_no_pending_responses()

    @pytest.mark.parametrize(
        "ref,expected",
        [
            ("POWERUSER", "arn:aws:iam::aws:policy/PowerUserAccess"),
            ("poweruseraccess", "arn:aws:iam::aws:policy/PowerUserAccess"),
            ("job-function/viewonly", "arn:aws:iam::aws:policy/job-function/ViewOnlyAccess"),
        ],
    )
    def test_short_forms_match_case_and_access_suffix(self, ref, expected):
        """`poweruser` -> PowerUserAccess without a dictionary: case-insensitive, 'Access' appended if needed."""
        iam, stubber = stubbed_iam((f"arn:aws:iam::aws:policy/{ref}", False), (f"arn:aws:iam::{ACCOUNT}:policy/{ref}", False))
        add_list_policies(stubber, "AWS", ["AmazonS3ReadOnlyAccess", "ReadOnlyAccess", "PowerUserAccess", "job-function/ViewOnlyAccess"])
        assert resolve_managed([ref], ACCOUNT, iam) == [expected]
        stubber.assert_no_pending_responses()

    @pytest.mark.parametrize("ref", ["readonly", "ReadOnly", "read-only", "READONLY"])
    def test_readonly_is_cactus_own_and_needs_no_lookup(self, ref):
        """AWS's ReadOnlyAccess is ~100,000 characters: `readonly` is Cactus's compact policy instead."""
        assert resolve_managed([ref], ACCOUNT, None) == [READONLY]

    def test_viewonly_is_cactus_own_too_and_aws_s_on_a_role(self):
        """`viewonly` shows what there is, never what it holds: Describe and List, no Get."""
        assert resolve_managed(["ViewOnly"], ACCOUNT, None) == ["viewonly"]
        assert resolve_managed(["viewonly"], ACCOUNT, None, role=True) == [
            "arn:aws:iam::aws:policy/job-function/ViewOnlyAccess"]
        [statement] = managed_statements(["viewonly"], None)
        # Only what ViewOnlyAccess itself grants: S3's two lists, not s3:List* (versions, uploads, access grants).
        assert {"s3:ListAllMyBuckets", "s3:ListBucket"} <= set(statement["Action"]) and "s3:List*" not in statement["Action"]
        assert not any(a.endswith(":Get*") or a in ("dynamodb:Query", "dynamodb:Scan") for a in statement["Action"])
        # ViewOnlyAccess has none of Secrets Manager's, nor SSM's DescribeParameters, nor CloudWatch's alarms.
        assert not any(a.split(":")[0] in ("secretsmanager", "ssm") or a == "cloudwatch:Describe*" for a in statement["Action"])
        assert describe_managed("viewonly") == "viewonly (cactus)"
        assert describe_managed("arn:aws:iam::aws:policy/job-function/ViewOnlyAccess") == "ViewOnlyAccess"

    def test_unrestricted_needs_no_iam_and_is_administrator_access_on_a_role(self):
        """Not narrowed by a policy of its own: the guards and the credentials it comes from decide."""
        assert resolve_managed(["Unrestricted"], ACCOUNT, None) == ["unrestricted"]
        assert resolve_managed(["unrestricted"], ACCOUNT, None, role=True) == ["arn:aws:iam::aws:policy/AdministratorAccess"]
        assert managed_statements(["unrestricted"], None) == [{"Effect": "Allow", "Action": "*", "Resource": "*"}]

    def test_unrestricted_offers_the_escalation_guard_on_both_credentials(self):
        """Allow * can rewrite IAM: the start offers `medium`, scoped or on a role (where nothing is read from IAM)."""
        scoped = resolve_policy(PolicySpec(managed=["unrestricted"]), ACCOUNT, None)
        assert "iam:PassRole" in escalation_actions(scoped)
        on_role = resolve_policy(PolicySpec(managed=["unrestricted"]), ACCOUNT, None, role=True)
        assert on_role.managed_arns == ["arn:aws:iam::aws:policy/AdministratorAccess"]
        assert "iam:PassRole" in escalation_actions(on_role)

    @pytest.mark.parametrize("ref", ["admin", "Administrator"])
    def test_admin_is_administrator_access_as_in_setup(self, ref):
        """'Access' appended does not reach AdministratorAccess: `admin` is named."""
        iam, stubber = stubbed_iam(("arn:aws:iam::aws:policy/AdministratorAccess", True))
        assert resolve_managed([ref], ACCOUNT, iam) == ["arn:aws:iam::aws:policy/AdministratorAccess"]
        stubber.assert_no_pending_responses()

    def test_short_form_falls_back_to_customer_managed_and_lists_once(self):
        iam, stubber = stubbed_iam(("arn:aws:iam::aws:policy/team", False), (f"arn:aws:iam::{ACCOUNT}:policy/team", False))
        add_list_policies(stubber, "AWS", ["ReadOnlyAccess"])
        add_list_policies(stubber, "Local", ["TeamAccess", "OtherAccess"], account=ACCOUNT)
        # The second name: two exact misses, then the cached listings (no further ListPolicies).
        stubber.add_client_error("get_policy", service_error_code="NoSuchEntity", expected_params={"PolicyArn": "arn:aws:iam::aws:policy/other"})
        stubber.add_client_error("get_policy", service_error_code="NoSuchEntity", expected_params={"PolicyArn": f"arn:aws:iam::{ACCOUNT}:policy/other"})
        assert resolve_managed(["team", "other"], ACCOUNT, iam) == [
            f"arn:aws:iam::{ACCOUNT}:policy/TeamAccess", f"arn:aws:iam::{ACCOUNT}:policy/OtherAccess",
        ]
        stubber.assert_no_pending_responses()  # one ListPolicies per scope, not per name

    def test_exact_normalized_name_beats_access_suffix_and_aws_beats_customer(self):
        iam, stubber = stubbed_iam(("arn:aws:iam::aws:policy/audit", False), (f"arn:aws:iam::{ACCOUNT}:policy/audit", False))
        add_list_policies(stubber, "AWS", ["AuditAccess", "Audit"])
        assert resolve_managed(["audit"], ACCOUNT, iam) == ["arn:aws:iam::aws:policy/Audit"]

        iam, stubber = stubbed_iam(("arn:aws:iam::aws:policy/audit", False), (f"arn:aws:iam::{ACCOUNT}:policy/audit", False))
        add_list_policies(stubber, "AWS", ["AuditAccess"])
        assert resolve_managed(["audit"], ACCOUNT, iam) == ["arn:aws:iam::aws:policy/AuditAccess"]  # Local never listed

    def test_ambiguous_short_form_is_an_error(self):
        iam, stubber = stubbed_iam(("arn:aws:iam::aws:policy/x", False), (f"arn:aws:iam::{ACCOUNT}:policy/x", False))
        add_list_policies(stubber, "AWS", ["X-Access", "XAccess"])
        with pytest.raises(PolicyError, match="ambiguous.*X-Access.*XAccess"):
            resolve_managed(["x"], ACCOUNT, iam)

    def test_list_denied_is_an_error_not_a_guess(self):
        iam, stubber = stubbed_iam(("arn:aws:iam::aws:policy/x", False), (f"arn:aws:iam::{ACCOUNT}:policy/x", False))
        stubber.add_client_error("list_policies", service_error_code="AccessDenied")
        with pytest.raises(PolicyError, match="iam:ListPolicies failed.*AccessDenied"):
            resolve_managed(["x"], ACCOUNT, iam)

    def test_access_denied_on_lookup_is_an_error_not_a_guess(self):
        iam = boto3.client("iam", region_name="us-east-1")
        stubber = Stubber(iam)
        stubber.add_client_error("get_policy", service_error_code="AccessDenied")
        stubber.activate()
        # Said as what it means: the profile cannot read IAM (PowerUserAccess), and what to do instead.
        with pytest.raises(PolicyError, match="may not call iam:GetPolicy.*PowerUserAccess.*inline file"):
            resolve_managed(["X"], ACCOUNT, iam)

    def test_another_lookup_error_names_its_code(self):
        iam = boto3.client("iam", region_name="us-east-1")
        stubber = Stubber(iam)
        stubber.add_client_error("get_policy", service_error_code="Throttling")
        stubber.activate()
        with pytest.raises(PolicyError, match="iam:GetPolicy.*failed .Throttling"):
            resolve_managed(["X"], ACCOUNT, iam)

    def test_duplicates_collapse_and_limit_applies(self):
        iam, _ = stubbed_iam()
        assert resolve_managed([RO, RO], ACCOUNT, iam) == [RO]
        with pytest.raises(PolicyError, match="at most 10"):
            resolve_managed([f"arn:aws:iam::aws:policy/P{i}" for i in range(11)], ACCOUNT, iam)


class FakeIam:
    """IAM's GetPolicy/GetPolicyVersion: the managed policies' documents, by ARN."""

    def __init__(self, documents):
        self.documents, self.read = documents, []

    def get_policy(self, PolicyArn):
        return {"Policy": {"DefaultVersionId": "v3"}}

    def get_policy_version(self, PolicyArn, VersionId):
        self.read.append((PolicyArn, VersionId))
        if PolicyArn not in self.documents:
            raise ClientError({"Error": {"Code": "AccessDenied", "Message": "no"}}, "GetPolicyVersion")
        return {"PolicyVersion": {"Document": self.documents[PolicyArn]}}


POWER_USER = "arn:aws:iam::aws:policy/PowerUserAccess"
POWER_USER_DOC = {"Version": "2012-10-17", "Statement": [
    {"Sid": "NotIam", "Effect": "Allow", "NotAction": ["iam:*", "organizations:*", "account:*"], "Resource": "*"},
    {"Sid": "SomeIam", "Effect": "Allow", "Action": ["iam:CreateServiceLinkedRole", "iam:ListRoles"], "Resource": "*"}]}


class TestNamedPolicies:
    def test_readonly_is_reads_of_the_services_a_build_session_uses(self):
        [statement] = readonly_statements()
        assert statement["Effect"] == "Allow" and statement["Resource"] == "*"
        actions = statement["Action"]
        assert "s3:Get*" in actions and "ec2:Describe*" in actions and "iam:List*" in actions
        # No secret values, and no wildcard on the service (IAM refuses `*:Get*`).
        assert "secretsmanager:Get*" not in actions and all(not a.startswith("*") for a in actions)
        for action in actions:
            assert re.fullmatch(r"[a-z0-9-]+:[A-Za-z*]+", action), action

    def test_readonly_leaves_room_for_grants(self):
        document, _ = compose_inline(named=readonly_statements())
        assert INLINE_POLICY_MAX_CHARS - len(document) >= 650

    def test_the_agent_cannot_mint_keys_the_host_never_recorded(self):
        """The session layer is the last: its credentials may not call GetScopedCredentials (a new, unknown key)."""
        document, _ = compose_inline(named=[{"Effect": "Allow", "Action": "*", "Resource": "*"}])
        last = json.loads(document)["Statement"][-1]
        assert last == {"Sid": "DenyRescope", "Effect": "Deny", "Action": "sts:GetScopedCredentials",
                        "Resource": "*"}
        role = resolve_policy(PolicySpec(managed=["readonly"]), ACCOUNT, None, role=True)
        assert json.loads(role.inline_document)["Statement"][-1]["Sid"] == "DenyRescope"

    def test_a_managed_policy_is_copied_without_its_sids(self):
        iam = FakeIam({POWER_USER: POWER_USER_DOC})
        statements = managed_statements([POWER_USER], iam)
        assert [s.get("Sid") for s in statements] == [None, None] and statements[0]["NotAction"][0] == "iam:*"
        assert iam.read == [(POWER_USER, "v3")]  # its default version

    def test_an_unreadable_managed_policy_says_what_is_needed(self):
        with pytest.raises(PolicyError, match="iam:GetPolicyVersion"):
            managed_statements(["arn:aws:iam::aws:policy/Mine"], FakeIam({}))

    def test_a_managed_policy_too_large_points_to_readonly(self):
        huge = {"Version": "2012-10-17", "Statement": [
            {"Effect": "Allow", "Action": [f"svc{i}:Get*" for i in range(300)], "Resource": "*"}]}
        with pytest.raises(PolicyError, match=r"named policies ~\d+\).*ReadOnlyAccess.*readonly and viewonly are Cactus's own"):
            resolve_policy(PolicySpec(managed=[RO]), ACCOUNT, FakeIam({RO: huge}))

    def test_saved_grants_that_no_longer_fit_are_named(self):
        """Grants saved before (no size limit beside a managed ARN) may not fit beside `readonly` now."""
        grants = [{"Sid": f"Grant{i}", "Effect": "Allow", "Action": [f"svc{i}:Action{j}" for j in range(8)],
                   "Resource": f"arn:aws:svc{i}:eu-west-1:123456789012:thing/name-{i}"} for i in range(6)]
        with pytest.raises(PolicyError, match=r"named policies ~\d+, granted statements ~\d+\).*take back grants"):
            resolve_policy(PolicySpec(managed=["readonly"]), ACCOUNT, None, grants=grants)


class TestInline:
    def test_load_valid_file(self, tmp_path):
        f = tmp_path / "p.json"
        f.write_text(json.dumps(allow_doc("s3:GetObject")))
        assert load_inline_file(f)["Statement"][0]["Action"] == ["s3:GetObject"]

    @pytest.mark.parametrize(
        "content,match",
        [
            ("not json", "not valid JSON"),
            ("[]", "must be an object"),
            ('{"Version": "2008-10-17", "Statement": []}', "Version"),
            ('{"Version": "2012-10-17", "Statement": []}', "non-empty list"),
            ('{"Version": "2012-10-17", "Statement": [{"Effect": "Maybe", "Action": "*", "Resource": "*"}]}', "Effect"),
            ('{"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Resource": "*"}]}', "Action"),
            ('{"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "*"}]}', "Resource"),
            (json.dumps(allow_doc("s3:*", sid=ASSUME_ROLE_DENY_SID)), "reserved"),
        ],
    )
    def test_rejects_bad_files(self, tmp_path, content, match):
        f = tmp_path / "p.json"
        f.write_text(content)
        with pytest.raises(PolicyError, match=match):
            load_inline_file(f)

    def test_missing_file(self, tmp_path):
        with pytest.raises(PolicyError, match="cannot read"):
            load_inline_file(tmp_path / "missing.json")

    def test_an_empty_session_layer_is_refused(self):
        with pytest.raises(PolicyError, match="empty"):
            compose_inline(None)

    def test_named_then_custom_then_grants(self):
        grant = {"Sid": "Grant1", "Effect": "Allow", "Action": "s3:PutObject", "Resource": "*"}
        document, _ = compose_inline(allow_doc("lambda:*", sid="Custom"), [grant], [{"Effect": "Allow", "Action": "ec2:Describe*", "Resource": "*"}])
        assert [s.get("Sid") for s in json.loads(document)["Statement"]] == [None, "Custom", "Grant1", "DenyRescope"]

    def test_single_statement_object_is_accepted(self):
        doc = {"Version": "2012-10-17", "Statement": {"Effect": "Allow", "Action": "s3:*", "Resource": "*"}}
        assert len(json.loads(compose_inline(doc)[0])["Statement"]) == 2  # and the re-scoping deny

    def test_size_warning_and_limit(self):
        big = allow_doc(*[f"svc:Action{i:04d}" for i in range(95)])
        document, warnings = compose_inline(big)
        assert len(document) <= INLINE_POLICY_MAX_CHARS
        assert warnings and "characters" in warnings[0]

        with pytest.raises(PolicyError, match="GetScopedCredentials takes 2048"):
            compose_inline(allow_doc(*[f"svc:Action{i:04d}" for i in range(200)]))


class TestGuardLayers:
    def test_allow_everything_then_the_denies(self):
        [layer] = guard_layers([ASSUME_ROLE_DENY])
        statements = json.loads(layer)["Statement"]
        assert statements[0] == {"Effect": "Allow", "Action": "*", "Resource": "*"}
        assert statements[1] == ASSUME_ROLE_DENY and ASSUME_ROLE_DENY["Action"][0] == "sts:AssumeRo*"

    def test_denies_that_do_not_fit_one_layer_take_a_second(self):
        denies = [{"Sid": f"DenyX{i}", "Effect": "Deny", "Action": [f"svc:Action{j:04d}" for j in range(40)],
                   "Resource": "*"} for i in range(3)]
        layers = guard_layers(denies)
        assert len(layers) == 2 and all(len(layer) <= INLINE_POLICY_MAX_CHARS for layer in layers)
        assert all(json.loads(layer)["Statement"][0]["Action"] == "*" for layer in layers)

    def test_then_the_session_layer_s_free_room(self):
        """A deny counts the same in any layer: what the guard layers cannot hold goes beside the session's."""
        denies = [{"Sid": f"DenyX{i}", "Effect": "Deny", "Action": [f"svc:Action{j:04d}" for j in range(60)],
                   "Resource": "*"} for i in range(3)]
        session = [{"Effect": "Allow", "Action": "s3:Get*", "Resource": "*"}]
        layers = pack_layers(denies, None, session)
        assert len(layers) == 3 and all(len(layer) <= INLINE_POLICY_MAX_CHARS for layer in layers)
        last = json.loads(layers[-1])["Statement"]
        assert last[0] == session[0] and last[-1]["Sid"] == "DenyRescope" and len(last) == 3
        # Every action of every deny is still denied somewhere.
        packed = [s for layer in layers for s in json.loads(layer)["Statement"] if s["Effect"] == "Deny"]
        assert {a for s in packed for a in s["Action"] if a.startswith("svc:")} == {
            f"svc:Action{j:04d}" for j in range(60)}

    def test_a_deny_too_long_for_any_room_left_is_cut_in_two(self):
        big = {"Sid": "DenyBig", "Effect": "Deny", "Action": [f"svc:Action{j:04d}" for j in range(150)],
               "Resource": "*"}
        layers = guard_layers([big])
        halves = [json.loads(layer)["Statement"][1] for layer in layers]
        assert len(layers) == 2 and halves[0]["Sid"] == "DenyBig" and "Sid" not in halves[1]
        assert halves[0]["Action"] + halves[1]["Action"] == big["Action"]

    def test_denies_beyond_three_layers_are_refused(self):
        denies = [{"Sid": f"DenyX{i}", "Effect": "Deny", "Action": [f"svc:Action{j:04d}" for j in range(80)],
                   "Resource": "*"} for i in range(4)]
        with pytest.raises(PolicyError, match="do not fit.*lower a guard"):
            pack_layers(denies, None, [{"Effect": "Allow", "Action": "s3:Get*", "Resource": "*"}])

    @pytest.mark.parametrize("deny", [
        {"Sid": "Everything", "Effect": "Deny", "Action": "*", "Resource": "*"},
        {"Sid": "AllSts", "Effect": "Deny", "Action": ["sts:*"], "Resource": "*",
         "Condition": {"Bool": {"aws:ViaAWSService": "false"}}},
        {"Sid": "AllButS3", "Effect": "Deny", "NotAction": "s3:*", "Resource": "*"},
    ])
    def test_a_deny_that_would_refuse_the_next_layer_is_refused(self, deny):
        """The session layer is added on the guard layer's credentials: a deny of that call leaves none."""
        with pytest.raises(PolicyError, match=r"covers sts:GetScopedCredentials.*NotAction"):
            guard_layers([deny])

    def test_the_tool_s_own_denies_leave_the_next_layer_alone(self):
        from cactus.escalation import inline_deny_statements
        from cactus.exfiltration import exfiltration_deny
        from cactus.policies import MCP_ONLY_DENY
        from cactus.remote import instance_deny_statements
        denies = [*inline_deny_statements("high", enabled=True), *exfiltration_deny(ACCOUNT, "account"),
                  *instance_deny_statements(), MCP_ONLY_DENY]
        for deny in denies:
            guard_layers([deny])


class TestResolvePolicy:
    def test_named_plus_inline(self, tmp_path):
        f = tmp_path / "extra.json"
        f.write_text(json.dumps(allow_doc("lambda:InvokeFunction", sid="Extra")))
        resolved = resolve_policy(PolicySpec(managed=["readonly"], inline_file=f), ACCOUNT, None)
        assert resolved.managed_arns == [READONLY]
        assert resolved.inline_file == str(f)
        assert [s.get("Sid") for s in json.loads(resolved.inline_document)["Statement"]] == [None, "Extra",
                                                                                              "DenyRescope"]
        assert resolved.to_dict()["managed"] == [READONLY]
        # The always-on deny of sts:AssumeRo* is left out: neither readonly nor the file allows it.
        assert resolved.to_dict()["guard"] == []
        assert len(resolved.layers()) == 1 and resolved.layers()[-1] == resolved.inline_document
        # A grant that allows it brings the deny back, in a guard layer of its own.
        granted = resolved.with_grants([{"Sid": "G", "Effect": "Allow", "Action": "sts:AssumeRole", "Resource": "*"}])
        assert [s.get("Sid") for s in granted.to_dict()["guard"][0]["Statement"]] == [None, ASSUME_ROLE_DENY_SID]


class TestJobFunctionParts:
    """netadmin, dbadmin, sysadmin: Cactus's parts of AWS's job functions, which fit; the job functions on a role."""

    @pytest.mark.parametrize("name, job", [("netadmin", "NetworkAdministrator"), ("dbadmin", "DatabaseAdministrator"),
                                           ("sysadmin", "SystemAdministrator")])
    def test_they_fit_with_room_for_grants_and_are_the_job_function_on_a_role(self, name, job):
        policy = resolve_policy(PolicySpec(managed=[name]), ACCOUNT, None)
        assert INLINE_POLICY_MAX_CHARS - len(policy.layers()[-1]) > 500
        on_role = resolve_policy(PolicySpec(managed=[name]), ACCOUNT, None, role=True)
        assert on_role.managed_arns == [f"arn:aws:iam::aws:policy/job-function/{job}"]


class TestCompactNamed:
    """policies.compact_named: what the named policies allow, in fewer characters."""

    @pytest.mark.parametrize("wider, narrower, covers", [
        ("ec2:*", "ec2:Describe*", True), ("ec2:Describe*", "ec2:DescribeVpcs", True), ("*", "s3:Get*", True),
        ("ec2:Describe*", "ec2:*", False), ("ec2:DescribeVpcs", "ec2:Describe*", False),
        ("s3:Get*", "s3:GetObject*", True), ("s3:Get?bject", "s3:GetObject", True), ("s3:GetObject", "s3:Get?bject", False),
        ("EC2:describe*", "ec2:DescribeVpcs", True), ("logs:Describe*", "logs:DescribeLogGroups", True)])
    def test_pattern_covers(self, wider, narrower, covers):
        from cactus.policies import pattern_covers
        assert pattern_covers(wider, narrower) is covers

    def test_what_another_allows_everywhere_is_left_out_and_alike_statements_merge(self):
        from cactus.policies import compact_named
        named = [*readonly_statements(),
                 {"Effect": "Allow", "Action": ["lambda:*", "ec2:DescribeVpcs", "logs:DescribeLogGroups"], "Resource": "*"},
                 {"Effect": "Allow", "Action": "iam:PassRole", "Resource": "*",
                  "Condition": {"StringEquals": {"iam:PassedToService": "lambda.amazonaws.com"}}},
                 {"Effect": "Allow", "Action": "ec2:CreateTags", "Resource": "arn:aws:ec2:*:*:subnet/*"},
                 # Allowed everywhere by readonly already: nothing of it is left.
                 {"Effect": "Allow", "Action": "ec2:DescribeSubnets", "Resource": "arn:aws:ec2:*:*:subnet/*"}]
        compact = compact_named(named)
        actions = [a for s in compact for a in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])]
        # readonly's lambda:Get*/List* go under lambda:*; DescribeVpcs and DescribeLogGroups under readonly's.
        assert "lambda:*" in actions and "lambda:Get*" not in actions and "ec2:DescribeVpcs" not in actions
        assert "logs:DescribeLogGroups" not in actions and "ec2:Describe*" in actions
        assert sum(1 for s in compact if s.get("Resource") == "*" and "Condition" not in s) == 1  # merged
        # A conditioned statement, and one on other resources, are kept whole.
        assert any(s.get("Condition") for s in compact)
        assert [s["Action"] for s in compact if s.get("Resource") == "arn:aws:ec2:*:*:subnet/*"] == ["ec2:CreateTags"]

    def test_alone_readonly_is_unchanged_and_a_duplicate_is_kept_once(self):
        from cactus.policies import compact_named
        assert compact_named(readonly_statements()) == readonly_statements()
        twice = compact_named([*readonly_statements(), *readonly_statements()])
        assert twice == readonly_statements()

    def test_a_sid_and_a_deny_are_kept_as_they_are(self):
        from cactus.policies import compact_named
        own = [{"Effect": "Allow", "Action": "s3:*", "Resource": "*"},
               {"Sid": "Mine", "Effect": "Allow", "Action": "s3:GetObject", "Resource": "*"},
               {"Effect": "Deny", "Action": "s3:GetObject", "Resource": "*"}]
        assert compact_named(own) == own


class TestFitDenies:
    """policies.fit_denies: a deny of what the session layer never allows only takes room."""

    @pytest.mark.parametrize("a, b, overlap", [
        ("ec2:*", "ec2:Delete*", True), ("s3:Get*", "s3:Delete*", False), ("*", "kms:Schedule*", True),
        ("iam:*AccessKey", "iam:Get*", True), ("ec2:DeleteVpc", "ec2:Delete*", True), ("ec2:DeleteVpc", "ec2:Get*", False),
        ("EC2:delete*", "ec2:DELETEvpc", True), ("s3:?etObject", "s3:GetObject", True), ("sqs:Purge*", "sns:*", False),
        ("apigateway:DELETE", "apigateway:GET", False)])
    def test_patterns_overlap(self, a, b, overlap):
        from cactus.policies import patterns_overlap
        assert patterns_overlap(a, b) is overlap and patterns_overlap(b, a) is overlap

    def test_only_what_the_session_can_reach_is_denied(self):
        from cactus.destructive import destructive_deny
        from cactus.policies import MCP_ONLY_DENY, fit_denies
        [on] = destructive_deny("on", "ws")
        assert fit_denies([on], readonly_statements()) == []
        [kept] = fit_denies([on], allow_doc("s3:*", "lambda:InvokeFunction")["Statement"])
        assert kept["Sid"] == on["Sid"] and {a.split(":")[0] for a in kept["Action"]} == {"s3"}
        # Allow * and NotAction allow nearly everything: nothing is left out.
        assert fit_denies([on], [{"Effect": "Allow", "Action": "*", "Resource": "*"}]) == [on]
        assert fit_denies([on], [{"Effect": "Allow", "NotAction": "iam:*", "Resource": "*"}]) == [on]
        # A NotAction deny (mcp_only) is never cut.
        assert fit_denies([MCP_ONLY_DENY], readonly_statements()) == [MCP_ONLY_DENY]

    def test_a_request_for_what_a_guard_denies_is_named(self):
        from cactus.destructive import destructive_deny
        policy = resolve_policy(PolicySpec(managed=["readonly"]), ACCOUNT, None,
                                deny_statements=destructive_deny("on", "ws"))
        assert policy.guard_denied(["ec2:DisableTransitGatewayRouteTablePropagation", "ec2:*", "s3:GetObject"]) == [
            "ec2:DisableTransitGatewayRouteTablePropagation", "ec2:*"]
        # `own` depends on the resource: not named here.
        own = resolve_policy(PolicySpec(managed=["readonly"]), ACCOUNT, None,
                             deny_statements=destructive_deny("own", "ws"))
        assert own.guard_denied(["ec2:TerminateInstances"]) == []

    def test_inline_only_with_allow_is_fine(self, tmp_path):
        f = tmp_path / "only.json"
        f.write_text(json.dumps(allow_doc("s3:ListAllMyBuckets")))
        assert resolve_policy(PolicySpec(inline_file=f), ACCOUNT, None).managed_arns == []

    def test_nothing_allowed_fails_closed(self, tmp_path):
        f = tmp_path / "deny.json"
        f.write_text(json.dumps({"Version": "2012-10-17", "Statement": [{"Effect": "Deny", "Action": "*", "Resource": "*"}]}))
        with pytest.raises(PolicyError, match="no Allow statement"):
            resolve_policy(PolicySpec(inline_file=f), ACCOUNT, None)

    def test_grants_come_after_the_custom_statements(self, tmp_path):
        f = tmp_path / "extra.json"
        f.write_text(json.dumps(allow_doc("lambda:InvokeFunction", sid="Custom")))
        grant = {"Sid": "Grant1", "Effect": "Allow", "Action": ["s3:PutObject"], "Resource": ["arn:aws:s3:::b/*"]}
        resolved = resolve_policy(PolicySpec(managed=[POWER_USER], inline_file=f), ACCOUNT,
                                  FakeIam({POWER_USER: POWER_USER_DOC}), [grant])
        statements = json.loads(resolved.inline_document)["Statement"]
        assert [s.get("Sid") for s in statements] == [None, None, "Custom", "Grant1", "DenyRescope"]
        assert resolved.grants == [grant] and resolved.custom == allow_doc("lambda:InvokeFunction", sid="Custom")
        assert resolved.to_dict()["grants"] == ["Grant1"]
        assert describe_inline(resolved) == f"{f} + 1 granted statement(s)"

        widened = resolved.with_grants([grant, {**grant, "Sid": "Grant2"}])
        assert [s.get("Sid") for s in json.loads(widened.inline_document)["Statement"]][-3:] == [
            "Grant1", "Grant2", "DenyRescope"]
        assert resolved.grants == [grant]  # the original is untouched

    def test_the_data_perimeter_example_fits_next_to_readonly(self):
        """examples/policies/data-perimeter.json, from Session policies: a deny, with room left for grants."""
        from pathlib import Path

        from cactus.escalation import inline_deny_statements

        example = Path(__file__).resolve().parent.parent / "examples" / "policies" / "data-perimeter.json"
        resolved = resolve_policy(PolicySpec(managed=["readonly"], inline_file=example), ACCOUNT, None,
                                  deny_statements=inline_deny_statements("high", True))
        [perimeter] = [st for st in json.loads(resolved.inline_document)["Statement"] if st.get("Sid") == "KeepDataInThisAccount"]
        assert perimeter["Condition"] == {"StringNotEquals": {"aws:ResourceAccount": "${aws:PrincipalAccount}"}}
        assert len(resolved.inline_document) < 1800  # the guards are in their own layer

    def test_grants_alone_count_as_an_allow(self, tmp_path):
        grant = {"Sid": "Grant1", "Effect": "Allow", "Action": ["s3:PutObject"], "Resource": ["*"]}
        resolved = resolve_policy(PolicySpec(managed=[]), ACCOUNT, None, [grant])
        assert resolved.grants == [grant]
        with pytest.raises(PolicyError, match="no Allow statement"):
            resolve_policy(PolicySpec(managed=[]), ACCOUNT, None, [{**grant, "Effect": "Deny"}])


class TestGrantsFile:
    """workspaces/<hash>/policies/<profile>.json: written by `A`, merged at every start."""

    def test_missing_means_none(self, tmp_path):
        assert load_grants(tmp_path / "none.json") == []

    def test_save_appends_and_load_reads_back(self, tmp_path):
        path = tmp_path / "policies" / "default.json"
        first = {"Sid": "Grant1", "Effect": "Allow", "Action": ["s3:PutObject"], "Resource": ["arn:aws:s3:::b/*"]}
        second = {"Sid": "Grant2", "Effect": "Allow", "Action": ["s3:GetObject"], "Resource": ["arn:aws:s3:::b/*"]}
        save_grant(path, [first])
        save_grant(path, [second])
        assert load_grants(path) == [first, second]
        document = json.loads(path.read_text())
        assert document["Version"] == "2012-10-17"
        assert os.stat(path).st_mode & 0o777 == 0o600
        assert os.stat(path.parent).st_mode & 0o777 == 0o700

    def test_hand_edited_file_is_validated_like_an_inline_file(self, tmp_path):
        path = tmp_path / "default.json"
        path.write_text(json.dumps({"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "s3:*"}]}))
        with pytest.raises(PolicyError, match="needs Resource"):
            load_grants(path)
        path.write_text(json.dumps({"Version": "2012-10-17", "Statement": [{"Sid": ASSUME_ROLE_DENY_SID, "Effect": "Deny", "Action": "*", "Resource": "*"}]}))
        with pytest.raises(PolicyError, match="reserved"):
            load_grants(path)


def test_describe_managed():
    assert describe_managed(READONLY) == "readonly (cactus)"
    assert describe_managed(RO) == "ReadOnlyAccess"
    assert describe_managed(f"arn:aws:iam::{ACCOUNT}:policy/X") == f"arn:aws:iam::{ACCOUNT}:policy/X"


class TestEscalationActions:
    """Read from the session layer: the user's own permissions are the ceiling, not read here."""

    def test_admin_is_broad_readonly_and_power_user_are_not(self):
        admin = resolve_policy(PolicySpec(), ACCOUNT, None, [{"Effect": "Allow", "Action": "*", "Resource": "*"}])
        assert "iam:PassRole" in escalation_actions(admin)
        assert escalation_actions(resolve_policy(PolicySpec(managed=["readonly"]), ACCOUNT, None)) == []
        power = resolve_policy(PolicySpec(managed=[POWER_USER]), ACCOUNT, FakeIam({POWER_USER: POWER_USER_DOC}))
        assert escalation_actions(power) == []


class TestCactusRolePolicy:
    """On a cactus role: named policies by ARN, one inline document with the denies, the file and the grants."""

    def test_named_policies_go_by_arn_and_readonly_is_read_only_access(self):
        iam = FakeIam({POWER_USER: POWER_USER_DOC})
        policy = resolve_policy(PolicySpec(managed=["readonly", POWER_USER]), ACCOUNT, iam, role=True)
        assert policy.role and policy.managed_arns == [RO, POWER_USER]
        inline = json.loads(policy.inline_document)
        assert [s.get("Sid") for s in inline["Statement"]] == [ASSUME_ROLE_DENY_SID, "DenyRescope"]  # denies alone
        assert iam.read == [(POWER_USER, "v3")]  # read for the checks only; ReadOnlyAccess never
        assert policy.to_dict()["role"] and describe_managed(RO) == "ReadOnlyAccess"

    def test_grants_are_recomposed_into_the_inline_document(self):
        policy = resolve_policy(PolicySpec(managed=["readonly"]), ACCOUNT, None, role=True)
        grant = {"Sid": "Grant1", "Effect": "Allow", "Action": "s3:GetObject", "Resource": "arn:aws:s3:::b/*"}
        assert "Grant1" in policy.with_grants([grant]).inline_document
        # No guard: only the re-scoping deny inline, the ARNs allow.
        assert [s["Sid"] for s in json.loads(policy.with_denies([]).inline_document)["Statement"]] == ["DenyRescope"]

    def test_an_inline_policy_over_the_limit_names_what_to_do(self):
        big = [{"Sid": f"G{i}", "Effect": "Allow", "Action": "s3:GetObject", "Resource": f"arn:aws:s3:::bucket-{i:04d}/*"}
               for i in range(40)]
        with pytest.raises(PolicyError, match="AssumeRole takes 2048.*name managed policies instead"):
            resolve_policy(PolicySpec(managed=["readonly"]), ACCOUNT, None, big, role=True)

    def test_unreadable_named_policies_are_a_warning_on_a_role(self):
        """AssumeRole needs only the ARNs: a profile that cannot read IAM is warned, not refused."""
        policy = resolve_policy(PolicySpec(managed=[POWER_USER]), ACCOUNT, FakeIam({}), role=True)
        assert policy.managed_arns == [POWER_USER] and "cannot be read" in policy.warnings[0]

    def test_admin_by_arn_is_broad_on_a_role(self):
        admin = "arn:aws:iam::aws:policy/AdministratorAccess"
        iam = FakeIam({admin: {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "*", "Resource": "*"}]}})
        assert "iam:PassRole" in escalation_actions(resolve_policy(PolicySpec(managed=[admin]), ACCOUNT, iam, role=True))
