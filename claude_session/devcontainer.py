"""
devcontainer.json generation and the few Docker calls the tool needs.

This module is the single definition of what the container can see. Everything
under ~/.claude is per workspace; the only thing shared between sessions is the
Claude login token, reached through one symlink into a dedicated mount.
"""

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Optional

from .config import BASE_DIR_NAME
from .credentials import AWS_MOUNT
from .launcher import detect_platform, wsl_path_to_unc


CLAUDE_HOME = "/home/vscode/.claude"
AUTH_MOUNT = "/run/claude-session/claude-auth"
CREDENTIALS_FILE = ".credentials.json"
IMAGE = "mcr.microsoft.com/devcontainers/base:ubuntu"

DOCKER_TIMEOUT = 30


class WorkspaceSafetyError(Exception):
    """A workspace path the tool must write to cannot be trusted."""


def workspace_hash(workspace_path: str) -> str:
    """Stable 12-hex-character id for a workspace path."""
    return hashlib.sha256(workspace_path.encode()).hexdigest()[:12]


def generate_devcontainer_json(
    workspace_path: Path,
    ws_hash: str,
    session_id: str,
    network: Optional[str] = None,
) -> dict:
    """
    Build the devcontainer configuration for one session on a workspace.

    Args:
        network: Docker network to pin the container to. None means Docker's
            default bridge (only when the network could not be created).
    """
    base = f"${{localEnv:HOME}}/{BASE_DIR_NAME}"
    in_container = "/workspaces/${localWorkspaceFolderBasename}"
    git_dir = workspace_path / ".git"

    mounts = [
        # This session's credentials, read-only: the container must not rewrite them.
        f"source={base}/sessions/{session_id}/aws,target={AWS_MOUNT},type=bind,readonly",
        # The whole Claude home is per workspace: history, IDE lock files (which
        # carry the IDE websocket auth token), MCP config, agents and hooks.
        f"source={base}/workspaces/{ws_hash}/claude-data,target={CLAUDE_HOME},type=bind",
        # Shared on purpose, so you log in to Claude once. Holds the token only.
        f"source={base}/claude-auth,target={AUTH_MOUNT},type=bind",
        # The container must not edit its own confinement rules.
        f"source=${{localWorkspaceFolder}}/.devcontainer,target={in_container}/.devcontainer,type=bind,readonly",
    ]
    # Git hooks and config are executed by the *host* when you later run git here.
    for git_path in ("hooks", "config"):
        if (git_dir / git_path).exists():
            mounts.append(
                f"source=${{localWorkspaceFolder}}/.git/{git_path},target={in_container}/.git/{git_path},type=bind,readonly"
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
        # Own network namespace, so sessions cannot reach each other's IDE
        # websocket or any other container on the default bridge.
        run_args.append(f"--network={network}")

    creds_in_home = f"$HOME/.claude/{CREDENTIALS_FILE}"
    creds_shared = f"{AUTH_MOUNT}/{CREDENTIALS_FILE}"
    post_start = [
        # AWS CLI v2 into the user's home (no sudo: no-new-privileges blocks setuid).
        "command -v aws >/dev/null 2>&1 || ("
        "curl -fsSL \"https://awscli.amazonaws.com/awscli-exe-linux-$(uname -m).zip\" -o /tmp/awscliv2.zip"
        " && unzip -o -q /tmp/awscliv2.zip -d /tmp"
        " && /tmp/aws/install -i $HOME/.local/aws-cli -b $HOME/.local/bin"
        " && rm -rf /tmp/aws /tmp/awscliv2.zip)",
        # If Claude Code replaced the symlink with a real file (token refresh),
        # push the newer token back to the shared copy before re-linking.
        f'if [ -f "{creds_in_home}" ] && [ ! -L "{creds_in_home}" ] && [ "{creds_in_home}" -nt "{creds_shared}" ];'
        f' then cp -f "{creds_in_home}" "{creds_shared}" && chmod 600 "{creds_shared}"; fi',
        f'ln -sfn "{creds_shared}" "{creds_in_home}"',
        "aws --version",
    ]

    return {
        "name": "Claude Code Session",
        "image": IMAGE,
        "init": True,
        "updateRemoteUserUID": True,
        "customizations": {"vscode": {"extensions": ["anthropic.claude-code"]}},
        "runArgs": run_args,
        "mounts": mounts,
        "workspaceMount": f"source=${{localWorkspaceFolder}},target={in_container},type=bind,consistency=cached",
        "workspaceFolder": in_container,
        "containerEnv": {
            "AWS_CONFIG_FILE": f"{AWS_MOUNT}/config",
            "AWS_SHARED_CREDENTIALS_FILE": "/dev/null",
            "AWS_SDK_LOAD_CONFIG": "1",
            "AWS_EC2_METADATA_DISABLED": "true",
            "CLAUDE_CONFIG_DIR": CLAUDE_HOME,
            "NPM_CONFIG_IGNORE_SCRIPTS": "true",
        },
        "remoteEnv": {"PATH": "/home/vscode/.local/bin:${containerEnv:PATH}"},
        # Joined with ";" so a failed AWS CLI download (corporate proxy, say)
        # cannot skip the token wiring that follows.
        "postStartCommand": "; ".join(post_start),
    }


def write_devcontainer_json(
    workspace_path: Path,
    ws_hash: str,
    session_id: str,
    network: Optional[str] = None,
) -> list[str]:
    """
    Write .devcontainer/devcontainer.json into the workspace.

    Refuses to write through symlinks: the previous session had write access to
    the workspace, and following a `.devcontainer` symlink would turn that into
    an arbitrary write on the host.

    Returns:
        The git paths that were mounted read-only, for reporting.
    """
    devcontainer_dir = workspace_path / ".devcontainer"
    devcontainer_file = devcontainer_dir / "devcontainer.json"

    for path in (devcontainer_dir, devcontainer_file):
        if path.is_symlink():
            raise WorkspaceSafetyError(f"{path} is a symlink. Refusing to write through it - remove it and re-run.")

    devcontainer_dir.mkdir(parents=True, exist_ok=True)
    config = generate_devcontainer_json(workspace_path, ws_hash, session_id, network)
    devcontainer_file.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")

    return [f".git/{p}" for p in ("hooks", "config") if any(f"/.git/{p}," in m for m in config["mounts"])]


# --- Docker -----------------------------------------------------------------


def network_name(ws_hash: str) -> str:
    return f"claude-session-{ws_hash}"


def ensure_network(name: str) -> bool:
    """Create the per-workspace network if needed. False means Docker is unreachable."""
    if _docker("network", "inspect", name).returncode == 0:
        return True
    return _docker("network", "create", "--driver", "bridge", name).returncode == 0


def remove_network(name: str) -> bool:
    """Best effort: fails while a container is still attached."""
    return _docker("network", "rm", name).returncode == 0


def find_container_by_workspace(workspace_path: str) -> Optional[str]:
    """
    Find the devcontainer by its `devcontainer.local_folder` label.

    Dev Containers labels the container with the path as the *editor* sees it, so
    on WSL that is the Windows UNC path rather than the Linux one. Both are tried.
    """
    candidates = [workspace_path]
    if detect_platform() == "wsl":
        candidates.append(wsl_path_to_unc(workspace_path))

    for candidate in candidates:
        result = _docker("ps", "-aq", "--filter", f"label=devcontainer.local_folder={candidate}")
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.split()[0]
    return None


def remove_container(container_id: str) -> bool:
    return _docker("rm", "-f", container_id).returncode == 0


def _docker(*args: str) -> subprocess.CompletedProcess:
    """Run a docker command; a missing or hung docker CLI looks like a failure."""
    try:
        return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=DOCKER_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError) as e:
        return subprocess.CompletedProcess(["docker", *args], returncode=1, stdout="", stderr=str(e))
