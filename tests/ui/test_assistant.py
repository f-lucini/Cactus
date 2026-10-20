"""
The help assistant's button follows its setting (`assistant` in Settings).
No question is asked: that would be a model call.
"""

import re

import pytest
import yaml

from .conftest import CONNECTED

pytestmark = pytest.mark.ui


def test_assistant_button_follows_its_setting(page, server, sign_in, expect, keep_files):
    keep_files(server.config_file)
    server.config_file.unlink(missing_ok=True)
    asked: list[str] = []
    page.on("request", lambda request: asked.append(request.url) if "/api/assistant/ask" in request.url else None)
    sign_in(page, "settings")

    # On by default: the button opens the panel, which asks nothing by itself.
    button = page.get_by_role("button", name="Ask the assistant")
    expect(button).to_be_visible()
    button.click()
    panel = page.get_by_role("dialog", name="Cactus assistant")
    expect(panel.get_by_text(re.compile(r"^Ask me how to use Cactus"))).to_be_visible()
    expect(panel.get_by_text(re.compile(r"in the analysis sandbox|on Bedrock"))).to_be_visible()  # where it would run
    expect(panel.get_by_role("button", name="Ask", exact=True)).to_be_disabled()
    panel.get_by_role("button", name="Close").click()
    expect(panel).to_have_count(0)

    # Off in Settings (its section Advanced): gone as soon as the settings are saved, and after a reload.
    page.get_by_role("navigation", name="Sections").get_by_role("link", name="Advanced").click()
    setting = page.get_by_label("assistant", exact=True)
    save = page.get_by_role("button", name="Save", exact=True)
    setting.select_option("false")
    save.click()
    expect(button).to_have_count(0)
    assert yaml.safe_load(server.config_file.read_text(encoding="utf-8")) == {"assistant": False}
    assert server.api("GET", "/assistant")[1]["enabled"] is False
    page.reload()
    expect(page.get_by_text(CONNECTED, exact=True)).to_be_visible()
    expect(page.get_by_role("heading", name="Settings", exact=True)).to_be_visible()
    expect(button).to_have_count(0)

    setting.select_option("true")
    save.click()
    expect(button).to_be_visible()
    assert not asked, asked
