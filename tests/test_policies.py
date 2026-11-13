"""Profile expansion, rule selection, name resolution and inline composition."""

import json
import os

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import Stubber

from cactus.config import DEFAULT_SESSION_POLICY_ARN, PoliciesConfig, PolicyRule, PolicySpec
from cactus.policies import (
    ASSUME_ROLE_DENY,
    ASSUME_ROLE_DENY_SID,
    INLINE_POLICY_MAX_CHARS,
    PolicyError,
    compose_inline,
    describe_inline,
    describe_managed,
    expand_profiles,
    load_grants,
    load_inline_file,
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
        assert select_spec("anything", PoliciesConfig()).managed == [DEFAULT_SESSION_POLICY_ARN]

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
            ("readonly", RO),
            ("ReadOnly", RO),
            ("read-only", RO),
            ("readonlyaccess", RO),
            ("POWERUSER", "arn:aws:iam::aws:policy/PowerUserAccess"),
            ("viewonly", "arn:aws:iam::aws:policy/job-function/ViewOnlyAccess"),
            ("job-function/viewonly", "arn:aws:iam::aws:policy/job-function/ViewOnlyAccess"),
        ],
    )
    def test_short_forms_match_case_and_access_suffix(self, ref, expected):
        """`readonly` -> ReadOnlyAccess without a dictionary: case-insensitive, 'Access' appended if needed."""
        iam, stubber = stubbed_iam((f"arn:aws:iam::aws:policy/{ref}", False), (f"arn:aws:iam::{ACCOUNT}:policy/{ref}", False))
        add_list_policies(stubber, "AWS", ["AmazonS3ReadOnlyAccess", "ReadOnlyAccess", "PowerUserAccess", "job-function/ViewOnlyAccess"])
        assert resolve_managed([ref], ACCOUNT, iam) == [expected]
        stubber.assert_no_pending_responses()

    @pytest.mark.parametrize("ref", ["admin", "Administrator"])
    def test_admin_is_administrator_access_as_in_setup(self, ref):
        """'Access' appended does not reach AdministratorAccess: `admin` is named, as `cactus setup` names it."""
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
        # One wildcard covers AssumeRole and AssumeRoleWithSAML/WebIdentity, not AssumeRoot (the role
        # template denies it); GetFederationToken cannot be called with role credentials, so it is not listed.
        assert ASSUME_ROLE_DENY["Action"] == ["sts:AssumeRole*"]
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

    def test_grants_go_between_the_custom_statements_and_the_deny(self, tmp_path):
        f = tmp_path / "extra.json"
        f.write_text(json.dumps(allow_doc("lambda:InvokeFunction", sid="Custom")))
        grant = {"Sid": "Grant1", "Effect": "Allow", "Action": ["s3:PutObject"], "Resource": ["arn:aws:s3:::b/*"]}
        iam, _ = stubbed_iam()
        resolved = resolve_policy(PolicySpec(managed=[RO], inline_file=f), ACCOUNT, iam, [grant])
        statements = json.loads(resolved.inline_document)["Statement"]
        assert [s["Sid"] for s in statements] == ["Custom", "Grant1", ASSUME_ROLE_DENY_SID]
        assert resolved.grants == [grant] and resolved.custom == allow_doc("lambda:InvokeFunction", sid="Custom")
        assert resolved.to_dict()["grants"] == ["Grant1"]
        assert describe_inline(resolved) == f"{f} + 1 granted statement(s)"

        widened = resolved.with_grants([grant, {**grant, "Sid": "Grant2"}])
        assert [s["Sid"] for s in json.loads(widened.inline_document)["Statement"]] == ["Custom", "Grant1", "Grant2", ASSUME_ROLE_DENY_SID]
        assert resolved.grants == [grant]  # the original is untouched

    def test_the_data_perimeter_example_fits_next_to_a_managed_policy(self):
        """examples/policies/data-perimeter.json, from Session policies: a deny alone, with room left for grants."""
        from pathlib import Path

        from cactus.escalation import inline_deny_statements

        example = Path(__file__).resolve().parent.parent / "examples" / "policies" / "data-perimeter.json"
        resolved = resolve_policy(PolicySpec(managed=[RO], inline_file=example), ACCOUNT, None,
                                  deny_statements=inline_deny_statements("high", True))
        [perimeter] = [st for st in json.loads(resolved.inline_document)["Statement"] if st.get("Sid") == "KeepDataInThisAccount"]
        assert perimeter["Condition"] == {"StringNotEquals": {"aws:ResourceAccount": "${aws:PrincipalAccount}"}}
        assert len(resolved.inline_document) < 1800  # the highest guard level included

    def test_grants_alone_count_as_an_allow(self):
        grant = {"Sid": "Grant1", "Effect": "Allow", "Action": ["s3:PutObject"], "Resource": ["*"]}
        resolved = resolve_policy(PolicySpec(managed=["arn:aws:iam::aws:policy/X"]), ACCOUNT, None, [grant])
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
    assert describe_managed(RO) == "ReadOnlyAccess"
    assert describe_managed(f"arn:aws:iam::{ACCOUNT}:policy/X") == f"arn:aws:iam::{ACCOUNT}:policy/X"


class TestEffectiveEscalationActions:
    """Session policy AND role: both must allow an escalation action for it to count."""

    ADMIN = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "*", "Resource": "*"}]}

    class Iam:
        def __init__(self, documents, role_allows, role_inline=None, can_list=True):
            self.documents, self.role_allows, self.simulated = documents, role_allows, []
            self.role_inline, self.can_list = role_inline or {}, can_list

        def get_policy(self, PolicyArn):
            return {"Policy": {"DefaultVersionId": "v1"}}

        def get_policy_version(self, PolicyArn, VersionId):
            return {"PolicyVersion": {"Document": self.documents[PolicyArn]}}

        def simulate_principal_policy(self, PolicySourceArn, ActionNames):
            # As IAM's: no ResourceArns is "*", which a statement on specific ARNs does not match.
            self.simulated.append(ActionNames)
            return {"EvaluationResults": [
                {"EvalActionName": a, "EvalDecision": "allowed" if a in self.role_allows else "implicitDeny"}
                for a in ActionNames]}

        def _listing(self):
            if not self.can_list:
                raise ClientError({"Error": {"Code": "AccessDenied", "Message": "no"}}, "ListRolePolicies")

        def list_attached_role_policies(self, RoleName, **_):
            self._listing()
            return {"AttachedPolicies": [], "IsTruncated": False}

        def list_role_policies(self, RoleName, **_):
            self._listing()
            return {"PolicyNames": list(self.role_inline), "IsTruncated": False}

        def get_role_policy(self, RoleName, PolicyName):
            return {"PolicyDocument": self.role_inline[PolicyName]}

    PASS_SOME = {"Statement": [{"Effect": "Allow", "Action": "iam:PassRole",
                                "Resource": "arn:aws:iam::123456789012:role/app-*"}]}

    def policy(self, arn):
        from cactus.policies import compose_inline, ResolvedPolicy
        document, _ = compose_inline()
        return ResolvedPolicy(managed_arns=[arn], inline_document=document)

    def test_admin_session_on_a_role_that_allows_passrole(self):
        from cactus.policies import effective_escalation_actions
        arn = "arn:aws:iam::aws:policy/AdministratorAccess"
        iam = self.Iam({arn: self.ADMIN}, role_allows={"iam:PassRole"})
        assert effective_escalation_actions(iam, self.policy(arn), "arn:aws:iam::1:role/R") == ["iam:PassRole"]

    def test_a_role_allowed_on_some_roles_only_counts(self):
        """The simulator says implicitDeny on "*"; the role's own policy allows iam:PassRole on app-*."""
        from cactus.policies import effective_escalation_actions
        arn = "arn:aws:iam::aws:policy/AdministratorAccess"
        iam = self.Iam({arn: self.ADMIN}, role_allows=set(), role_inline={"pass": self.PASS_SOME})
        assert effective_escalation_actions(iam, self.policy(arn), "arn:aws:iam::1:role/R") == ["iam:PassRole"]

    def test_without_the_reads_the_simulator_stands(self):
        from cactus.policies import effective_escalation_actions
        arn = "arn:aws:iam::aws:policy/AdministratorAccess"
        iam = self.Iam({arn: self.ADMIN}, role_allows=set(), role_inline={"pass": self.PASS_SOME}, can_list=False)
        assert effective_escalation_actions(iam, self.policy(arn), "arn:aws:iam::1:role/R") == []

    def test_a_read_only_session_is_never_simulated(self):
        from cactus.policies import effective_escalation_actions
        arn = "arn:aws:iam::aws:policy/ReadOnlyAccess"
        read_only = {"Statement": [{"Effect": "Allow", "Action": ["iam:Get*", "iam:List*", "s3:Get*"], "Resource": "*"}]}
        iam = self.Iam({arn: read_only}, role_allows={"iam:PassRole"})
        assert effective_escalation_actions(iam, self.policy(arn), "arn:aws:iam::1:role/R") == []
        assert iam.simulated == []


class TestRoleSelfDenies:
    def test_explicit_denies_only(self):
        from cactus.escalation import ROLE_CHANGE_CHECKED, ROLE_POLICY_CHANGE_CHECKED
        from cactus.policies import role_self_denies
        seen = {}

        class Iam:
            def simulate_principal_policy(self, **kwargs):
                seen.setdefault("calls", []).append(kwargs)
                decisions = {"sts:AssumeRole": "explicitDeny", "iam:PutRolePolicy": "explicitDeny",
                             "iam:DeleteRole": "implicitDeny", "iam:CreatePolicyVersion": "explicitDeny"}
                return {"EvaluationResults": [{"EvalActionName": a, "EvalDecision": decisions.get(a, "allowed")}
                                              for a in kwargs["ActionNames"]]}

        role = "arn:aws:iam::123456789012:role/CactusAgentRole"
        assert role_self_denies(Iam(), role) == {"sts:AssumeRole", "iam:PutRolePolicy", "iam:CreatePolicyVersion"}
        first, versions, probe = seen["calls"]
        assert first["PolicySourceArn"] == role and first["ResourceArns"] == [role]
        assert first["ActionNames"] == ["sts:AssumeRole", *ROLE_CHANGE_CHECKED]
        # A new version of the role's deny policy would rewrite its denies.
        assert versions["ActionNames"] == ROLE_POLICY_CHANGE_CHECKED
        assert versions["ResourceArns"] == ["arn:aws:iam::123456789012:policy/CactusAgentRole-DenyPrivilegeEscalation"]
        assert probe["ActionNames"] == ["sts:AssumeRole"]
        assert probe["ResourceArns"] == ["arn:aws:iam::999999999999:role/cactus-probe"]

    def test_assuming_only_the_role_itself_denied_is_not_denied(self):
        """The session's sts:AssumeRole* deny is dropped for every role: the role's own must cover others too."""
        from cactus.policies import role_self_denies

        class Iam:
            def simulate_principal_policy(self, **kwargs):
                own = kwargs["ResourceArns"] == ["arn:aws:iam::123456789012:role/R"]
                return {"EvaluationResults": [{"EvalActionName": a, "EvalDecision": "explicitDeny" if own else
                                               "allowed"} for a in kwargs["ActionNames"]]}

        assert "sts:AssumeRole" not in role_self_denies(Iam(), "arn:aws:iam::123456789012:role/R")

    def test_no_statement_is_no_inline_policy(self):
        from cactus.policies import compose_inline
        assert compose_inline(None, [], []) == ("", [])

    def test_the_role_protection_names_its_role_only(self):
        from cactus.escalation import role_protection_deny
        deny = role_protection_deny("arn:aws:iam::1:role/R")
        assert deny["Effect"] == "Deny" and deny["Resource"] == ["arn:aws:iam::1:role/R", "arn:aws:iam::1:policy/R-*"]
        assert "iam:*PolicyVersion" in deny["Action"]  # its deny policy and ceiling, from the role template
        assert len(json.dumps(deny, separators=(",", ":"))) < 260

    def test_a_grant_whose_role_protection_does_not_fit_is_refused(self):
        """Session._protect_role: never the grant without the deny, or the session could drop its own denies."""
        import pytest
        from types import SimpleNamespace
        from cactus.escalation import ROLE_PROTECTION_SID
        from cactus.policies import PolicyError, ResolvedPolicy
        from cactus.session import Session
        grant = {"Effect": "Allow", "Action": ["iam:PutRolePolicy"],
                 "Resource": [f"arn:aws:iam::123456789012:role/{'r' * 58}{i:02d}" for i in range(20)]}
        state = SimpleNamespace(name="default", params=SimpleNamespace(role_arn="arn:aws:iam::123456789012:role/R"))
        me = SimpleNamespace(_role_kept=set())
        short = ResolvedPolicy(managed_arns=[], inline_document="", deny_statements=[],
                               grants=[{**grant, "Resource": grant["Resource"][:2]}])
        protected = Session._protect_role(me, state, short)
        assert any(d.get("Sid") == ROLE_PROTECTION_SID for d in protected.deny_statements)
        long = ResolvedPolicy(managed_arns=[], inline_document="", deny_statements=[], grants=[grant])
        assert long.with_grants([grant]).inline_document  # fits on its own
        with pytest.raises(PolicyError):
            Session._protect_role(me, state, long)
