"""
The Settings page writes the config file the CLI reads: through the form and
as raw YAML, checked by the server before anything is written.
"""

import re

import pytest
import yaml

from .conftest import field, open_advanced, open_session_form

pytestmark = pytest.mark.ui


def saved_config(server) -> dict:
    return yaml.safe_load(server.config_file.read_text(encoding="utf-8")) or {}


@pytest.fixture
def settings(page, server, sign_in, keep_files):
    """The Settings page on a main config that does not exist yet; whatever the test writes is undone."""
    keep_files(server.config_file)
    server.config_file.unlink(missing_ok=True)
    return sign_in(page, "settings")


def test_form_edit_is_saved_to_the_file_and_reverted(settings, server, expect):
    page = settings
    expect(page.get_by_text(re.compile(r"not created yet"))).to_be_visible()
    expect(page.get_by_text(str(server.config_file), exact=True)).to_be_visible()
    save = page.get_by_role("button", name="Save", exact=True)
    expect(save).to_be_disabled()
    role = page.get_by_label("role_name", exact=True)
    expect(role).to_have_attribute("placeholder", "CactusAgentRole")  # the default that applies

    role.fill("UiTestRole")
    save.click()
    expect(page.get_by_text(f"Saved to {server.config_file}")).to_be_visible()
    assert saved_config(server) == {"role_name": "UiTestRole"}
    assert server.api("GET", "/config")[1]["role_name"] == "UiTestRole"
    page.reload()
    expect(role).to_have_value("UiTestRole")

    # Emptied, the key leaves the file and the default applies again.
    role.fill("")
    save.click()
    expect(page.get_by_text(f"Saved to {server.config_file}")).to_be_visible()
    assert saved_config(server) == {}
    assert server.api("GET", "/config")[1]["role_name"] == "CactusAgentRole"


def test_raw_yaml_is_checked_before_it_is_written(settings, server, expect, watch):
    page = settings
    server.config_file.parent.mkdir(parents=True, exist_ok=True)
    server.config_file.write_bytes(b"# kept as typed\nrole_name: UiRawRole\n")
    page.get_by_role("button", name="Reload").click()
    page.get_by_role("button", name="Raw YAML").click()
    raw = page.get_by_role("textbox", name="Raw YAML", exact=True)
    expect(raw).to_have_value("# kept as typed\nrole_name: UiRawRole\n")
    save = page.get_by_role("button", name="Save", exact=True)

    watch.allow(r"/api/config/file")
    raw.fill("role_name: UiRawRole\nbogus_key: 1\n")
    save.click()
    expect(page.get_by_text("unknown keys: bogus_key")).to_be_visible()
    raw.fill("role_name: [unclosed\n")
    save.click()
    expect(page.get_by_text(re.compile(r"^not valid YAML"))).to_be_visible()
    assert server.config_file.read_text(encoding="utf-8") == "# kept as typed\nrole_name: UiRawRole\n"

    # Comments and layout are kept as typed.
    raw.fill("# still kept\nrole_name: UiRawTwo\n")
    save.click()
    expect(page.get_by_text(f"Saved to {server.config_file}")).to_be_visible()
    assert server.config_file.read_text(encoding="utf-8") == "# still kept\nrole_name: UiRawTwo\n"
    page.get_by_role("button", name="Form").click()
    expect(page.get_by_label("role_name", exact=True)).to_have_value("UiRawTwo")


def test_escalation_slider_saves_the_level(settings, server, expect):
    page = settings
    settings_section(page, "Policies")
    guard = page.get_by_role("group", name="escalation_guard", exact=True)
    slider = guard.get_by_role("slider", name="Escalation guard level")
    save = page.get_by_role("button", name="Save", exact=True)
    expect(slider).to_have_value("0")

    guard.get_by_role("button", name=re.compile(r"^\s*high\s*$", re.I)).click()
    expect(slider).to_have_value("3")
    save.click()
    expect(page.get_by_text(f"Saved to {server.config_file}")).to_be_visible()
    assert saved_config(server) == {"escalation_guard": "high"}

    guard.get_by_role("button", name=re.compile(r"^use the config default")).click()
    save.click()
    expect(page.get_by_text(f"Saved to {server.config_file}")).to_be_visible()
    assert saved_config(server) == {}
    expect(slider).to_have_value("0")


def settings_section(page, label: str) -> None:
    """Scroll the form to one of its sections through the links bar (AWS access, Policies, ... Advanced)."""
    page.get_by_role("navigation", name="Sections").get_by_role("link", name=re.compile(rf"{re.escape(label)}$")).click()


def save_and_wait(page, server, expect) -> None:
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text(f"Saved to {server.config_file}")).to_be_visible()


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
    chooser = page.get_by_label("Configuration file", exact=True)

    chooser.select_option(label="+ New organization…")
    name = page.get_by_label("Name of the organization", exact=True)
    create = page.get_by_role("button", name="Create", exact=True)
    name.fill("../acme")
    create.click()
    expect(page.get_by_text(re.compile(r"^The name must be 1-64 characters of letters, digits"))).to_be_visible()
    # The server refuses it on its own, whatever page or program asks.
    status, body = server.api("PUT", "/config/file?org=..%2Facme", {"content": "role_name: Evil\n"})
    assert status == 400 and "must be 1-64 characters" in body["detail"], (status, body)
    status, body = server.api("PUT", "/config/orgs/active", {"name": "../acme"})
    assert status == 400, (status, body)
    assert not active.exists() and not (server.home / ".cactus" / "acme.yaml").exists()

    name.fill("ui-acme")
    create.click()
    expect(page.get_by_text("Created ui-acme. Set what differs from the main config, then Save.")).to_be_visible()
    expect(chooser).to_have_value("ui-acme")
    assert org_file.is_file()

    page.get_by_role("button", name="Use for new sessions").click()
    expect(page.get_by_text("New sessions now use ui-acme (laid over the main config).")).to_be_visible()
    expect(page.get_by_text("✓ used by new sessions")).to_be_visible()
    assert active.read_text(encoding="utf-8").strip() == "ui-acme"

    page.locator("nav.app-nav").get_by_role("link", name=re.compile(r"^Sessions")).click()
    open_session_form(page, expect)
    org = page.get_by_label("Configuration (--org)", exact=True)
    expect(org).to_have_value("ui-acme")
    expect(org.locator("option:checked")).to_have_text("ui-acme (selected in Settings)")
    expect(open_advanced(page)).to_contain_text("--org ui-acme")
    # The main config alone, chosen in the form, is said too: without --org the CLI would take Settings' choice.
    org.select_option(label="Main config only")
    expect(open_advanced(page)).to_contain_text("--org ''")

    page.locator("nav.app-nav").get_by_role("link", name=re.compile(r"^Settings")).click()
    chooser.select_option("ui-acme")
    expect(page.get_by_text("✓ used by new sessions")).to_be_visible()
    page.once("dialog", lambda dialog: dialog.accept())
    page.get_by_role("button", name="Delete", exact=True).click()
    expect(chooser).to_have_value("")
    expect(chooser.locator("option", has_text="ui-acme")).to_have_count(0)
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
    settings_section(page, "Network, git")
    page.get_by_label("egress.mode", exact=True).select_option("allowlist")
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
    for bad in ("http://jane:s3cret@proxy.example.com:3128", "https://proxy.example.com:3128", "proxy.example.com"):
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
    page.get_by_label("egress.mode", exact=True).select_option("open")
    save_and_wait(page, server, expect)
    assert saved_config(server)["egress"]["mode"] == "open"


def test_update_check_turned_off_is_saved(settings, server, expect):
    """Turning the daily release check off is written as update_check: false, which the server and the CLI read."""
    page = settings
    settings_section(page, "Advanced")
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
    settings_section(page, "Advanced")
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
