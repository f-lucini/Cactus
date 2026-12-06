"""IAM Access Analyzer checks on a permission request (src/policycheck.py)."""

import pytest

from cactus.config import PolicyCheckConfig
from cactus.policycheck import (
    AccessCheck,
    CheckOutcome,
    PolicyCheckError,
    PolicyFinding,
    apply_fixes,
    check_access_not_granted,
    parse_findings,
    parse_troubleshooting,
    policy_document,
    run_checks,
    troubleshoot,
    validate_policy,
)


def statement(sid="Grant1", actions=None, resources=None):
    return {"Sid": sid, "Effect": "Allow",
            "Action": actions if actions is not None else ["s3:GetObject"],
            "Resource": resources if resources is not None else ["arn:aws:s3:::bucket/*"]}


def finding(issue_code, finding_type="ERROR", statement_index=0, field="Action", element_index=0, details="x"):
    """A ValidatePolicy finding as the API shapes it."""
    return {
        "findingType": finding_type,
        "issueCode": issue_code,
        "findingDetails": details,
        "locations": [{"path": [
            {"value": "Statement"}, {"index": statement_index}, {"value": field}, {"index": element_index},
        ]}],
    }


class FakeAnalyzer:
    def __init__(self, findings=None, access_result=None, fail=None):
        self.findings = findings or []
        self.access_result = access_result
        self.fail = fail
        self.calls = []

    def validate_policy(self, **kwargs):
        self.calls.append(("validate_policy", kwargs))
        if self.fail == "validate":
            raise RuntimeError("no permission")
        return {"findings": self.findings}

    def check_access_not_granted(self, **kwargs):
        self.calls.append(("check_access_not_granted", kwargs))
        if self.fail == "access":
            raise RuntimeError("not available in this region")
        return self.access_result


class TestParsing:
    def test_the_path_becomes_a_readable_location_and_coordinates(self):
        [parsed] = parse_findings({"findings": [finding("INVALID_ACTION", element_index=2)]}, [statement()])
        assert parsed.locations == ["Statement[0].Action[2]"]
        assert parsed.removable == (0, "Action", 2)
        assert parsed.blocking

    def test_suggestions_are_reported_but_are_not_blocking(self):
        [parsed] = parse_findings({"findings": [finding("REDUNDANT_ACTION", "SUGGESTION")]}, [statement()])
        assert not parsed.blocking

    def test_untrusted_text_is_clipped_and_stripped(self):
        raw = finding("INVALID_ACTION", details="bad\x1b[31m" + "x" * 5000)
        [parsed] = parse_findings({"findings": [raw]}, [statement()])
        assert "\x1b" not in parsed.details and len(parsed.details) <= 600

    def test_policy_document_is_a_complete_identity_policy(self):
        document = policy_document([statement()])
        assert '"Version":"2012-10-17"' in document and '"Statement"' in document


class TestAutomaticFix:
    def test_a_nonexistent_action_is_removed(self):
        statements = [statement(actions=["s3:GetObject", "s3:NoSuchAction"])]
        findings = parse_findings({"findings": [finding("INVALID_ACTION", element_index=1)]}, statements)
        assert apply_fixes(statements, findings) == [statement(actions=["s3:GetObject"])]

    def test_an_exact_duplicate_is_removed(self):
        statements = [statement(actions=["s3:GetObject", "s3:GetObject"])]
        findings = parse_findings({"findings": [finding("REDUNDANT_ACTION", "SUGGESTION", element_index=0)]},
                                  statements)
        assert apply_fixes(statements, findings) == [statement(actions=["s3:GetObject"])]

    def test_an_overlap_is_never_fixed_because_the_fix_could_widen_the_grant(self):
        """
        Access Analyzer calls ["arn:aws:s3:::b/*", "*"] redundant and points at
        the first. Deleting it would turn one bucket into every resource - the
        opposite of what an automatic fix may do. It is reported, not fixed.
        """
        statements = [statement(resources=["arn:aws:s3:::bucket/*", "*"])]
        findings = parse_findings(
            {"findings": [finding("REDUNDANT_RESOURCE", "SUGGESTION", field="Resource", element_index=0)]},
            statements)
        assert findings[0].removable is None
        assert apply_fixes(statements, findings) is None

    def test_nothing_fixable_means_no_offer(self):
        statements = [statement()]
        findings = parse_findings({"findings": [finding("PASS_ROLE_WITH_STAR_IN_RESOURCE", "SECURITY_WARNING")]},
                                  statements)
        assert apply_fixes(statements, findings) is None

    def test_a_fix_that_would_empty_a_statement_is_refused(self):
        """A statement with no Action grants nothing; the request needs rewriting, not patching."""
        statements = [statement(actions=["s3:NoSuchAction"])]
        findings = parse_findings({"findings": [finding("INVALID_ACTION", element_index=0)]}, statements)
        assert apply_fixes(statements, findings) is None

    def test_several_removals_do_not_shift_each_other(self):
        statements = [statement(actions=["s3:Bad1", "s3:GetObject", "s3:Bad2"])]
        findings = parse_findings({"findings": [
            finding("INVALID_ACTION", element_index=0), finding("INVALID_ACTION", element_index=2),
        ]}, statements)
        assert apply_fixes(statements, findings) == [statement(actions=["s3:GetObject"])]

    def test_the_original_statements_are_not_mutated(self):
        statements = [statement(actions=["s3:GetObject", "s3:NoSuchAction"])]
        before = [dict(s) for s in statements]
        findings = parse_findings({"findings": [finding("INVALID_ACTION", element_index=1)]}, statements)
        apply_fixes(statements, findings)
        assert statements == before


class TestValidatePolicy:
    def test_findings_come_back_parsed(self):
        client = FakeAnalyzer([finding("INVALID_ACTION")])
        [parsed] = validate_policy(client, [statement()])
        assert parsed.issue_code == "INVALID_ACTION"
        assert client.calls[0][1]["policyType"] == "IDENTITY_POLICY"

    def test_a_failure_is_raised_as_a_policy_check_error(self):
        with pytest.raises(PolicyCheckError, match="ValidatePolicy failed"):
            validate_policy(FakeAnalyzer(fail="validate"), [statement()])


class TestCheckAccessNotGranted:
    def test_pass_means_nothing_critical_is_granted(self):
        result = check_access_not_granted(FakeAnalyzer(access_result={"result": "PASS"}),
                                          [statement()], ["iam:CreateUser"])
        assert result.passed and result.actions_checked == ["iam:CreateUser"]
        assert "none of the 1 critical action" in result.describe()

    def test_fail_names_the_statement_responsible(self):
        """The API answers with statements, not actions; the result must not claim otherwise."""
        response = {"result": "FAIL", "message": "grants access",
                    "reasons": [{"statementId": "Grant1S1", "statementIndex": 1, "description": "..."}]}
        result = check_access_not_granted(FakeAnalyzer(access_result=response), [statement()],
                                          ["iam:CreateUser", "sts:AssumeRole"])
        assert not result.passed
        assert result.granting_statements == ["Grant1S1"]
        assert "FAIL" in result.describe() and "Grant1S1" in result.describe()

    def test_a_statement_without_a_sid_is_named_by_position(self):
        response = {"result": "FAIL", "reasons": [{"statementIndex": 0}]}
        result = check_access_not_granted(FakeAnalyzer(access_result=response), [statement()], ["iam:CreateUser"])
        assert result.granting_statements == ["statement 1"]

    def test_no_actions_means_no_call(self):
        client = FakeAnalyzer()
        assert check_access_not_granted(client, [statement()], []).passed
        assert client.calls == []

    def test_at_most_one_hundred_actions_are_sent(self):
        client = FakeAnalyzer(access_result={"result": "PASS"})
        check_access_not_granted(client, [statement()], [f"s3:Action{i}" for i in range(150)])
        assert len(client.calls[0][1]["access"][0]["actions"]) == 100


class TestRunChecks:
    def test_both_checks_run_when_both_are_on(self):
        client = FakeAnalyzer([finding("INVALID_ACTION", element_index=1)], {"result": "PASS"})
        config = PolicyCheckConfig(validate=True, auto_fix=True, check_access_not_granted=True,
                                   critical_actions=["iam:CreateUser"])
        outcome = run_checks([statement(actions=["s3:GetObject", "s3:Bad"])], config, lambda: client)
        assert [c[0] for c in client.calls] == ["validate_policy", "check_access_not_granted"]
        assert outcome.fixed_statements == [statement(actions=["s3:GetObject"])]
        assert outcome.access_check.passed
        assert not outcome.clean  # the INVALID_ACTION is an ERROR

    def test_check_access_not_granted_is_off_by_default(self):
        client = FakeAnalyzer([])
        outcome = run_checks([statement()], PolicyCheckConfig(), lambda: client)
        assert [c[0] for c in client.calls] == ["validate_policy"]
        assert outcome.access_check is None
        assert outcome.clean

    def test_auto_fix_off_means_no_offer(self):
        client = FakeAnalyzer([finding("INVALID_ACTION", element_index=1)])
        config = PolicyCheckConfig(validate=True, auto_fix=False)
        outcome = run_checks([statement(actions=["s3:GetObject", "s3:Bad"])], config, lambda: client)
        assert outcome.fixed_statements is None and outcome.findings

    def test_everything_off_makes_no_calls_at_all(self):
        client = FakeAnalyzer()
        config = PolicyCheckConfig(validate=False, check_access_not_granted=False)
        assert run_checks([statement()], config, lambda: client).clean
        assert client.calls == []

    def test_a_check_that_cannot_run_is_reported_and_never_raises(self):
        """Access Analyzer being unreachable must not stop the user answering the request."""
        config = PolicyCheckConfig(validate=True, check_access_not_granted=True,
                                   critical_actions=["iam:CreateUser"])
        outcome = run_checks([statement()], config,
                             lambda: FakeAnalyzer(fail="validate", access_result={"result": "PASS"}))
        assert outcome.errors and "ValidatePolicy failed" in outcome.errors[0]
        assert outcome.access_check.passed  # the other check still ran

    def test_an_unreadable_answer_is_not_taken_for_a_pass(self):
        config = PolicyCheckConfig(validate=False, check_access_not_granted=True,
                                   critical_actions=["iam:CreateUser"])
        outcome = run_checks([statement()], config, lambda: FakeAnalyzer(access_result=None))
        assert outcome.access_check is None
        assert outcome.errors and "returned no answer" in outcome.errors[0]

    def test_a_client_that_cannot_be_built_is_reported(self):
        def broken():
            raise RuntimeError("ProfileNotFound")

        outcome = run_checks([statement()], PolicyCheckConfig(), broken)
        assert outcome.errors == ["ProfileNotFound"]

    def test_describe_puts_blocking_findings_first(self):
        outcome = CheckOutcome(findings=[
            PolicyFinding("SUGGESTION", "REDUNDANT_ACTION", "tidy up"),
            PolicyFinding("ERROR", "INVALID_ACTION", "does not exist"),
        ], access_check=AccessCheck(passed=True, actions_checked=["iam:CreateUser"]))
        lines = outcome.describe()
        assert lines[0].startswith("ERROR") and lines[1].startswith("SUGGESTION")
        assert "CheckAccessNotGranted" in lines[2]


# --- Access Troubleshooter ----------------------------------------------------

SCP = "arn:aws:organizations::111122223333:policy/o-exampleorgid/service_control_policy/p-examplepolicyid111"
BUCKET = "arn:aws:s3:::bucket/reports/report.json"


def evaluation(action="s3:PutObject", resource=BUCKET, effect="IMPLICIT_DENY", checks=None):
    """One evaluation as GetRequestAuthorizationDetails returns it (its own example's shape)."""
    return {"action": action, "resource": resource, "evaluatedEffect": effect, "context": {}, "matchedPolicies": [],
            "checks": checks if checks is not None else [
                {"checkType": "PRINCIPAL", "evaluatedEffect": "ALLOW", "relevantPolicyTypes": ["IDENTITY_BASED_POLICY"],
                 "matchedPolicies": [{"uri": "arn:aws:iam::aws:policy/AdministratorAccess", "matchedStatements": []}]},
                {"checkType": "SESSION", "evaluatedEffect": "IMPLICIT_DENY", "relevantPolicyTypes": ["SESSION_POLICY"],
                 "matchedPolicies": []}]}


def scp_denied(action="s3:PutObject", resource=BUCKET):
    return evaluation(action, resource, "EXPLICIT_DENY", [
        {"checkType": "SERVICE_CONTROL_POLICY", "evaluatedEffect": "EXPLICIT_DENY", "targetArn": "r-examp",
         "relevantPolicyTypes": ["SERVICE_CONTROL_POLICY"],
         "matchedPolicies": [{"uri": SCP, "matchedStatements": [{"sid": "DenyS3", "evaluatedEffect": "DENY"}]}]},
        {"checkType": "SESSION", "evaluatedEffect": "IMPLICIT_DENY", "relevantPolicyTypes": ["SESSION_POLICY"],
         "matchedPolicies": []}])


class FakeToolbox:
    def __init__(self, pages=None, error=None):
        self.pages = list(pages or [])
        self.error = error
        self.calls = []

    def get_request_authorization_details(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.pages.pop(0)


class TestAccessTroubleshooter:
    def test_a_session_deny_gives_the_exact_statement(self):
        found = troubleshoot(FakeToolbox([{"evaluations": [evaluation()]}]), "abc123")
        assert found.grantable
        assert found.statements() == [{"Effect": "Allow", "Action": ["s3:PutObject"], "Resource": [BUCKET]}]
        assert found.notes([])[0] == (f"Access Troubleshooter: denied s3:PutObject on {BUCKET}: "
                                      "nothing in this session's policy allows it")

    def test_an_scp_deny_says_that_approving_changes_nothing(self):
        found = troubleshoot(FakeToolbox([{"evaluations": [scp_denied()]}]), "abc123")
        assert not found.grantable and found.statements() == []
        notes = found.notes([statement(actions=["s3:PutObject"], resources=[BUCKET])])
        assert ("denied explicitly by a service control policy (SCP) of the organization (p-examplepolicyid111)"
                in notes[0])
        assert "approving changes nothing for s3:PutObject" in notes[1]

    def test_no_matched_policy_names_no_layer(self):
        """
        The shape seen live for a call made through CloudFormation: an implicit deny that matched no policy at
        all, AdministratorAccess and FullAWSAccess included. No layer is named (every SCP and RCP target used to
        be, wrongly); the denied call still gives the statement to compare or build, and the note says why.
        """
        org = "arn:aws:organizations::111122223333"
        page = {"requestContext": {"aws:CalledViaLast": "cloudformation.amazonaws.com"},
                "evaluations": [{"action": "iam:GetRole", "resource": "arn:aws:iam::111122223333:role/r",
                                 "context": {}, "evaluatedEffect": "IMPLICIT_DENY", "matchedPolicies": []}],
                "policies": [
                    {"type": "IDENTITY_BASED_POLICY", "uri": "arn:aws:iam::aws:policy/AdministratorAccess"},
                    {"type": "SERVICE_CONTROL_POLICY", "uri": "arn:aws:organizations::aws:policy/service_control_policy/"
                     "p-FullAWSAccess", "attachedTo": [{"arn": f"{org}:root/o-x/r-ab12"}]},
                    {"type": "RESOURCE_CONTROL_POLICY", "uri": "arn:aws:organizations::aws:policy/"
                     "resource_control_policy/p-RCPFullAWSAccess", "attachedTo": [{"arn": f"{org}:root/o-x/r-ab12"}]},
                    {"type": "SESSION_POLICY", "uri": "inline:s1"}]}
        found = parse_troubleshooting("abc", [page])
        assert found.denials[0].causes == [] and not found.grantable and found.via == "cloudformation.amazonaws.com"
        assert found.statements() == [{"Effect": "Allow", "Action": ["iam:GetRole"],
                                       "Resource": ["arn:aws:iam::111122223333:role/r"]}]
        notes = found.notes([])
        assert len(notes) == 1 and "IAM's details name no policy" in notes[0] and "cloudformation" in notes[0]
        assert "SCP" not in notes[0] and "RCP" not in notes[0] and "approving changes nothing" not in notes[0]

    def test_without_checks_the_layer_is_read_from_the_policies(self):
        """The shape the API returned live for a scoped session: no `checks`, matched policies and their types."""
        allow = [{"sid": "<Statement1>", "evaluatedEffect": "ALLOW"}]
        page = {"evaluations": [{
            "action": "iam:ListRoles", "resource": "arn:aws:iam::111122223333:role/", "context": {},
            "evaluatedEffect": "IMPLICIT_DENY", "matchedPolicies": [
                {"uri": "arn:aws:iam::aws:policy/AdministratorAccess", "matchedStatements": allow},
                {"uri": "arn:aws:organizations::aws:policy/service_control_policy/p-FullAWSAccess",
                 "matchedStatements": allow},
                {"uri": "inline:b7b11afe86da679d", "matchedStatements": allow}]}],
            "policies": [
                {"type": "IDENTITY_BASED_POLICY", "inline": False, "uri": "arn:aws:iam::aws:policy/AdministratorAccess"},
                {"type": "SERVICE_CONTROL_POLICY", "inline": False, "uri": SCP},
                {"type": "SERVICE_CONTROL_POLICY", "inline": False,
                 "uri": "arn:aws:organizations::aws:policy/service_control_policy/p-FullAWSAccess"},
                {"type": "SESSION_POLICY", "inline": True, "uri": "inline:b7b11afe86da679d"},
                {"type": "SESSION_POLICY", "inline": True, "uri": "inline:c507f1811505fab9"}]}
        found = parse_troubleshooting("abc", [page])
        assert found.denials[0].causes == [("SESSION", "IMPLICIT_DENY", [])] and found.grantable
        assert found.statements() == [{"Effect": "Allow", "Action": ["iam:ListRoles"],
                                       "Resource": ["arn:aws:iam::111122223333:role/"]}]
        # A matched Deny names its policy, by type.
        page["evaluations"][0]["evaluatedEffect"] = "EXPLICIT_DENY"
        page["evaluations"][0]["matchedPolicies"].append(
            {"uri": SCP, "matchedStatements": [{"sid": "DenyIam", "evaluatedEffect": "DENY"}]})
        found = parse_troubleshooting("abc", [page])
        assert found.denials[0].causes == [("SERVICE_CONTROL_POLICY", "EXPLICIT_DENY", [SCP])] and not found.grantable

    def test_without_checks_each_organization_target_needs_an_allow_of_its_own(self):
        """
        The shape seen live for a scoped session: SCPs listed with `attachedTo` (root, OUs, account). FullAWSAccess
        on the root and the account does not make up for an OU whose own SCP does not allow the call.
        """
        org = "arn:aws:organizations::111122223333"
        root, ou, account = f"{org}:root/o-x/r-ab12", f"{org}:ou/o-x/ou-ab12-11111111", f"{org}:account/o-x/111122223333"
        full = "arn:aws:organizations::aws:policy/service_control_policy/p-FullAWSAccess"
        allow = [{"sid": "FullAWSAccess", "evaluatedEffect": "ALLOW"}]

        def page(full_on, ou_scp_matches=False):
            matched = [{"uri": full, "matchedStatements": allow}, {"uri": "inline:s1", "matchedStatements": allow}]
            if ou_scp_matches:
                matched.append({"uri": SCP, "matchedStatements": allow})
            return {"evaluations": [{"action": "s3:PutObject", "resource": BUCKET, "evaluatedEffect": "IMPLICIT_DENY",
                                     "context": {}, "matchedPolicies": matched}],
                    "policies": [
                        {"type": "SERVICE_CONTROL_POLICY", "inline": False, "uri": full,
                         "attachedTo": [{"arn": a} for a in full_on]},
                        {"type": "SERVICE_CONTROL_POLICY", "inline": False, "uri": SCP, "attachedTo": [{"arn": ou}]},
                        # Not evaluated for the call (no RCP matched): never named.
                        {"type": "RESOURCE_CONTROL_POLICY", "inline": False, "uri": "rcp-full",
                         "attachedTo": [{"arn": a} for a in (root, ou, account)]},
                        {"type": "SESSION_POLICY", "inline": True, "uri": "inline:s1"},
                        {"type": "SESSION_POLICY", "inline": True, "uri": "inline:s2"}]}

        # The OU has only an allow-list SCP that does not name s3:PutObject: the SCP at that level denies.
        found = parse_troubleshooting("abc", [page([root, account])])
        assert found.denials[0].causes == [("SESSION", "IMPLICIT_DENY", []),
                                           ("SERVICE_CONTROL_POLICY", "IMPLICIT_DENY", [ou])]
        assert not found.grantable and found.statements() == []
        assert "no service control policy (SCP) of the organization allows it at OU ou-ab12-11111111" in found.notes([])[0]
        assert "approving changes nothing for s3:PutObject" in found.notes([])[1]
        # FullAWSAccess on every level (the default), or the OU's own SCP allowing it: only the session denies.
        for allowed in (parse_troubleshooting("abc", [page([root, ou, account])]),
                        parse_troubleshooting("abc", [page([root, account], ou_scp_matches=True)])):
            assert allowed.denials[0].causes == [("SESSION", "IMPLICIT_DENY", [])] and allowed.grantable

    def test_an_scp_check_with_nothing_matched_names_its_target(self):
        target = "arn:aws:organizations::111122223333:ou/o-x/ou-ab12-11111111"
        denied = evaluation(checks=[{"checkType": "SERVICE_CONTROL_POLICY", "evaluatedEffect": "IMPLICIT_DENY",
                                     "targetArn": target, "matchedPolicies": []}])
        found = parse_troubleshooting("abc", [{"evaluations": [denied]}])
        assert found.denials[0].causes == [("SERVICE_CONTROL_POLICY", "IMPLICIT_DENY", [target])]

    def test_the_users_own_permissions_are_named(self):
        own = evaluation(checks=[{"checkType": "PRINCIPAL", "evaluatedEffect": "IMPLICIT_DENY", "matchedPolicies": []},
                                 {"checkType": "SESSION", "evaluatedEffect": "IMPLICIT_DENY", "matchedPolicies": []}])
        found = parse_troubleshooting("abc", [{"evaluations": [own]}])
        assert "nothing in your own permissions (identity policies) allows it" in found.notes([])[0]
        assert not found.grantable

    def test_statements_wider_than_the_denial_or_missing_it_are_flagged(self):
        found = parse_troubleshooting("abc", [{"evaluations": [evaluation()]}])
        wide = found.notes([statement(actions=["s3:*"], resources=["*"])])
        assert any("wider than the denied call" in n and '"Resource":["' + BUCKET in n for n in wide)
        other = found.notes([statement(actions=["s3:GetObject"], resources=["*"])])
        assert any("do not cover the denied call" in n for n in other)
        exact = found.notes([statement(actions=["s3:PutObject"], resources=[BUCKET])])
        assert len(exact) == 1  # what was denied, nothing to correct

    def test_actions_on_one_resource_go_together_and_allowed_ones_are_left_out(self):
        pages = [{"evaluations": [evaluation("s3:PutObject"), evaluation("s3:PutObjectTagging"),
                                  evaluation("s3:GetObject", effect="ALLOW", checks=[])], "nextToken": "t"},
                 {"evaluations": [evaluation("kms:GenerateDataKey", "arn:aws:kms:eu-west-1:111122223333:key/k")]}]
        client = FakeToolbox(pages)
        found = troubleshoot(client, "abc")
        assert client.calls == [{"authorizationId": "abc"}, {"authorizationId": "abc", "nextToken": "t"}]
        assert found.statements() == [
            {"Effect": "Allow", "Action": ["s3:PutObject", "s3:PutObjectTagging"], "Resource": [BUCKET]},
            {"Effect": "Allow", "Action": ["kms:GenerateDataKey"],
             "Resource": ["arn:aws:kms:eu-west-1:111122223333:key/k"]}]

    def test_text_from_the_answer_is_cleaned_and_bounded(self):
        found = parse_troubleshooting("abc", [{"evaluations": [evaluation("s3:Put\x1b[31mObject", "x" * 5000)] * 30}])
        assert len(found.denials) == 20
        assert "\x1b" not in found.denials[0].action and len(found.denials[0].resource) == 2000

    def test_details_not_found_are_explained_and_never_raise(self):
        from botocore.exceptions import ClientError

        missing = ClientError({"Error": {"Code": "ResourceNotFoundException", "Message": "expired"}},
                              "GetRequestAuthorizationDetails")
        found = troubleshoot(FakeToolbox(error=missing), "abc")
        assert found.statements() == [] and "no details for this ID in this region" in found.notes([])[0]
        denied = troubleshoot(FakeToolbox(error=RuntimeError("AccessDeniedException")), "abc")
        assert denied.notes([]) == ["Access Troubleshooter (abc) could not run: AccessDeniedException"]

    def test_with_the_real_client_and_stubber(self):
        """The calls and answers match the iam-toolbox model (validated by Stubber)."""
        import boto3
        from botocore.stub import Stubber

        client = boto3.client("iam-toolbox", region_name="eu-west-1", aws_access_key_id="x", aws_secret_access_key="y")
        with Stubber(client) as stubber:
            stubber.add_response("get_request_authorization_details",
                                 {"evaluations": [scp_denied()], "requestContext": {}, "policies": [
                                     {"type": "SERVICE_CONTROL_POLICY", "uri": SCP, "inline": False,
                                      "attachedTo": [{"arn": "arn:aws:organizations::111122223333:root/o-exampleorgid/r-examp"}]}]},
                                 {"authorizationId": "a0b1c2d3e4f5"})
            found = troubleshoot(client, "a0b1c2d3e4f5")
            stubber.assert_no_pending_responses()
        assert found.denials[0].causes[0] == ("SERVICE_CONTROL_POLICY", "EXPLICIT_DENY", [SCP])
