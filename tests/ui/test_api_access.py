"""
Who may call the API (api/auth.py, api/security.py): only the holder of the
token, only from the server's own page, and no browser on the API port.
"""

import pytest

from .conftest import http

pytestmark = pytest.mark.ui

# Everything the Web UI reads, each refused without the token.
PROTECTED = ["/sessions", "/reports", "/config", "/config/file", "/config/profiles", "/config/orgs",
             "/notifications", "/preferences", "/documentation", "/assistant", "/workspaces", "/fs/list", "/ui"]


def test_api_refuses_calls_without_the_token(server):
    for path in PROTECTED:
        status, body = server.api("GET", path, token=None)
        assert status == 401, (path, status, body)
        assert server.api("GET", path, token="0" * 64)[0] == 401, path
        assert server.api("GET", path)[0] == 200, path
    # Writes too; the shutdown above all.
    assert server.api("PUT", "/preferences", {"theme": "light"}, token=None)[0] == 401
    assert server.api("POST", "/shutdown", token=None)[0] == 401
    assert server.health(), "the server stopped on a call without the token"
    # The update notices: refused like the rest, and never called here with
    # the token, which could have the server ask GitHub (a test stays offline).
    for method, path, body in (("GET", "/updates", None), ("POST", "/updates/check", None),
                               ("POST", "/updates/dismiss", {"version": "9.9.9"})):
        assert server.api(method, path, body, token=None)[0] == 401, path
        assert server.api(method, path, body, token="0" * 64)[0] == 401, path
    # The health check answers anyone, and says whether the caller holds the token.
    assert server.api("GET", "/health", token=None)[1]["authenticated"] is False
    assert server.api("GET", "/health")[1]["authenticated"] is True


def test_api_refuses_other_pages_and_host_names(server):
    token = {"Authorization": f"Bearer {server.token()}"}
    # A page from another origin (a dev container's server VS Code forwarded,
    # a web site): refused even with the token.
    status, _ = http("GET", f"{server.ui_url}/api/sessions", headers={**token, "Origin": "http://127.0.0.1:1"})
    assert status == 403
    # DNS rebinding: any name other than localhost is refused.
    status, _ = http("GET", f"{server.ui_url}/api/sessions", headers={**token, "Host": "evil.example"})
    assert status == 400


def test_websocket_needs_the_token(page, server, sign_in, watch):
    watch.allow(r"/api/ws", r"WebSocket")
    sign_in(page)
    outcome = page.evaluate(
        """async (token) => {
          const attempt = (protocols) => new Promise((resolve) => {
            const url = `ws://${location.host}/api/ws`;
            const ws = protocols ? new WebSocket(url, protocols) : new WebSocket(url);
            let opened = false;
            ws.onopen = () => { opened = true; ws.send(JSON.stringify({ type: 'ping' })); };
            ws.onmessage = (e) => { resolve({ opened, reply: JSON.parse(e.data).type }); ws.close(); };
            ws.onclose = () => resolve({ opened, reply: null });
            setTimeout(() => resolve({ opened, reply: 'timeout' }), 20000);
          });
          return {
            none: await attempt(null),
            wrong: await attempt(['cactus', 'cactus.token.' + '0'.repeat(64)]),
            right: await attempt(['cactus', 'cactus.token.' + token]),
          };
        }""",
        server.token(),
    )
    assert outcome["none"] == {"opened": False, "reply": None}, outcome
    assert outcome["wrong"] == {"opened": False, "reply": None}, outcome
    assert outcome["right"] == {"opened": True, "reply": "pong"}, outcome


def test_api_port_turns_a_browser_away(page, server, expect, watch):
    # The browser may ask the API port for an icon: refused like everything else there.
    watch.allow(r"favicon")
    for path in ("/", "/api/sessions", "/index.html"):
        response = page.goto(server.api_url + path)
        expect(page.get_by_text("desktop shortcut")).to_be_visible()
        assert page.evaluate("document.scripts.length") == 0, path
        assert "default-src 'none'" in (response.headers.get("content-security-policy") or ""), path
        assert "Bearer" not in page.content() and "sessions_active" not in page.content(), path
