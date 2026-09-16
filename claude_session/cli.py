"""Command-line interface for claude-session."""

import sys
from pathlib import Path
from typing import Optional

from .config import Config, DEFAULT_CONFIG_PATH
from .devcontainer import WorkspaceSafetyError
from .session import Session
from .setup import ensure_claude_session_dirs, run_setup


def main() -> int:
    """Main entry point for the CLI."""
    import argparse
    
    # Check if first arg looks like a path (not a subcommand)
    # This allows: claude-session ~/my-project
    args_list = sys.argv[1:]
    
    # If first arg exists and is not a known subcommand and not a flag
    if args_list and not args_list[0].startswith('-') and args_list[0] not in ('start', 'setup', 'stop', 'help', '--help', '-h'):
        # Treat as implicit start command
        args_list = ['start'] + args_list
    
    parser = argparse.ArgumentParser(
        prog="claude-session",
        description="Run Claude Code in a devcontainer with temporary AWS credentials.",
        epilog="Examples:\n"
               "  claude-session ~/my-project          Start session (shorthand)\n"
               "  claude-session start ~/my-project    Start session (explicit)\n"
               "  claude-session setup                 Setup directories only\n",
        formatter_class=argparse.RawDescriptionHelpFormatter,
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
        "--config", "-c",
        type=Path,
        default=None,
        help=f"Path to config file (default: {DEFAULT_CONFIG_PATH})",
    )
    start_parser.add_argument(
        "--profile", "-p",
        type=str,
        default=None,
        help="AWS profile to use (overrides config file)",
    )
    start_parser.add_argument(
        "--role", "-r",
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
        "--task", "-t",
        type=str,
        default=None,
        help="Description of the task for this session",
    )
    
    # setup command
    setup_parser = subparsers.add_parser(
        "setup",
        help="Set up claude-session directories and optionally a workspace",
    )
    setup_parser.add_argument(
        "workspace",
        type=str,
        nargs="?",
        default=None,
        help="Path to workspace to set up (optional)",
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
    
    args = parser.parse_args(args_list)
    
    if args.command == "start":
        return cmd_start(args)
    elif args.command == "setup":
        return cmd_setup(args)
    elif args.command == "stop":
        return cmd_stop(args)
    
    return 1


def cmd_start(args) -> int:
    """Handle the start command."""
    # Validate workspace path
    workspace = Path(args.workspace).expanduser().resolve()
    
    if not workspace.exists():
        # Ask user if they want to create it
        print(f"Workspace path does not exist: {workspace}")
        try:
            response = input("Create directory? [y/N] ").strip().lower()
            if response in ("y", "yes"):
                workspace.mkdir(parents=True, exist_ok=True)
                print(f"Created: {workspace}")
            else:
                print("Aborted.")
                return 1
        except (KeyboardInterrupt, EOFError):
            print("\nAborted.")
            return 1
    
    if not workspace.is_dir():
        print(f"Error: Workspace path is not a directory: {workspace}")
        return 1
    
    # Ensure claude-session directories exist
    ensure_claude_session_dirs()
    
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


def cmd_setup(args) -> int:
    """Handle the setup command."""
    workspace = Path(args.workspace).expanduser().resolve() if args.workspace else None
    
    if workspace and not workspace.exists():
        # Ask user if they want to create it
        print(f"Workspace path does not exist: {workspace}")
        try:
            response = input("Create directory? [y/N] ").strip().lower()
            if response in ("y", "yes"):
                workspace.mkdir(parents=True, exist_ok=True)
                print(f"Created: {workspace}")
            else:
                print("Aborted.")
                return 1
        except (KeyboardInterrupt, EOFError):
            print("\nAborted.")
            return 1
    
    try:
        run_setup(workspace)
    except WorkspaceSafetyError as e:
        print(f"Error: {e}")
        return 1

    return 0


def cmd_stop(args) -> int:
    """Handle the stop command."""
    print("Use Ctrl+C in the session terminal to stop an active session.")
    print("Or specify --session-id to stop a specific session (not implemented yet).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
