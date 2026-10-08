"""
The Sessions page without starting a session: the list, and the New session
form's checks and pickers against the server's host (an isolated home with
three made-up profiles). test_live_session.py starts a real one.
"""

import json
import re
import shutil
from datetime import datetime, timedelta, timezone

import pytest

from .conftest import HOST_PROFILES, field, launch_tab, open_advanced, open_session_form, option_labels, write_config

pytestmark = pytest.mark.ui

POLICY_TITLE = "Session policy (-p PROFILE=POLICY)"


def profile_item(page, name: str):
    """A host profile's row in the picker's list."""
    return page.locator("label").filter(has=page.get_by_text(name, exact=True))


def test_sessions_list_starts_empty(page, server, sign_in, expect):
    assert server.api("GET", "/sessions")[1] == []
    sign_in(page)
    expect(page.get_by_text("No sessions yet.")).to_be_visible()
    expect(page.get_by_text("Select a session to view details")).to_be_visible()
    expect(page.get_by_test_id("session-card")).to_have_count(0)


def test_finished_session_on_disk_is_listed(page, sign_in, expect, finished_session, tmp_path):
    session_id = finished_session(workspace=str(tmp_path / "ui-finished"))
    sign_in(page)
    expect(page.get_by_role("heading", name=re.compile(r"^Recent"))).to_be_visible()
    expect(page.get_by_role("heading", name="Active", exact=True)).to_have_count(0)
    card = page.get_by_test_id("session-card").filter(has_text=session_id)
    expect(card).to_contain_text("ui-finished")
    expect(card).to_contain_text("stopped")
    expect(card).to_contain_text("no AWS access")
    expect(card.get_by_role("button", name="Start again")).to_be_visible()
    expect(card.get_by_role("button", name="Stop", exact=True)).to_have_count(0)

    card.click()
    expect(page.get_by_role("row", name=re.compile(r"^Status\s+stopped"))).to_be_visible()
    expect(page.get_by_text("Started with (what Start again runs)")).to_be_visible()
    expect(page.get_by_text(re.compile(r"^cactus start -p none .*--no-ide"))).to_be_visible()


def test_form_checks_the_workspace(session_form, server, expect, watch, tmp_path):
    page = session_form
    workspace = page.get_by_label("Workspace directory", exact=True)
    start = page.get_by_role("button", name="Start session")
    expect(start).to_be_disabled()

    # A relative path: the server says so, and nothing starts.
    watch.allow(r"/api/fs/stat")
    workspace.fill("relative/project")
    start.click()
    expect(page.get_by_text("path must be absolute")).to_be_visible()

    a_file = tmp_path / "notes.txt"
    a_file.write_text("not a directory\n")
    workspace.fill(str(a_file))
    start.click()
    expect(page.get_by_text("exists and is not a directory.")).to_be_visible()

    # A directory that does not exist is created only after a confirmation.
    missing = tmp_path / "new-project"
    workspace.fill(str(missing))
    start.click()
    confirm = page.get_by_role("dialog", name="Create the workspace directory?")
    expect(confirm).to_be_visible()
    expect(confirm.get_by_text(str(missing.resolve()), exact=True)).to_be_visible()
    confirm.get_by_role("button", name="Cancel").click()
    expect(confirm).to_have_count(0)
    assert not missing.exists()
    assert server.api("GET", "/sessions")[1] == []


def test_form_without_aws_hides_the_profiles(session_form, expect):
    page = session_form
    page.get_by_role("checkbox", name=re.compile(r"^No AWS access")).check()
    expect(page.get_by_placeholder(re.compile(r"host profiles"))).to_have_count(0)
    expect(page.get_by_text(re.compile(r"^No AWS credentials in this session"))).to_be_visible()
    expect(open_advanced(page)).to_contain_text("-p none")


def test_path_picker_browses_the_host(session_form, server, expect):
    page = session_form
    projects = server.home / "projects"
    (projects / "alpha").mkdir(parents=True)
    try:
        browse = field(page, "Workspace directory").get_by_role("button", name="Browse…")
        picker = page.get_by_role("dialog", name="Choose the workspace")
        # Escape closes it, and the keyboard is back on the button that opened it.
        browse.click()
        expect(picker).to_be_visible()
        page.keyboard.press("Escape")
        expect(picker).to_have_count(0)
        expect(browse).to_be_focused()

        browse.click()
        # It opens on the server's home directory, without its hidden entries.
        expect(picker.get_by_text("projects", exact=True)).to_be_visible()
        expect(picker.get_by_text(".cactus", exact=True)).to_have_count(0)
        expect(picker.get_by_text(".aws", exact=True)).to_have_count(0)
        picker.get_by_text("projects", exact=True).click()
        picker.get_by_text("alpha", exact=True).click()
        expect(picker.get_by_text(str((projects / "alpha").resolve()), exact=True)).to_be_visible()
        expect(picker.get_by_text("Empty directory")).to_be_visible()
        picker.get_by_role("button", name="Up", exact=True).click()
        expect(picker.get_by_text(str(projects.resolve()), exact=True)).to_be_visible()
        picker.get_by_text("alpha", exact=True).click()
        picker.get_by_role("button", name="Select this directory").click()
        expect(picker).to_have_count(0)
        expect(page.get_by_label("Workspace directory", exact=True)).to_have_value(str((projects / "alpha").resolve()))
    finally:
        shutil.rmtree(projects, ignore_errors=True)


def test_profile_picker_and_session_policies(session_form, expect):
    from api.routes.config import COMMON_POLICIES

    page = session_form
    bar = page.get_by_placeholder(re.compile(rf"^Search {len(HOST_PROFILES)} host profiles"))
    bar.fill("ui-")
    expect(page.get_by_text('Select all matching "ui-"')).to_be_visible()
    expect(profile_item(page, "ui-dev")).to_contain_text(HOST_PROFILES["ui-dev"])
    expect(profile_item(page, "ui-prod")).to_be_visible()
    expect(profile_item(page, "default")).to_have_count(0)
    profile_item(page, "ui-dev").locator("input").check()
    bar.press("Escape")
    expect(page.get_by_text("1 selected")).to_be_visible()

    # The config's policy is listed once, as the default, never twice.
    policy = page.get_by_title(POLICY_TITLE)
    expect(policy.locator("option")).to_have_count(len(COMMON_POLICIES) + 1)  # + Custom
    expect(policy.locator("option:checked")).to_have_text("ReadOnlyAccess (config default)")
    labels = option_labels(policy)
    assert "ReadOnlyAccess" not in labels and not any("From config" in label for label in labels), labels

    command = open_advanced(page)
    expect(command).to_have_text(re.compile(r"-p ui-dev (?!=)"))
    policy.select_option(label="SecurityAudit")
    expect(command).to_contain_text("-p ui-dev=SecurityAudit")

    # A policy that can rewrite IAM raises the escalation guard, and says why.
    policy.select_option(label="AdministratorAccess")
    expect(page.get_by_text(re.compile(r"has a policy that can rewrite IAM")).first).to_be_visible()
    expect(command).to_contain_text("-p ui-dev=AdministratorAccess")
    expect(command).to_contain_text("-g medium")
    policy.select_option(label="ReadOnlyAccess (config default)")
    expect(command).to_have_text(re.compile(r"-p ui-dev (?!=)"))

    # A glob typed in the bar is added as a pattern, expanded at start.
    bar.fill("ui-*")
    bar.press("Enter")
    bar.press("Escape")  # the list would cover the selected profiles
    expect(page.get_by_text("2 selected")).to_be_visible()
    expect(command).to_contain_text("-p 'ui-*'")
    page.get_by_role("button", name="Remove ui-dev").click()
    expect(page.get_by_text("1 selected")).to_be_visible()
    expect(command).not_to_contain_text("ui-dev")
    page.get_by_role("button", name="Clear", exact=True).click()
    expect(page.get_by_text(re.compile(r"^Nothing selected: the profiles from the config apply"))).to_be_visible()


def test_defaults_come_from_the_config(page, server, sign_in, expect, keep_files):
    from api.routes.config import COMMON_POLICIES
    from cactus.launcher import EDITORS

    # As the form names them: Cursor and Kiro are marked experimental.
    cursor = EDITORS["cursor"].name + (" (experimental)" if EDITORS["cursor"].experimental else "")
    keep_files(server.config_file)
    server.config_file.unlink(missing_ok=True)
    sign_in(page)
    open_session_form(page, expect)
    editor = page.get_by_label("Editor (--ide)", exact=True)
    expect(editor.locator("option")).to_have_count(len(EDITORS))
    expect(editor.locator("option:checked")).to_have_text("VS Code (config default)")
    assert "VS Code" not in option_labels(editor)
    command = open_advanced(page)
    editor.select_option(label=cursor)
    expect(command).to_contain_text("--ide cursor")
    editor.select_option(label="VS Code (config default)")
    expect(command).not_to_contain_text("--ide")
    launch_tab(page, "Network")
    expect(page.get_by_label("Network (--egress)", exact=True).locator("option:checked")).to_have_text("Open (config default)")

    # The config names other defaults: the same lists, its choices marked instead.
    write_config(server, {"ide": "cursor",
                          "policies": {"default": {"managed": ["arn:aws:iam::aws:policy/SecurityAudit"]}}})
    page.reload()
    open_session_form(page, expect)
    expect(editor.locator("option:checked")).to_have_text(f"{cursor} (config default)")
    labels = option_labels(editor)
    assert "VS Code" in labels and cursor not in labels, labels
    bar = page.get_by_placeholder(re.compile(r"host profiles"))
    bar.fill("ui-dev")
    profile_item(page, "ui-dev").locator("input").check()
    bar.press("Escape")
    policy = page.get_by_title(POLICY_TITLE)
    expect(policy.locator("option")).to_have_count(len(COMMON_POLICIES) + 1)
    expect(policy.locator("option:checked")).to_have_text("SecurityAudit (config default)")
    labels = option_labels(policy)
    assert "ReadOnlyAccess" in labels and "SecurityAudit" not in labels, labels


def test_escalation_slider_in_the_form(session_form, expect):
    page = session_form
    command = open_advanced(page)
    launch_tab(page, "AWS")
    guard = page.get_by_role("group", name="Escalation guard (-g)", exact=True)
    slider = guard.get_by_role("slider", name="Escalation guard level")
    expect(slider).to_have_value("0")
    expect(guard.get_by_text("(config default)")).to_be_visible()
    expect(command).not_to_contain_text("-g ")

    guard.get_by_role("button", name=re.compile(r"^\s*high\s*$", re.I)).click()
    expect(slider).to_have_value("3")
    expect(command).to_contain_text("-g high")
    slider.focus()
    page.keyboard.press("ArrowLeft")
    expect(slider).to_have_value("2")
    expect(command).to_contain_text("-g medium")

    guard.get_by_role("button", name="use the config default (off)").click()
    expect(slider).to_have_value("0")
    expect(command).not_to_contain_text("-g ")


def test_policy_json_modal_saves_a_policy_file(session_form, server, expect, watch, keep_files):
    page = session_form
    saved = server.home / ".cactus" / "policies" / "ui-test-policy.json"
    keep_files(saved)
    command = open_advanced(page)
    launch_tab(page, "AWS")
    label = "Inline policy file for every profile (--policy-file PATH)"
    field(page, label).get_by_title("Paste a policy document instead of choosing a file").click()
    modal = page.get_by_role("dialog", name="Inline policy for every profile")
    document = modal.get_by_role("textbox", name="Policy document (JSON)")
    expect(document).to_have_value(re.compile(r'"s3:ListBucket"'))  # the template
    modal.get_by_label("File name", exact=True).fill("ui-test-policy")
    save = modal.get_by_role("button", name="Save and use")

    # Checked on the server before anything is written.
    watch.allow(r"/api/config/policy-files")
    document.fill("{ not json")
    save.click()
    expect(modal.get_by_text(re.compile(r"not valid JSON"))).to_be_visible()
    document.fill(json.dumps({"Version": "2012-10-17"}))
    save.click()
    expect(modal.get_by_text(re.compile(r"must be an object with 'Version' and 'Statement'"))).to_be_visible()
    assert not saved.exists()

    policy = {"Version": "2012-10-17",
              "Statement": [{"Effect": "Allow", "Action": ["s3:ListBucket"], "Resource": "arn:aws:s3:::ui-test-bucket"}]}
    document.fill(json.dumps(policy, indent=2))
    save.click()
    expect(modal).to_have_count(0)
    expect(page.get_by_label(label, exact=True)).to_have_value(str(saved))
    assert json.loads(saved.read_text(encoding="utf-8")) == policy
    expect(command).to_contain_text("--policy-file")
    expect(command).to_contain_text("ui-test-policy.json")


def test_timeline_filters_tools_and_searches(page, server, sign_in, expect, finished_session, tmp_path):
    session_id = finished_session(workspace=str(tmp_path / "ui-timeline"))
    at = datetime.now(timezone.utc) - timedelta(minutes=50)

    def stamp(minutes: int) -> str:
        return (at + timedelta(minutes=minutes)).isoformat()

    def call(minutes: int, name: str, params: dict) -> dict:
        return {"type": "assistant", "timestamp": stamp(minutes), "message": {"content": [
            {"type": "tool_use", "id": f"t{minutes}", "name": name, "input": params}]}}

    records = [
        {"type": "user", "timestamp": stamp(0), "message": {"content": "read the config and list the files"}},
        call(1, "Read", {"file_path": "/workspace/config.yaml"}),
        call(2, "Bash", {"command": "ls -la"}),
        call(3, "Bash", {"command": "git status"}),
        call(4, "Write", {"file_path": "/workspace/notes.md", "content": "done"}),
    ]
    transcript = server.layout.journal_dir(session_id) / "transcripts" / "projects" / "w" / "s.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")

    sign_in(page)
    page.get_by_test_id("session-card").filter(has_text=session_id).click()
    page.get_by_role("button", name="Timeline", exact=True).click()
    timeline = page.get_by_test_id("session-timeline")
    chat = timeline.get_by_role("group", name="Chat shown")
    points = timeline.locator("ol > li")
    expect(points).to_have_count(5)
    # The messages, then the busiest tool first, each with its count.
    expect(chat.get_by_role("button")).to_have_text(["Messages 1", "Bash 2", "Read 1", "Write 1"])

    # The tool calls alone.
    chat.get_by_role("button", name="Messages 1").click()
    expect(points).to_have_count(4)
    expect(timeline.locator("ol")).not_to_contain_text("read the config and list the files")
    chat.get_by_role("button", name="Messages 1").click()

    chat.get_by_role("button", name="Bash 2").click()
    expect(chat.get_by_role("button", name="Bash 2")).to_have_attribute("aria-pressed", "false")
    expect(points).to_have_count(3)
    expect(timeline.locator("ol")).not_to_contain_text("git status")

    # The search looks only through what the filters left, and marks what it found.
    timeline.get_by_role("searchbox", name="Search the timeline's points").fill("CONFIG")
    expect(points).to_have_count(2)
    expect(timeline.locator("ol mark").first).to_have_text("config")
    timeline.get_by_role("searchbox", name="Search the timeline's points").fill("git status")
    expect(timeline.get_by_text("Nothing to show with these filters.")).to_be_visible()

    chat.get_by_role("button", name="Show all").click()
    expect(points).to_have_count(1)
    expect(points).to_contain_text("Bash: git status")

    # The tools filter the chat: without its lane, they are not offered.
    timeline.get_by_role("group", name="Lanes shown").get_by_role("button", name="Chat 5").click()
    expect(chat).to_have_count(0)


def test_launch_options_cover_clone_mode_and_config_keys(session_form, expect):
    page = session_form
    command = open_advanced(page)
    expect(page.get_by_text("All from the config")).to_be_visible()

    # Clone mode, with the session's own branches: --git items, counted on the Git tab.
    launch_tab(page, "Git")
    page.get_by_text("On a copy (clone mode)").click()
    branches = page.get_by_label("Branches it may have pushed back (--git push_branches=)", exact=True)
    branches.fill("fix/*")
    branches.press("Enter")
    expect(command).to_contain_text("--git 'clone=true,push_branches=fix/*'")
    expect(page.get_by_role("tab", name=re.compile(r"^Git")).get_by_label("2 changed")).to_be_visible()
    # The config's choice is the default: picking it again sends nothing.
    page.get_by_text("In the workspace").click()
    expect(command).not_to_contain_text("clone=")

    # Keys of the config with a field of their own go in their option; any other is a -s item.
    launch_tab(page, "Scans and budget")
    page.get_by_label("Over budget (-b enforce=)", exact=True).select_option("true")
    expect(command).to_contain_text("-b enforce=true")
    launch_tab(page, "More")
    other = page.get_by_label("Other config keys (-s KEY=VALUE)", exact=True)
    other.fill("tools+=[jq, ripgrep]")
    other.press("Enter")
    expect(command).to_contain_text("-s 'tools+=[jq, ripgrep]'")

    page.get_by_role("button", name="Reset all").click()
    expect(page.get_by_text("All from the config")).to_be_visible()
    expect(command).not_to_contain_text("enforce")
    expect(command).not_to_contain_text("-s ")
