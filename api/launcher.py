"""
Zero-terminal launcher for claude-session UI.

Starts the FastAPI backend in the background (no visible terminal)
and opens the browser to the Web UI.
"""

import argparse
import os
import platform
import signal
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path
from typing import Optional


DEFAULT_PORT = 8420
PID_FILE = Path.home() / ".claude-session" / "api.pid"


def is_port_in_use(port: int) -> bool:
    """Check if a port is already in use."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def get_running_pid() -> Optional[int]:
    """Get the PID of a running server, or None."""
    if not PID_FILE.exists():
        return None
    try:
        pid = int(PID_FILE.read_text().strip())
        # Check if process is alive
        if platform.system() == "Windows":
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x0400, False, pid)  # PROCESS_QUERY_INFORMATION
            if handle:
                kernel32.CloseHandle(handle)
                return pid
        else:
            os.kill(pid, 0)  # Doesn't kill, just checks
            return pid
    except (OSError, ValueError, ProcessLookupError):
        PID_FILE.unlink(missing_ok=True)
        return None


def wait_for_server(port: int, timeout: float = 10.0) -> bool:
    """Wait for the server to become available."""
    start = time.time()
    while time.time() - start < timeout:
        if is_port_in_use(port):
            return True
        time.sleep(0.2)
    return False


def start_server_background(port: int) -> int:
    """
    Start the API server as a background process.
    
    Returns the PID of the background process.
    """
    system = platform.system()
    python = sys.executable
    
    # Ensure PID file directory exists
    PID_FILE.parent.mkdir(parents=True, exist_ok=True)
    
    if system == "Windows":
        # Windows: use CREATE_NO_WINDOW flag
        CREATE_NO_WINDOW = 0x08000000
        DETACHED_PROCESS = 0x00000008
        
        process = subprocess.Popen(
            [python, "-m", "uvicorn", "api.main:app", 
             "--host", "127.0.0.1", "--port", str(port)],
            creationflags=CREATE_NO_WINDOW | DETACHED_PROCESS,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        pid = process.pid
        
    else:
        # Unix: use nohup and setsid
        log_file = PID_FILE.parent / "api.log"
        
        process = subprocess.Popen(
            [python, "-m", "uvicorn", "api.main:app",
             "--host", "127.0.0.1", "--port", str(port)],
            stdout=open(log_file, "w"),
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            preexec_fn=os.setpgrp,
        )
        pid = process.pid
    
    # Save PID
    PID_FILE.write_text(str(pid))
    
    return pid


def stop_server() -> bool:
    """Stop a running server."""
    pid = get_running_pid()
    if pid is None:
        return False
    
    system = platform.system()
    
    try:
        if system == "Windows":
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], 
                         capture_output=True)
        else:
            os.kill(pid, signal.SIGTERM)
            # Give it time to shut down gracefully
            for _ in range(10):
                time.sleep(0.5)
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
            else:
                # Force kill if still running
                os.kill(pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        pass
    
    PID_FILE.unlink(missing_ok=True)
    return True


def create_shortcut(port: int) -> str:
    """
    Create a desktop shortcut/launcher for the UI.
    
    Returns the path to the created shortcut.
    """
    system = platform.system()
    python = sys.executable
    
    if system == "Windows":
        # Create a Windows shortcut (.lnk)
        try:
            import winshell
            from win32com.client import Dispatch
        except ImportError:
            # Fallback: create a .bat file
            desktop = Path.home() / "Desktop"
            bat_path = desktop / "claude-session-ui.bat"
            bat_content = f'''@echo off
start "" pythonw -m api.launcher --port {port}
'''
            bat_path.write_text(bat_content)
            return str(bat_path)
        
        desktop = Path(winshell.desktop())
        shortcut_path = desktop / "claude-session UI.lnk"
        
        shell = Dispatch("WScript.Shell")
        shortcut = shell.CreateShortCut(str(shortcut_path))
        shortcut.Targetpath = "pythonw.exe"
        shortcut.Arguments = f"-m api.launcher --port {port}"
        shortcut.WorkingDirectory = str(Path.home())
        shortcut.Description = "claude-session Web UI"
        shortcut.save()
        
        return str(shortcut_path)
    
    elif system == "Linux":
        # Create a .desktop file
        applications_dir = Path.home() / ".local" / "share" / "applications"
        applications_dir.mkdir(parents=True, exist_ok=True)
        
        desktop_path = applications_dir / "claude-session-ui.desktop"
        desktop_content = f"""[Desktop Entry]
Version=1.0
Type=Application
Name=claude-session UI
Comment=Web UI for claude-session
Exec={python} -m api.launcher --port {port}
Terminal=false
Categories=Development;
StartupNotify=true
"""
        desktop_path.write_text(desktop_content)
        desktop_path.chmod(0o755)
        
        return str(desktop_path)
    
    elif system == "Darwin":
        # macOS: create a simple shell script (full .app would require more work)
        applications_dir = Path.home() / "Applications"
        applications_dir.mkdir(parents=True, exist_ok=True)
        
        script_path = applications_dir / "claude-session-ui"
        script_content = f"""#!/bin/bash
{python} -m api.launcher --port {port}
"""
        script_path.write_text(script_content)
        script_path.chmod(0o755)
        
        return str(script_path)
    
    raise RuntimeError(f"Unsupported platform: {system}")


def main(argv: Optional[list[str]] = None) -> int:
    """Main entry point for the launcher."""
    parser = argparse.ArgumentParser(
        prog="claude-session-ui",
        description="Start the claude-session Web UI (no terminal required).",
    )
    parser.add_argument(
        "--port", "-p",
        type=int,
        default=DEFAULT_PORT,
        help=f"Port to run the server on (default: {DEFAULT_PORT})",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Don't open the browser automatically",
    )
    parser.add_argument(
        "--stop",
        action="store_true",
        help="Stop a running server",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Check if the server is running",
    )
    parser.add_argument(
        "--create-shortcut",
        action="store_true",
        help="Create a desktop shortcut/launcher",
    )
    parser.add_argument(
        "--foreground",
        action="store_true",
        help="Run server in foreground (for debugging)",
    )
    
    args = parser.parse_args(argv)
    
    # Handle commands
    if args.status:
        pid = get_running_pid()
        if pid and is_port_in_use(args.port):
            print(f"Server running (PID {pid}) on http://127.0.0.1:{args.port}")
            return 0
        elif pid:
            print(f"PID file exists ({pid}) but server not responding")
            return 1
        else:
            print("Server not running")
            return 1
    
    if args.stop:
        if stop_server():
            print("Server stopped")
            return 0
        else:
            print("Server was not running")
            return 1
    
    if args.create_shortcut:
        try:
            path = create_shortcut(args.port)
            print(f"Created shortcut: {path}")
            return 0
        except Exception as e:
            print(f"Failed to create shortcut: {e}", file=sys.stderr)
            return 1
    
    # Check if already running
    if is_port_in_use(args.port):
        existing_pid = get_running_pid()
        if existing_pid:
            print(f"Server already running (PID {existing_pid})")
        else:
            print(f"Port {args.port} already in use")
        
        if not args.no_browser:
            webbrowser.open(f"http://127.0.0.1:{args.port}")
        return 0
    
    # Start server
    if args.foreground:
        # Run in foreground for debugging
        from .main import run
        if not args.no_browser:
            # Open browser after a short delay
            import threading
            def open_browser():
                time.sleep(2)
                webbrowser.open(f"http://127.0.0.1:{args.port}")
            threading.Thread(target=open_browser, daemon=True).start()
        run(port=args.port)
        return 0
    
    # Start in background
    print(f"Starting claude-session UI on http://127.0.0.1:{args.port}")
    pid = start_server_background(args.port)
    
    # Wait for server to be ready
    if not wait_for_server(args.port, timeout=15.0):
        print("Warning: Server may not have started correctly", file=sys.stderr)
        return 1
    
    print(f"Server started (PID {pid})")
    
    if not args.no_browser:
        webbrowser.open(f"http://127.0.0.1:{args.port}")
    
    return 0


if __name__ == "__main__":
    sys.exit(main())
