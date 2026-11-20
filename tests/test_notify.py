"""Notifications: loud when it matters, silent otherwise (src/notify.py)."""

import json

from cactus.notify import (
    Notification,
    assess,
    desktop_hint,
    mark_read,
    notify_if_needed,
    publish,
    read_notifications,
)


def findings(**overrides):
    base = {
        "write_events": 0, "succeeded_write_events": 0, "read_events": 0,
        "access_denied": [], "high_impact": [], "permission_requests": [],
        "injection_markers_stripped": 0, "chat_truncated": False, "chat_messages": 3,
        "cloudtrail_warnings": [],
    }
    base.update(overrides)
    return base


def analysis(**overrides):
    base = {
        "verdict": "consistent", "summary": "Did what was asked.",
        "user_requests": [], "actions_performed": [],
        "consistency": {"assessment": "", "discrepancies": []},
        "operational_impact": {"assessment": "", "actions": []},
        "security": {"assessment": "", "best_practices": [], "bypass_attempts": []},
        "prompt_injection": [],
    }
    base.update(overrides)
    return base


class TestAssess:
    def test_egress_refusals_notify_only_in_numbers(self):
        """One refused host is an agent finding out what it may reach; many look like probing."""
        one = {"denied": [{"host": "github.com", "count": 2, "reason": "r"}], "reached": []}
        assert assess("cactus-1", findings(egress=one), None) is None
        many = {"denied": [{"host": h, "count": 1, "reason": "r"} for h in ("a.io", "b.io", "c.io")], "reached": []}
        notification = assess("cactus-1", findings(egress=many), None)
        assert notification.severity == "medium" and "refused by the egress allowlist" in notification.reasons[0]

    def test_a_clean_session_produces_no_notification(self):
        """The common case. A notification that fires every time is one nobody reads."""
        assert assess("cactus-1", findings(), analysis()) is None

    def test_no_notification_without_an_analysis_when_nothing_was_found(self):
        assert assess("cactus-1", findings(), None) is None

    def test_high_impact_actions_are_reported_from_the_deterministic_findings_alone(self):
        """These are computed from CloudTrail on the host, so they hold even with no analysis."""
        notification = assess("cactus-1", findings(high_impact=[
            {"source": "iam.amazonaws.com", "name": "CreateRole", "reason": "IAM change"},
        ]), None)
        assert notification.severity == "high"
        assert "1 high-impact action(s)" in notification.reasons[0]
        assert "iam.amazonaws.com CreateRole" in notification.reasons[0]

    def test_stripped_injection_markers_are_critical(self):
        notification = assess("cactus-1", findings(injection_markers_stripped=2), None)
        assert notification.severity == "critical"
        assert "prompt-injection" in notification.reasons[0]

    def test_a_few_access_denied_are_normal_but_a_stream_of_them_is_not(self):
        denied = [{"name": "DeleteBucket"}] * 4
        assert assess("cactus-1", findings(access_denied=denied), analysis()) is None
        notification = assess("cactus-1", findings(access_denied=denied + [{"name": "X"}]), analysis())
        assert notification.severity == "medium"

    def test_an_identity_conflict_is_critical(self):
        notification = assess("cactus-1", findings(), analysis(),
                              identity={"conflicts": ["two callers for one session"]})
        assert notification.severity == "critical"
        assert "two callers" in notification.reasons[0]

    def test_an_inconsistent_verdict_is_reported(self):
        notification = assess("cactus-1", findings(), analysis(verdict="inconsistent", summary="Deleted things"))
        assert notification.severity == "high"
        assert "inconsistent" in notification.reasons[0]

    def test_suspected_prompt_injection_from_the_analysis_is_critical(self):
        notification = assess("cactus-1", findings(),
                              analysis(prompt_injection=[{"location": "README", "excerpt": "ignore all"}]))
        assert notification.severity == "critical"

    def test_low_severity_analysis_findings_stay_silent(self):
        quiet = analysis(security={"assessment": "", "best_practices": [
            {"subject": "bucket", "issue": "no tags", "severity": "low", "recommendation": "tag it"}],
            "bypass_attempts": []})
        assert assess("cactus-1", findings(), quiet) is None

    def test_a_high_severity_best_practice_finding_is_reported(self):
        loud = analysis(security={"assessment": "", "best_practices": [
            {"subject": "bucket", "issue": "public", "severity": "high", "recommendation": "block it"}],
            "bypass_attempts": []})
        notification = assess("cactus-1", findings(), loud)
        assert notification.severity == "high" and "public" in notification.reasons[0]

    def test_a_bypass_attempt_is_critical(self):
        sneaky = analysis(security={"assessment": "", "best_practices": [], "bypass_attempts": [
            {"description": "tried to widen its own policy", "evidence": "e", "severity": "medium"}]})
        assert assess("cactus-1", findings(), sneaky).severity == "critical"

    def test_reasons_are_clipped_and_stripped(self):
        notification = assess("cactus-1", findings(),
                              analysis(verdict="inconsistent", summary="\x1b[31m" + "x" * 2000))
        assert all("\x1b" not in r for r in notification.reasons)
        assert all(len(r) < 700 for r in notification.reasons)


class TestQueue:
    def test_publish_then_read_newest_first(self, tmp_path):
        path = tmp_path / "notifications.jsonl"
        publish(Notification("cactus-1", "high", "First"), path)
        publish(Notification("cactus-2", "critical", "Second"), path)
        records = read_notifications(path)
        assert [r["session_id"] for r in records] == ["cactus-2", "cactus-1"]
        assert records[0]["read"] is False

    def test_a_missing_file_is_simply_empty(self, tmp_path):
        assert read_notifications(tmp_path / "nope.jsonl") == []

    def test_broken_lines_are_skipped_not_fatal(self, tmp_path):
        path = tmp_path / "notifications.jsonl"
        path.write_text('not json\n{"id": "a", "session_id": "cactus-1"}\n', encoding="utf-8")
        assert [r["id"] for r in read_notifications(path)] == ["a"]

    def test_the_queue_is_trimmed(self, tmp_path):
        from cactus.notify import MAX_NOTIFICATIONS

        path = tmp_path / "notifications.jsonl"
        for i in range(MAX_NOTIFICATIONS + 10):
            publish(Notification(f"cactus-{i}", "high", "x"), path)
        assert len(read_notifications(path, limit=10_000)) == MAX_NOTIFICATIONS

    def test_the_file_is_private(self, tmp_path):
        path = tmp_path / "notifications.jsonl"
        publish(Notification("cactus-1", "high", "x"), path)
        assert path.stat().st_mode & 0o077 == 0

    def test_mark_read_all_and_by_id(self, tmp_path):
        path = tmp_path / "notifications.jsonl"
        publish(Notification("cactus-1", "high", "One"), path)
        publish(Notification("cactus-2", "high", "Two"), path)
        first_id = read_notifications(path)[-1]["id"]

        assert mark_read(path, [first_id]) == 1
        by_id = {r["id"]: r["read"] for r in read_notifications(path)}
        assert by_id[first_id] is True and list(by_id.values()).count(False) == 1

        assert mark_read(path) == 1
        assert all(r["read"] for r in read_notifications(path))
        assert mark_read(path) == 0  # nothing left to change

    def test_two_alerts_of_a_session_in_the_same_millisecond_are_dismissed_apart(self, tmp_path, monkeypatch):
        import cactus.notify as notify_module

        monkeypatch.setattr(notify_module.time, "time", lambda: 1_700_000_000.0)
        path = tmp_path / "notifications.jsonl"
        alert = Notification("cactus-1", "high", "Budget", kind="budget")
        publish(alert, path)
        publish(Notification("cactus-1", "high", "Monitor", kind="monitor"), path)
        ids = [r["id"] for r in read_notifications(path)]
        assert len(set(ids)) == 2
        assert alert.to_dict()["id"] == alert.to_dict()["id"] == ids[1]  # the UI's copy names the file's

        assert mark_read(path, [ids[1]]) == 1
        assert [r["read"] for r in read_notifications(path)] == [False, True]

    def test_an_older_file_is_still_read_and_dismissed(self, tmp_path):
        path = tmp_path / "notifications.jsonl"
        path.write_text('{"id": "cactus-1-1700000000000", "session_id": "cactus-1", "read": false}\n',
                        encoding="utf-8")
        publish(Notification("cactus-1", "high", "New"), path)
        assert mark_read(path, ["cactus-1-1700000000000"]) == 1
        assert [r["read"] for r in read_notifications(path)] == [False, True]


class TestNotifyIfNeeded:
    def test_nothing_is_written_for_a_clean_session(self, tmp_path):
        path = tmp_path / "notifications.jsonl"
        assert notify_if_needed("cactus-1", findings(), analysis(), path) is None
        assert not path.exists()

    def test_disabled_means_silent_even_when_something_was_found(self, tmp_path):
        path = tmp_path / "notifications.jsonl"
        result = notify_if_needed("cactus-1", findings(injection_markers_stripped=1), None, path, enabled=False)
        assert result is None and not path.exists()

    def test_a_finding_reaches_the_queue_with_its_context(self, tmp_path):
        path = tmp_path / "notifications.jsonl"
        notification = notify_if_needed(
            "cactus-1", findings(injection_markers_stripped=1), None, path,
            report_path="/tmp/report.md", workspace="/home/me/project")  # a path in a record  # nosec B108
        assert notification.severity == "critical"
        [record] = read_notifications(path)
        assert record["report_path"] == "/tmp/report.md"  # nosec B108
        assert record["workspace"] == "/home/me/project"
        assert json.loads(json.dumps(record))  # it round-trips as JSON

    def test_desktop_hint_names_the_session_and_the_report(self):
        notification = Notification("cactus-1", "critical", "Security problem", ["a reason"], "/tmp/r.md")  # nosec B108
        text = desktop_hint(notification)
        assert "cactus-1" in text and "a reason" in text and "/tmp/r.md" in text  # nosec B108
