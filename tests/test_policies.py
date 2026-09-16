"""Profile expansion, rule selection, name resolution and inline composition."""

import json

import boto3
import pytest
from botocore.stub import Stubber

from claude_session.config import DEFAULT_SESSION_POLICY_ARN, PoliciesConfig, PolicyRule, PolicySpec
from claude_session.policies import (
    ASSUME_ROLE_DENY,
    ASSUME_ROLE_DENY_SID,
    INLINE_POLICY_MAX_CHARS,
    PolicyError,
    compose_inline,
    describe_managed,
    expand_profiles,
    load_inline_file,
    resolve_managed,
    resolve_policy,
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

    def test_override_beats_everything(self):
        override = PolicySpec(managed=["Override"])
        assert select_spec("prod-payments", self.POLICIES, override) is override

    def test_builtin_default(self):
        assert select_spec("anything", PoliciesConfig()).managed == [DEFAULT_SESSION_POLICY_ARN]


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
        iam, _ = stubbed_iam(("arn:aws:iam::aws:policy/Nope", False), (f"arn:aws:iam::{ACCOUNT}:policy/Nope", False))
        with pytest.raises(PolicyError, match="neither an AWS managed policy nor"):
            resolve_managed(["Nope"], ACCOUNT, iam)

    def test_access_denied_on_lookup_is_an_error_not_a_guess(self):
        iam = boto3.client("iam", region_name="us-east-1")
        stubber = Stubber(iam)
        stubber.add_client_error("get_policy", service_error_code="AccessDenied")
        stubber.activate()
        with pytest.raises(PolicyError, match="iam:GetPolicy.*AccessDenied"):
            resolve_managed(["X"], ACCOUNT, iam)

    def test_duplicates_collapse_and_limit_applies(self):
        iam, _ = stubbed_iam()
        assert resolve_managed([RO, RO], ACCOUNT, iam) == [RO]
        with pytest.raises(PolicyError, match="at most 10"):
            resolve_managed([f"arn:aws:iam::aws:policy/P{i}" for i in range(11)], ACCOUNT, iam)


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

    def test_compose_without_custom_is_the_deny_alone(self):
        document, warnings = compose_inline(None)
        parsed = json.loads(document)
        assert parsed["Statement"] == [ASSUME_ROLE_DENY]
        assert set(ASSUME_ROLE_DENY["Action"]) == {
            "sts:AssumeRole", "sts:AssumeRoleWithSAML", "sts:AssumeRoleWithWebIdentity", "sts:GetFederationToken",
        }
        assert warnings == []

    def test_compose_appends_the_deny_to_custom_statements(self):
        document, _ = compose_inline(allow_doc("lambda:*", sid="Custom"))
        statements = json.loads(document)["Statement"]
        assert [s.get("Sid") for s in statements] == ["Custom", ASSUME_ROLE_DENY_SID]
        assert statements[-1]["Effect"] == "Deny"

    def test_single_statement_object_is_accepted(self):
        doc = {"Version": "2012-10-17", "Statement": {"Effect": "Allow", "Action": "s3:*", "Resource": "*"}}
        assert len(json.loads(compose_inline(doc)[0])["Statement"]) == 2

    def test_size_warning_and_limit(self):
        big = allow_doc(*[f"svc:Action{i:04d}" for i in range(95)])
        document, warnings = compose_inline(big)
        assert len(document) <= INLINE_POLICY_MAX_CHARS
        assert warnings and "characters" in warnings[0]

        with pytest.raises(PolicyError, match="AssumeRole allows"):
            compose_inline(allow_doc(*[f"svc:Action{i:04d}" for i in range(200)]))


class TestResolvePolicy:
    def test_managed_plus_inline(self, tmp_path):
        f = tmp_path / "extra.json"
        f.write_text(json.dumps(allow_doc("lambda:InvokeFunction")))
        iam, _ = stubbed_iam()
        resolved = resolve_policy(PolicySpec(managed=[RO], inline_file=f), ACCOUNT, iam)
        assert resolved.managed_arns == [RO]
        assert resolved.inline_file == str(f)
        assert json.loads(resolved.inline_document)["Statement"][-1]["Sid"] == ASSUME_ROLE_DENY_SID
        assert resolved.to_dict()["managed"] == [RO]

    def test_inline_only_with_allow_is_fine(self, tmp_path):
        f = tmp_path / "only.json"
        f.write_text(json.dumps(allow_doc("s3:ListAllMyBuckets")))
        iam, _ = stubbed_iam()
        assert resolve_policy(PolicySpec(inline_file=f), ACCOUNT, iam).managed_arns == []

    def test_nothing_allowed_fails_closed(self, tmp_path):
        f = tmp_path / "deny.json"
        f.write_text(json.dumps({"Version": "2012-10-17", "Statement": [{"Effect": "Deny", "Action": "*", "Resource": "*"}]}))
        iam, _ = stubbed_iam()
        with pytest.raises(PolicyError, match="no Allow statement"):
            resolve_policy(PolicySpec(inline_file=f), ACCOUNT, iam)


def test_describe_managed():
    assert describe_managed(RO) == "ReadOnlyAccess"
    assert describe_managed(f"arn:aws:iam::{ACCOUNT}:policy/X") == f"arn:aws:iam::{ACCOUNT}:policy/X"
