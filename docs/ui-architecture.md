# UI Architecture for claude-session

## Overview

This document describes the UI architecture that enables using claude-session without opening a terminal. The architecture provides two independent clients (VS Code Extension and Web UI) that communicate with a shared FastAPI backend.

## Goals

1. **Zero-terminal usage**: Users can start/stop sessions, respond to permission requests, and view reports without ever opening a terminal
2. **CLI preservation**: Existing CLI remains fully functional and unchanged
3. **Core integrity**: No modifications to core logic (session, credentials, permissions, report)
4. **Maximum code reuse**: Shared React library between VS Code WebView and Web UI
5. **Real-time notifications**: Permission requests arrive as native notifications even when UI is not focused
6. **Security**: AWS credentials never exposed via API; agents in sandbox cannot bypass isolation

## Architecture Diagram

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                              CLIENTS                                         │
├─────────────────────────────────────┬───────────────────────────────────────┤
│         VS Code Extension           │            Web UI (Browser)           │
│  ┌─────────────┐ ┌───────────────┐  │  ┌────────────────────────────────┐  │
│  │  TreeView   │ │   WebView     │  │  │     React SPA (standalone)     │  │
│  │  (native)   │ │  (React)      │  │  │     served by backend          │  │
│  └─────────────┘ └───────────────┘  │  └────────────────────────────────┘  │
│         │               │           │              │                        │
│         └───────┬───────┘           │              │                        │
│                 │                   │              │                        │
│    VS Code Notification API         │    Browser Notification API           │
└─────────────────┼───────────────────┴──────────────┼────────────────────────┘
                  │                                  │
                  │         HTTP REST + WebSocket    │
                  └──────────────┬───────────────────┘
                                 │
┌────────────────────────────────┼────────────────────────────────────────────┐
│                         BACKEND (FastAPI)                                   │
│                                │                                            │
│  ┌─────────────────────────────┴─────────────────────────────────────────┐  │
│  │                         API Layer                                      │  │
│  │  ┌────────────┐ ┌────────────┐ ┌────────────┐ ┌────────────────────┐  │  │
│  │  │ /sessions  │ │ /reports   │ │ /config    │ │ /ws (WebSocket)    │  │  │
│  │  └────────────┘ └────────────┘ └────────────┘ └────────────────────┘  │  │
│  └───────────────────────────────────────────────────────────────────────┘  │
│                                 │                                           │
│  ┌──────────────────────────────┴────────────────────────────────────────┐  │
│  │                      Session Manager                                   │  │
│  │  - Wraps core Session class                                           │  │
│  │  - Manages background session processes                               │  │
│  │  - Polls permission requests                                          │  │
│  │  - Broadcasts events via WebSocket                                    │  │
│  └───────────────────────────────────────────────────────────────────────┘  │
│                                 │                                           │
│  ┌──────────────────────────────┴────────────────────────────────────────┐  │
│  │                    Serves Static Web UI                                │  │
│  │                    (React build artifacts)                             │  │
│  └───────────────────────────────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────────────────────────────┘
                                 │
                                 │ imports
                                 ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│                         CORE (unchanged)                                    │
│                                                                             │
│  ┌────────────┐ ┌────────────┐ ┌────────────┐ ┌────────────┐ ┌──────────┐  │
│  │  session   │ │credentials │ │permissions │ │   report   │ │  config  │  │
│  └────────────┘ └────────────┘ └────────────┘ └────────────┘ └──────────┘  │
└─────────────────────────────────────────────────────────────────────────────┘
```

## Directory Structure

```
claude-session/
├── claude_session/           # Existing core (unchanged)
│   ├── cli.py
│   ├── session.py
│   ├── permissions.py
│   ├── credentials.py
│   ├── config.py
│   ├── report.py
│   └── ...
├── api/                      # NEW: FastAPI backend
│   ├── __init__.py
│   ├── main.py              # FastAPI app, mounts static files
│   ├── routes/
│   │   ├── __init__.py
│   │   ├── sessions.py      # Session CRUD
│   │   ├── reports.py       # Report generation/viewing
│   │   └── config.py        # Config read/write
│   ├── websocket.py         # WebSocket handler
│   ├── session_manager.py   # Background session orchestration
│   ├── models.py            # Pydantic models
│   └── launcher.py          # Zero-terminal launcher
├── ui/                       # NEW: Frontend code
│   ├── shared/              # Shared React components
│   │   ├── package.json
│   │   ├── src/
│   │   │   ├── components/
│   │   │   │   ├── SessionList.tsx
│   │   │   │   ├── SessionCard.tsx
│   │   │   │   ├── PermissionRequest.tsx
│   │   │   │   ├── ReportViewer.tsx
│   │   │   │   └── ConfigEditor.tsx
│   │   │   ├── hooks/
│   │   │   │   ├── useWebSocket.ts
│   │   │   │   └── useNotifications.ts
│   │   │   └── types/
│   │   │       └── index.ts
│   │   └── tsconfig.json
│   ├── web/                 # Standalone web app
│   │   ├── package.json
│   │   ├── src/
│   │   │   ├── App.tsx
│   │   │   ├── main.tsx
│   │   │   └── pages/
│   │   ├── index.html
│   │   └── vite.config.ts
│   └── vscode-extension/    # VS Code extension
│       ├── package.json
│       ├── src/
│       │   ├── extension.ts
│       │   ├── SessionTreeProvider.ts
│       │   ├── WebViewProvider.ts
│       │   └── NotificationHandler.ts
│       └── tsconfig.json
└── pyproject.toml           # Updated with new deps & entry points
```

## API Endpoints

### REST API

All endpoints require the backend to be running locally. No authentication (localhost only).

#### Sessions

```
GET    /api/sessions              # List all sessions (active + recent)
POST   /api/sessions              # Start a new session
GET    /api/sessions/{id}         # Get session details
DELETE /api/sessions/{id}         # Stop a session
GET    /api/sessions/{id}/status  # Get session status and credential expiry
```

#### Permission Requests

```
GET    /api/sessions/{id}/permissions           # List pending permission requests
POST   /api/sessions/{id}/permissions/{req_id}  # Respond to a permission request
       Body: { "action": "approve" | "deny" | "always", "edited_statements": [...] }
```

#### Reports

```
GET    /api/reports               # List available reports
GET    /api/reports/{session_id}  # Get report content
POST   /api/reports/{session_id}  # Generate report for a session
```

#### Config

```
GET    /api/config                # Get current config
PUT    /api/config                # Update config (writes YAML file)
GET    /api/config/profiles       # List available AWS profiles
```

#### Health & Static

```
GET    /api/health                # Health check
GET    /                          # Web UI (index.html)
GET    /assets/*                  # Static assets
```

### WebSocket

```
WS /api/ws
```

Events (server → client):
```json
{"type": "session_started", "session_id": "claude-xxx", "workspace": "/path"}
{"type": "session_stopped", "session_id": "claude-xxx"}
{"type": "permission_request", "session_id": "claude-xxx", "request": {...}}
{"type": "permission_responded", "session_id": "claude-xxx", "request_id": "1", "by": "other_client"}
{"type": "credentials_renewed", "session_id": "claude-xxx", "expires_at": "..."}
{"type": "session_error", "session_id": "claude-xxx", "error": "..."}
```

Commands (client → server):
```json
{"type": "subscribe", "session_id": "claude-xxx"}  # Subscribe to specific session
{"type": "unsubscribe", "session_id": "claude-xxx"}
```

## Security Considerations

### AWS Credentials Protection

- Credentials are **never** exposed via API
- API only returns credential status: `{"status": "active", "expires_in_seconds": 1200}` or `{"status": "expired", "error": "SSO session expired"}`
- Credential rotation happens in the backend process, not via API calls

### Permission Request Handling

- Permission requests are **critical security events**
- First client to respond wins; other clients see `permission_responded` event
- Response requires explicit user action (button click)
- **Agents in sandbox cannot respond to permissions** - the API only accepts responses from authenticated UI clients, not from within containers

### Localhost-Only Binding

- Backend binds to `127.0.0.1` only by default
- No authentication needed for localhost (implicit trust)
- Optional: bind to other addresses with explicit warning

### Agent Isolation

The UI architecture must not create any path for a sandboxed agent to:
1. Respond to its own permission requests
2. Access credentials directly
3. Control the session that contains it

This is enforced by:
- Backend runs on the **host**, outside any container
- Containers have no network access to localhost (Docker network isolation)
- Permission request responses require the request to be displayed and acknowledged

## Session Manager

The `SessionManager` class wraps the core `Session` class and adds:

1. **Background execution**: Sessions run as background threads/processes
2. **Event broadcasting**: Changes are pushed to WebSocket clients
3. **Request polling**: Periodically checks `requests/` directory for new permission requests
4. **Multi-session support**: Can manage multiple sessions simultaneously

```python
class SessionManager:
    def __init__(self, layout: Layout):
        self._sessions: dict[str, ManagedSession] = {}
        self._websocket_manager = WebSocketManager()
    
    async def start_session(self, workspace: str, config: Config) -> str:
        # Returns session_id
        ...
    
    async def stop_session(self, session_id: str) -> None:
        ...
    
    async def respond_to_permission(
        self, session_id: str, request_id: str, 
        action: str, edited_statements: list | None
    ) -> None:
        # Writes response file, broadcasts event
        ...
```

## Notifications

### VS Code Extension

Uses VS Code's native notification API:
```typescript
vscode.window.showInformationMessage(
    `Permission request from session ${sessionId}`,
    'View', 'Approve', 'Deny'
).then(action => { ... });
```

### Web UI

Uses the browser Notification API:
```typescript
if (Notification.permission === 'granted') {
    new Notification('claude-session: Permission Request', {
        body: request.reason,
        requireInteraction: true,
        actions: [
            { action: 'approve', title: 'Approve' },
            { action: 'deny', title: 'Deny' }
        ]
    });
}
```

## Zero-Terminal Launcher

### Command

```bash
claude-session-ui [--port PORT] [--no-browser]
```

This command:
1. Starts the FastAPI backend in background (no visible terminal)
2. Opens the default browser to `http://localhost:PORT`
3. Creates a system tray icon (optional, platform-dependent)

### Cross-Platform Implementation

#### Windows + WSL (Priority)

```python
def launch_windows():
    # Use pythonw.exe or CREATE_NO_WINDOW flag
    import subprocess
    import sys
    
    # Start backend without window
    subprocess.Popen(
        [sys.executable, "-m", "api.main"],
        creationflags=subprocess.CREATE_NO_WINDOW,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    
    # Open browser
    import webbrowser
    webbrowser.open(f"http://localhost:{port}")
```

#### Linux

```python
def launch_linux():
    import subprocess
    import os
    
    # Use nohup or systemd user service
    subprocess.Popen(
        ["nohup", sys.executable, "-m", "api.main"],
        stdout=open(os.devnull, 'w'),
        stderr=open(os.devnull, 'w'),
        preexec_fn=os.setpgrp,
    )
```

#### macOS

```python
def launch_macos():
    # Similar to Linux, or use launchd
    ...
```

### Desktop Shortcut Generation

```bash
claude-session-ui --create-shortcut
```

Creates:
- **Windows**: `.lnk` file on Desktop or Start Menu
- **Linux**: `.desktop` file in `~/.local/share/applications/`
- **macOS**: `.app` bundle or alias

## Implementation Notes

### Phase 1: Backend API

1. Create `api/` directory structure
2. Implement REST endpoints wrapping core functions
3. Add WebSocket for real-time events
4. Test with curl/httpie

### Phase 2: Shared UI Components

1. Set up React project with TypeScript
2. Implement core components (SessionList, PermissionRequest, etc.)
3. Implement WebSocket hook
4. Build as library for consumption by both clients

### Phase 3: Web UI

1. Create Vite project using shared components
2. Implement routing and pages
3. Add browser notification support
4. Build static files served by backend

### Phase 4: VS Code Extension

1. Create extension project
2. Implement TreeView for session navigation
3. Implement WebView using shared components
4. Add native notification handling

### Phase 5: Launcher

1. Implement cross-platform launcher
2. Add shortcut generation
3. Test on Windows+WSL, Linux, macOS

## Dependencies

### Python (Backend)

```toml
[project.optional-dependencies]
ui = [
    "fastapi>=0.109.0",
    "uvicorn[standard]>=0.27.0",
    "websockets>=12.0",
    "pydantic>=2.0",
]
```

### Node.js (Frontend)

Shared:
- React 18
- TypeScript 5
- Vite (build tool)

Web UI:
- React Router
- TailwindCSS (minimal styling)

VS Code Extension:
- @vscode/webview-ui-toolkit
- vscode (extension API)

## Entry Points

```toml
[project.scripts]
claude-session = "claude_session.cli:main"  # Existing CLI (unchanged)
claude-session-api = "api.main:run"          # Start API server
claude-session-ui = "api.launcher:main"      # Zero-terminal launcher
```
