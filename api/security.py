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

Requests without an `Origin` header (curl, the VS Code extension, the CLI)
are local processes of the same user and are trusted, like the terminal.
"""

import re
from typing import Optional

from starlette.types import ASGIApp, Receive, Scope, Send

ALLOWED_HOSTS = ["127.0.0.1", "localhost", "[::1]"]

# Any port: the API port is configurable and the Vite dev server has its own.
ALLOWED_ORIGIN_RE = re.compile(r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d{1,5})?$")

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def is_allowed_origin(origin: Optional[str]) -> bool:
    """True for a loopback origin or no origin at all (non-browser client)."""
    if origin is None:
        return True
    return ALLOWED_ORIGIN_RE.match(origin.strip()) is not None


class OriginGuardMiddleware:
    """Refuse state-changing HTTP requests and WebSocket handshakes from foreign origins."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        origin = None
        for name, value in scope.get("headers", []):
            if name == b"origin":
                origin = value.decode("latin-1")
                break

        if scope["type"] == "http" and scope.get("method", "GET") in SAFE_METHODS:
            await self.app(scope, receive, send)
            return

        if is_allowed_origin(origin):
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
