"""
devcontainer.json generation and the few Docker calls the tool needs.

This module is the single definition of what the container can see. Everything
under ~/.claude is per workspace; the Claude login is shared between workspaces
by the host (see login.py), not through the container.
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
# Where Claude Code loads managed (organization-level) instructions on Linux;
# they cannot be excluded by user or project settings.
CONTEXT_MOUNT = "/etc/claude-code"
CONTEXT_FILE = "CLAUDE.md"
# Permission request channel (`ask_access`): two directories, one command.
REQUESTS_MOUNT = "/run/claude-session/requests"
RESPONSES_MOUNT = "/run/claude-session/responses"
PERM_COMMAND = "claude-perm"
PERM_COMMAND_MOUNT = f"/usr/local/bin/{PERM_COMMAND}"
CONTAINER_BIN_DIR = Path(__file__).resolve().parent / "container-bin"

# The tools image is built once by the tool from this Dockerfile (aws + terraform,
# and the Claude CLI with claude_cli), then reused: `devcontainer.json` references
# it by name with no features, so nothing is downloaded or compiled when the
# container starts. Two names keep the with- and without-CLI variants from
# rebuilding over each other.
DEVCONTAINER_IMAGE_DIR = Path(__file__).resolve().parent / "devcontainer-image"
DEVCONTAINER_IMAGE = "claude-session-devcontainer"
DEVCONTAINER_IMAGE_CLI = "claude-session-devcontainer-cli"
CLAUDE_CODE_EXTENSION = "anthropic.claude-code"

DOCKER_TIMEOUT = 30
IMAGE_BUILD_TIMEOUT = 20 * 60


def devcontainer_image(claude_cli: bool = False) -> str:
    """The tools image name for this session (with or without the Claude CLI baked in)."""
    return DEVCONTAINER_IMAGE_CLI if claude_cli else DEVCONTAINER_IMAGE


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
    ask_access: bool = False,
    claude_cli: bool = False,
    extensions: Optional[list[str]] = None,
) -> dict:
    """
    Build the devcontainer configuration for one session on a workspace.

    Args:
        network: Docker network to pin the container to. None means Docker's
            default bridge (only when the network could not be created).
        ask_access: mount the session's CLAUDE.md as managed instructions and
            the `claude-perm` command with its request channel.
        claude_cli: use the tools image that has the Claude Code CLI baked in.
        extensions: extra VS Code extension ids to install besides claude-code.
    """
    base = f"${{localEnv:HOME}}/{BASE_DIR_NAME}"
    session = f"{base}/sessions/{session_id}"
    in_container = "/workspaces/${localWorkspaceFolderBasename}"
    git_dir = workspace_path / ".git"

    mounts = [
        # This session's credentials at the AWS default location, read-only: the
        # container can neither rewrite them nor add a credentials file.
        f"source={session}/aws,target={AWS_MOUNT},type=bind,readonly",
        # The whole Claude home is per workspace: history, IDE lock files (which
        # carry the IDE websocket auth token), MCP config, agents and hooks. The
        # login token inside it is kept in step with the shared copy by the host.
        f"source={base}/workspaces/{ws_hash}/claude-data,target={CLAUDE_HOME},type=bind",
        # The container must not edit its own confinement rules.
        f"source=${{localWorkspaceFolder}}/.devcontainer,target={in_container}/.devcontainer,type=bind,readonly",
    ]
    if ask_access:
        mounts += [
            f"source={session}/context,target={CONTEXT_MOUNT},type=bind,readonly",
            f"source={session}/bin/{PERM_COMMAND},target={PERM_COMMAND_MOUNT},type=bind,readonly",
            # Requests go one way, answers the other: the container can never
            # plant a symlink where the host writes.
            f"source={session}/requests,target={REQUESTS_MOUNT},type=bind",
            f"source={session}/responses,target={RESPONSES_MOUNT},type=bind,readonly",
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

    container_env = {
        "AWS_SDK_LOAD_CONFIG": "1",
        "AWS_EC2_METADATA_DISABLED": "true",
        "CLAUDE_CONFIG_DIR": CLAUDE_HOME,
        "NPM_CONFIG_IGNORE_SCRIPTS": "true",
    }
    if claude_cli:
        # The CLI was baked into the image; it must not download a newer copy of
        # itself at run time (rebuild the tools image to update).
        container_env["DISABLE_AUTOUPDATER"] = "1"

    # The claude-code extension is always installed; the config's `extensions`
    # are added after it, de-duplicated.
    extension_ids = list(dict.fromkeys([CLAUDE_CODE_EXTENSION, *(extensions or [])]))

    # No postStartCommand: every tool is already in the image and the login needs
    # no wiring inside the container, so nothing runs at start.
    return {
        # The name ends up in the VS Code window title ("[Dev Container: ...]"),
        # which is how the tool finds this session's window to close it at stop.
        "name": f"Claude Code Session {ws_hash}",
        "image": devcontainer_image(claude_cli),
        "init": True,
        "updateRemoteUserUID": True,
        "customizations": {"vscode": {"extensions": extension_ids}},
        "runArgs": run_args,
        "mounts": mounts,
        "workspaceMount": f"source=${{localWorkspaceFolder}},target={in_container},type=bind,consistency=cached",
        "workspaceFolder": in_container,
        "containerEnv": container_env,
    }


def write_devcontainer_json(
    workspace_path: Path,
    ws_hash: str,
    session_id: str,
    network: Optional[str] = None,
    ask_access: bool = False,
    claude_cli: bool = False,
    extensions: Optional[list[str]] = None,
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
    config = generate_devcontainer_json(
        workspace_path, ws_hash, session_id, network, ask_access, claude_cli, extensions
    )
    devcontainer_file.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")

    return [f".git/{p}" for p in ("hooks", "config") if any(f"/.git/{p}," in m for m in config["mounts"])]


# --- Docker -----------------------------------------------------------------


def ensure_devcontainer_image(image: str, claude_cli: bool = False) -> tuple[bool, str]:
    """
    Build the tools image if it is not present, so the container start is a plain
    run with nothing to download. Reused across sessions.

    Returns:
        (built, message). `built` is True when a build ran, False when the image
        was already there or Docker was unreachable; the message is for the user.
    """
    if _docker("image", "inspect", image).returncode == 0:
        return False, f"Tools image {image}: ready."
    print(f"Building the tools image {image} from {DEVCONTAINER_IMAGE_DIR} (first time only; a few minutes)...")
    result = _docker(
        "build", "--pull",
        "--build-arg", f"INCLUDE_CLAUDE_CLI={'true' if claude_cli else 'false'}",
        "-t", image, str(DEVCONTAINER_IMAGE_DIR),
        timeout=IMAGE_BUILD_TIMEOUT,
    )
    if result.returncode != 0:
        return False, (
            f"Warning: could not build the tools image {image} (docker: "
            f"{(result.stderr or result.stdout or 'unreachable').strip()[-400:]}). "
            f"`devcontainer up` will report the details."
        )
    return True, f"Tools image {image}: built."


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


def _docker(*args: str, timeout: int = DOCKER_TIMEOUT) -> subprocess.CompletedProcess:
    """Run a docker command; a missing or hung docker CLI looks like a failure."""
    try:
        return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)
    except (subprocess.TimeoutExpired, OSError) as e:
        return subprocess.CompletedProcess(["docker", *args], returncode=1, stdout="", stderr=str(e))
