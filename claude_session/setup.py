"""Auto-setup: create missing directories and the devcontainer configuration."""

from pathlib import Path
from typing import Optional

from .devcontainer import generate_workspace_hash, write_devcontainer_json


def ensure_claude_session_dirs() -> dict[str, Path]:
    """
    Ensure all required directories exist in ~/.claude-session/.

    Returns:
        Dictionary with paths: base, active, active_aws, sessions, claude_auth, workspaces.
    """
    base = Path.home() / ".claude-session"
    active = base / "active"
    active_aws = active / "aws"
    sessions = base / "sessions"
    claude_auth = base / "claude-auth"
    workspaces = base / "workspaces"

    for d in [base, active, active_aws, sessions, claude_auth, workspaces]:
        d.mkdir(parents=True, exist_ok=True)
        # Credentials and login tokens live here; keep them to the owner.
        try:
            d.chmod(0o700)
        except (OSError, NotImplementedError):
            pass

    return {
        "base": base,
        "active": active,
        "active_aws": active_aws,
        "sessions": sessions,
        "claude_auth": claude_auth,
        "workspaces": workspaces,
    }


def setup_devcontainer(workspace_path: Path, force: bool = False) -> bool:
    """
    Create .devcontainer/devcontainer.json in the workspace if it doesn't exist.

    The content comes from the same generator `claude-session start` uses, so
    there is only one definition of what the container may see.

    Args:
        workspace_path: Path to the workspace directory.
        force: If True, overwrite existing devcontainer.json.

    Returns:
        True if devcontainer was created, False if it already existed.

    Raises:
        WorkspaceSafetyError: If .devcontainer or devcontainer.json is a symlink.
    """
    devcontainer_file = workspace_path / ".devcontainer" / "devcontainer.json"

    if devcontainer_file.exists() and not force:
        return False

    workspace_hash = generate_workspace_hash(str(Path(workspace_path).resolve()))
    # No network here: `claude-session start` regenerates the file and pins the
    # container to its own network once Docker is known to be reachable.
    write_devcontainer_json(workspace_path, workspace_hash, network=None)

    return True


def run_setup(workspace_path: Optional[Path] = None) -> None:
    """
    Run full setup: create directories and optionally set up workspace.

    Args:
        workspace_path: If provided, also set up devcontainer in the workspace.
    """
    print("Setting up claude-session directories...")

    dirs = ensure_claude_session_dirs()
    print(f"  Base directory: {dirs['base']}")
    print(f"  Claude auth:    {dirs['claude_auth']}")
    print(f"  Workspaces:     {dirs['workspaces']}")
    print(f"  Sessions:       {dirs['sessions']}")

    if workspace_path:
        if setup_devcontainer(workspace_path):
            print(f"  Created: {workspace_path / '.devcontainer' / 'devcontainer.json'}")
        else:
            print(f"  Exists:  {workspace_path / '.devcontainer' / 'devcontainer.json'}")

    print("\nSetup complete!")
    print("\nNote: devcontainer.json is regenerated on each 'claude-session start'")
    print("with workspace-specific Claude data isolation.")
