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


def test_expired_entries_are_dropped_and_this_session_replaced():
    old = revoke_statement("claude-old", NOW - timedelta(hours=2))
    recent = revoke_statement("claude-other", NOW - timedelta(minutes=10))
    mine = revoke_statement("claude-me", NOW - timedelta(minutes=5))
    foreign = {"Sid": "SomeoneElse", "Effect": "Deny", "Action": "s3:*", "Resource": "*"}

    merged = merged_statements([old, recent, mine, foreign], "claude-me", NOW, now=NOW)
    assert [s["Sid"] for s in merged] == ["Revokeclaudeother", "SomeoneElse", "Revokeclaudeme"]
    assert merged[-1]["Condition"]["DateLessThan"]["aws:TokenIssueTime"] == "2026-09-23T12:00:00Z"
