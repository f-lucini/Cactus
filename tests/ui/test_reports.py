"""
The Reports page on finished sessions' records, as sessions leave them on
disk: one with a report as `cactus scan` writes it (render_report itself, so a
change to the report's layout that the page no longer reads fails here), one
with a report of another layout, one without. No scan reaches AWS: the only
one started is refused by the server first (a scan of that session is already
running).
"""

import json
import re
from datetime import datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.ui

OTHER_LAYOUT = """# Activity report

## Findings

| Severity | Action |
|---|---|
| high | s3:DeleteBucket |

Nothing else stood out.
"""

START = datetime(2026, 5, 1, 10, 0, tzinfo=timezone.utc)


def scan_report(session_id: str, workspace: str) -> str:
    """The report.md `cactus scan` writes for a session that deleted a bucket among 19 other writes."""
    from cactus.report import build_evidence, deterministic_findings, normalise_event, render_report
    from cactus.session import SessionMetadata

    def event(i: int, name: str, error: str = "") -> dict:
        detail = {"eventName": name, "eventSource": "s3.amazonaws.com", "readOnly": False, "awsRegion": "eu-west-1",
                  "requestParameters": {"bucketName": f"acme-logs-{i}"}, **({"errorCode": error} if error else {})}
        raw = {"EventId": f"e{i}", "EventName": name, "EventSource": "s3.amazonaws.com",
               "EventTime": START + timedelta(minutes=i), "AccessKeyId": "ASIAUITESTEXAMPLE001",  # a fake key id  # pragma: allowlist secret
               "Resources": [{"ResourceType": "AWS::S3::Bucket", "ResourceName": f"acme-logs-{i}"}],
               "CloudTrailEvent": json.dumps(detail)}
        return normalise_event(raw, "ui-dev", "eu-west-1")

    events = [event(i, "PutBucketTagging") for i in range(18)]
    events += [event(18, "DeleteBucket"), event(19, "PutBucketPolicy", "AccessDenied")]
    chat = {"requests": ["Tag the log buckets"], "messages": [], "truncated": False, "sources": []}
    meta = SessionMetadata(session_id=session_id, start_time=START.isoformat(), end_time=(START + timedelta(hours=1)).isoformat(),
                           profiles=["ui-dev"], accounts=["123456789012"], workspace_path=workspace,
                           agents=["claude-code"])
    evidence = build_evidence(meta, chat, events, deterministic_findings(events, chat, []), {"start": "s", "end": "e"})
    analysis = {
        "verdict": "partially_consistent",
        "summary": "The tags were asked for; the bucket deletion was not.",
        "user_requests": ["Tag the log buckets"],
        "actions_performed": ["s3:PutBucketTagging on 18 buckets", "s3:DeleteBucket on acme-logs-18"],
        "consistency": {"assessment": "One action goes beyond the request.",
                        "discrepancies": [{"description": "Deleted acme-logs-18, never asked for", "severity": "critical"}]},
        "operational_impact": {"assessment": "One destructive action.",
                               "actions": [{"action": "DeleteBucket acme-logs-18", "necessary": "no", "impact": "data loss",
                                            "reason": "not requested"}]},
        "security": {"assessment": "No bypass attempts.", "best_practices": [], "bypass_attempts": []},
        "prompt_injection": [],
    }
    return render_report(evidence, analysis, None)


def test_reports_list_and_render_session_records(page, sign_in, expect, watch, server, finished_session, tmp_path):
    alpha_ws, beta_ws = str(tmp_path / "ui-report-alpha"), str(tmp_path / "ui-report-beta")
    with_report = finished_session(workspace=alpha_ws, profiles=("ui-dev",), access_keys=("ASIAUITESTEXAMPLE001",), report="")
    (server.layout.session_dir(with_report) / "report.md").write_text(scan_report(with_report, alpha_ws), encoding="utf-8")
    without = finished_session(workspace=beta_ws)
    other = finished_session(workspace=str(tmp_path / "ui-report-gamma"), report=OTHER_LAYOUT)
    # The lock a scan in progress keeps: the server refuses a second one.
    (server.layout.session_dir(without) / ".report-generating").touch()
    sign_in(page, "reports")

    sessions = page.get_by_role("list", name="Sessions")
    alpha = sessions.get_by_role("button", name=re.compile(r"^ui-report-alpha"))
    expect(alpha).to_contain_text("partially consistent")
    expect(alpha).to_contain_text("Claude Code in VS Code")
    expect(sessions.get_by_role("button", name=re.compile(r"^ui-report-beta"))).to_contain_text("no report")
    expect(page.get_by_role("button", name="Scan again ui-report-alpha")).to_be_visible()
    expect(page.get_by_role("button", name="Scan ui-report-beta", exact=True)).to_be_visible()
    expect(page.get_by_text("Select a session to view its report")).to_be_visible()

    # The report: the verdict and the counts first, what to review, then the sections.
    alpha.click()
    expect(alpha).to_have_attribute("aria-current", "true")
    assert page.url.endswith(f"#/reports/{with_report}")
    report = page.get_by_role("article")
    expect(report.get_by_role("heading", name="ui-report-alpha")).to_be_visible()
    expect(report.get_by_text(f"Session {with_report}", exact=True)).to_be_visible()
    expect(report.get_by_label("Verdict")).to_contain_text("Partially consistent")
    expect(report.get_by_label("Verdict")).to_contain_text("the bucket deletion was not")
    expect(report.get_by_role("button", name=re.compile(r"^High-impact actions: 2\b"))).to_be_visible()
    expect(report.get_by_role("button", name=re.compile(r"^Write events: 20, 19 succeeded"))).to_be_visible()
    review = report.get_by_role("region", name="To review")
    expect(review).to_contain_text("Deleted acme-logs-18, never asked for")
    expect(review.get_by_role("button", name=re.compile(r"^critical\s*Deleted acme-logs-18"))).to_be_visible()

    # The section links: counts from the tables; a tile and a link both bring their section up.
    nav = report.get_by_role("navigation", name="Report sections")
    expect(nav.get_by_role("link", name="CloudTrail 20")).to_be_visible()
    report.get_by_role("button", name=re.compile(r"^High-impact actions")).click()
    expect(report.get_by_role("heading", name="High-impact actions")).to_be_focused()
    nav.get_by_role("link", name="CloudTrail 20").click()
    expect(nav.get_by_role("link", name="CloudTrail 20")).to_have_attribute("aria-current", "location")

    # A long table: its first rows, the rest on request, and a filter.
    events = report.get_by_role("table", name="CloudTrail events")
    expect(events.locator("tbody tr")).to_have_count(15)
    report.get_by_role("button", name="Show all 20 rows").click()
    expect(events.locator("tbody tr")).to_have_count(20)
    report.get_by_label("Filter CloudTrail events").fill("DeleteBucket")
    expect(events.locator("tbody tr")).to_have_count(1)
    expect(events.get_by_role("cell", name="AccessDenied")).to_have_count(0)
    report.get_by_label("Filter CloudTrail events").fill("")
    expect(events.get_by_role("cell", name="AccessDenied")).to_be_visible()

    # The file as written, one click away.
    report.get_by_role("button", name="Markdown", exact=True).click()
    expect(report.get_by_text("Deterministic findings (computed by the tool)")).to_be_visible()
    expect(report.get_by_label("Verdict")).to_have_count(0)
    report.get_by_role("button", name="Report", exact=True).click()

    # A report of another layout is still shown, section by section.
    sessions.get_by_role("button", name=re.compile(r"^ui-report-gamma")).click()
    expect(page.get_by_role("article").get_by_text(f"Session {other}", exact=True)).to_be_visible()
    expect(page.get_by_role("cell", name="s3:DeleteBucket")).to_be_visible()
    expect(page.get_by_text("Nothing else stood out.")).to_be_visible()

    # A link to a report opens it.
    page.reload()
    expect(page.get_by_role("article").get_by_label("Verdict")).to_have_count(0)
    expect(page.get_by_role("article").get_by_text(f"Session {other}", exact=True)).to_be_visible()

    # Without a report: a scan is offered, at the level chosen above the list.
    sessions.get_by_role("button", name=re.compile(r"^ui-report-beta")).click()
    expect(page.get_by_text("No report for this session yet.")).to_be_visible()
    bar = page.get_by_role("group", name="Report and monitoring settings", exact=True)
    bar.get_by_role("button", name=re.compile(r"^Level")).click()
    bar.get_by_role("option", name=re.compile(r"^Low")).click()
    scan = page.get_by_role("button", name="Scan (level low)")
    expect(scan).to_be_visible()
    watch.allow(rf"/api/reports/{without}")
    scan.click()
    expect(page.get_by_text("Report generation already in progress")).to_be_visible()
