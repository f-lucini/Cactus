"""
Browser-side hardening for a loopback API without authentication.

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

Requests without an `Origin` header (curl, the VS Code extension, the CLI)
are local processes of the same user and are trusted, like the terminal.
"""

import os
from typing import Optional

from starlette.types import ASGIApp, Receive, Scope, Send

ALLOWED_HOSTS = ["127.0.0.1", "localhost"]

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
