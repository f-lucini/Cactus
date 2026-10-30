"""
The banner a finished analysis raises (src/notify.py writes the queue the
page polls), and dismissing it.
"""

import json
import re

import pytest

from .conftest import CONNECTED

pytestmark = pytest.mark.ui


def records(path) -> list[dict]:
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    return [json.loads(line) for line in lines if line.strip()]


def test_notification_banner_shows_and_dismisses(page, server, sign_in, expect, keep_files, watch):
    from cactus.notify import Notification, publish

    queue = server.layout.notifications
    keep_files(queue)
    queue.unlink(missing_ok=True)
    # Written as the analysis writes them; the newest is listed first.
    publish(Notification(session_id="cactus-00000000000000a1", severity="high", title="Destructive actions in the session",
                         reasons=["s3:DeleteBucket on ui-test-bucket"], workspace="/work/ui-alpha"), queue)
    publish(Notification(session_id="cactus-00000000000000a2", severity="critical", title="Credentials exposed in the chat",
                         reasons=["an access key in a prompt"]), queue)

    sign_in(page)
    banner = page.get_by_test_id("notification-banner")
    expect(banner).to_contain_text("2 sessions need a look")
    banner.get_by_role("button", name="Details").click()
    expect(banner.get_by_text("Destructive actions in the session")).to_be_visible()
    expect(banner.get_by_text("s3:DeleteBucket on ui-test-bucket")).to_be_visible()
    expect(banner.get_by_text("[critical]")).to_be_visible()

    # A finding opens its session's report (none here: these sessions are made up); the banner stays above every page.
    watch.allow(r"/api/reports/cactus-00000000000000a")
    banner.get_by_role("button", name="Open report").first.click()
    expect(page).to_have_url(re.compile(r"#/reports/cactus-00000000000000a\d$"))
    expect(page.get_by_role("heading", name="Analysis", exact=True)).to_be_visible()

    banner.get_by_role("button", name="Dismiss", exact=True).first.click()  # the newest: the credentials one
    expect(banner).not_to_contain_text("Credentials exposed in the chat")
    expect(banner.get_by_text("Destructive actions in the session").first).to_be_visible()
    read = {r["session_id"]: r["read"] for r in records(queue)}
    assert read == {"cactus-00000000000000a1": False, "cactus-00000000000000a2": True}, read

    banner.get_by_role("button", name="Dismiss all").click()
    expect(banner).to_have_count(0)
    assert all(r["read"] for r in records(queue))
    page.reload()
    expect(page.get_by_text(CONNECTED, exact=True)).to_be_visible()
    expect(page.get_by_role("heading", name="Analysis", exact=True)).to_be_visible()
    expect(banner).to_have_count(0)
