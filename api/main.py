"""
FastAPI application for Cactus UI.

This is the main entry point for the API server. It mounts all routes
and serves the static Web UI files.
"""

import asyncio
import os
import signal
import re
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, Optional

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response

from cactus.host import WSL, detect_platform
from cactus.remote import publish_notices
from cactus.session import clean_up_orphans

from . import auth
from .models import HealthResponse, LoginExchangeRequest, LoginExchangeResponse, UiAddress
from .routes import (assistant, channel, config, docs, fs, notifications, permissions, preferences, remote, reports,
                     sessions, signin, updates)
from .security import (ALLOWED_HOSTS, PORTS, BrowserPortMiddleware, OriginGuardMiddleware,
                       SecurityHeadersMiddleware)
from .session_manager import get_session_manager
from .websocket import get_ws_manager, setup_session_manager_events, websocket_endpoint


# Version from package
try:
    from cactus import __version__
except ImportError:
    __version__ = "0.0.0"


# See HealthResponse.api_revision; the Web UI (and the VS Code extension, which
# says so in a message) requires the value it was built for,
# and its index.html names it (UI_REVISION_META): a build made for an earlier
# revision gets a notice to rebuild it (_index_response).
API_REVISION = 15
UI_REVISION_META = re.compile(rb'<meta name="cactus-api-revision" content="(\d{1,6})"')
STALE_BUILD_NOTICE = (
    '<div role="alert" style="padding:10px 16px;background:#e8b843;color:#241a03;'
    'font:14px -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif">'
    "This Web UI build is older than the Cactus server: options added since (such as the agents and "
    "editors) are missing from it. Rebuild it with <code>npm install &amp;&amp; npm run build</code> in "
    "<code>ui/web</code>, then reload this page (no restart needed).</div>"
)

# Static files directory (built Web UI). Its real location is fixed here, at
# import: the checkout can be a session's workspace (Cactus in Cactus), and a
# symbolic link the agent puts in the directory's place, or inside it, must not
# move what this server serves without the token (a link to ~/.cactus would hand
# out the API token as /api-token).
STATIC_DIR = Path(__file__).parent.parent / "ui" / "web" / "dist"
STATIC_ROOT = STATIC_DIR.resolve()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Application lifespan: startup and shutdown hooks."""
    # Startup: a new API token first (auth.rotate_token), before the port opens.
    auth.rotate_token()
    session_manager = get_session_manager()
    # Session threads broadcast from outside the event loop; the WS manager
    # needs to know which loop owns the connections.
    get_ws_manager().bind_loop(asyncio.get_running_loop())
    setup_session_manager_events(session_manager)
    # Sessions whose process was killed (this server's, before a restart, or
    # a terminal's): their containers refuse everything and nothing ends them.
    try:
        await asyncio.to_thread(clean_up_orphans, session_manager.layout)
    except Exception as e:  # a start must not fail on a cleanup
        print(f"Could not clean up after sessions that lost their process: {e!r}")
    try:  # remote sessions whose work is still on their instance (remote.py)
        await asyncio.to_thread(publish_notices, session_manager.layout)
    except Exception as e:
        print(f"Could not check the remote sessions: {e!r}")
    await session_manager.start_polling()
    # The remote sessions scheduled to continue, and the cactus chat's commands (src/schedule.py, src/phone.py).
    from . import schedule_runner
    if not schedule_runner.start(session_manager.layout):
        print("The schedule runs in another cactus process (cactus schedule run).")

    yield

    schedule_runner.stop()

    # Shutdown (cactus-ui --stop, a SIGTERM): every running session must be
    # torn down here or its credential files and container outlive the server.
    # `cactus stop <workspace>` does not signal this process: it asks the poll
    # loop to stop that one session (session_manager.py).
    await session_manager.stop_polling()
    await asyncio.to_thread(session_manager.stop_all)


app = FastAPI(
    title="Cactus API",
    description="Coding Agents Cloud Temporary User Sessions — API for managing Cactus sessions, permissions, and reports.",
    version=__version__,
    lifespan=lifespan,
    # No Swagger UI or ReDoc pages: they load their scripts from a CDN, and any
    # script running on this origin can read the token the Web UI keeps.
    docs_url=None,
    redoc_url=None,
    openapi_url="/api/openapi.json",
)


# The API binds to 127.0.0.1 only. Every call needs the token (auth.py): other
# local programs, and containers on engines that reach the host's loopback, are
# kept out. The user's own browser driven by a foreign page is guarded against
# too (security.py). No CORS: only the server's own page may call it.
# Middleware order: the last one added is the outermost.
app.add_middleware(auth.TokenAuthMiddleware)
app.add_middleware(OriginGuardMiddleware)
app.add_middleware(BrowserPortMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)


# API routes
app.include_router(sessions.router, prefix="/api")
app.include_router(reports.router, prefix="/api")
app.include_router(config.router, prefix="/api")
app.include_router(fs.router, prefix="/api")
app.include_router(docs.router, prefix="/api")
app.include_router(notifications.router, prefix="/api")
app.include_router(preferences.router, prefix="/api")
app.include_router(assistant.router, prefix="/api")
app.include_router(channel.router, prefix="/api")
app.include_router(remote.router, prefix="/api")
app.include_router(updates.router, prefix="/api")
app.include_router(signin.router, prefix="/api")
app.include_router(permissions.router, prefix="/api")


@app.get("/api/health", response_model=HealthResponse, tags=["health"])
async def health_check(
    request: Request,
    challenge: Optional[str] = Query(None, pattern="^[0-9a-f]{32}$",
                                     description="Random hex a client sends to check this server holds the token"),
) -> HealthResponse:
    """Health check endpoint: answered without the token, and says whether the caller has it."""
    manager = get_session_manager()
    headers = {k.lower(): v for k, v in request.headers.raw}
    on_wsl = detect_platform() == WSL
    token = auth.load_token()
    return HealthResponse(
        status="ok",
        version=__version__,
        sessions_active=manager.get_active_count(),
        platform=sys.platform,
        api_revision=API_REVISION,
        authenticated=auth.is_valid(auth.presented_token(headers), token),
        proof=auth.server_proof(token, challenge) if challenge else None,
        # Only where a client on the Windows side needs them to find the file.
        token_file=str(auth.token_file()) if on_wsl else "",
        wsl_distro=os.environ.get("WSL_DISTRO_NAME") if on_wsl else None,
        time=time.time(),
    )


@app.get("/api/ui", response_model=UiAddress, tags=["health"])
async def ui_address(request: Request) -> UiAddress:
    """Where the Web UI is this time: a port chosen at random at every start (security.PORTS)."""
    return UiAddress(url=f"http://127.0.0.1:{PORTS['ui'] or request.url.port}", pid=os.getpid())


_stopping = False


@app.post("/api/shutdown", status_code=202, tags=["health"])
async def shutdown() -> dict:
    """
    Stop the server as Ctrl+C would: the lifespan stops every session it runs.
    `cactus-ui --stop` asks here first, and signals only a server that does
    not answer.
    """
    global _stopping
    if not _stopping:  # a second SIGINT makes uvicorn exit at once, without the lifespan's teardown
        _stopping = True
        asyncio.get_running_loop().call_later(0.2, signal.raise_signal, signal.SIGINT)
    return {"status": "stopping"}


_login_codes = auth.LoginCodes()


@app.post("/api/auth/exchange", response_model=LoginExchangeResponse, tags=["auth"],
          responses={401: {"description": "The code is not genuine, has expired or was used already"}})
async def exchange_login_code(body: LoginExchangeRequest) -> LoginExchangeResponse:
    """The Web UI trades the one-time code in its address for the API token."""
    token = auth.load_token()
    if not _login_codes.redeem(token, body.code):
        raise HTTPException(status_code=401, detail="This sign-in link has expired or was used already: "
                                                    "open Cactus again from its shortcut, cactus-ui or VS Code")
    return LoginExchangeResponse(token=token)


@app.websocket("/api/ws")
async def ws_endpoint(websocket: WebSocket) -> None:
    """WebSocket endpoint for real-time events."""
    await websocket_endpoint(websocket)


# Serve the built Web UI. The build directory is checked per request, not at
# import: `npm run build` after the server started must not need a restart.

NOT_BUILT = {
    "message": "Cactus API is running",
    "web_ui": "not built (cd ui/web && npm install && npm run build)",
    "schema": "/api/openapi.json",
    "health": "/api/health",
}


def _static_file(path: str) -> Optional[Path]:
    """
    The file under STATIC_DIR that `path` names, or None: missing, outside it,
    or reached through a symbolic link (the directory itself moved, or a link
    inside it), which the build never makes and a session's agent could.
    """
    if not path or ".." in path or path.startswith("/"):
        return None
    try:
        if STATIC_DIR.resolve() != STATIC_ROOT:
            return None
        file_path = (STATIC_DIR / path).resolve()
        if file_path != STATIC_ROOT / path or not file_path.is_file():
            return None
    except (ValueError, OSError):
        return None
    return file_path


def _index_file() -> Optional[Path]:
    return _static_file("index.html")


def _index_response() -> Response:
    """
    index.html, never cached: the built bundle has a content hash in its name,
    but the page that references it does not, and browsers would otherwise
    keep serving a stale page (heuristic caching on Last-Modified) after a
    rebuild, showing the old UI.
    """
    headers = {"Cache-Control": "no-cache", **PAGE_SECURITY_HEADERS}
    index = _index_file()
    if index is None:
        return JSONResponse(NOT_BUILT, status_code=404)
    try:
        page = index.read_bytes()
    except OSError:
        return FileResponse(index, headers=headers)
    if ui_build_revision(page) < API_REVISION and b"<body>" in page:
        page = page.replace(b"<body>", b"<body>" + STALE_BUILD_NOTICE.encode(), 1)
    return Response(page, media_type="text/html; charset=utf-8", headers=headers)


def ui_build_revision(page: bytes) -> int:
    """The API revision a built index.html was made for; 0 for a build from before the tag."""
    match = UI_REVISION_META.search(page)
    return int(match.group(1)) if match else 0


# The page shows text the container wrote (permission requests, reports): its
# scripts come from this server only, so a `javascript:` link or injected
# markup cannot run, and no other site may frame it to steer a click on Approve.
PAGE_SECURITY_HEADERS = {
    "Content-Security-Policy": ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                                "img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; "
                                "frame-ancestors 'none'"),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
}


@app.get("/", include_in_schema=False)
async def serve_index():
    """The Web UI, or a pointer to the API when it is not built."""
    if _index_file() is not None:
        return _index_response()
    return JSONResponse(NOT_BUILT)


@app.get("/{path:path}", include_in_schema=False)
async def serve_spa(path: str):
    """Static assets, else index.html for SPA routes."""
    file_path = _static_file(path)
    if file_path is not None:
        return FileResponse(file_path)
    if path.startswith("api/"):
        return JSONResponse({"detail": "Not found"}, status_code=404)
    if _index_file() is not None:
        return _index_response()
    return JSONResponse(NOT_BUILT, status_code=404)


# At shutdown, how long uvicorn waits for open connections and requests (a
# WebSocket that does not close, a long call) before cancelling them: without
# a bound it could wait forever, and the sessions' teardown that follows
# (lifespan) would be cut off by `cactus-ui --stop` (launcher.STOP_TIMEOUT).
CONNECTIONS_GRACE = 10


def run(host: str = "127.0.0.1", port: int = 8420, ui_port: int = 0) -> None:
    """
    Serve the API on `port` and the Web UI on `ui_port`, 0 being a free port
    chosen now (security.PORTS): both sockets are bound here, so the Web UI's
    address is known before the first request. CACTUS_UI_PORT fixes it, for
    the Vite dev server's proxy.
    """
    import socket

    import uvicorn

    ui_port = ui_port or int(os.environ.get("CACTUS_UI_PORT", "0") or 0)
    sockets = []
    for wanted in (port, ui_port):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, wanted))
        sockets.append(sock)
    PORTS.update(api=port, ui=sockets[1].getsockname()[1])
    server = uvicorn.Server(uvicorn.Config(app, log_level="info", timeout_graceful_shutdown=CONNECTIONS_GRACE))
    server.run(sockets=sockets)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(prog="python -m api.main", description="The Cactus API and Web UI server")
    parser.add_argument("--port", type=int, default=8420, help="API port (the extension and the CLI use it)")
    parser.add_argument("--ui-port", type=int, default=0, help="Web UI port (default: a free one, new every start)")
    options = parser.parse_args()
    run(port=options.port, ui_port=options.ui_port)
