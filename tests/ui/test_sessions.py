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

from .conftest import (HOST_PROFILES, choose_chip, field, launch_tab, open_advanced, open_session_form, option_labels, pick_profile,
                       session_chip, write_config)

pytestmark = pytest.mark.ui

POLICY_TITLE = "Session policy for ui-dev (-p ui-dev=POLICY)"  # the picker's select, per profile


def policy_label(value: str) -> str:
    """A common policy's label in the pickers, as the server names it (the wording changes; the value does not)."""
    from api.routes.config import COMMON_POLICIES
    return next(p["label"] for p in COMMON_POLICIES if p["value"] == value)


def setting_values(items: list[str]) -> list[tuple]:
    """`--set` items as the config reads them (KEY, op, YAML value): the same whatever the JSON's spacing."""
    import yaml

    parsed = []
    for item in items:
        key, op, value = re.match(r"^([^+=]+)(\+?=)(.*)$", item, re.S).groups()
        parsed.append((key, op, json.dumps(yaml.safe_load(value), sort_keys=True)))
    return sorted(parsed)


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
    expect(page.get_by_text(re.compile(r"^cactus start -p none .*--ide none"))).to_be_visible()


def test_form_checks_the_workspace(session_form, server, expect, watch, tmp_path):
    page = session_form
    workspace = page.get_by_label("Workspace", exact=True)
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
    # The config's answer moves the form (the chips, the hints) while it loads: a click that lands as it
    # moves is lost (measured on the platform machines), so click again until the box holds.
    no_aws = page.get_by_role("checkbox", name=re.compile(r"^No AWS access"))
    for _ in range(5):
        if no_aws.is_checked():
            break
        no_aws.click()
        page.wait_for_timeout(300)
    expect(no_aws).to_be_checked()
    expect(page.get_by_placeholder(re.compile(r"host profiles"))).to_have_count(0)
    expect(open_advanced(page)).to_contain_text("-p none")


def test_path_picker_browses_the_host(session_form, server, expect):
    page = session_form
    projects = server.home / "projects"
    (projects / "alpha").mkdir(parents=True)
    try:
        browse = field(page, "Workspace").get_by_role("button", name="Browse…")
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
        expect(page.get_by_label("Workspace", exact=True)).to_have_value(str((projects / "alpha").resolve()))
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
    # + New custom policy…, Names or ARNs… (and the policies saved: none yet)
    expect(policy.locator("option")).to_have_count(len(COMMON_POLICIES) + 2)
    expect(policy.locator("option:checked")).to_have_text(f"{policy_label('readonly')} (config default)")
    expect(policy.locator("option", has_text=policy_label("viewonly"))).to_have_count(1)
    labels = option_labels(policy)
    assert policy_label("readonly") not in labels and not any("From config" in label for label in labels), labels

    command = open_advanced(page)
    expect(command).to_have_text(re.compile(r"-p ui-dev (?!=)"))
    policy.select_option(label="PowerUserAccess")
    expect(command).to_contain_text("-p ui-dev=PowerUserAccess")

    # A policy that can rewrite IAM raises the escalation guard, and says why.
    policy.select_option(label="AdministratorAccess")
    expect(page.get_by_text(re.compile(r"has a policy that can rewrite IAM")).first).to_be_visible()
    # The panel shows the guard it raised: the AWS tab, scrolled to it.
    expect(page.get_by_role("tab", name=re.compile(r"^AWS"))).to_have_attribute("aria-selected", "true")
    expect(page.get_by_role("group", name="Escalation guard (-g)", exact=True)).to_be_in_viewport()
    expect(command).to_contain_text("-p ui-dev=AdministratorAccess")
    expect(command).to_contain_text("-g medium")
    policy.select_option(label=f"{policy_label('readonly')} (config default)")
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
    expect(page.get_by_text(re.compile(r"^None picked: the config's"))).to_be_visible()


def test_defaults_come_from_the_config(page, server, sign_in, expect, keep_files):
    from api.routes.config import COMMON_POLICIES
    from cactus.launcher import EDITORS

    # As the form names them: Cursor and Kiro are marked experimental.
    cursor = EDITORS["cursor"].name + (" (experimental)" if EDITORS["cursor"].experimental else "")
    keep_files(server.config_file)
    server.config_file.unlink(missing_ok=True)
    sign_in(page)
    open_session_form(page, expect)
    editor = session_chip(page, "Editor")
    expect(editor).to_contain_text("VS Code")
    editor.click()
    listed = page.get_by_role("listbox", name="Editor").get_by_role("option")
    expect(listed).to_have_count(len(EDITORS))
    expect(listed.filter(has_text="VS Code")).to_contain_text("config")
    page.keyboard.press("Escape")
    command = open_advanced(page)
    choose_chip(page, "Editor", cursor)
    expect(command).to_contain_text("--ide cursor")
    choose_chip(page, "Editor", "VS Code")
    expect(command).not_to_contain_text("--ide")
    # VS Code attaches over SSH unless Dev Containers is chosen, which says what it forwards.
    expect(session_chip(page, "Attach with")).to_contain_text("SSH")
    choose_chip(page, "Attach with", "Dev Containers")
    expect(command).to_contain_text("attach=dev-container")
    expect(page.get_by_text(re.compile(r"forwards this computer's SSH agent, git credentials and Docker credentials"))).to_be_visible()
    choose_chip(page, "Attach with", "SSH")
    expect(command).not_to_contain_text("attach=")
    launch_tab(page, "Network")
    expect(page.get_by_label("Network (--egress)", exact=True).locator("option:checked")).to_have_text("Open (config default)")

    # The config names other defaults: the same lists, its choices marked instead.
    write_config(server, {"ide": "cursor",
                          "policies": {"default": {"managed": ["arn:aws:iam::aws:policy/AmazonS3ReadOnlyAccess"]}}})
    page.reload()
    open_session_form(page, expect)
    expect(editor).to_contain_text(cursor)
    editor.click()
    expect(page.get_by_role("listbox", name="Editor").get_by_role("option").filter(has_text=cursor)).to_contain_text("config")
    page.keyboard.press("Escape")
    bar = page.get_by_placeholder(re.compile(r"host profiles"))
    bar.fill("ui-dev")
    profile_item(page, "ui-dev").locator("input").check()
    bar.press("Escape")
    policy = page.get_by_title(POLICY_TITLE)
    expect(policy.locator("option")).to_have_count(len(COMMON_POLICIES) + 2)
    expect(policy.locator("option:checked")).to_have_text("AmazonS3ReadOnlyAccess (config default)")
    labels = option_labels(policy)
    assert policy_label("readonly") in labels and "AmazonS3ReadOnlyAccess" not in labels, labels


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


def test_exfiltration_guard_in_the_form(session_form, expect):
    page = session_form
    command = open_advanced(page)
    launch_tab(page, "Network")
    choice = page.get_by_label("Exfiltration guard (--egress exfiltration=)", exact=True)
    expect(choice.locator("option:checked")).to_have_text("Off (config default)")
    expect(command).not_to_contain_text("exfiltration=")
    launch_tab(page, "AWS")
    guard = page.get_by_role("group", name="Escalation guard (-g)", exact=True)
    expect(guard).not_to_contain_text(" + ")

    launch_tab(page, "Network")
    choice.select_option("org")
    expect(command).to_contain_text("exfiltration=org")
    # Every combination of the guards fits (policies.pack_layers): no character count to watch.
    launch_tab(page, "AWS")
    expect(guard).not_to_contain_text("characters")

    launch_tab(page, "Network")
    choice.select_option("")
    expect(command).not_to_contain_text("exfiltration=")


def select_profiles(page, *names):
    bar = page.get_by_placeholder(re.compile(r"host profiles"))
    for name in names:
        bar.fill(name)
        profile_item(page, name).locator("input").check()
    bar.press("Escape")


def test_a_custom_policy_is_saved_and_listed_for_every_profile(session_form, server, expect, watch, keep_files):
    page = session_form
    saved = server.home / ".cactus" / "policies" / "ui-custom-policy.json"
    keep_files(saved)
    command = open_advanced(page)
    select_profiles(page, "ui-dev")
    policy = page.get_by_title(POLICY_TITLE)
    watch.allow(r"/api/config/policy-files")
    policy.select_option(label="New custom policy…")
    modal = page.get_by_role("dialog", name="New custom policy for ui-dev")
    modal.get_by_label("File name", exact=True).fill("ui-custom-policy")
    modal.get_by_role("button", name="Save and use").click()
    expect(modal).to_have_count(0)
    # The profile's policy is the saved file now, listed under "Custom, saved" from then on.
    expect(policy.locator("option:checked")).to_have_text("ui-custom-policy (custom)")
    expect(policy.locator("optgroup[label='Custom, saved'] option").first).to_have_text("ui-custom-policy (custom)")
    expect(command).to_contain_text(f"-p ui-dev={saved}")
    assert saved.exists()


def test_role_ceiling_and_inline_policy_per_profile_and_for_all(session_form, expect):
    page = session_form
    command = open_advanced(page)
    launch_tab(page, "AWS")
    # "For all profiles", folded at the bottom of the tab: the config's profiles with none picked, the picked ones after.
    page.get_by_role("button", name=re.compile(r"^For all profiles \(the config's")).click()
    expect(field(page, "Inline policy (--policy-file)")).to_be_visible()
    expect(field(page, "Region (--region)")).to_be_visible()
    select_profiles(page, "ui-dev")
    expect(page.get_by_role("button", name=re.compile(r"^For all profiles \(1 picked\)"))).to_be_visible()
    page.get_by_text("Credentials, ceiling and inline policy per profile").click()
    credentials = page.get_by_title("How ui-dev's credentials are made")
    credentials.select_option(label="Role")
    # A role with no name (and no role_name in the config) is the template's CactusAgentRole, said in the command.
    expect(command).to_contain_text("-p ui-dev:CactusAgentRole")
    # On a role, the role's policy is the ceiling: the field is there, greyed.
    dev_ceiling = page.locator("select[id$='ui-dev-ceiling']")
    expect(dev_ceiling).to_be_disabled()
    expect(dev_ceiling).to_have_text("The role's own policy")
    page.get_by_label("Role name for ui-dev").fill("AgentRole")
    expect(command).to_contain_text("-p ui-dev:AgentRole")
    page.get_by_text("Profile role").click()
    expect(command).to_contain_text("-p ui-dev/n")
    page.get_by_label("Profile that assumes the role for ui-dev").fill("ui-prod")
    expect(command).to_contain_text("-p ui-dev:AgentRole/n@ui-prod")
    credentials.select_option(label="Scoped (your credentials) (config default)")
    expect(command).not_to_contain_text("ui-dev:")
    dev_ceiling.select_option(value="readonly")
    expect(command).to_contain_text('ceiling={"ui-dev":"readonly"}')
    page.get_by_text("Unrestricted", exact=True).click()
    expect(command).to_contain_text("-p ui-dev=unrestricted")
    # "For all profiles": every profile's default, the row's own choice first (the mapping's "*" after it).
    select_profiles(page, "ui-prod")
    page.get_by_label("Ceiling (-s ceiling=)", exact=True).select_option(value="viewonly")
    expect(command).to_contain_text('ceiling={"ui-dev":"readonly","*":"viewonly"}')
    # A row with no ceiling of its own shows the one for all profiles as its default.
    expect(page.locator("select[id$='ui-prod-ceiling'] option:checked")).to_have_text(f"{policy_label('viewonly')} (all profiles)")
    field(page, "Session policy (-p PROFILE=)").locator("select").select_option(value="readonly")
    expect(command).to_contain_text("-p ui-dev=unrestricted")
    expect(command).to_contain_text("-p ui-prod=readonly")


def test_deleting_resources_and_its_tag(session_form, expect):
    page = session_form
    command = open_advanced(page)
    launch_tab(page, "AWS")
    choice = page.get_by_label("Deletion guard (-s destructive_guard=)", exact=True)
    expect(choice.locator("option:checked")).to_have_text("Allowed (config default)")
    tag = page.get_by_label(re.compile(r"^Tag at creation \(.*\) \(-s destructive_tag=\)$"))
    expect(tag).to_have_count(0)
    choice.select_option(label="Only what the agent creates")
    expect(command).to_contain_text("destructive_guard=own")
    tag.fill("owner=agent")
    expect(command).to_contain_text("destructive_tag=owner=agent")
    tag.fill("aws:bad=1")  # refused, so left out of the command
    expect(command).not_to_contain_text("destructive_tag=")


def test_policy_json_modal_saves_a_policy_file(session_form, server, expect, watch, keep_files):
    page = session_form
    saved = server.home / ".cactus" / "policies" / "ui-test-policy.json"
    keep_files(saved)
    command = open_advanced(page)
    launch_tab(page, "AWS")  # no profile picked: the config's, in the folded fields at the bottom
    page.get_by_role("button", name=re.compile(r"^For all profiles")).click()
    label = "Inline policy (--policy-file)"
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
    card = page.get_by_test_id("session-card").filter(has_text=session_id)
    card.click()
    # The card has its own Timeline button, as the details do: the card's.
    card.get_by_role("button", name="Timeline", exact=True).click()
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
    clone = page.get_by_label("Where the agent works (--git clone=)", exact=True)
    clone.select_option("true")
    branches = page.get_by_label("Branches it may have pushed back (--git push_branches=)", exact=True)
    branches.fill("fix/*")
    branches.press("Enter")
    expect(command).to_contain_text("--git 'clone=true,push_branches=fix/*'")
    expect(page.get_by_role("tab", name=re.compile(r"^Git")).get_by_label("2 changed")).to_be_visible()
    # The config's choice is the default: picking it again sends nothing.
    clone.select_option("")
    expect(command).not_to_contain_text("clone=")

    # Keys of the config with a field of their own go in their option; any other is a -s item.
    launch_tab(page, "Analysis and budget")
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


def test_form_sends_what_its_command_says(session_form, server, expect, watch, tmp_path):
    """
    The form's Start posts JSON, and its equivalent command is what a user
    copies into a terminal: both must start the same session. The command is
    parsed here by the CLI's own parser and compared, option by option, with
    the body the page posted (caught before it reaches the server, so nothing
    starts), and the body must pass the server's model. One choice in every
    launch tab, the kinds most likely to drift: lists, booleans, the git
    identity, budgets and `-s` items.
    """
    import shlex

    from api.models import StartSessionRequest
    from cactus.cli import agent_args, build_parser, grouped_options, RECORDED_OPTIONS
    from cactus.session import option_settings

    page = session_form
    posted: list[dict] = []

    def catch(route):
        if route.request.method != "POST":
            route.continue_()
            return
        posted.append(route.request.post_data_json)
        route.fulfill(status=409, json={"detail": "caught by the test: not started"})

    page.route(re.compile(r"/api/sessions$"), catch)
    watch.allow(r"409.*/api/sessions")  # the answer this test gives the page

    workspace = tmp_path / "ui-form-body"
    workspace.mkdir()
    page.get_by_label("Workspace", exact=True).fill(str(workspace))
    pick_profile(page, "ui-dev")
    choose_chip(page, "Agents", "Codex")
    page.keyboard.press("Escape")
    command = open_advanced(page)

    launch_tab(page, "AWS")
    page.get_by_role("button", name=re.compile(r"^For all profiles")).click()  # the region is every profile's
    page.get_by_label("Region (--region)", exact=True).fill("eu-central-1")
    launch_tab(page, "Container")
    page.get_by_role("checkbox", name=re.compile(r"^Do not open the editor")).check()
    launch_tab(page, "Network")
    page.get_by_label("Network (--egress)", exact=True).select_option("allowlist")
    for label, host in (("Allowed hosts (--egress allow=)", "api.example.com"),
                        ("Denied hosts (--egress deny=)", "bad.example.com")):
        box = page.get_by_label(label, exact=True)
        box.fill(host)
        box.press("Enter")
    page.get_by_label("Package registries (--egress packages=)", exact=True).select_option("false")
    launch_tab(page, "Git")
    page.get_by_label("Where the agent works (--git clone=)", exact=True).select_option("true")
    branches = page.get_by_label("Branches it may have pushed back (--git push_branches=)", exact=True)
    branches.fill("fix/*")
    branches.press("Enter")
    page.get_by_label("Identity (--git identity=)", exact=True).select_option("set")
    page.get_by_label("Git user name", exact=True).fill("Jane Doe")
    page.get_by_label("Git user email", exact=True).fill("jane.doe@example.com")
    launch_tab(page, "Analysis and budget")
    page.get_by_label("Token budget (-b tokens=)", exact=True).fill("50000")
    page.get_by_label("Over budget (-b enforce=)", exact=True).select_option("true")
    launch_tab(page, "More")
    other = page.get_by_label("Other config keys (-s KEY=VALUE)", exact=True)
    other.fill("tools+=[jq]")
    other.press("Enter")
    expect(command).to_contain_text("--egress")

    shown = command.inner_text()
    page.get_by_role("button", name="Start session").click()
    expect(page.get_by_text("caught by the test: not started")).to_be_visible()
    assert len(posted) == 1, posted
    body = posted[0]
    StartSessionRequest.model_validate(body)  # the server's own model takes it

    words = shlex.split(shown)
    assert words[:2] == ["cactus", "start"], shown
    args = build_parser().parse_args(words[1:])
    grouped, group_settings = grouped_options(args)
    recorded = {key: grouped[key] for key in RECORDED_OPTIONS if key in grouped}

    assert args.workspace == body["workspace"] == str(workspace)
    assert args.permission == body["permissions"] == ["ui-dev"]
    assert "roles" not in body and args.role is None  # the form sends a cactus role as -s role_name=, not -r
    assert args.region == body["region"] == "eu-central-1"
    assert agent_args(args.agent) == body["agent"] == ["claude-code", "codex"]
    assert args.ide == ["none"] and grouped.get("launch_ide") is body["launch_ide"] is False
    assert grouped.get("egress") == body["egress"] == "allowlist"
    assert grouped.get("egress_allow") == body["egress_allow"] == ["api.example.com"]
    assert grouped.get("egress_deny") == body["egress_deny"] == ["bad.example.com"]
    assert grouped.get("egress_packages") is body["egress_packages"] is False
    assert grouped.get("git_clone") is body["git_clone"] is True
    assert grouped.get("git_push_branches") == body["git_push_branches"] == ["fix/*"]
    assert grouped.get("git_identity") == body["git_identity"] == {"name": "Jane Doe", "email": "jane.doe@example.com"}
    assert grouped.get("token_budget") == body["token_budget"] == 50000
    # Everything else reaches the config as `--set` items: the same ones either way.
    from_command = option_settings({**recorded, "settings": [*(args.settings or []), *group_settings]})
    assert setting_values(from_command) == setting_values(option_settings(body)), (shown, body)
    assert "budget.enforce=true" in from_command and "tools+=[jq]" in from_command


def test_start_again_keeps_the_recorded_options(page, server, sign_in, expect, watch, finished_session, tmp_path):
    """
    "Start again" and its gear ("Modify options and start") start from what
    the session recorded at its start. A workspace that is gone is created only
    after a confirmation; the gear opens the form filled with the record, and
    starting from it posts the same options (caught here: nothing starts).
    """
    from cactus.session import load_metadata, save_metadata, start_options

    workspace = tmp_path / "ui-start-again"
    session_id = finished_session(workspace=str(workspace), profiles=("ui-dev",))
    session_dir = server.layout.session_dir(session_id)
    meta = load_metadata(session_dir)
    meta.start_options = {
        **start_options(str(workspace), permissions=["ui-dev"], egress="allowlist", agent=["claude-code", "codex"],
                        launch_ide=False, settings=["budget.enforce=true"], token_budget=50000),
        "egress_allow": ["api.example.com"], "git_clone": True, "git_push_branches": ["fix/*"],
    }
    save_metadata(meta, session_dir)

    posted: list[dict] = []

    def catch(route):
        posted.append(route.request.post_data_json)
        route.fulfill(status=409, json={"detail": "caught by the test: not started"})

    page.route(re.compile(r"/api/sessions$"), lambda route: catch(route) if route.request.method == "POST"
               else route.continue_())
    watch.allow(r"409.*/api/sessions", r"40\d.*/restart")  # caught here; and "the workspace does not exist"
    sign_in(page)
    card = page.get_by_test_id("session-card").filter(has_text=session_id)

    # The workspace is gone: asked first, and Cancel creates nothing.
    card.get_by_role("button", name="Start again").click()
    confirm = page.get_by_role("dialog", name="Create the workspace directory?")
    expect(confirm).to_be_visible()
    expect(confirm.get_by_text(str(workspace), exact=True)).to_be_visible()
    confirm.get_by_role("button", name="Cancel").click()
    expect(confirm).to_have_count(0)
    assert not workspace.exists()
    assert [s["session_id"] for s in server.api("GET", "/sessions")[1]] == [session_id]

    # The gear: the form, filled with the record.
    workspace.mkdir()
    card.get_by_role("button", name="Modify options and start").click()
    dialog = page.get_by_role("dialog", name="Modify session options")
    expect(dialog).to_be_visible()
    command = open_advanced(dialog)
    for part in ("-p ui-dev", "--agent claude-code,codex", "--ide none", "allowlist", "allow=api.example.com",
                 "clone=true", "push_branches=fix/*", "enforce=true", "tokens=50000"):
        expect(command).to_contain_text(part)
    dialog.get_by_role("button", name="Start with these options").click()
    expect(dialog.get_by_text("caught by the test: not started")).to_be_visible()
    body = posted[-1]
    assert body["workspace"] == str(workspace) and body["permissions"] == ["ui-dev"]
    assert body["agent"] == ["claude-code", "codex"] and body["launch_ide"] is False
    assert body["egress"] == "allowlist" and body["egress_allow"] == ["api.example.com"]
    assert body["git_clone"] is True and body["git_push_branches"] == ["fix/*"]
    assert body["token_budget"] == 50000 and "budget.enforce=true" in body["settings"]


def test_git_access_sent_is_what_was_ticked(session_form, server, expect, watch, keep_files, tmp_path):
    """
    Git credentials reach the container: the Git tab's ticks decide which of
    the config's tokens and whether its SSH key go, and a token added for the
    session goes with its repositories. What the page posts, and the command
    it shows, must carry exactly that (caught: nothing starts).
    """
    import shlex

    from cactus.cli import RECORDED_OPTIONS, build_parser, grouped_options
    from cactus.session import option_settings

    page = session_form
    keep_files(server.config_file)
    write_config(server, {"git": {
        "credentials": [{"host": "github.com", "token_file": "~/.cactus/git/github.token"},
                        {"host": "gitlab.example.com", "token_file": "~/.cactus/git/gitlab.token"}],
        "ssh_key": "~/.ssh/id_ui_test"}})
    page.reload()
    open_session_form(page, expect)

    posted: list[dict] = []

    def catch(route):
        posted.append(route.request.post_data_json)
        route.fulfill(status=409, json={"detail": "caught by the test: not started"})

    page.route(re.compile(r"/api/sessions$"), lambda route: catch(route) if route.request.method == "POST"
               else route.continue_())
    watch.allow(r"409.*/api/sessions")
    workspace = tmp_path / "ui-git-access"
    workspace.mkdir()
    page.get_by_label("Workspace", exact=True).fill(str(workspace))
    page.get_by_role("checkbox", name=re.compile(r"^No AWS access")).check()
    command = open_advanced(page)

    launch_tab(page, "Git")
    page.get_by_role("checkbox", name="HTTPS token for gitlab.example.com").uncheck()
    page.get_by_role("checkbox", name=re.compile(r"^SSH key ")).uncheck()
    session_token = tmp_path / "session.token"
    page.get_by_label("New token: host", exact=True).fill("git.example.org")
    page.get_by_label("New token: token file", exact=True).fill(str(session_token))
    page.get_by_label("New token: repositories (owner/repo globs)", exact=True).fill("acme/*")
    page.get_by_role("group", name=re.compile(r"^Tokens for this session")).get_by_role("button", name="Add").click()
    expect(page.get_by_label("Token 1: host", exact=True)).to_have_value("git.example.org")
    expect(command).to_contain_text("token=github.com")
    expect(command).not_to_contain_text("gitlab.example.com")

    shown = command.inner_text()
    page.get_by_role("button", name="Start session").click()
    expect(page.get_by_text("caught by the test: not started")).to_be_visible()
    body = posted[-1]
    assert body["git_credentials"] == ["github.com"], body
    assert body["git_ssh_key"] is False
    assert body["git_tokens"] == [{"host": "git.example.org", "token_file": str(session_token), "remotes": ["acme/*"]}]

    args = build_parser().parse_args(shlex.split(shown)[1:])
    grouped, group_settings = grouped_options(args)
    # The command names the session's own token too: the CLI keeps only the hosts --git token= lists.
    assert grouped.get("git_credentials") == ["github.com", "git.example.org"], shown
    assert grouped.get("git_ssh_key") is False, shown
    recorded = {key: grouped[key] for key in RECORDED_OPTIONS if key in grouped}
    assert setting_values(option_settings({**recorded, "settings": [*(args.settings or []), *group_settings]})) \
        == setting_values(option_settings(body)), (shown, body)


def test_the_allowlist_turns_the_exfiltration_guard_on(session_form, expect):
    page = session_form
    launch_tab(page, "Network")
    guard = page.get_by_label("Exfiltration guard (--egress exfiltration=)", exact=True)
    expect(guard.locator("option:checked")).to_have_text("Off (config default)")
    # Unset in the config, the guard follows the session's network: account with the allowlist.
    page.get_by_label("Network (--egress)", exact=True).select_option("allowlist")
    expect(guard.locator("option:checked")).to_have_text("Account (config default)")


def test_configure_shows_model_and_effort_for_the_agents_only(page, server, sign_in, expect, keep_files):
    keep_files(server.config_file)
    write_config(server, {"agent": ["codex"]})
    sign_in(page, "sessions/configure")
    # What the bar holds is not repeated here.
    expect(page.get_by_label("ide", exact=True)).to_have_count(0)
    expect(page.get_by_label("attach", exact=True)).to_have_count(0)
    expect(page.get_by_label("models.codex", exact=True)).to_be_visible()
    expect(page.get_by_label("models.claude-code", exact=True)).to_have_count(0)
    expect(page.get_by_label("agent_cli", exact=True)).to_be_visible()  # not folded away
    bar = page.get_by_role("group", name="Defaults of new local sessions")
    expect(bar.get_by_role("button", name=re.compile(r"^Attach with"))).to_contain_text("SSH")
