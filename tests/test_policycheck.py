"""IAM Access Analyzer checks on a permission request (src/cactus/policycheck.py)."""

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
    policy_document,
    run_checks,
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
