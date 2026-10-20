"""
The frame around the pages: navigation, the connection indicator, the theme.
"""

import re

import pytest

from .conftest import CONNECTED, SIGNED_OUT, wait_for

pytestmark = pytest.mark.ui

# Navigation label -> what shows the page is there.
ROUTES = {
    "Local": ("heading", "Local sessions"),
    "Remote": ("heading", "Remote sessions"),
    "Schedule": ("heading", "Schedule"),
    "Permissions": ("heading", "Permissions"),
    "Guardrails": ("heading", "Guardrails"),
    "Monitoring": ("heading", "Monitoring"),
    "Reports": ("heading", "Reports"),
    "Mobile": ("heading", "Mobile"),
    "Settings": ("heading", "Settings"),
    "Documentation": ("navigation", "Documentation pages"),
}


def test_every_route_renders_without_errors(page, server, sign_in, expect, watch):
    sign_in(page)
    nav = page.locator("nav.app-nav")
    for label, (role, name) in ROUTES.items():
        link = nav.get_by_role("link", name=re.compile(f"^{label}"))
        link.click()
        expect(link).to_have_attribute("aria-current", "page")
        expect(page.get_by_role(role, name=name, exact=True)).to_be_visible()
        expect(page.get_by_text("This page failed to render")).to_have_count(0)

    # Straight to an address, as a bookmark or the extension opens it, a tab
    # of a page included; an unknown one is the local sessions page.
    for route, heading in (("#/reports", "Reports"), ("#/permissions", "Permissions"),
                           ("#/remote/configure", "Remote sessions"), ("#/nowhere", "Local sessions")):
        page.goto(f"{server.ui_url}/{route}")
        expect(page.get_by_role("heading", name=heading, exact=True)).to_be_visible()

    # The build and the server are the same revision: neither notice shows.
    expect(page.get_by_text("older than the Cactus server")).to_have_count(0)
    expect(page.get_by_text("older than this Web UI")).to_have_count(0)
    watch.assert_clean()


def test_theme_choice_is_kept_on_the_host(page, new_page, server, sign_in, expect, keep_files):
    keep_files(server.home / ".cactus" / "ui-preferences.json")
    sign_in(page)
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")  # the default
    page.get_by_role("radio", name="Light theme").click()
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    wait_for(lambda: server.api("GET", "/preferences")[1].get("theme") == "light", 15, "the choice to reach the host")

    # Another browser profile starts with empty storage (the origin is new at
    # every server start): the host's copy of the choice applies.
    other = sign_in(new_page())
    expect(other.locator("html")).to_have_attribute("data-theme", "light")
    other.get_by_role("radio", name="Dark theme").click()
    expect(other.locator("html")).to_have_attribute("data-theme", "dark")


def test_connection_indicator_follows_the_server(page, fresh_server, sign_in, expect, watch):
    own = fresh_server()  # stopped and started again below: not the shared one
    # The page keeps polling a server that is gone.
    watch.allow(r"/api/", r"WebSocket", r"ERR_CONNECTION_REFUSED", r"Failed to fetch")
    sign_in(page, via=own)

    own.stop()
    # The socket closes at once; the next health check then says the server is offline.
    expect(page.get_by_text(re.compile(r"^(Disconnected|Server offline)$"))).to_be_visible(timeout=60_000)
    expect(page.get_by_text(CONNECTED, exact=True)).to_have_count(0)

    # Started again, the server has a new token: the browser holding the old
    # one is signed out until it is signed in again.
    own.start()
    page.reload()
    expect(page.get_by_text(SIGNED_OUT)).to_be_visible()
    sign_in(page, via=own)
