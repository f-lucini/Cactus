"""
The companion (companion/index.html) in a real Chromium: pairing, a request,
the sign-in and the sealed reply, with Telegram's WebApp object and IAM
Identity Center's OIDC endpoints faked, and the reply opened by companion.py,
so the two sides are checked to speak the same format. No server, no network.
"""

import base64
import hashlib
import json
import os
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from cactus import companion
from cactus.companion import Pairing, open_reply, request_payload, session_key

pytestmark = pytest.mark.ui

PAGE_DIR = Path(__file__).resolve().parents[2] / "companion"
START = "https://d-1234567890.awsapps.com/start"
ORIGIN = "https://companion.example"

# Telegram's WebApp, as much as the companion uses: storage kept in localStorage (it survives a reload).
FAKE_TELEGRAM = """
window.__opened = [];
const params = new URLSearchParams(location.search);
const storage = {
  getItem: (k, cb) => cb(null, localStorage.getItem('tg:' + k)),
  setItem: (k, v, cb) => { localStorage.setItem('tg:' + k, v); cb(null, true); },
  removeItem: (k, cb) => { localStorage.removeItem('tg:' + k); cb(null, true); },
};
window.Telegram = { WebApp: {
  initData: 'query_id=x', initDataUnsafe: { start_param: params.get('startapp') || undefined },
  version: '9.1', platform: 'test', isVersionAtLeast: () => true,
  ready() {}, expand() {}, SecureStorage: storage, DeviceStorage: storage,
  showScanQrPopup(options, callback) { callback(window.__scan); },
  showConfirm(message, callback) { callback(true); },
  openLink(url) { window.__opened.push(url); },
  openTelegramLink(url) { window.__opened.push(url); },
} };
"""


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


@pytest.fixture
def page(browser):
    context = browser.new_context(viewport={"width": 400, "height": 800})
    seen = {"register": [], "token": []}

    def page_files(route):
        name = urllib.parse.urlsplit(route.request.url).path.lstrip("/") or "index.html"
        kind = "text/html" if name.endswith(".html") else "text/javascript"
        route.fulfill(body=(PAGE_DIR / name).read_text(), content_type=kind)

    def oidc(route):
        body = json.loads(route.request.post_data or "{}")
        if route.request.url.endswith("/client/register"):
            # A CORS simple request, as on a device: AWS answers its preflight 403 without CORS headers.
            assert route.request.headers.get("content-type", "").startswith("text/plain")
            seen["register"].append(body)
            route.fulfill(json={"clientId": "client-1", "clientSecret": "secret-1",
                                "clientSecretExpiresAt": int(datetime.now(timezone.utc).timestamp()) + 90 * 86400},
                          headers={"access-control-allow-origin": "*"})
        else:
            seen["token"].append(body)
            route.fulfill(json={"accessToken": "access-1", "expiresIn": 3600, "refreshToken": "refresh-1"},
                          headers={"access-control-allow-origin": "*"})

    context.route(f"{ORIGIN}/**", page_files)
    context.route("https://telegram.org/js/telegram-web-app.js",
                  lambda route: route.fulfill(body=FAKE_TELEGRAM, content_type="text/javascript"))
    context.route("https://oidc.eu-west-1.amazonaws.com/**", oidc)
    tab = context.new_page()
    tab.seen = seen
    errors = []
    tab.on("pageerror", lambda e: errors.append(str(e)))
    yield tab
    context.close()
    assert not errors


def pair(page, tmp_path) -> Pairing:
    pairing = Pairing.create(tmp_path, [(START, "eu-west-1")], "acme_cactus_bot")
    page.goto(f"{ORIGIN}/index.html")
    page.wait_for_selector("#not-paired:not([hidden])")
    page.evaluate("(text) => { window.__scan = text; }", pairing.text())
    page.click("#scan")
    page.wait_for_selector("#pair:not([hidden])")
    assert page.inner_text("#pair-fingerprint") == pairing.fingerprint()
    page.fill("#pair-phrase", "green kettle")
    page.click("#pair-save")
    page.wait_for_selector("#paired:not([hidden])")
    assert page.inner_text("#home-phrase") == "green kettle"
    return pairing


def test_pairing_a_request_and_a_sealed_sign_in(page, tmp_path):
    pairing = pair(page, tmp_path)
    nonce = os.urandom(16)
    payload = request_payload(pairing.key, nonce, datetime.now(timezone.utc) + timedelta(hours=8), 0)
    page.goto(f"{ORIGIN}/index.html?startapp={payload}")
    page.wait_for_selector("#request:not([hidden])")
    assert page.inner_text("#request-phrase") == "green kettle"
    page.click("#signin")
    page.wait_for_selector("#redirect:not([hidden])")
    registered = page.seen["register"][0]
    assert registered["issuerUrl"] == START and registered["redirectUris"] == [companion.REDIRECT_URI]
    authorize = urllib.parse.urlsplit(page.evaluate("window.__opened[0]"))
    query = dict(urllib.parse.parse_qsl(authorize.query))
    assert authorize.netloc == "oidc.eu-west-1.amazonaws.com" and query["client_id"] == "client-1"

    # Another sign-in's address is refused; this one's goes on.
    page.fill("#redirect-text", f"{companion.REDIRECT_URI}?code=c0de&state=forged")
    page.click("#redirect-continue")
    page.wait_for_selector("#error:not([hidden])")
    page.fill("#redirect-text", f"{companion.REDIRECT_URI}?code=c0de&state={query['state']}")
    page.click("#redirect-continue")
    page.wait_for_selector("#reply:not([hidden])")

    token = page.seen["token"][0]
    verifier = token["codeVerifier"]  # PKCE: the challenge sent first is its hash
    assert b64u(hashlib.sha256(verifier.encode()).digest()) == query["code_challenge"]
    assert token["code"] == "c0de" and token["grantType"] == "authorization_code"
    reply = page.input_value("#reply-text")
    assert len(reply) <= companion.MAX_REPLY_CHARS
    cache = open_reply(session_key(pairing.key, nonce), nonce, reply)
    assert cache["accessToken"] == "access-1" and cache["refreshToken"] == "refresh-1" and cache["startUrl"] == START
    assert page.evaluate("localStorage.getItem('tg:cactus_flow')") is None  # nothing of the sign-in kept

    # Telegram's Android WebView refuses the Clipboard API: the reply is copied from its selection instead.
    page.evaluate("""() => {
      navigator.clipboard.writeText = () => Promise.reject(new DOMException('denied', 'NotAllowedError'));
      document.execCommand = (command) => { window.__copied = command === 'copy' && getSelection().toString()
        || document.activeElement.value.slice(document.activeElement.selectionStart,
                                              document.activeElement.selectionEnd); return true; };
    }""")
    page.click("#reply-copy")
    assert page.inner_text("#reply-copy") == "Copied" and page.evaluate("window.__copied") == reply


def test_a_request_from_elsewhere_opens_nothing(page, tmp_path):
    pair(page, tmp_path)
    forged = request_payload(os.urandom(32), os.urandom(16), datetime.now(timezone.utc) + timedelta(hours=1), 0)
    page.goto(f"{ORIGIN}/index.html?startapp={forged}")
    page.wait_for_selector("#error:not([hidden])")
    assert "did not come from the computer" in page.inner_text("#error")
    assert page.is_hidden("#request") and not page.seen["register"]
