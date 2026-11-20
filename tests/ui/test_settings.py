"""
The configuration the CLI reads, written from the Web UI: each page's
Configure tab and Settings (through the form, and as raw YAML, checked by the
server before anything is written), and each page's context bar, which saves
one key at once and can undo it.
"""

import re

import pytest
import yaml

from .conftest import choose_chip, field, open_advanced, open_session_form, session_chip

pytestmark = pytest.mark.ui


def saved_config(server) -> dict:
    return yaml.safe_load(server.config_file.read_text(encoding="utf-8")) or {}


@pytest.fixture
def settings(page, server, sign_in, keep_files):
    """The Settings page on a main config that does not exist yet; whatever the test writes is undone."""
    keep_files(server.config_file)
    server.config_file.unlink(missing_ok=True)
    return sign_in(page, "settings")


def go(page, route: str) -> None:
    """A page and tab by its address, as a link or a bookmark opens it."""
    page.evaluate(f"window.location.hash = '#/{route}'")


def save_and_wait(page, server, expect) -> None:
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text(f"Saved to {server.config_file}")).to_be_visible()


def test_form_edit_is_saved_to_the_file_and_reverted(settings, server, expect):
    page = settings
    expect(page.get_by_text("Not created yet: the defaults apply.")).to_be_visible()
    expect(page.get_by_text(str(server.config_file), exact=True)).to_be_visible()
    page.get_by_role("navigation", name="Sections").get_by_role("link", name="AWS access").click()
    save = page.get_by_role("button", name="Save", exact=True)
    expect(save).to_have_count(0)  # nothing to save yet
    region = page.get_by_label("region", exact=True)
    expect(region).to_have_attribute("placeholder", "from profile")  # the default that applies

    region.fill("eu-south-1")
    expect(page.get_by_role("region", name="Save the configuration")).to_contain_text("Unsaved changes in AWS access")
    save_and_wait(page, server, expect)
    assert saved_config(server) == {"region": "eu-south-1"}
    assert server.api("GET", "/config")[1]["region"] == "eu-south-1"
    page.reload()
    expect(region).to_have_value("eu-south-1")

    # Emptied, the key leaves the file and the default applies again.
    region.fill("")
    save_and_wait(page, server, expect)
    assert saved_config(server) == {}
    assert server.api("GET", "/config")[1]["region"] is None


def test_unsaved_changes_follow_the_user_across_pages(settings, server, expect):
    """A change not saved yet stays while another page is open, and the save bar there names where it is."""
    page = settings
    go(page, "settings/aws")
    page.get_by_label("region", exact=True).fill("eu-west-3")
    page.locator("nav.app-nav").get_by_role("link", name=re.compile(r"^Guardrails")).click()
    bar = page.get_by_role("region", name="Save the configuration")
    expect(bar.get_by_role("link", name="AWS access")).to_be_visible()
    bar.get_by_role("link", name="AWS access").click()
    expect(page.get_by_label("region", exact=True)).to_have_value("eu-west-3")
    page.get_by_role("button", name="Discard", exact=True).click()
    expect(page.get_by_label("region", exact=True)).to_have_value("")
    assert not server.config_file.exists()


def test_context_bar_choices_reach_new_sessions_and_save_on_request(settings, server, expect):
    """
    A choice in the bar above a page is not written: it is what the next
    sessions started from this window get, in the start form's fields or as
    -s items. Save as default writes it to the file (Undo puts it back);
    Reset drops it.
    """
    page = settings
    go(page, "guardrails")
    bar = page.get_by_role("group", name="Guardrails", exact=True)
    network = bar.get_by_role("button", name=re.compile(r"^Network"))
    network.click()
    bar.get_by_role("option", name=re.compile(r"^Allowlist")).click()
    expect(network).to_contain_text("Allowlist")
    expect(bar.get_by_text("For new sessions from here")).to_be_visible()
    assert not server.config_file.exists()  # nothing written
    assert server.api("GET", "/config")[1]["egress"]["mode"] == "open"  # the file's value

    bar.get_by_role("button", name="Reset", exact=True).click()
    expect(network).to_contain_text("Open")
    network.click()
    bar.get_by_role("option", name=re.compile(r"^Allowlist")).click()
    bar.get_by_role("button", name="Save as default", exact=True).click()
    expect(bar.get_by_role("status")).to_contain_text("Saved to cactus.yaml")
    assert saved_config(server) == {"egress": {"mode": "allowlist"}}
    assert server.api("GET", "/config")[1]["egress"]["mode"] == "allowlist"
    bar.get_by_role("button", name="Undo", exact=True).click()
    expect(bar.get_by_role("status")).to_have_count(0)
    assert saved_config(server) == {}

    # Choices of several pages, in a new session's form: a field it has, or -s.
    go(page, "permissions")
    checks = page.get_by_role("group", name="Permission settings")
    checks.get_by_role("button", name=re.compile(r"^Access Analyzer")).click()
    checks.get_by_role("option", name=re.compile(r"^Off")).click()
    go(page, "sessions")
    agents = page.get_by_role("group", name="Defaults of new local sessions")
    agents.get_by_role("button", name=re.compile(r"^Agents")).click()
    agents.get_by_role("option", name=re.compile(r"Codex$")).click()
    page.keyboard.press("Escape")
    expect(agents.get_by_role("button", name=re.compile(r"^Agents"))).to_contain_text("Claude Code, Codex")
    open_session_form(page, expect)
    command = open_advanced(page)
    expect(command).to_contain_text("codex")
    expect(command).to_contain_text("policy_validation.validate=false")
    assert saved_config(server) == {}


def test_an_invalid_file_says_why_and_is_fixed_as_text(page, server, sign_in, keep_files, expect, watch):
    """A file the server cannot read shows its reason on every page that edits it, and Raw YAML still opens it."""
    keep_files(server.config_file)
    server.config_file.parent.mkdir(parents=True, exist_ok=True)
    server.config_file.write_text("region: [unclosed\n", encoding="utf-8")
    watch.allow(r"/api/config")
    sign_in(page, "guardrails")
    expect(page.get_by_text(re.compile(rf"^Cannot read {re.escape(str(server.config_file))}"))).to_be_visible()
    page.get_by_role("link", name="Settings › Raw YAML").click()
    raw = page.get_by_role("textbox", name="Raw YAML", exact=True)
    expect(raw).to_have_value("region: [unclosed\n")
    raw.fill("region: eu-south-1\n")
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text(f"Saved to {server.config_file}")).to_be_visible()
    go(page, "guardrails")
    expect(page.get_by_label("egress.exfiltration_guard", exact=True)).to_be_visible()


def test_raw_yaml_is_checked_before_it_is_written(settings, server, expect, watch):
    page = settings
    server.config_file.parent.mkdir(parents=True, exist_ok=True)
    server.config_file.write_bytes(b"# kept as typed\nregion: eu-south-1\n")
    page.get_by_role("navigation", name="Sections").get_by_role("link", name="Raw YAML").click()
    page.get_by_role("button", name="Reload").click()
    raw = page.get_by_role("textbox", name="Raw YAML", exact=True)
    expect(raw).to_have_value("# kept as typed\nregion: eu-south-1\n")
    save = page.get_by_role("button", name="Save", exact=True)

    watch.allow(r"/api/config/file")
    raw.fill("region: eu-south-1\nbogus_key: 1\n")
    save.click()
    expect(page.get_by_text("unknown keys: bogus_key")).to_be_visible()
    raw.fill("region: [unclosed\n")
    save.click()
    expect(page.get_by_text(re.compile(r"^not valid YAML"))).to_be_visible()
    assert server.config_file.read_text(encoding="utf-8") == "# kept as typed\nregion: eu-south-1\n"

    # Comments and layout are kept as typed.
    raw.fill("# still kept\nregion: eu-west-3\n")
    save.click()
    expect(page.get_by_text(f"Saved to {server.config_file}")).to_be_visible()
    assert server.config_file.read_text(encoding="utf-8") == "# still kept\nregion: eu-west-3\n"
    page.get_by_role("navigation", name="Sections").get_by_role("link", name="AWS access").click()
    expect(page.get_by_label("region", exact=True)).to_have_value("eu-west-3")


def test_escalation_guard_is_saved_from_the_bar(settings, server, expect):
    """The escalation guard is one of the Permissions bar's choices: written only by Save as default, undone by Undo."""
    page = settings
    go(page, "permissions/configure")
    bar = page.get_by_role("group", name="Permission settings", exact=True)
    guard = bar.get_by_role("button", name=re.compile(r"^Escalation guard"))
    expect(guard).to_contain_text("Off")

    guard.click()
    bar.get_by_role("option", name=re.compile(r"^High")).click()
    expect(guard).to_contain_text("High")
    assert not server.config_file.exists()  # a choice for new sessions, not the file
    bar.get_by_role("button", name="Save as default", exact=True).click()
    expect(bar.get_by_role("status")).to_contain_text("Saved to cactus.yaml")
    assert saved_config(server) == {"escalation_guard": "high"}

    bar.get_by_role("button", name="Undo", exact=True).click()
    expect(bar.get_by_role("status")).to_have_count(0)
    assert saved_config(server) == {}
    expect(guard).to_contain_text("Off")


def test_organization_is_created_used_and_deleted(settings, server, expect, keep_files):
    """
    An organization's file, made from Settings, is what new sessions start
    with once chosen: the choice is ~/.cactus/active-org (which the CLI reads
    too), the New session form preselects it and its command says --org.
    Deleting the file forgets the choice, so nothing points at a file that is
    gone. A name that could become a path is refused, by the page and by the
    server.
    """
    page = settings
    orgs_dir = server.home / ".cactus" / "orgs"
    org_file, active = orgs_dir / "ui-acme.yaml", server.home / ".cactus" / "active-org"
    keep_files(org_file, active)
    org_file.unlink(missing_ok=True)
    active.unlink(missing_ok=True)
    name = page.get_by_label("Name of the organization", exact=True)
    create = page.get_by_role("button", name="Create", exact=True)
    name.fill("../acme")
    create.click()
    expect(page.get_by_text(re.compile(r"^The name must be 1-64 characters of letters, digits"))).to_be_visible()
    # The server refuses it on its own, whatever page or program asks.
    status, body = server.api("PUT", "/config/file?org=..%2Facme", {"content": "region: eu-west-1\n"})
    assert status == 400 and "must be 1-64 characters" in body["detail"], (status, body)
    status, body = server.api("PUT", "/config/orgs/active", {"name": "../acme"})
    assert status == 400, (status, body)
    assert not active.exists() and not (server.home / ".cactus" / "acme.yaml").exists()

    name.fill("ui-acme")
    create.click()
    expect(page.get_by_text("Created ui-acme: the pages now edit it.")).to_be_visible()
    # The sidebar's chooser: the file every page edits, here the new one, not used by new sessions yet.
    chooser = page.get_by_label("Configuration", exact=True)
    expect(chooser).to_have_value("ui-acme")
    expect(page.get_by_text("Not used by new sessions")).to_be_visible()
    assert org_file.is_file()

    page.get_by_test_id("config-file").filter(has_text="ui-acme").get_by_role("button", name="Use for new sessions").click()
    expect(page.get_by_text("New sessions now use ui-acme (laid over the main config).")).to_be_visible()
    expect(page.get_by_test_id("config-file").filter(has_text="ui-acme")).to_contain_text("✓ used by new sessions")
    expect(page.get_by_text("Not used by new sessions")).to_have_count(0)
    assert active.read_text(encoding="utf-8").strip() == "ui-acme"

    page.locator("nav.app-nav").get_by_role("link", name=re.compile(r"^Local")).click()
    open_session_form(page, expect)
    expect(session_chip(page, "Configuration")).to_contain_text("ui-acme")
    expect(open_advanced(page)).to_contain_text("--org ui-acme")
    # The main config alone, chosen in the form, is said too: without --org the CLI would take Settings' choice.
    choose_chip(page, "Configuration", "Main config only")
    expect(open_advanced(page)).to_contain_text("--org ''")

    page.get_by_role("button", name="Close", exact=True).click()
    page.locator("nav.app-nav").get_by_role("link", name=re.compile(r"^Settings")).click()
    page.once("dialog", lambda dialog: dialog.accept())
    page.get_by_test_id("config-file").filter(has_text="ui-acme").get_by_role("button", name="Delete", exact=True).click()
    expect(page.get_by_test_id("config-file").filter(has_text="ui-acme")).to_have_count(0)
    expect(chooser).to_have_count(0)  # with no organization, there is nothing to choose
    assert not org_file.exists()
    assert not active.exists(), "the deleted organization is still the one new sessions use"


def test_egress_allowlist_and_upstream_are_saved_and_checked(settings, server, expect, watch):
    """
    The network allowlist is a security setting: the hosts typed in the form
    land in the file as typed, and an upstream proxy with a password in it (it
    would sit in the session's files) or not http://HOST:PORT is refused by
    the server with its reason shown in the form, without echoing the secret
    and without writing anything.
    """
    page = settings
    go(page, "guardrails/network")
    bar = page.get_by_role("group", name="Guardrails", exact=True)
    bar.get_by_role("button", name=re.compile(r"^Network")).click()
    bar.get_by_role("option", name=re.compile(r"^Allowlist")).click()
    bar.get_by_role("button", name="Save as default", exact=True).click()
    expect(bar.get_by_role("status")).to_contain_text("Saved to cactus.yaml")
    page.get_by_label("egress.allow", exact=True).fill("registry.example.com")
    page.get_by_label("egress.allow", exact=True).press("Enter")
    page.get_by_label("egress.deny", exact=True).fill("leaky.example.com")
    page.get_by_label("egress.deny", exact=True).press("Enter")
    expect(field(page, "egress.allow").get_by_role("button", name="Remove registry.example.com")).to_be_visible()
    save_and_wait(page, server, expect)
    assert saved_config(server) == {"egress": {"mode": "allowlist", "allow": ["registry.example.com"],
                                               "deny": ["leaky.example.com"]}}

    watch.allow(r"/api/config")
    upstream = page.get_by_label("egress.upstream", exact=True)
    reason = page.get_by_text(re.compile(r"^egress\.upstream must be http://HOST:PORT"))
    for bad in ("http://jane:s3cret@proxy.example.com:3128", "https://proxy.example.com:3128", "proxy.example.com"):  # refused on purpose  # pragma: allowlist secret
        upstream.fill(bad)
        with page.expect_response(lambda r: r.url.endswith("/api/config") and r.request.method == "PUT") as answer:
            page.get_by_role("button", name="Save", exact=True).click()
        assert answer.value.status == 400, bad
        expect(reason).to_be_visible()
        expect(page.get_by_text("s3cret")).to_have_count(0)  # only the field itself holds it
        assert "upstream" not in saved_config(server)["egress"], bad

    upstream.fill("http://proxy.example.com:3128")
    save_and_wait(page, server, expect)
    expect(reason).to_have_count(0)
    assert saved_config(server)["egress"] == {"mode": "allowlist", "allow": ["registry.example.com"],
                                              "deny": ["leaky.example.com"], "upstream": "http://proxy.example.com:3128"}
    assert server.api("GET", "/config")[1]["egress"]["upstream"] == "http://proxy.example.com:3128"

    # Back to open: the hosts stay in the file for the sessions started with allowlist.
    bar.get_by_role("button", name=re.compile(r"^Network")).click()
    bar.get_by_role("option", name=re.compile(r"^Open")).click()
    bar.get_by_role("button", name="Save as default", exact=True).click()
    expect(bar.get_by_role("status")).to_contain_text("Saved to cactus.yaml")
    assert saved_config(server)["egress"] == {"mode": "open", "allow": ["registry.example.com"],
                                              "deny": ["leaky.example.com"], "upstream": "http://proxy.example.com:3128"}


def test_update_check_turned_off_is_saved(settings, server, expect):
    """Turning the daily release check off is written as update_check: false, which the server and the CLI read."""
    page = settings
    go(page, "settings/advanced")
    check = page.get_by_label("update_check", exact=True)
    expect(check).to_have_value("true")  # on unless the user says otherwise
    check.select_option("false")
    save_and_wait(page, server, expect)
    assert saved_config(server) == {"update_check": False}
    assert server.api("GET", "/config")[1]["update_check"] is False
    page.reload()
    expect(check).to_have_value("false")


def test_allowed_tools_list_is_saved(settings, server, expect):
    """
    Limiting the agent's tools starts from the usual file and shell tools;
    what is removed and added in the form is the list the host enforces.
    Unticked, the key leaves the file and every tool is allowed again.
    """
    page = settings
    go(page, "guardrails/tools")
    tools = field(page, "allowed_tools")
    limit = tools.get_by_role("checkbox", name="Limit the agent's tools")
    limit.check()
    expect(tools.get_by_role("button", name="Remove Bash")).to_be_visible()
    tools.get_by_role("button", name="Remove Bash").click()
    tools.get_by_role("button", name="Remove TodoWrite").click()
    adder = page.get_by_label("allowed_tools", exact=True)
    adder.fill("mcp__github__*")
    tools.get_by_role("button", name="Add", exact=True).click()
    # Claude Code's permission syntax is not a tool name: refused in the form, nothing added.
    adder.fill("Bash(rm:*)")
    adder.press("Enter")
    expect(tools.get_by_text(re.compile(r'"Bash\(rm:\*\)" is not valid here'))).to_be_visible()
    adder.fill("")
    save_and_wait(page, server, expect)
    assert saved_config(server) == {"allowed_tools": ["Read", "Edit", "Write", "Glob", "Grep", "mcp__github__*"]}
    assert server.api("GET", "/config")[1]["allowed_tools"] == ["Read", "Edit", "Write", "Glob", "Grep", "mcp__github__*"]

    limit.uncheck()
    save_and_wait(page, server, expect)
    assert saved_config(server) == {}
    assert server.api("GET", "/config")[1]["allowed_tools"] is None
