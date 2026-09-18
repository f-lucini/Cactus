"""
FastAPI application for claude-session UI.

This is the main entry point for the API server. It mounts all routes
and serves the static Web UI files.
"""

import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse

from .models import HealthResponse
from .routes import config, reports, sessions
from .session_manager import get_session_manager
from .websocket import get_ws_manager, setup_session_manager_events, websocket_endpoint


# Version from package
try:
    from claude_session import __version__
except ImportError:
    __version__ = "0.0.0"


# Static files directory (built Web UI)
STATIC_DIR = Path(__file__).parent.parent / "ui" / "web" / "dist"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Application lifespan: startup and shutdown hooks."""
    # Startup
    session_manager = get_session_manager()
    setup_session_manager_events(session_manager)
    await session_manager.start_polling()
    
    yield
    
    # Shutdown
    await session_manager.stop_polling()


app = FastAPI(
    title="claude-session API",
    description="API for managing claude-session sessions, permissions, and reports.",
    version=__version__,
    lifespan=lifespan,
    docs_url="/api/docs",
    redoc_url="/api/redoc",
    openapi_url="/api/openapi.json",
)


# CORS - only allow same-origin and specific localhost dev ports
# The API only binds to 127.0.0.1, so external access is blocked at network level
# CORS here guards against malicious websites making requests to localhost
ALLOWED_ORIGINS = [
    "http://localhost:8420",
    "http://127.0.0.1:8420",
    "http://localhost:3000",  # Vite dev server
    "http://localhost:5173",  # Vite default
    "http://127.0.0.1:3000",
    "http://127.0.0.1:5173",
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=False,  # No cookies/auth headers needed
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Content-Type"],
)


# API routes
app.include_router(sessions.router, prefix="/api")
app.include_router(reports.router, prefix="/api")
app.include_router(config.router, prefix="/api")


@app.get("/api/health", response_model=HealthResponse, tags=["health"])
async def health_check() -> HealthResponse:
    """Health check endpoint."""
    manager = get_session_manager()
    return HealthResponse(
        status="ok",
        version=__version__,
        sessions_active=manager.get_active_count(),
    )


@app.websocket("/api/ws")
async def ws_endpoint(websocket: WebSocket) -> None:
    """WebSocket endpoint for real-time events."""
    await websocket_endpoint(websocket)


# Serve static Web UI files
if STATIC_DIR.exists():
    app.mount("/assets", StaticFiles(directory=STATIC_DIR / "assets"), name="assets")
    
    @app.get("/")
    async def serve_index():
        """Serve the main Web UI page."""
        index_path = STATIC_DIR / "index.html"
        if index_path.exists():
            return FileResponse(index_path)
        return JSONResponse(
            {"error": "Web UI not built. Run: cd ui/web && npm run build"},
            status_code=503,
        )
    
    # Catch-all for SPA routing
    @app.get("/{path:path}")
    async def serve_spa(path: str):
        """Serve SPA routes (falls back to index.html)."""
        # Security: reject path traversal attempts
        if ".." in path or path.startswith("/"):
            return JSONResponse({"error": "Invalid path"}, status_code=400)
        
        # Normalize and validate path stays within STATIC_DIR
        try:
            file_path = (STATIC_DIR / path).resolve()
            if not str(file_path).startswith(str(STATIC_DIR.resolve())):
                return JSONResponse({"error": "Invalid path"}, status_code=400)
        except (ValueError, OSError):
            return JSONResponse({"error": "Invalid path"}, status_code=400)
        
        # Check if it's a static file
        if file_path.exists() and file_path.is_file():
            return FileResponse(file_path)
        
        # Fall back to index.html for SPA routing
        index_path = STATIC_DIR / "index.html"
        if index_path.exists():
            return FileResponse(index_path)
        
        return JSONResponse({"error": "Not found"}, status_code=404)
else:
    @app.get("/")
    async def no_ui():
        """Placeholder when Web UI is not built."""
        return JSONResponse({
            "message": "claude-session API is running",
            "web_ui": "not built",
            "docs": "/api/docs",
            "health": "/api/health",
        })


def run(host: str = "127.0.0.1", port: int = 8420, reload: bool = False) -> None:
    """Run the API server."""
    import uvicorn
    
    uvicorn.run(
        "api.main:app",
        host=host,
        port=port,
        reload=reload,
        log_level="info",
    )


if __name__ == "__main__":
    run()
