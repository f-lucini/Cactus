"""WebSocket handler for real-time events."""

import asyncio
import json
from typing import Optional

from fastapi import WebSocket, WebSocketDisconnect

from .auth import WS_PROTOCOL
from .models import WSEvent
from .security import is_allowed_origin
from .session_manager import SessionManager


class WebSocketManager:
    """Manages WebSocket connections and broadcasts events."""

    def __init__(self):
        self._connections: list[WebSocket] = []
        self._subscriptions: dict[WebSocket, set[str]] = {}  # ws -> session_ids
        self._lock = asyncio.Lock()
        # The loop that owns the connections; set at startup (see main.lifespan).
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Remember the server's event loop so other threads can broadcast into it."""
        self._loop = loop
    
    async def connect(self, websocket: WebSocket) -> None:
        """
        Accept a new WebSocket connection. A browser sends the token as a
        subprotocol (auth.py) and fails the handshake unless the server picks
        one of those it offered: the plain `cactus` one, never the token.
        """
        offered = [p.strip() for p in websocket.headers.get("sec-websocket-protocol", "").split(",")]
        await websocket.accept(subprotocol=WS_PROTOCOL if WS_PROTOCOL in offered else None)
        async with self._lock:
            self._connections.append(websocket)
            self._subscriptions[websocket] = set()
    
    async def disconnect(self, websocket: WebSocket) -> None:
        """Remove a WebSocket connection."""
        async with self._lock:
            if websocket in self._connections:
                self._connections.remove(websocket)
            self._subscriptions.pop(websocket, None)
    
    async def subscribe(self, websocket: WebSocket, session_id: str) -> None:
        """Subscribe a connection to a specific session's events."""
        async with self._lock:
            if websocket in self._subscriptions:
                self._subscriptions[websocket].add(session_id)
    
    async def unsubscribe(self, websocket: WebSocket, session_id: str) -> None:
        """Unsubscribe a connection from a session's events."""
        async with self._lock:
            if websocket in self._subscriptions:
                self._subscriptions[websocket].discard(session_id)
    
    async def broadcast(self, event: WSEvent) -> None:
        """Send an event to all subscribed connections."""
        message = event.model_dump_json()
        
        async with self._lock:
            to_remove = []
            
            for ws in self._connections:
                # Check if subscribed to this session or to all sessions
                subscriptions = self._subscriptions.get(ws, set())
                if not subscriptions or event.session_id in subscriptions:
                    try:
                        await ws.send_text(message)
                    except Exception:
                        to_remove.append(ws)
            
            for ws in to_remove:
                self._connections.remove(ws)
                self._subscriptions.pop(ws, None)
    
    def sync_broadcast(self, event: WSEvent) -> None:
        """
        Broadcast from any thread.

        Session threads (start/stop/error events) are not on the event loop;
        the coroutine is handed to the server's loop rather than run on a
        throwaway one, which could not touch these connections.
        """
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            loop.create_task(self.broadcast(event))
        else:
            asyncio.run_coroutine_threadsafe(self.broadcast(event), loop)
    
    @property
    def connection_count(self) -> int:
        """Number of active connections."""
        return len(self._connections)


# Singleton instance
_ws_manager: Optional[WebSocketManager] = None


def get_ws_manager() -> WebSocketManager:
    """Get or create the singleton WebSocketManager."""
    global _ws_manager
    if _ws_manager is None:
        _ws_manager = WebSocketManager()
    return _ws_manager


async def websocket_endpoint(websocket: WebSocket) -> None:
    """
    WebSocket endpoint handler.
    
    Protocol:
    - Server sends: {"type": "...", "session_id": "...", "data": {...}}
    - Client sends: {"type": "subscribe", "session_id": "..."} or {"type": "unsubscribe", ...}
    """
    # WebSockets are not covered by CORS: a foreign page could otherwise read
    # every permission request (session ids included). Belt and braces with
    # OriginGuardMiddleware, in case the endpoint is mounted elsewhere.
    if not is_allowed_origin(websocket.headers.get("origin"), websocket.headers.get("host")):
        await websocket.close(code=1008)
        return

    manager = get_ws_manager()
    await manager.connect(websocket)

    try:
        while True:
            try:
                data = await websocket.receive_text()
                message = json.loads(data)
                if not isinstance(message, dict):
                    raise json.JSONDecodeError("expected an object", data, 0)

                msg_type = message.get("type")
                session_id = message.get("session_id")
                if session_id is not None and not isinstance(session_id, str):
                    session_id = None
                
                if msg_type == "subscribe" and session_id:
                    await manager.subscribe(websocket, session_id)
                    await websocket.send_json({
                        "type": "subscribed",
                        "session_id": session_id,
                    })
                    
                elif msg_type == "unsubscribe" and session_id:
                    await manager.unsubscribe(websocket, session_id)
                    await websocket.send_json({
                        "type": "unsubscribed",
                        "session_id": session_id,
                    })
                    
                elif msg_type == "ping":
                    await websocket.send_json({"type": "pong"})
                    
            except json.JSONDecodeError:
                await websocket.send_json({
                    "type": "error",
                    "message": "Invalid JSON",
                })
                
    except WebSocketDisconnect:
        pass
    finally:
        await manager.disconnect(websocket)


def setup_session_manager_events(session_manager: SessionManager) -> None:
    """Connect SessionManager events to WebSocket broadcasts."""
    ws_manager = get_ws_manager()
    
    def on_event(event: WSEvent) -> None:
        ws_manager.sync_broadcast(event)
    
    session_manager.add_event_callback(on_event)
