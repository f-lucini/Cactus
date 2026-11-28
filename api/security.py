"""
Browser-side hardening for the loopback API (the token is auth.py's).

The server binds to 127.0.0.1 only, so the threats left are the ones a web
page in the user's own browser can mount against localhost:

- DNS rebinding: evil.example resolves to 127.0.0.1, so the page's requests
  are same-origin for the browser and CORS never applies. Rejecting any
  `Host` other than localhost closes this.
- Cross-site POSTs without preflight (`navigator.sendBeacon`, form posts):
  CORS stops the page from *reading* the answer, not from sending the request.
  A state-changing request that carries a foreign `Origin` is refused.
- WebSockets are not subject to CORS at all: the endpoint checks `Origin`
  before accepting.
- Other pages on localhost: the only page allowed is the server's own
  (same origin: `Origin` is `http://` + the request's `Host`). Any port on
  localhost would not do: the dev container's web servers are forwarded to
  localhost by VS Code, and a page the agent serves must not be able to
  answer the agent's own permission requests. No CORS is needed: the built
  UI is same-origin, and so is the Vite dev server through its proxy (its
  origin is allowed only when named in CACTUS_DEV_ORIGIN).

Requests without an `Origin` header (curl, the VS Code extension) are not
browsers: they pass this guard, and the token (auth.py) decides.
"""

import os
from pathlib import Path
from typing import Optional

from starlette.types import ASGIApp, Receive, Scope, Send

ALLOWED_HOSTS = ["127.0.0.1", "localhost"]

# The server's two ports (main.run sets them): the fixed API port, for the
# extension and the CLI, and the Web UI's, chosen at random at every start. A
# browser origin that is new each time means nothing a browser kept for an
# old one (a service worker or a cached page left by whatever held the port
# while the server was down) is ever used with the real server. A browser is
# therefore turned away from the fixed port. None: one port for everything
# (tests, a server started with plain uvicorn).
PORTS: dict[str, Optional[int]] = {"api": None, "ui": None}

# What a browser that lands on the API port is shown: no script, no link.
API_PORT_PAGE = (b"<!doctype html><meta charset=utf-8><title>Cactus</title>"
                 b"<p>Open Cactus from its desktop shortcut, with <code>cactus-ui</code>, "
                 b"or with <em>Cactus: Open Web UI</em> in VS Code.</p>")

# On every answer. The page adds its CSP (main.py).
SECURITY_HEADERS = [
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
    (b"cross-origin-resource-policy", b"same-origin"),
    (b"cross-origin-opener-policy", b"same-origin"),
]

# The Vite dev server's origin (e.g. http://localhost:3000), for development only.
DEV_ORIGIN_ENV = "CACTUS_DEV_ORIGIN"


def is_allowed_origin(origin: Optional[str], host: Optional[str]) -> bool:
    """True with no origin (a non-browser client) or for the page this server itself serves."""
    if origin is None:
        return True
    origin = origin.strip()
    if host and origin == f"http://{host.strip()}":
        return True
    dev = os.environ.get(DEV_ORIGIN_ENV, "").strip()
    return bool(dev) and origin == dev


def served_file(root: Path, relative: str) -> Optional[Path]:
    """
    The regular file `relative` names under `root`, or None. Every endpoint
    that serves a file a request names goes through here (the built Web UI,
    the documentation's files and images, some of them without the token):
    forward slashes only, as a backslash, a drive or stream colon or a name
    Windows trims would change what the path names after the checks; no
    empty, `.` or `..` part; and the path must resolve to itself under
    `root`, so no symbolic link anywhere on the way: the build and the
    checkout make none, a session's agent could.
    """
    parts = relative.split("/")
    if (not relative or any(c in relative for c in "\\:\0")
            or any(p in ("", ".", "..") or p.endswith((".", " ")) for p in parts)):
        return None
    base = os.path.realpath(root)
    joined = os.path.normpath(os.path.join(base, *parts))
    real = os.path.realpath(joined)
    if not real.startswith(base + os.sep):
        return None
    if real != joined or not os.path.isfile(real):
        return None
    return Path(real)


class OriginGuardMiddleware:
    """Refuse HTTP requests and WebSocket handshakes from any page but the server's own."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        # Reads too: a browser sends Origin on a cross-origin fetch, never on a
        # plain navigation or a same-origin GET, so nothing legitimate is refused.
        headers = dict(scope.get("headers", []))
        origin = headers[b"origin"].decode("latin-1") if b"origin" in headers else None
        host = headers[b"host"].decode("latin-1") if b"host" in headers else None

        if is_allowed_origin(origin, host):
            await self.app(scope, receive, send)
            return

        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return

        body = b'{"detail":"Origin not allowed"}'
        await send({
            "type": "http.response.start",
            "status": 403,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
        })
        await send({"type": "http.response.body", "body": body})


def from_a_browser(headers: dict[bytes, bytes]) -> bool:
    """
    Browsers send Origin on anything cross-origin, and Sec-Fetch-Site and
    Sec-Fetch-Dest on every request. Not Sec-Fetch-Mode alone: Node's fetch
    (the VS Code extension's) sends that one too.
    """
    return b"origin" in headers or b"sec-fetch-site" in headers or b"sec-fetch-dest" in headers


class BrowserPortMiddleware:
    """On the API port (PORTS["api"]), browsers get a static page, a 403 or a closed WebSocket."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        api_port = PORTS["api"]
        server = scope.get("server") or (None, None)
        if (scope["type"] not in ("http", "websocket") or api_port is None or server[1] != api_port
                or PORTS["ui"] in (None, api_port) or not from_a_browser(dict(scope.get("headers", [])))):
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        page = dict(scope.get("headers", [])).get(b"sec-fetch-mode") == b"navigate"
        body = API_PORT_PAGE if page else b'{"detail":"Not for browsers: open the Web UI from its shortcut"}'
        await send({"type": "http.response.start", "status": 200 if page else 403, "headers": [
            (b"content-type", b"text/html; charset=utf-8" if page else b"application/json"),
            (b"content-length", str(len(body)).encode()),
            (b"content-security-policy", b"default-src 'none'"),
            (b"cache-control", b"no-store"),
        ]})
        await send({"type": "http.response.body", "body": body})


class SecurityHeadersMiddleware:
    """SECURITY_HEADERS on every HTTP answer."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def with_headers(message):
            if message["type"] == "http.response.start":
                present = {k.lower() for k, _ in message.get("headers", [])}
                message["headers"] = list(message.get("headers", [])) + [
                    (k, v) for k, v in SECURITY_HEADERS if k not in present]
            await send(message)

        await self.app(scope, receive, with_headers)
