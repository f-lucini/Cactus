"""Command-line interface for claude-session."""

import argparse
import sys
from pathlib import Path
from typing import Optional

from .config import Config, DEFAULT_CONFIG_PATH
from .session import Session


def main() -> int:
    """Main entry point for the CLI."""
    parser = argparse.ArgumentParser(
        prog="claude-session",
        description="Run Claude Code in a devcontainer with temporary AWS credentials.",
    )
    
    subparsers = parser.add_subparsers(dest="command", required=True)
    
    # start command
    start_parser = subparsers.add_parser(
        "start",
        help="Start a new session",
    )
    start_parser.add_argument(
        "workspace",
        type=str,
        help="Path to the workspace directory",
    )
    start_parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help=f"Path to config file (default: {DEFAULT_CONFIG_PATH})",
    )
    start_parser.add_argument(
        "--profile",
        type=str,
        default=None,
        help="AWS profile to use (overrides config file)",
    )
    start_parser.add_argument(
        "--role",
        type=str,
        default=None,
        help="IAM role name to assume (overrides config file)",
    )
    start_parser.add_argument(
        "--region",
        type=str,
        default=None,
        help="AWS region (overrides config file)",
    )
    start_parser.add_argument(
        "--task",
        type=str,
        default=None,
        help="Description of the task for this session",
    )
    
    # stop command
    stop_parser = subparsers.add_parser(
        "stop",
        help="Stop an active session (typically use Ctrl+C instead)",
    )
    stop_parser.add_argument(
        "--session-id",
        type=str,
        help="Session ID to stop (if not the current foreground session)",
    )
    
    args = parser.parse_args()
    
    if args.command == "start":
        return cmd_start(args)
    elif args.command == "stop":
        return cmd_stop(args)
    
    return 1


def cmd_start(args) -> int:
    """Handle the start command."""
    # Validate workspace path
    workspace = Path(args.workspace).resolve()
    if not workspace.exists():
        print(f"Error: Workspace path does not exist: {workspace}")
        return 1
    if not workspace.is_dir():
        print(f"Error: Workspace path is not a directory: {workspace}")
        return 1
    
    # Check for devcontainer.json
    devcontainer_path = workspace / ".devcontainer" / "devcontainer.json"
    if not devcontainer_path.exists():
        print(f"Warning: No .devcontainer/devcontainer.json found in {workspace}")
        print("You may need to create one. See docs/SETUP.md for instructions.")
    
    # Load config
    cli_overrides = {
        "source_profile": args.profile,
        "role_name": args.role,
        "region": args.region,
    }
    
    try:
        config = Config.load(
            config_path=args.config,
            cli_overrides=cli_overrides,
        )
    except Exception as e:
        print(f"Error loading config: {e}")
        return 1
    
    # Create and start session
    session = Session(
        config=config,
        workspace_path=str(workspace),
        task_description=args.task,
    )
    
    try:
        session.start()
    except SystemExit:
        raise
    except KeyboardInterrupt:
        session.stop()
    except Exception as e:
        print(f"Error: {e}")
        session.stop()
        return 1
    
    return 0


def cmd_stop(args) -> int:
    """Handle the stop command."""
    print("Use Ctrl+C in the session terminal to stop an active session.")
    print("Or specify --session-id to stop a specific session (not implemented yet).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
