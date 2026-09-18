"""WebSocket handler for real-time events."""

import asyncio
import json
from typing import Optional

from fastapi import WebSocket, WebSocketDisconnect

from .models import WSEvent
from .session_manager import SessionManager


class WebSocketManager:
    """Manages WebSocket connections and broadcasts events."""
    
    def __init__(self):
        self._connections: list[WebSocket] = []
        self._subscriptions: dict[WebSocket, set[str]] = {}  # ws -> session_ids
        self._lock = asyncio.Lock()
    
    async def connect(self, websocket: WebSocket) -> None:
        """Accept a new WebSocket connection."""
        await websocket.accept()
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
        Synchronous broadcast for use from non-async contexts.
        
        Creates a new event loop if needed.
        """
        try:
            loop = asyncio.get_running_loop()
            # Schedule the broadcast on the running loop
            asyncio.create_task(self.broadcast(event))
        except RuntimeError:
            # No running loop - create one
            asyncio.run(self.broadcast(event))
    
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
    manager = get_ws_manager()
    await manager.connect(websocket)
    
    try:
        while True:
            try:
                data = await websocket.receive_text()
                message = json.loads(data)
                
                msg_type = message.get("type")
                session_id = message.get("session_id")
                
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
