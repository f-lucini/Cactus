"""Auto-setup: create missing directories and copy devcontainer template."""

import shutil
from pathlib import Path
from typing import Optional

# devcontainer.json template content
DEVCONTAINER_JSON = '''{
  "name": "Claude Code Session",
  "image": "mcr.microsoft.com/devcontainers/base:ubuntu",
  "customizations": {
    "vscode": {
      "extensions": [
        "anthropics.claude-code"
      ]
    }
  },
  "mounts": [
    {
      "source": "${localEnv:HOME}/.claude-session/active/aws",
      "target": "/run/claude-session/aws",
      "type": "bind"
    },
    {
      "source": "${localEnv:HOME}/.claude-session/claude-config",
      "target": "/home/vscode/.claude",
      "type": "bind"
    },
    {
      "source": "${localWorkspaceFolder}/.devcontainer",
      "target": "/workspace/.devcontainer",
      "type": "bind",
      "consistency": "cached"
    }
  ],
  "containerEnv": {
    "AWS_CONFIG_FILE": "/run/claude-session/aws/config",
    "AWS_SHARED_CREDENTIALS_FILE": "/dev/null",
    "AWS_SDK_LOAD_CONFIG": "1",
    "AWS_EC2_METADATA_DISABLED": "true",
    "CLAUDE_CONFIG_DIR": "/home/vscode/.claude"
  },
  "postCreateCommand": "sudo chattr +i /workspace/.devcontainer/devcontainer.json 2>/dev/null || sudo chmod 444 /workspace/.devcontainer/devcontainer.json; curl -fsSL 'https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip' -o '/tmp/awscliv2.zip' && unzip -q /tmp/awscliv2.zip -d /tmp && sudo /tmp/aws/install && rm -rf /tmp/aws /tmp/awscliv2.zip || echo 'Note: AWS CLI install requires network access'"
}
'''


def ensure_claude_session_dirs() -> dict[str, Path]:
    """
    Ensure all required directories exist in ~/.claude-session/.
    
    Returns:
        Dictionary with paths: base, active, active_aws, sessions, claude_config.
    """
    base = Path.home() / ".claude-session"
    active = base / "active"
    active_aws = active / "aws"
    sessions = base / "sessions"
    claude_config = base / "claude-config"
    
    for d in [base, active, active_aws, sessions, claude_config]:
        d.mkdir(parents=True, exist_ok=True)
    
    return {
        "base": base,
        "active": active,
        "active_aws": active_aws,
        "sessions": sessions,
        "claude_config": claude_config,
    }


def setup_devcontainer(workspace_path: Path, force: bool = False) -> bool:
    """
    Create .devcontainer/devcontainer.json in the workspace if it doesn't exist.
    
    Args:
        workspace_path: Path to the workspace directory.
        force: If True, overwrite existing devcontainer.json.
        
    Returns:
        True if devcontainer was created, False if it already existed.
    """
    devcontainer_dir = workspace_path / ".devcontainer"
    devcontainer_file = devcontainer_dir / "devcontainer.json"
    
    if devcontainer_file.exists() and not force:
        return False
    
    devcontainer_dir.mkdir(parents=True, exist_ok=True)
    devcontainer_file.write_text(DEVCONTAINER_JSON)
    
    return True


def run_setup(workspace_path: Optional[Path] = None) -> None:
    """
    Run full setup: create directories and optionally set up workspace.
    
    Args:
        workspace_path: If provided, also set up devcontainer in the workspace.
    """
    print("Setting up claude-session directories...")
    
    dirs = ensure_claude_session_dirs()
    print(f"  Created: {dirs['base']}")
    print(f"  Created: {dirs['claude_config']}")
    
    if workspace_path:
        if setup_devcontainer(workspace_path):
            print(f"  Created: {workspace_path / '.devcontainer' / 'devcontainer.json'}")
        else:
            print(f"  Exists:  {workspace_path / '.devcontainer' / 'devcontainer.json'}")
    
    print("\nSetup complete!")
