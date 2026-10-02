"""
The Reports page on finished sessions' records, as sessions leave them on
disk: one with its report, one without. No scan reaches AWS: the only one
started is refused by the server first (that session had no credentials).
"""

import pytest

pytestmark = pytest.mark.ui

REPORT = """# Activity report

## Findings

| Severity | Action |
|---|---|
| high | s3:DeleteBucket |

Nothing else stood out.
"""


def test_reports_list_and_render_session_records(page, sign_in, expect, watch, finished_session, tmp_path):
    with_report = finished_session(workspace=str(tmp_path / "ui-report-alpha"), profiles=("ui-dev",),
                                   access_keys=("ASIAUITESTEXAMPLE001",), report=REPORT)
    without = finished_session(workspace=str(tmp_path / "ui-report-beta"))
    sign_in(page, "reports")

    alpha = page.get_by_text("📄 ui-report-alpha")
    beta = page.get_by_text("📋 ui-report-beta")
    expect(alpha).to_be_visible()
    expect(beta).to_be_visible()
    expect(page.get_by_text(with_report)).to_contain_text("Claude Code in VS Code")
    expect(page.get_by_text("✅ generated", exact=False)).to_have_count(1)
    expect(page.get_by_role("button", name="Scan again")).to_have_count(1)
    expect(page.get_by_text("Select a session to view its report")).to_be_visible()

    alpha.click()
    expect(page.get_by_text(f"Session {with_report}", exact=True)).to_be_visible()
    expect(page.get_by_text("Activity report", exact=True)).to_be_visible()
    expect(page.get_by_role("cell", name="s3:DeleteBucket")).to_be_visible()
    expect(page.get_by_text("Nothing else stood out.")).to_be_visible()

    # Without a report: a scan is offered, at the level chosen above the list.
    beta.click()
    expect(page.get_by_text("No report for this session yet.")).to_be_visible()
    page.get_by_label("Level", exact=True).select_option("low")
    scan = page.get_by_role("button", name="Scan (level low)")
    expect(scan).to_be_visible()
    watch.allow(rf"/api/reports/{without}")
    scan.click()
    expect(page.get_by_text("Session has no credentials to report on")).to_be_visible()
