"""Revoking the credentials a session already holds (revoke.py)."""

from datetime import datetime, timedelta, timezone

from cactus.revoke import cutoff_now, merged_statements, revoke_statement, statement_id

NOW = datetime(2026, 9, 23, 12, 0, 0, tzinfo=timezone.utc)


def test_the_statement_denies_one_session_before_the_cutoff():
    statement = revoke_statement("claude-0123abcd", NOW)
    assert statement["Sid"] == "Revokeclaude0123abcd" == statement_id("claude-0123abcd")
    assert statement["Condition"] == {
        "StringLike": {"aws:userid": "*:claude-0123abcd"},
        "DateLessThan": {"aws:TokenIssueTime": "2026-09-23T12:00:00Z"},
    }


def test_the_cutoff_has_no_fraction_of_a_second():
    """aws:TokenIssueTime is to the second: the new credentials, issued right after, must not be denied."""
    assert cutoff_now(NOW.replace(microsecond=999_999)) == NOW


def test_the_issue_time_is_sts_own_to_the_second():
    from cactus.revoke import issued_at
    assert issued_at(NOW.replace(microsecond=400_000) + timedelta(hours=1), 3600) == NOW
    assert issued_at(datetime(2026, 9, 23, 13, 0, 0), 3600) == NOW  # no time zone: UTC, as STS says


def test_expired_entries_are_dropped_and_this_session_replaced():
    old = revoke_statement("claude-old", NOW - timedelta(hours=2))
    recent = revoke_statement("claude-other", NOW - timedelta(minutes=10))
    mine = revoke_statement("claude-me", NOW - timedelta(minutes=5))
    foreign = {"Sid": "SomeoneElse", "Effect": "Deny", "Action": "s3:*", "Resource": "*"}

    merged = merged_statements([old, recent, mine, foreign], "claude-me", NOW, now=NOW)
    assert [s["Sid"] for s in merged] == ["Revokeclaudeother", "SomeoneElse", "Revokeclaudeme"]
    assert merged[-1]["Condition"]["DateLessThan"]["aws:TokenIssueTime"] == "2026-09-23T12:00:00Z"


class Iam:
    """A role's inline policies, in memory."""

    def __init__(self, statements=None):
        import json
        self.json = json
        self.document = None if statements is None else json.dumps({"Version": "2012-10-17", "Statement": statements})
        self.deleted = False

    def get_role_policy(self, RoleName, PolicyName):
        from botocore.exceptions import ClientError
        if self.document is None:
            raise ClientError({"Error": {"Code": "NoSuchEntity", "Message": "none"}}, "GetRolePolicy")
        return {"PolicyDocument": self.json.loads(self.document)}

    def put_role_policy(self, RoleName, PolicyName, PolicyDocument):
        self.document = PolicyDocument

    def delete_role_policy(self, RoleName, PolicyName):
        self.document, self.deleted = None, True


class TestPrune:
    """Each session start tidies what earlier revocations left on the role."""

    def test_no_policy_is_nothing_to_do(self):
        from cactus.revoke import prune_expired
        assert prune_expired(Iam(), "CactusRole", now=NOW) == "absent"

    def test_expired_entries_go_and_the_rest_stays(self):
        import json
        from cactus.revoke import prune_expired
        iam = Iam([revoke_statement("claude-old", NOW - timedelta(hours=2)),
                   revoke_statement("claude-recent", NOW - timedelta(minutes=30))])
        assert prune_expired(iam, "CactusRole", now=NOW) == "pruned"
        assert [s["Sid"] for s in json.loads(iam.document)["Statement"]] == ["Revokeclauderecent"]
        assert prune_expired(iam, "CactusRole", now=NOW) == "unchanged"

    def test_the_policy_is_deleted_once_nothing_can_match(self):
        from cactus.revoke import prune_expired
        iam = Iam([revoke_statement("claude-old", NOW - timedelta(hours=2))])
        assert prune_expired(iam, "CactusRole", now=NOW) == "deleted" and iam.deleted


class TestConcurrentWrites:
    """Two sessions revoking on one role at once: each makes sure its own entry stays."""

    def iam(self):
        import boto3
        from botocore.stub import Stubber
        client = boto3.client("iam", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="x")
        return client, Stubber(client)

    @staticmethod
    def document(*statements):
        import json
        import urllib.parse
        return urllib.parse.quote(json.dumps({"Version": "2012-10-17", "Statement": list(statements)}))

    def test_an_entry_another_session_overwrote_is_written_again(self):
        from cactus.revoke import revoke_older_credentials
        client, stubber = self.iam()
        other = revoke_statement("claude-other", NOW)
        mine = revoke_statement("claude-me", NOW)
        get = {"RoleName": "CactusRole", "PolicyName": "CactusRevokedSessions"}
        policy = {"RoleName": "CactusRole", "PolicyName": "CactusRevokedSessions"}
        stubber.add_client_error("get_role_policy", "NoSuchEntity", expected_params=get)
        stubber.add_response("put_role_policy", {})
        # The other session's write landed in between, without this session's entry.
        stubber.add_response("get_role_policy", {**policy, "PolicyDocument": self.document(other)}, get)
        stubber.add_response("get_role_policy", {**policy, "PolicyDocument": self.document(other)}, get)
        stubber.add_response("put_role_policy", {})
        stubber.add_response("get_role_policy", {**policy, "PolicyDocument": self.document(other, mine)}, get)
        slept = []
        with stubber:
            revoke_older_credentials(client, "CactusRole", "claude-me", NOW, sleep=slept.append)
            stubber.assert_no_pending_responses()
        assert slept == [1]

    def test_an_entry_that_never_stays_is_an_error(self):
        import pytest
        from cactus.revoke import WRITE_ATTEMPTS, RevokeError, revoke_older_credentials
        client, stubber = self.iam()
        policy = {"RoleName": "CactusRole", "PolicyName": "CactusRevokedSessions",
                  "PolicyDocument": self.document(revoke_statement("claude-other", NOW))}
        for _ in range(WRITE_ATTEMPTS):
            stubber.add_response("get_role_policy", dict(policy))  # boto3 decodes the document in place
            stubber.add_response("put_role_policy", {})
            stubber.add_response("get_role_policy", dict(policy))
        with stubber, pytest.raises(RevokeError, match="did not keep"):
            revoke_older_credentials(client, "CactusRole", "claude-me", NOW, sleep=lambda _: None)
