"""
The Settings page writes the config file the CLI reads: through the form and
as raw YAML, checked by the server before anything is written.
"""

import re

import pytest
import yaml

from .conftest import field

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
    role = field(page, "role_name").locator("input")
    expect(role).to_have_attribute("placeholder", "CactusAgentRole")  # the default that applies

    role.fill("UiTestRole")
    save.click()
    expect(page.get_by_text(f"Saved to {server.config_file}")).to_be_visible()
    assert saved_config(server) == {"role_name": "UiTestRole"}
    assert server.api("GET", "/config")[1]["role_name"] == "UiTestRole"
    page.reload()
    expect(field(page, "role_name").locator("input")).to_have_value("UiTestRole")

    # Emptied, the key leaves the file and the default applies again.
    field(page, "role_name").locator("input").fill("")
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
    raw = page.locator("textarea")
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
    expect(field(page, "role_name").locator("input")).to_have_value("UiRawTwo")


def test_escalation_slider_saves_the_level(settings, server, expect):
    page = settings
    guard = field(page, "escalation_guard")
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
