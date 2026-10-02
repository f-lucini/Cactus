"""
Signing in without typing anything (api/auth.py): the launcher's one-time
code in the address, traded once for the token the page keeps.
"""

import time

import pytest

from .conftest import CONNECTED, SIGNED_OUT, http

pytestmark = pytest.mark.ui


def test_plain_address_is_signed_out(page, server, expect):
    # Signed out, the page opens no websocket: the server would refuse it at
    # every retry, each a console error (which the page fixture fails on).
    sockets: list[str] = []
    page.on("websocket", lambda ws: sockets.append(ws.url))
    page.goto(server.ui_url + "/")
    expect(page.get_by_text(SIGNED_OUT)).to_be_visible()
    expect(page.get_by_role("link", name="Sessions")).to_have_count(0)
    assert page.evaluate("localStorage.getItem('cactus.apiToken')") is None
    assert not sockets, sockets


def test_launcher_address_signs_in_and_leaves_no_code(page, server, expect):
    sockets: list[str] = []
    page.on("websocket", lambda ws: sockets.append(ws.url))
    # A query before the fragment must not get in the way.
    page.goto(server.signed_in_url().replace("/#/", "/?x=1#/", 1))
    expect(page.get_by_text(CONNECTED, exact=True)).to_be_visible()
    assert "login=" not in page.url, page.url
    token = page.evaluate("localStorage.getItem('cactus.apiToken')")
    assert token == server.token()

    # Reloaded without a code: still signed in, the websocket up again, and
    # the token never in an address (it travels as a subprotocol).
    page.reload()
    expect(page.get_by_text(CONNECTED, exact=True)).to_be_visible()
    assert len(sockets) >= 2 and all(url.endswith("/api/ws") for url in sockets), sockets
    assert not any(token in url for url in sockets)


def test_login_code_works_once(server):
    # The address `cactus-ui --url` prints, as the desktop shortcut opens it.
    result = server.launcher("--url")
    assert result.returncode == 0, result.stderr
    url = result.stdout.strip()
    assert url.startswith(f"{server.ui_url}/#/?login="), url
    code = url.split("login=", 1)[1]

    def exchange(value: str) -> tuple[int, object]:
        return http("POST", f"{server.ui_url}/api/auth/exchange", {"code": value})

    status, body = exchange(code)
    assert status == 200 and body["token"] == server.token()
    assert exchange(code)[0] == 401, "a used code was accepted again"
    assert exchange(f"{int(time.time())}.{'0' * 32}.{'0' * 64}")[0] == 401, "a forged code was accepted"


def test_forged_code_leaves_the_page_signed_out(page, server, expect, watch):
    watch.allow(r"/api/auth/exchange")
    sockets: list[str] = []
    page.on("websocket", lambda ws: sockets.append(ws.url))
    page.goto(f"{server.ui_url}/#/?login={int(time.time())}.{'0' * 32}.{'0' * 64}")
    expect(page.get_by_text(SIGNED_OUT)).to_be_visible()
    assert not sockets, sockets
    assert "login=" not in page.url, page.url


def test_route_in_the_address_is_kept(page, server, expect):
    # A fresh browser profile, opened on a page the way the VS Code extension does.
    page.goto(server.signed_in_url("settings"))
    expect(page.get_by_text(CONNECTED, exact=True)).to_be_visible()
    expect(page.get_by_role("heading", name="Settings", exact=True)).to_be_visible()
    assert page.url.endswith("#/settings"), page.url
