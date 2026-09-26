"""Headless browser check of the sign-in flow (run on a test machine with cactus-ui running)."""
import json, sys, time, urllib.request
from playwright.sync_api import sync_playwright
from api.launcher import signed_in_url

port = int(sys.argv[1]) if len(sys.argv) > 1 else 8420
api = f"http://127.0.0.1:{port}"
base = signed_in_url(port).split("/#")[0]  # the Web UI's port of this start
with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page()
    ws_frames = []
    page.on("websocket", lambda ws: ws_frames.append(ws.url))
    # 0. A browser on the API port: a page without scripts saying how to open the Web UI.
    page.goto(api + "/")
    page.wait_for_selector("text=desktop shortcut", timeout=15000)
    assert page.evaluate("document.scripts.length") == 0
    print("api port turns the browser away: OK")
    # 1. Plain address, never signed in: the page says so.
    page.goto(base + "/")
    page.wait_for_selector("text=Open Cactus from its shortcut", timeout=15000)
    print("signed-out page: OK")
    # 2. The launcher's address: signed in, code gone from the address.
    page.goto(signed_in_url(port).replace("/#/", "/?x=1#/", 1))
    page.wait_for_selector("text=Connected", timeout=15000)
    assert "login=" not in page.url, page.url
    token = page.evaluate("localStorage.getItem('cactus.apiToken')")
    assert token and len(token) == 64
    print("signed in, address cleaned:", page.url)
    # 3. Reload without a code: still signed in (localStorage), websocket up.
    page.reload()
    page.wait_for_selector("text=Connected", timeout=15000)
    print("reload keeps the sign-in: OK; websockets:", ws_frames[-1:])
    # 4. The same code a second time is refused.
    url = signed_in_url(port)
    code = url.split("login=")[1]
    req = lambda c: urllib.request.Request(base + "/api/auth/exchange", data=json.dumps({"code": c}).encode(),
                                           headers={"Content-Type": "application/json"}, method="POST")
    assert urllib.request.urlopen(req(code)).status == 200
    try:
        urllib.request.urlopen(req(code)); raise SystemExit("reused code accepted")
    except urllib.error.HTTPError as e:
        assert e.code == 401
    print("reused code refused: OK")
    # 5. A fresh browser profile with the extension-style route: signed in on that page.
    ctx = browser.new_context()
    p2 = ctx.new_page()
    p2.goto(signed_in_url(port).replace("#/?", "#/settings?"))
    p2.wait_for_selector("text=Connected", timeout=15000)
    assert p2.url.endswith("#/settings"), p2.url
    print("route kept:", p2.url)
    # 6. The API without the token.
    try:
        urllib.request.urlopen(api + "/api/sessions"); raise SystemExit("anonymous call accepted")
    except urllib.error.HTTPError as e:
        assert e.code == 401
    print("anonymous API call refused: OK")
    browser.close()
