"""
Authentication of the local API, with nothing for the user to type.

The API binds to 127.0.0.1, but a loopback port is not private: every local
program can connect to it, and on Docker Desktop, colima and podman so can a
container (host.docker.internal and its kin lead to the host's loopback). The
agent must not be able to answer its own permission requests, so every call
carries a token:

- The token is 32 random bytes (`secrets`), created on the first start in
  `~/.cactus/api-token` with mode 0600 (on Windows the profile's ACL). It is
  never in the repository, a URL, a command line or a log; the container never
  sees `~/.cactus`. Deleting the file (and restarting the server) signs out
  every browser.
- The VS Code extension and the launcher read the file: they run as the user,
  on the host.
- The browser gets it without a prompt: the launcher, the desktop shortcut and
  the extension open the page with a *login code* in the fragment
  (`#/?login=...`, never sent in a request line), minted from the token:
  a time stamp, a nonce and their HMAC. The page exchanges it once, within
  LOGIN_CODE_TTL seconds, for the token, and keeps that in the origin's
  localStorage. A code in a browser's command line is useless once used or
  expired.
- Not a cookie: cookies ignore the port, so the browser would send one to any
  web server on 127.0.0.1, the dev container's forwarded ports included.
  localStorage belongs to one origin, port included.
- Requests present it as `Authorization: Bearer <token>`; a browser WebSocket,
  which cannot set headers, as the subprotocol `cactus.token.<token>`.

What stays out of reach: another program of the same user can read the file,
as it can read the SSO cache in ~/.aws and every browser profile. The token
keeps out the container, other users of the machine and web pages; a
compromised account is not something a local API can defend against.
"""

import hashlib
import hmac
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Optional

from starlette.types import ASGIApp, Receive, Scope, Send

TOKEN_FILE_NAME = "api-token"
TOKEN_BYTES = 32
# Long enough for a browser to start and load the page (a first start can
# show its own welcome pages before loading it), short enough that a code read
# from a process list is stale; each code works once anyway.
LOGIN_CODE_TTL = 300
WS_PROTOCOL = "cactus"
WS_TOKEN_PREFIX = "cactus.token."

# Paths answered without the token: the health check (clients use it to find
# the server, and it says whether the caller is signed in), the code exchange
# itself, and the repository documentation the pages link and embed (plain
# navigations and <img> cannot carry a header). Everything else under /api/
# needs the token; the static Web UI outside /api/ holds nothing secret.
PUBLIC_PATHS = frozenset({
    "/api/health",
    "/api/auth/exchange",
    "/api/docs",
    "/api/docs/oauth2-redirect",
    "/api/redoc",
    "/api/openapi.json",
    "/api/documentation/file",
    "/api/documentation/image",
})


def token_file() -> Path:
    return Path.home() / ".cactus" / TOKEN_FILE_NAME


def load_token(path: Optional[Path] = None) -> str:
    """The API token, created on first use. Several processes may race here: O_EXCL decides."""
    path = path or token_file()
    existing = _read_token(path)
    if existing:
        return existing
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    token = secrets.token_hex(TOKEN_BYTES)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        existing = _read_token(path)
        if existing:
            return existing
        # Present but unusable (empty, truncated, edited): replace it.
        path.unlink(missing_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, token.encode("ascii"))
    finally:
        os.close(fd)
    return token


def _read_token(path: Path) -> Optional[str]:
    try:
        value = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    if len(value) == 2 * TOKEN_BYTES and all(c in "0123456789abcdef" for c in value):
        return value
    return None


def _mac(token: str, message: str) -> str:
    return hmac.new(token.encode("ascii"), message.encode("ascii"), hashlib.sha256).hexdigest()


def mint_login_code(token: str, now: Optional[float] = None) -> str:
    """<time>.<nonce>.<hmac>: proves the holder of the token asked for this browser to be signed in."""
    stamp = str(int(now if now is not None else time.time()))
    nonce = secrets.token_hex(16)
    return f"{stamp}.{nonce}.{_mac(token, f'login:{stamp}.{nonce}')}"


class LoginCodes:
    """Checks login codes: genuine, fresh, and each one used once."""

    def __init__(self) -> None:
        self._used: dict[str, float] = {}
        self._lock = threading.Lock()

    def redeem(self, token: str, code: str, now: Optional[float] = None) -> bool:
        now = now if now is not None else time.time()
        parts = code.split(".") if isinstance(code, str) and len(code) <= 200 else []
        if len(parts) != 3 or not parts[0].isdigit():
            return False
        stamp, nonce, mac = parts
        if not hmac.compare_digest(mac, _mac(token, f"login:{stamp}.{nonce}")):
            return False
        age = now - int(stamp)
        if age < -5 or age > LOGIN_CODE_TTL:  # a little clock slack between launcher and server
            return False
        with self._lock:
            self._used = {n: t for n, t in self._used.items() if now - t <= LOGIN_CODE_TTL + 5}
            if nonce in self._used:
                return False
            self._used[nonce] = now
        return True


def presented_token(headers: dict[bytes, bytes]) -> Optional[str]:
    """The token a request carries: the Authorization header, or a WebSocket subprotocol."""
    auth = headers.get(b"authorization", b"").decode("latin-1").strip()
    if auth[:7].lower() == "bearer ":
        return auth[7:].strip()
    for proto in headers.get(b"sec-websocket-protocol", b"").decode("latin-1").split(","):
        proto = proto.strip()
        if proto.startswith(WS_TOKEN_PREFIX):
            return proto[len(WS_TOKEN_PREFIX):]
    return None


def is_valid(presented: Optional[str], token: str) -> bool:
    return bool(presented) and hmac.compare_digest(presented.encode("latin-1", "replace"), token.encode("ascii"))


class TokenAuthMiddleware:
    """401 (or a closed WebSocket) for any /api/ call without the token, except PUBLIC_PATHS."""

    def __init__(self, app: ASGIApp, token_path: Optional[Path] = None):
        self.app = app
        self.token_path = token_path

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if not path.startswith("/api/") or path.rstrip("/") in PUBLIC_PATHS:
            await self.app(scope, receive, send)
            return
        token = load_token(self.token_path or token_file())
        if is_valid(presented_token(dict(scope.get("headers", []))), token):
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        body = b'{"detail":"Not signed in: open Cactus from its desktop shortcut, cactus-ui or the VS Code extension"}'
        await send({
            "type": "http.response.start",
            "status": 401,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"www-authenticate", b"Bearer"),
            ],
        })
        await send({"type": "http.response.body", "body": body})
