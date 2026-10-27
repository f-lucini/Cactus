"""
The update notices (src/updates.py, api/routes/updates.py): the banner a newer
release raises, the Updates page, and what update_check turns off.

Everything here reads the cache the server's daily check leaves in
~/.cactus/update-check.json, seeded by the tests in the shared server's
isolated home: no test asks GitHub. The cache is marked as just checked, so
even on a machine whose tree is a clone of the GitHub repository (a release
channel) the server finds no check due and stays offline.
"""

import json
import re
from datetime import datetime, timezone

import pytest

from cactus import __version__, updates

from .conftest import CONNECTED, write_config

pytestmark = pytest.mark.ui

CURRENT = updates.parse_version(__version__)
NEXT = f"{CURRENT[0]}.{CURRENT[1] + 1}.0"
NEWEST = f"{CURRENT[0] + 1}.0.0"


def release(version: str, highlights: list[str], security: bool = False) -> dict:
    """A release as check() saves it (parse_releases' shape)."""
    repo = updates.repository() or "acme/cactus"
    return {"version": version, "tag": f"v{version}", "name": f"Cactus {version}", "date": "2026-10-01T09:00:00Z",
            "highlights": highlights, "security": security,
            "url": f"https://github.com/{repo}/releases/tag/v{version}"}


def seed_cache(server, keep_files, releases: list[dict]) -> None:
    """What the last check found, for the release channel this tree has ('' on the test machines)."""
    cache = server.layout.base / updates.CACHE_FILE
    keep_files(cache)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({
        "repository": updates.repository(),
        # Just checked: no check is due, so the server never asks GitHub here.
        "checked": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "error": None,
        "releases": releases,
    }), encoding="utf-8")


def figure(page, name: str):
    """One of the Updates page's figures (Installed, Latest, Last checked): the value under its name."""
    return page.locator(f'xpath=//div[div[normalize-space(.)="{name}"]]/*[2]')


def open_signed_in_waiting_for_updates(page, sign_in, route: str = ""):
    """Sign in on `route` and wait for the banner's first read of /api/updates, so its absence means something."""
    with page.expect_response(lambda r: r.url.endswith("/api/updates") and r.request.method == "GET") as answer:
        sign_in(page, route)
    assert answer.value.status == 200
    return answer.value.json()


@pytest.fixture
def default_config(server, keep_files):
    """No config file: update_check's default (on) applies; whatever the test writes is undone."""
    keep_files(server.config_file)
    server.config_file.unlink(missing_ok=True)


def test_banner_announces_a_release_and_its_dismissal_sticks(page, server, sign_in, expect, keep_files, default_config):
    """
    A newer release shows on every page with its first highlight; What's new
    leads to the Updates page, which lists what is newer than the version
    running and how to install it; Dismiss is remembered by the server, so a
    reload (or another browser) does not bring the banner back.
    """
    seed_cache(server, keep_files, [
        release(NEWEST, ["Sessions resume where they stopped", "A faster image build"]),
        release(NEXT, ["Clone mode for one session"]),
        release(__version__, ["What you already have"]),  # not newer: never listed
    ])
    open_signed_in_waiting_for_updates(page, sign_in)
    banner = page.get_by_test_id("update-banner")
    expect(banner).to_contain_text(f"Cactus {NEWEST} is available")
    expect(banner).to_contain_text(f"You have {__version__}. New: Sessions resume where they stopped")

    banner.get_by_role("button", name="What's new").click()
    expect(page).to_have_url(re.compile(r"#/updates$"))
    expect(page.get_by_role("heading", name="Updates", exact=True)).to_be_visible()
    expect(banner).to_have_count(0)  # the page itself says it all
    expect(figure(page, "Installed")).to_have_text(__version__)
    expect(figure(page, "Latest")).to_have_text(NEWEST)
    for version, highlight in ((NEWEST, "A faster image build"), (NEXT, "Clone mode for one session")):
        expect(page.get_by_text(f"Cactus {version}", exact=True)).to_be_visible()
        expect(page.get_by_role("listitem").filter(has_text=highlight)).to_be_visible()
    expect(page.get_by_text("What you already have")).to_have_count(0)
    expect(page.get_by_role("link", name=re.compile(r"Release notes on GitHub"))).to_have_count(2)
    expect(page.get_by_text("security fix", exact=True)).to_have_count(0)
    # Installing stays the user's step: `./install.sh --update` in a clone, else the way it was installed.
    if updates.is_checkout():
        expect(page.get_by_text("./install.sh --update", exact=True)).to_be_visible()
    else:
        expect(page.get_by_text("Update Cactus the way you installed it.")).to_be_visible()
    expect(page.get_by_role("link", name=re.compile(r"Guide: Updating"))).to_have_attribute("href", "#/docs/updating")

    page.locator("nav.app-nav").get_by_role("link", name=re.compile(r"^Local")).click()
    banner.get_by_role("button", name="Dismiss").click()
    expect(banner).to_have_count(0)
    status, info = server.api("GET", "/updates")
    assert status == 200 and info["dismissed"] is True and info["latest"] == NEWEST, info
    assert json.loads((server.layout.base / updates.CACHE_FILE).read_text(encoding="utf-8"))["dismissed"] == NEWEST

    with page.expect_response(lambda r: r.url.endswith("/api/updates")):
        page.reload()
    expect(page.get_by_text(CONNECTED, exact=True)).to_be_visible()
    expect(banner).to_have_count(0)


def test_a_security_release_says_so(page, server, sign_in, expect, keep_files, default_config):
    """A release whose notes have a Security section is announced as a fix, not as news, on the banner and the page."""
    seed_cache(server, keep_files, [
        release(NEWEST, ["Nothing new to see"]),
        release(NEXT, ["Closes a hole in the proxy"], security=True),
    ])
    open_signed_in_waiting_for_updates(page, sign_in)
    banner = page.get_by_test_id("update-banner")
    expect(banner).to_contain_text(f"Cactus {NEWEST} fixes a security issue")
    banner.get_by_role("button", name="What's new").click()
    expect(page.get_by_text("security fix", exact=True)).to_have_count(1)


def test_update_check_off_shows_no_banner(page, server, sign_in, expect, keep_files, write_config_kept):
    """
    With update_check off the user asked not to be told: no banner, even with
    a newer release known, and the Updates page explains why nothing is
    checked (the daily check is off, or there is no release channel at all).
    """
    write_config_kept({"update_check": False})
    seed_cache(server, keep_files, [release(NEWEST, ["Sessions resume where they stopped"])])
    info = open_signed_in_waiting_for_updates(page, sign_in)
    assert info["enabled"] is False and info["newer"], info
    expect(page.get_by_role("heading", name="Local sessions", exact=True)).to_be_visible()
    expect(page.get_by_test_id("update-banner")).to_have_count(0)

    page.get_by_role("link", name="Updates", exact=True).click()
    expect(page.get_by_role("heading", name="Updates", exact=True)).to_be_visible()
    if updates.repository():
        expect(page.get_by_text(re.compile(r"The daily check is off \(Settings › Advanced, update_check\)"))).to_be_visible()
    else:
        expect(page.get_by_text(re.compile(r"^No release channel"))).to_be_visible()


@pytest.fixture
def write_config_kept(server, keep_files):
    """write_config on the shared server, the file put back afterwards."""
    keep_files(server.config_file)
    return lambda data: write_config(server, data)


@pytest.mark.skipif(bool(updates.repository()), reason="this tree is a clone of the GitHub repository: "
                    "Check now would ask GitHub, and these tests never go to the network")
def test_no_release_channel_and_check_now_stays_offline(page, server, sign_in, expect, keep_files, default_config):
    """
    An installation that is not a clone of the GitHub repository has no
    release channel: the page says so, and Check now returns at once without
    asking anyone (check() writes its cache after any attempt, failed or not,
    and none is written).
    """
    cache = server.layout.base / updates.CACHE_FILE
    keep_files(cache)
    cache.unlink(missing_ok=True)

    sign_in(page, "updates")
    expect(page.get_by_text("No release channel: this installation is not a clone of the GitHub repository.")).to_be_visible()
    expect(figure(page, "Installed")).to_have_text(__version__)
    expect(figure(page, "Latest")).to_have_text(__version__)
    expect(figure(page, "Last checked")).to_have_text("never")

    check = page.get_by_role("button", name="Check now")
    with page.expect_response(lambda r: r.url.endswith("/api/updates/check")) as answer:
        check.click()
    assert answer.value.status == 200
    assert answer.value.json()["checked"] is None and answer.value.json()["error"] is None, answer.value.json()
    expect(check).to_be_enabled()
    expect(figure(page, "Last checked")).to_have_text("never")
    expect(page.get_by_text("You have the latest release.")).to_have_count(0)
    assert not cache.exists(), "Check now wrote a cache: it tried to reach GitHub"
    expect(page.get_by_test_id("update-banner")).to_have_count(0)
