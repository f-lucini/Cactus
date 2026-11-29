"""
An agent's usage limit (its banner in Local sessions and its resume), the remote sessions' cards (their state,
Continue now or at a time, a schedule cancelled), a new session scheduled from its start panel, remote templates and
the usage-limit settings: what the page writes is checked on disk.
"""

import json
import re
import shutil
from datetime import datetime, timedelta, timezone

import pytest
import yaml

from .conftest import open_advanced, write_config, write_session

pytestmark = pytest.mark.ui

REMOTE_ID = "r20261019-090000-a1b2c3"


def test_a_usage_limit_is_resumed_from_its_banner(page, server, sign_in, expect, keep_files):
    from cactus.notify import Notification, publish

    queue = server.layout.notifications
    keep_files(queue)
    queue.unlink(missing_ok=True)
    session_id = write_session(server, "/work/ui-limit")
    try:
        check_the_banner(page, server, sign_in, expect, queue, session_id)
    finally:
        shutil.rmtree(server.layout.session_dir(session_id), ignore_errors=True)  # the shared server's list stays as it was


def check_the_banner(page, server, sign_in, expect, queue, session_id):
    from cactus.notify import Notification, publish

    resume_at = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(timespec="seconds")
    publish(Notification(session_id=session_id, severity="medium", kind="limit",
                         title="Claude Code reached its usage limit", workspace="/work/ui-limit",
                         reasons=["Resets at 16:50 (session limit)."], actions=["resume", "resume-at"],
                         details={"resume_at": resume_at, "agent": "claude-code"}), queue)
    sign_in(page)
    # The Local sessions page holds it; its link counts what waits there.
    local = page.locator("nav.app-nav").get_by_role("link", name=re.compile(r"^Local"))
    expect(local).to_contain_text("1")
    local.click()
    banner = page.get_by_test_id("limit-banner")
    expect(banner).to_contain_text("Claude Code reached its usage limit")
    # Not the security banner's: it asks for a decision, not a review.
    expect(page.get_by_test_id("notification-banner")).to_have_count(0)
    banner.get_by_role("button", name="Other time…").click()
    dialog = page.get_by_role("dialog", name="Resume Claude Code")
    dialog.get_by_role("radio", name="In 3 hours").click()
    dialog.get_by_role("button", name="Resume in 3h").click()
    expect(banner).to_contain_text("Resumes at")
    request = json.loads((server.layout.session_dir(session_id) / "resume-request.json").read_text())
    assert request["action"] == "schedule" and request["by"] == "web"
    at = datetime.fromisoformat(request["at"])
    assert timedelta(hours=2, minutes=58) < at - datetime.now(timezone.utc) < timedelta(hours=3, minutes=1)
    banner.get_by_role("button", name="Dismiss").click()
    expect(banner).to_have_count(0)


def test_remote_cards_say_their_state_and_continue_later(page, server, sign_in, expect, keep_files):
    from cactus.remote import RemoteState

    directory = server.layout.remote_dir(REMOTE_ID)
    keep_files(server.layout.base / "schedule.json")
    RemoteState(id=REMOTE_ID, workspace="/work/ui-remote", ws_hash="h", profile="sandbox", region="eu-west-1",
                status="launched", instance_id="i-0123456789abcdef0", launched_at="2026-10-19T09:00:00+00:00",
                task="Fix the tests", template="api", new_folder=True, runs=2).save(server.layout)
    try:
        sign_in(page, "remote")
        card = page.get_by_test_id("remote-card").filter(has_text="ui-remote")
        expect(card).to_contain_text("on its instance")
        for chip in ("api", "new folder", "run 2"):
            expect(card.get_by_text(chip, exact=True)).to_be_visible()
        card.get_by_role("button", name="Continue…").click()
        dialog = page.get_by_role("dialog", name="Continue ui-remote")
        expect(dialog.get_by_role("button", name="Continue now")).to_be_visible()  # now, unless Schedule is ticked
        dialog.get_by_role("checkbox", name="Schedule").check()
        dialog.get_by_role("radio", name="In 1 hour").click()
        dialog.get_by_role("textbox", name="Instruction").fill("Now add the docs")
        dialog.get_by_role("button", name="Continue in 1h").click()
        expect(card).to_contain_text("Continues at")
        jobs = json.loads((server.layout.base / "schedule.json").read_text())
        assert [(j["target"], j["task"], j["by"], j["status"]) for j in jobs] == \
            [(REMOTE_ID, "Now add the docs", "web", "scheduled")]
        card.get_by_role("button", name="Cancel", exact=True).click()
        expect(card).not_to_contain_text("Continues at")
        assert json.loads((server.layout.base / "schedule.json").read_text())[0]["status"] == "cancelled"
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def test_a_new_folder_is_checked_once_and_shown(page, server, sign_in, expect, keep_files, tmp_path):
    """
    Check what is sent, on a folder that does not exist: confirmed as a new
    folder, its plan is on screen at once (no second Check), brought into view.
    """
    keep_files(server.config_file)
    write_config(server, {"remote": {"profile": "sandbox"}})
    asked = []

    def plan(route):
        asked.append(json.loads(route.request.post_data))
        route.fulfill(json={"lines": ["An instance in eu-west-1, for this session"], "folder": ["nothing: a new folder"],
                            "git": False, "profiles": [], "workspace": asked[-1]["workspace"]})

    page.route(re.compile(r"/api/remote/plan$"), plan)
    sign_in(page, "remote")
    page.get_by_role("button", name="New remote session").click()
    panel = page.get_by_role("dialog", name="New remote session")
    workspace = tmp_path / "ui-new-folder"
    panel.get_by_label("Workspace", exact=True).fill(str(workspace))
    panel.get_by_label("Task", exact=True).fill("Clone the API and fix its tests")
    panel.get_by_role("button", name="Check what is sent").click()
    confirm = page.get_by_role("dialog", name="Start on a new folder?")
    confirm.get_by_role("button", name="New folder, check").click()
    expect(confirm).to_have_count(0)
    expect(panel.get_by_text("An instance in eu-west-1, for this session")).to_be_in_viewport()
    expect(panel.get_by_text("A new folder: made here when the work comes back.")).to_be_visible()
    expect(panel.get_by_role("button", name="Check what is sent")).to_have_count(0)
    assert len(asked) == 1 and asked[0]["new_folder"] == str(workspace)
    assert not workspace.exists()  # made only when the work comes back


def test_templates_are_edited_in_the_remote_page(page, server, sign_in, expect, keep_files):
    keep_files(server.config_file)
    write_config(server, {"remote": {"profile": "sandbox"}})
    sign_in(page, "remote/templates")
    page.get_by_label("New template's name").fill("api")
    page.get_by_role("button", name="Add a template").click()
    page.get_by_label("description", exact=True).fill("The API, with its tests")
    page.get_by_role("button", name="Add a repository").click()
    page.get_by_label("Repository 1 URL").fill("https://github.com/acme/api.git")
    page.get_by_label("Repository 1 branch").fill("main")
    page.get_by_text("the default (remote.template)").click()
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text(f"Saved to {server.config_file}")).to_be_visible()
    saved = yaml.safe_load(server.config_file.read_text(encoding="utf-8"))
    assert saved["remote"]["templates"] == {"api": {"description": "The API, with its tests", "repos": [
        {"url": "https://github.com/acme/api.git", "branch": "main"}]}}
    assert saved["remote"]["template"] == "api"
    # The tab stays open across a reload: it is in the address.
    page.reload()
    expect(page.get_by_role("heading", name="Templates", exact=True)).to_be_visible()


def test_usage_limits_section_saves_resume(page, server, sign_in, expect, keep_files):
    keep_files(server.config_file)
    server.config_file.unlink(missing_ok=True)
    sign_in(page, "sessions/configure")
    page.get_by_label("resume.local", exact=True).select_option("true")
    page.get_by_label("resume.message", exact=True).fill("Go on, then run the tests.")
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text(f"Saved to {server.config_file}")).to_be_visible()
    assert yaml.safe_load(server.config_file.read_text(encoding="utf-8")) == {
        "resume": {"local": True, "message": "Go on, then run the tests."}}


def test_the_usage_limit_choice_needs_no_schedule(page, sign_in, expect):
    # Resuming at the reset is a choice for a session started now as well: it is
    # sent with or without Schedule, and only for this kind of session.
    sign_in(page, "sessions")
    page.get_by_role("button", name="New session").click()
    panel = page.get_by_role("dialog", name="New local session")
    expect(panel.get_by_role("checkbox", name="Schedule")).not_to_be_checked()
    panel.get_by_label("At the usage limit").select_option("true")
    command = open_advanced(page)
    expect(command).to_contain_text("-s resume.local=true")
    expect(panel.get_by_role("button", name="Start session")).to_be_visible()


def test_a_new_local_session_is_scheduled_and_cancelled(page, server, sign_in, expect, keep_files, tmp_path):
    keep_files(server.layout.base / "schedule.json")
    sign_in(page, "sessions")
    page.get_by_role("button", name="New session").click()
    panel = page.get_by_role("dialog", name="New local session")
    workspace = tmp_path / "ui-scheduled"
    workspace.mkdir()
    panel.get_by_label("Workspace", exact=True).fill(str(workspace))
    panel.get_by_role("checkbox", name=re.compile(r"^No AWS access")).check()
    expect(panel.get_by_label("First instruction", exact=True)).to_have_count(0)
    panel.get_by_role("checkbox", name="Schedule").check()
    panel.get_by_label("First instruction", exact=True).fill("Run the tests")
    panel.get_by_role("radio", name="In 3 hours").click()
    panel.get_by_role("button", name="Schedule the session").click()
    expect(page.get_by_role("status").filter(has_text="The session starts at")).to_be_visible()
    job, = [j for j in json.loads((server.layout.base / "schedule.json").read_text()) if j["status"] == "scheduled"]
    assert (job["kind"], job["where"], job["task"], job["target"]) == ("start", "local", "Run the tests", str(workspace))
    assert job["options"]["no_aws"] is True
    row = page.get_by_test_id("scheduled-job").filter(has_text="New session · ui-scheduled")
    expect(row).to_contain_text("Run the tests")
    row.get_by_role("button", name="Cancel").click()
    expect(row).to_have_count(0)
    assert json.loads((server.layout.base / "schedule.json").read_text())[-1]["status"] == "cancelled"
