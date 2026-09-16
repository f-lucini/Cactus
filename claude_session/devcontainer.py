"""
Devcontainer configuration and Docker helpers.

Single source of truth for what the container can see. Everything in ~/.claude is
per-workspace; the only thing shared between sessions is the Claude login token,
which is reached through one symlink into a dedicated mount.
"""

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Optional


CLAUDE_HOME = "/home/vscode/.claude"
AWS_MOUNT = "/run/claude-session/aws"
AUTH_MOUNT = "/run/claude-session/claude-auth"
CREDENTIALS_FILE = ".credentials.json"

# Timeout for every docker CLI call we make.
DOCKER_TIMEOUT = 30


class WorkspaceSafetyError(Exception):
    """Raised when a workspace path we must write to cannot be trusted."""


def generate_workspace_hash(workspace_path: str) -> str:
    """
    Generate a stable hash for a workspace path.

    Args:
        workspace_path: Absolute path to workspace.

    Returns:
        12-character hex hash.
    """
    return hashlib.sha256(workspace_path.encode()).hexdigest()[:12]


def generate_devcontainer_json(
    workspace_path: Path,
    workspace_hash: str,
    network: Optional[str] = None,
) -> dict:
    """
    Build the devcontainer configuration for a workspace.

    Args:
        workspace_path: Path to the workspace directory.
        workspace_hash: Hash of the workspace path, used to isolate Claude data.
        network: Docker network to attach the container to. When None, the
            container falls back to Docker's default bridge.

    Returns:
        Dictionary with devcontainer configuration.
    """
    git_dir = workspace_path / ".git"

    mounts = [
        # AWS session credentials, read-only: the container must not rewrite them.
        f"source=${{localEnv:HOME}}/.claude-session/active/aws,target={AWS_MOUNT},type=bind,readonly",
        # The whole Claude home is per-workspace: history, IDE lock files (which
        # carry the IDE websocket auth token), MCP config, agents and hooks all
        # stay inside this one directory and are invisible to other sessions.
        f"source=${{localEnv:HOME}}/.claude-session/workspaces/{workspace_hash}/claude-data,target={CLAUDE_HOME},type=bind",
        # Shared across sessions on purpose, so you log in to Claude once. It
        # holds the login token and nothing else.
        f"source=${{localEnv:HOME}}/.claude-session/claude-auth,target={AUTH_MOUNT},type=bind",
        # The container generates its own confinement rules; it must not edit them.
        "source=${localWorkspaceFolder}/.devcontainer,target=/workspaces/${localWorkspaceFolderBasename}/.devcontainer,type=bind,readonly",
    ]

    # Git hooks and config are executed by the *host* when you later run git here.
    if (git_dir / "hooks").exists():
        mounts.append(
            "source=${localWorkspaceFolder}/.git/hooks,target=/workspaces/${localWorkspaceFolderBasename}/.git/hooks,type=bind,readonly"
        )

    if (git_dir / "config").exists():
        mounts.append(
            "source=${localWorkspaceFolder}/.git/config,target=/workspaces/${localWorkspaceFolderBasename}/.git/config,type=bind,readonly"
        )

    run_args = [
        "--cap-drop=ALL",
        "--cap-add=CHOWN",
        "--cap-add=DAC_OVERRIDE",
        "--cap-add=FOWNER",
        "--cap-add=SETGID",
        "--cap-add=SETUID",
        "--cap-add=AUDIT_WRITE",
        "--security-opt=no-new-privileges:true",
    ]
    if network:
        # Own network namespace and subnet, so sessions cannot reach each other's
        # IDE websocket or any other container on the default bridge.
        run_args.append(f"--network={network}")

    creds_in_home = f"$HOME/.claude/{CREDENTIALS_FILE}"
    creds_shared = f"{AUTH_MOUNT}/{CREDENTIALS_FILE}"

    post_start_commands = [
        # Install AWS CLI if not present
        "command -v aws >/dev/null 2>&1 || (curl -fsSL 'https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip' -o '/tmp/awscliv2.zip' && unzip -o -q /tmp/awscliv2.zip -d /tmp && /tmp/aws/install -i $HOME/.local/aws-cli -b $HOME/.local/bin && rm -rf /tmp/aws /tmp/awscliv2.zip)",
        # If a previous session replaced the symlink with a real file (Claude Code
        # rewriting the token), push the newer token back to the shared copy.
        f'if [ -f "{creds_in_home}" ] && [ ! -L "{creds_in_home}" ] && [ "{creds_in_home}" -nt "{creds_shared}" ]; then cp -f "{creds_in_home}" "{creds_shared}" && chmod 600 "{creds_shared}"; fi',
        # The one file shared with other sessions.
        f'ln -sfn "{creds_shared}" "{creds_in_home}"',
        # Verify AWS
        "aws --version",
    ]

    return {
        "name": "Claude Code Session",
        "image": "mcr.microsoft.com/devcontainers/base:ubuntu",
        "init": True,
        "updateRemoteUserUID": True,
        "customizations": {
            "vscode": {
                "extensions": ["anthropic.claude-code"]
            }
        },
        "runArgs": run_args,
        "mounts": mounts,
        "workspaceMount": "source=${localWorkspaceFolder},target=/workspaces/${localWorkspaceFolderBasename},type=bind,consistency=cached",
        "workspaceFolder": "/workspaces/${localWorkspaceFolderBasename}",
        "containerEnv": {
            "AWS_CONFIG_FILE": f"{AWS_MOUNT}/config",
            "AWS_SHARED_CREDENTIALS_FILE": "/dev/null",
            "AWS_SDK_LOAD_CONFIG": "1",
            "AWS_EC2_METADATA_DISABLED": "true",
            "AWS_METADATA_SERVICE_TIMEOUT": "0",
            "AWS_METADATA_SERVICE_NUM_ATTEMPTS": "0",
            "CLAUDE_CONFIG_DIR": CLAUDE_HOME,
            "NPM_CONFIG_IGNORE_SCRIPTS": "true",
            "NPM_CONFIG_AUDIT": "true",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PIP_DISABLE_PIP_VERSION_CHECK": "1"
        },
        "remoteEnv": {
            "PATH": "/home/vscode/.local/bin:${containerEnv:PATH}"
        },
        # Joined with ";" so a failing step (an AWS CLI download blocked by a
        # corporate proxy, say) cannot skip the credential wiring that follows.
        "postStartCommand": "; ".join(post_start_commands)
    }


def write_devcontainer_json(
    workspace_path: Path,
    workspace_hash: str,
    network: Optional[str] = None,
) -> list[str]:
    """
    Generate and write devcontainer.json to the workspace.

    Refuses to write through symlinks: the previous session had write access to
    the workspace, and following a `.devcontainer` symlink would turn that into
    an arbitrary write on the host.

    Returns:
        List of read-only-mounted git paths (for reporting what was protected).

    Raises:
        WorkspaceSafetyError: If .devcontainer or devcontainer.json is a symlink.
    """
    devcontainer_dir = workspace_path / ".devcontainer"
    devcontainer_file = devcontainer_dir / "devcontainer.json"

    if devcontainer_dir.is_symlink():
        raise WorkspaceSafetyError(
            f"{devcontainer_dir} is a symlink. Refusing to write through it - "
            "remove it and re-run."
        )
    if devcontainer_file.is_symlink():
        raise WorkspaceSafetyError(
            f"{devcontainer_file} is a symlink. Refusing to write through it - "
            "remove it and re-run."
        )

    devcontainer_dir.mkdir(parents=True, exist_ok=True)

    config = generate_devcontainer_json(workspace_path, workspace_hash, network)

    protected_paths = []
    for mount in config["mounts"]:
        if ".git/hooks" in mount and "readonly" in mount:
            protected_paths.append(".git/hooks")
        if ".git/config" in mount and "readonly" in mount:
            protected_paths.append(".git/config")

    with open(devcontainer_file, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2)

    return protected_paths


def network_name(workspace_hash: str) -> str:
    """Docker network name for a workspace."""
    return f"claude-session-{workspace_hash}"


def ensure_network(name: str) -> bool:
    """
    Create the per-workspace Docker network if it does not exist.

    Returns:
        True if the network is usable. False means we could not talk to Docker,
        in which case the caller must not pin the container to it.
    """
    if _docker(["network", "inspect", name]) == 0:
        return True
    return _docker(["network", "create", "--driver", "bridge", name]) == 0


def remove_network(name: str) -> bool:
    """Remove the per-workspace network. Best effort - fails while in use."""
    return _docker(["network", "rm", name]) == 0


def find_container_by_workspace(workspace_path: str) -> Optional[str]:
    """
    Find a devcontainer by its workspace label.

    Dev Containers labels the container with the path as the *editor* sees it, so
    on WSL that is the UNC path rather than the Linux one. Both are tried.
    """
    for candidate in _workspace_label_candidates(workspace_path):
        try:
            result = subprocess.run(
                ["docker", "ps", "-q", "--filter", f"label=devcontainer.local_folder={candidate}"],
                capture_output=True,
                text=True,
                timeout=DOCKER_TIMEOUT,
            )
        except (subprocess.TimeoutExpired, FileNotFoundError):
            return None

        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip().split("\n")[0]

    return None


def stop_container(container_id: str) -> bool:
    """Stop a Docker container."""
    return _docker(["stop", container_id]) == 0


def remove_container(container_id: str) -> bool:
    """Remove a Docker container."""
    return _docker(["rm", "-f", container_id]) == 0


def _workspace_label_candidates(workspace_path: str) -> list[str]:
    """The paths Dev Containers might have used to label the container."""
    candidates = [workspace_path]

    try:
        from .launchers import detect_platform

        if detect_platform() == "wsl":
            from .launchers.wsl import _wsl_path_to_unc

            candidates.append(_wsl_path_to_unc(workspace_path))
    except Exception:
        pass

    return candidates


def _docker(args: list[str]) -> int:
    """Run a docker command, returning its exit code (non-zero if unavailable)."""
    try:
        result = subprocess.run(
            ["docker", *args],
            capture_output=True,
            text=True,
            timeout=DOCKER_TIMEOUT,
        )
        return result.returncode
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return 1
