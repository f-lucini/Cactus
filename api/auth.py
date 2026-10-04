"""
Authentication of the local API, with nothing for the user to type.

The API binds to 127.0.0.1, but a loopback port is not private: every local
program can connect to it, and on Docker Desktop, colima and podman so can a
container (host.docker.internal and its kin lead to the host's loopback). The
agent must not be able to answer its own permission requests, so every call
carries a token:

- The token is 32 random bytes (`secrets`), written at every server start
  to `~/.cactus/api-token` with mode 0600. It
  is never in the repository, a URL, a command line or a log; the container
  never sees `~/.cactus`. A restart signs every browser out: the launcher,
  the shortcut and the extension sign it in again.
- The VS Code extension and the launcher read the file: they run as the user,
  on the host.
- The browser gets it without a prompt: the launcher, the desktop shortcut and
  the extension open the page with a *login code* in the fragment
  (`#/?login=...`, never sent in a request line), minted from the token:
  a time stamp, a nonce and their HMAC. The page exchanges it once, within
  LOGIN_CODE_TTL seconds, for the token, and keeps that in the origin's
  localStorage. A code is useless once used or expired.
- Not a cookie: cookies ignore the port, so the browser would send one to any
  web server on 127.0.0.1, the dev container's forwarded ports included.
  localStorage belongs to one origin, port included.
- Requests present it as `Authorization: Bearer <token>`; a browser WebSocket,
  which cannot set headers, as the subprotocol `cactus.token.<token>`.

- Clients check the server first: the health check answers a random
  challenge with an HMAC of it under the token, and the extension and
  `cactus-ui --stop` send the token only when that proof holds.
- The Web UI itself is on a port chosen at random at every start
  (security.py), so whatever a browser kept for an address while something
  else answered there (a cached page, a service worker) is never used again.

What stays out of reach: another program of the same user can read the file,
as it can read the SSO cache in ~/.aws and every browser profile. On Linux
another user of the machine can read a browser's command line, and with it a
login code for the second before the page uses it (mount /proc with
`hidepid=2` on a shared machine); on macOS and Windows the address does not
reach other users. The token keeps out the container, other users and web
pages; a compromised account is not something a local API can defend
against.
"""

import hashlib
import hmac
import os
import re
import secrets
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional

from starlette.types import ASGIApp, Receive, Scope, Send

TOKEN_FILE_NAME = "api-token"  # a file name, not a secret  # nosec B105
TOKEN_BYTES = 32
# Long enough for a browser to start and load the page (a first start can
# show its own welcome pages before loading it), short enough that a code read
# from a process list is stale; each code works once anyway.
LOGIN_CODE_TTL = 300
LOGIN_CODE_RE = re.compile(r"[0-9]{1,12}\.[0-9a-f]{32}\.[0-9a-f]{64}")
WS_PROTOCOL = "cactus"
WS_TOKEN_PREFIX = "cactus.token."  # a prefix, not a secret  # nosec B105

# Paths answered without the token: the health check (clients use it to find
# the server, and it says whether the caller is signed in), the code exchange
# itself, the API's schema, and the repository documentation the pages link and embed (plain
# navigations and <img> cannot carry a header). Everything else under /api/
# needs the token; the static Web UI outside /api/ holds nothing secret.
PUBLIC_PATHS = frozenset({
    "/api/health",
    "/api/auth/exchange",
    "/api/openapi.json",
    "/api/documentation/file",
    "/api/documentation/image",
})


def token_file() -> Path:
    return Path.home() / ".cactus" / TOKEN_FILE_NAME


def load_token(path: Optional[Path] = None) -> str:
    """The API token, created on first use (an unreadable or edited file is replaced)."""
    path = path or token_file()
    existing = _read_token(path)
    if existing:
        return existing
    return _install_token(path, replace=False)


def rotate_token(path: Optional[Path] = None) -> str:
    """
    A new token, at every server start. Whatever listened on the port while
    the server was down (a web server in a dev container that VS Code
    forwarded to 127.0.0.1:8420, say) may have been handed the old one by the
    extension or read it from a page on that origin: it is worthless now.
    """
    return _install_token(path or token_file(), replace=True)


def _install_token(path: Path, replace: bool) -> str:
    """
    Write a fresh token next to `path` and move it into place, so no reader
    ever sees a half-written file. Without `replace`, a token another process
    installed first wins (os.link fails on an existing file).
    """
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    token = secrets.token_hex(TOKEN_BYTES)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-")  # 0600
    try:
        os.write(fd, token.encode("ascii"))
        os.close(fd)
        if not replace:
            try:
                os.link(temp, path)
                return token
            except FileExistsError:
                existing = _read_token(path)
                if existing:
                    return existing
        os.replace(temp, path)
        return token
    finally:
        try:
            os.unlink(temp)
        except OSError:
            pass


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


def server_proof(token: str, challenge: str) -> str:
    """
    What the health check answers to `?challenge=`: proof that this server
    holds the token, so a client checks whom it is talking to before it sends
    the token (something else may hold the port while the server is down).
    """
    return _mac(token, f"server:{challenge}")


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
        if not isinstance(code, str) or not LOGIN_CODE_RE.fullmatch(code):
            return False
        stamp, nonce, mac = code.split(".")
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
