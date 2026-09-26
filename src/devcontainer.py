"""
devcontainer.json generation and the few Docker calls the tool needs.

This module is the single definition of what the container can see. Everything
under ~/.claude is per workspace; the Claude login is shared between workspaces
by the host (see login.py), not through the container.
"""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

from .agents import CLAUDE_CODE
from .config import BASE_DIR_NAME, BUILTIN_EXTENSIONS
from .credentials import AWS_MOUNT
from .gitaccess import GIT_MOUNT, GITCONFIG_FILE
from .host import WSL, detect_platform, host_timezone, wsl_path_to_unc


# The agent in the container (agents.py): its state directory, and where it
# loads managed instructions and settings, which user or project settings
# cannot override.
AGENT = CLAUDE_CODE
CLAUDE_HOME = AGENT.home
CONTEXT_MOUNT = AGENT.managed_dir
CONTEXT_FILE = AGENT.instructions_file
MANAGED_SETTINGS_FILE = AGENT.managed_settings_file
# Permission request channel (`ask_access`): two directories, one command.
REQUESTS_MOUNT = "/run/cactus/requests"
RESPONSES_MOUNT = "/run/cactus/responses"
PERM_COMMAND = "cactus-perm"
WORKSPACE_LABEL = "cactus.workspace"
# The Web UI server's API port (api/launcher.py DEFAULT_PORT).
UI_API_PORT = 8420
# Host-to-container signals, read-only in the container: the session window's
# extension (devcontainer-image/session-window) closes the window when
# STOP_MARKER appears, before the container is removed.
CONTROL_MOUNT = "/run/cactus/control"
CONTROL_DIR = "control"
STOP_MARKER = "stopping"
PERM_COMMAND_MOUNT = f"/usr/local/bin/{PERM_COMMAND}"
CONTAINER_BIN_DIR = Path(__file__).resolve().parent / "container-bin"

# Sockets VS Code's Dev Containers extension forwards from the host into every
# container it starts, without being asked to and whatever devcontainer.json
# says (it reports them in REMOTE_CONTAINERS_SOCKETS). They are container ->
# host bridges: the gpg-agent one can be asked to sign or decrypt with the
# host's keys, and the X11 one accepts unauthenticated clients, which means
# screen capture and synthetic input on the host's display.
#
# VS Code has no switch for this (microsoft/vscode-remote-release#8031, #11098),
# so cactus takes the paths away: an empty read-only file is bind-mounted where
# the relay wants to create its socket, and the bind fails. The parent
# directories stay writable, so nothing else in the container is affected.
FORWARDED_SOCKETS = ("/tmp/.X11-unix/X0", "/home/vscode/.gnupg/S.gpg-agent")
SOCKET_BLOCK_FILE = "blocked-socket"

# The tools image is built once by the tool from this Dockerfile (aws + terraform,
# the Claude CLI with claude_cli, and the config's `tools` packages), then reused:
# `devcontainer.json` references it by name with no features, so nothing is
# downloaded or compiled when the container starts. The name carries the variant
# (CLI or not, and a hash of the extra packages) so different sets never rebuild
# over each other.
DEVCONTAINER_IMAGE_DIR = Path(__file__).resolve().parent / "devcontainer-image"
DEVCONTAINER_IMAGE = "cactus-devcontainer"
DEVCONTAINER_IMAGE_CLI = "cactus-devcontainer-cli"
CLAUDE_CODE_EXTENSION = AGENT.vscode_extension

DOCKER_TIMEOUT = 30
IMAGE_BUILD_TIMEOUT = 20 * 60

# The image carries the digest of the build context it was built from (the
# Dockerfile and the files it copies), so a tool upgrade that changes either
# rebuilds it instead of silently reusing an image that is missing the new layers.
DOCKERFILE_LABEL = "cactus.dockerfile-sha256"


def dockerfile_digest() -> str:
    """sha256 over the tools-image build context (names and contents), or "" if it cannot be read."""
    digest = hashlib.sha256()
    try:
        for path in sorted(p for p in DEVCONTAINER_IMAGE_DIR.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
            digest.update(path.relative_to(DEVCONTAINER_IMAGE_DIR).as_posix().encode() + b"\0")
            digest.update(path.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    except OSError:
        return ""
    return digest.hexdigest()


def devcontainer_image(claude_cli: bool = False, tools: Optional[list[str]] = None) -> str:
    """
    The tools image name for this session: with or without the Claude CLI, and
    with a suffix for the extra `tools` packages (a hash of the sorted set).
    """
    name = DEVCONTAINER_IMAGE_CLI if claude_cli else DEVCONTAINER_IMAGE
    if tools:
        name += "-" + hashlib.sha256(" ".join(sorted(tools)).encode()).hexdigest()[:8]
    return name


class WorkspaceSafetyError(Exception):
    """A workspace path the tool must write to cannot be trusted."""


# Host directories a workspace must neither be, be inside, nor contain. The
# workspace is mounted read-write: with one of these in it the container would
# read the SSO cache, keys and logins, or rewrite the tool's own configuration.
PROTECTED_HOME_DIRS = (".aws", ".cactus", ".ssh", ".claude", ".gnupg", ".config")


def check_workspace_location(workspace: Path, home: Path) -> None:
    """
    Refuse a workspace that is the home directory or one of its parents (`/`,
    `/home`), a Windows user's home seen from WSL (`/mnt/c/Users/me`) or one
    of its parents, or a directory under one of the protected ones.

    Raises:
        WorkspaceSafetyError: with the reason, for the terminal or the UI.
    """
    parts = workspace.parts
    lowered = [p.lower() for p in parts]
    # A Windows user's home seen from WSL, and anyone's home on this machine:
    # /home/x, /Users/x (macOS), C:\\Users\\x.
    windows_home = len(parts) <= 5 and parts[:2] == ("/", "mnt") and (len(parts) < 4 or lowered[3] == "users")
    someones_home = len(parts) <= 3 and len(parts) >= 2 and lowered[1] in ("home", "users")
    if len(parts) <= 1 or workspace == home or workspace in home.parents or windows_home or someones_home:
        raise WorkspaceSafetyError(
            f"{workspace} is or contains a home directory, and the workspace is mounted read-write into the "
            f"container: your AWS, SSH and cactus files would be exposed to the agent. Pick a project directory.")
    if set(lowered) & set(PROTECTED_HOME_DIRS):
        raise WorkspaceSafetyError(
            f"{workspace} is inside one of {', '.join(PROTECTED_HOME_DIRS)}, which must not be mounted into the "
            f"container. Pick a project directory.")


def tool_locations() -> list[Path]:
    """
    Where the running tool's own code lives on the host: this package (with
    an editable install, the checkout: its api/ and the Web UI's build are
    next to it) and the Python environment it runs in.
    """
    package = Path(__file__).resolve().parent
    return [package, package.parent, Path(sys.prefix).resolve()]


def tool_code_dirs() -> list[Path]:
    """
    The directories whose every file the host runs or serves: this package,
    and next to it (with an editable install, in the checkout) the API and
    the Web UI, whose build is the page that holds the API token. A workspace
    inside one of them is refused too; elsewhere in the checkout (a worktree
    under it, say) it is not.
    """
    package = Path(__file__).resolve().parent
    return [package, package.parent / "api", package.parent / "ui"]


def check_not_the_tool(workspace: Path, locations: Optional[list[Path]] = None,
                       code_dirs: Optional[list[Path]] = None) -> None:
    """
    Refuse a workspace that holds the code of the tool that confines it, or
    lies inside it: the container would rewrite what the host runs next (the
    policies, the checks, the Web UI page that holds the API token). Same rule
    as the read-only .devcontainer: the container must not edit its own
    confinement.

    Raises:
        WorkspaceSafetyError
    """
    for location in locations if locations is not None else tool_locations():
        if workspace == location or workspace in location.parents:
            raise WorkspaceSafetyError(
                f"{workspace} contains the cactus that is running ({location}), and the workspace is writable "
                f"from the container: the agent could change the code your machine runs next. Run cactus from a "
                f"copy no session mounts, and work on cactus in a second checkout or a worktree "
                f"(git worktree add ../cactus-dev).")
    for location in code_dirs if code_dirs is not None else tool_code_dirs():
        if location in workspace.parents:
            raise WorkspaceSafetyError(
                f"{workspace} is inside the cactus that is running ({location}), and the workspace is writable "
                f"from the container: the agent could change the code your machine runs next. Run cactus from a "
                f"copy no session mounts, and work on cactus in a second checkout or a worktree "
                f"(git worktree add ../cactus-dev).")


def workspace_hash(workspace_path: str) -> str:
    """
    Stable 12-hex-character id for a workspace path. On Windows paths are
    case-insensitive: C:\\Proj and c:\\proj are one workspace, with one lock.
    """
    return hashlib.sha256(os.path.normcase(workspace_path).encode()).hexdigest()[:12]


def generate_devcontainer_json(
    workspace_path: Path,
    ws_hash: str,
    session_id: str,
    network: Optional[str] = None,
    ask_access: bool = False,
    claude_cli: bool = False,
    extensions: Optional[list[str]] = None,
    tools: Optional[list[str]] = None,
    aws_credentials: bool = True,
    bedrock: bool = False,
    proxy_env: Optional[dict[str, str]] = None,
    cactus_home: Optional[Path] = None,
) -> dict:
    """
    Build the devcontainer configuration for one session on a workspace.

    Args:
        network: Docker network to pin the container to. None means Docker's
            default bridge (only when the network could not be created).
        ask_access: mount the session's CLAUDE.md as managed instructions and
            the `cactus-perm` command with its request channel.
        claude_cli: use the tools image that has the Claude Code CLI baked in.
        extensions: extra VS Code extension ids to install besides claude-code.
        tools: extra packages baked into the tools image (they pick its name).
        aws_credentials: mount this session's ~/.aws. False for a session
            started with no AWS access at all (`-p none`): there is no
            credential file to mount, unless Claude Code's own (bedrock).
        bedrock: the agent signs in to Amazon Bedrock (auth `bedrock`) with
            the Claude profile of the session's ~/.aws: ~/.aws and the
            session's managed settings are mounted, and the extension's login
            prompt is turned off.
        proxy_env: the egress proxy's variables (egress: allowlist); the
            network is then an internal one whose only way out is that proxy.

    VS Code's gpg-agent and X11 forwarding is always blocked (see
    FORWARDED_SOCKETS): both are container-to-host bridges a session never needs.
    """
    # Absolute host paths, written by the tool that knows them: VS Code's
    # ${localEnv:HOME} is unset on Windows, and ${localWorkspaceFolder} plus a
    # "/suffix" mixes separators there. Forward slashes work for Docker on
    # every platform (C:/Users/me/.cactus).
    base = (cactus_home or Path.home() / BASE_DIR_NAME).as_posix()
    session = f"{base}/sessions/{session_id}"
    in_container = "/workspaces/${localWorkspaceFolderBasename}"
    git_dir = workspace_path / ".git"
    workspace_source = workspace_path.as_posix()

    mounts = []
    if aws_credentials or bedrock:
        # This session's credentials at the AWS default location, read-only: the
        # container can neither rewrite them nor add a credentials file.
        mounts.append(f"source={session}/aws,target={AWS_MOUNT},type=bind,readonly")
    mounts += [
        # The whole Claude home is per workspace: history, IDE lock files (which
        # carry the IDE websocket auth token), MCP config, agents and hooks. The
        # login token inside it is kept in step with the shared copy by the host.
        f"source={base}/workspaces/{ws_hash}/claude-data,target={CLAUDE_HOME},type=bind",
        # The container must not edit its own confinement rules.
        f"source={workspace_source}/.devcontainer,target={in_container}/.devcontainer,type=bind,readonly",
    ]
    if ask_access or bedrock:
        # Managed instructions (ask_access) and managed settings (bedrock).
        mounts.append(f"source={session}/context,target={CONTEXT_MOUNT},type=bind,readonly")
    if ask_access:
        mounts += [
            f"source={session}/bin/{PERM_COMMAND},target={PERM_COMMAND_MOUNT},type=bind,readonly",
            # Requests go one way, answers the other: the container can never
            # plant a symlink where the host writes.
            f"source={session}/requests,target={REQUESTS_MOUNT},type=bind",
            f"source={session}/responses,target={RESPONSES_MOUNT},type=bind,readonly",
        ]
    for socket_path in FORWARDED_SOCKETS:
        mounts.append(f"source={session}/{SOCKET_BLOCK_FILE},target={socket_path},type=bind,readonly")
    mounts.append(f"source={session}/{CONTROL_DIR},target={CONTROL_MOUNT},type=bind,readonly")
    # The only git config git reads in the container (gitaccess.py): identity,
    # and the session's HTTPS tokens with their helper when there are any.
    mounts.append(f"source={session}/git,target={GIT_MOUNT},type=bind,readonly")
    # Git hooks and config are executed by the *host* when you later run git here.
    for git_path in ("hooks", "config"):
        if (git_dir / git_path).exists():
            mounts.append(
                f"source={workspace_source}/.git/{git_path},target={in_container}/.git/{git_path},type=bind,readonly"
            )

    run_args = [
        # How the tool finds this container again: Dev Containers' own
        # local_folder label holds the path as the editor spells it (a UNC path
        # on WSL, a lower-case drive letter on Windows).
        f"--label={WORKSPACE_LABEL}={ws_hash}",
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
        AGENT.home_env: CLAUDE_HOME,
        "NPM_CONFIG_IGNORE_SCRIPTS": "true",
        # iam-policy-autopilot is in the tools image; it must not phone home
        # from a session (see src/devcontainer-image/Dockerfile).
        "DISABLE_IAM_POLICY_AUTOPILOT_TELEMETRY": "true",
        # Git reads the session's config and nothing else: not the ~/.gitconfig
        # VS Code copies from the host, nor the credential helper it installs to
        # forward the host's git credentials (gitaccess.py).
        "GIT_CONFIG_GLOBAL": f"{GIT_MOUNT}/{GITCONFIG_FILE}",
        "GIT_CONFIG_NOSYSTEM": "1",
        # A credential prompt must fail rather than be answered by the host: no
        # terminal prompt, and no VS Code askpass (also off in the settings below).
        "GIT_TERMINAL_PROMPT": "0",
    }
    timezone = host_timezone()
    if timezone:
        # The host's local time instead of UTC, so timestamps in the container
        # (shell, git, logs) match the host's clock.
        container_env["TZ"] = timezone
    if proxy_env:
        container_env.update(proxy_env)
    if claude_cli:
        # The CLI was baked into the image; it must not download a newer copy of
        # itself at run time (rebuild the tools image to update).
        container_env["DISABLE_AUTOUPDATER"] = "1"

    # The built-in extensions (claude-code first, then Live Preview) are always
    # installed; the config's `extensions` are added after them, de-duplicated.
    extension_ids = list(dict.fromkeys([CLAUDE_CODE_EXTENSION, *BUILTIN_EXTENSIONS, *(extensions or [])]))

    # No postStartCommand: every tool is already in the image and the login needs
    # no wiring inside the container, so nothing runs at start.
    return {
        # The name ends up in the VS Code window title ("[Dev Container: ...]"),
        # which is how the tool finds this session's window to close it at stop.
        "name": f"Claude Code Session {ws_hash}",
        "image": devcontainer_image(claude_cli, tools),
        "init": True,
        "updateRemoteUserUID": True,
        "customizations": {"vscode": {
            "extensions": extension_ids,
            "settings": {
                # VS Code must not answer git in the container with the account
                # signed in on the host: no askpass in terminals, no GitHub
                # session for git operations (gitaccess.py).
                "git.terminalAuthentication": False,
                "github.gitAuthentication": False,
                # Bedrock needs no claude.ai sign-in; the extension must not ask for one.
                **({"claudeCode.disableLoginPrompt": True} if bedrock else {}),
            },
        }},
        # VS Code must not forward a server in the container to the host's
        # 127.0.0.1:8420, where the Web UI's clients look for the API.
        "portsAttributes": {str(UI_API_PORT): {"onAutoForward": "ignore"}},
        "runArgs": run_args,
        "mounts": mounts,
        "workspaceMount": f"source=${{localWorkspaceFolder}},target={in_container},type=bind,consistency=cached",
        "workspaceFolder": in_container,
        "containerEnv": container_env,
    }


def ensure_mount_sources(session_dir: Path) -> None:
    """
    Create the session's bind sources that are not written later: the empty
    file mounted over the sockets VS Code forwards (see FORWARDED_SOCKETS), and
    the control directory. They must exist before the container starts: Docker
    makes a missing bind source into a *directory*, which would not shadow a
    socket.
    """
    path = session_dir / SOCKET_BLOCK_FILE
    if not path.exists():
        path.touch(mode=0o400)
    # The control directory too, for the same reason: a directory Docker
    # created would belong to root, and the host could not write the marker.
    # Readable by anyone: it holds no secret, and the container user may not
    # map to the host user (colima, podman).
    (session_dir / CONTROL_DIR).mkdir(mode=0o755, exist_ok=True)


def write_devcontainer_json(
    workspace_path: Path,
    ws_hash: str,
    session_id: str,
    network: Optional[str] = None,
    ask_access: bool = False,
    claude_cli: bool = False,
    extensions: Optional[list[str]] = None,
    tools: Optional[list[str]] = None,
    aws_credentials: bool = True,
    bedrock: bool = False,
    proxy_env: Optional[dict[str, str]] = None,
    cactus_home: Optional[Path] = None,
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
        workspace_path, ws_hash, session_id, network, ask_access, claude_cli, extensions, tools,
        aws_credentials, bedrock, proxy_env, cactus_home,
    )
    devcontainer_file.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")

    return [f".git/{p}" for p in ("hooks", "config") if any(f"/.git/{p}," in m for m in config["mounts"])]


# --- Docker -----------------------------------------------------------------


def ensure_devcontainer_image(
    image: str, claude_cli: bool = False, tools: Optional[list[str]] = None,
) -> tuple[bool, str]:
    """
    Build the tools image if it is not present, so the container start is a plain
    run with nothing to download. Reused across sessions.

    Args:
        tools: extra Ubuntu packages to install (the config's `tools`; already
            validated as package names, so they are passed as one build arg).

    Returns:
        (built, message). `built` is True when a build ran, False when the image
        was already there or Docker was unreachable; the message is for the user.
    """
    digest = dockerfile_digest()
    existing = _docker("image", "inspect", "--format", f"{{{{index .Config.Labels \"{DOCKERFILE_LABEL}\"}}}}", image)
    if existing.returncode == 0:
        if existing.stdout.strip() == digest and digest:
            return False, f"Tools image {image}: ready."
        reason = "rebuilding it (the Dockerfile changed)"
        print(f"Tools image {image} was built from a different Dockerfile; {reason}...")
    else:
        print(f"Building the tools image {image} from {DEVCONTAINER_IMAGE_DIR} (first time only; a few minutes)...")
    result = _docker(
        "build", "--pull",
        "--build-arg", f"INCLUDE_CLAUDE_CLI={'true' if claude_cli else 'false'}",
        "--build-arg", f"EXTRA_APT_PACKAGES={' '.join(sorted(tools or []))}",
        "--label", f"{DOCKERFILE_LABEL}={digest}",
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
    return f"cactus-{ws_hash}"


def ensure_network(name: str, internal: bool = False) -> bool:
    """
    Create the per-workspace network if needed. False means Docker is
    unreachable, or a network of the other kind is still in use.

    `internal` networks have no route out (egress: allowlist). A network left
    by an earlier session with the other setting is recreated: reusing an open
    network for an allowlist session would silently lift the limit.
    """
    found = _docker("network", "inspect", "--format", "{{.Internal}}", name)
    if found.returncode == 0:
        if found.stdout.strip().lower() == str(internal).lower():
            return True
        if _docker("network", "rm", name).returncode != 0:
            return False
    return _docker("network", "create", "--driver", "bridge", *(["--internal"] if internal else []), name).returncode == 0


def remove_network(name: str) -> bool:
    """Best effort: fails while a container is still attached."""
    return _docker("network", "rm", name).returncode == 0


def find_container_by_workspace(workspace_path: str) -> Optional[str]:
    """
    Find the devcontainer by the tool's own WORKSPACE_LABEL, or else (a
    container from before that label) by Dev Containers' `local_folder` one,
    which holds the path as the *editor* sees it: on WSL the Windows UNC path.
    """
    filters = [f"label={WORKSPACE_LABEL}={workspace_hash(workspace_path)}",
               f"label=devcontainer.local_folder={workspace_path}"]
    if detect_platform() == WSL:
        filters.append(f"label=devcontainer.local_folder={wsl_path_to_unc(workspace_path)}")

    for label in filters:
        result = _docker("ps", "-aq", "--filter", label)
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.split()[0]
    return None


def docker_context() -> Optional[str]:
    """
    The docker CLI's current context when it is not the default one, else None.

    colima (and other engines that are not Docker Desktop) is reached through
    a context of its own ("colima"), not /var/run/docker.sock. VS Code's Dev
    Containers takes the context from the folder URI it is opened with and,
    when the URI names none, forces "default": the editor must be told.
    """
    result = _docker("context", "show")
    name = result.stdout.strip() if result.returncode == 0 else ""
    return name if name and name != "default" else None


def remove_container(container_id: str) -> bool:
    return _docker("rm", "-f", container_id).returncode == 0


def bind_mount(source: Path, target: str, readonly: bool = False) -> list[str]:
    """
    `docker run` arguments for a bind mount. --mount, not -v: a Windows
    source (C:/Users/...) has a colon, which -v reads as its separator.
    """
    return ["--mount", f"type=bind,source={Path(source).as_posix()},target={target}" + (",readonly" if readonly else "")]


def _docker(*args: str, timeout: int = DOCKER_TIMEOUT) -> subprocess.CompletedProcess:
    """Run a docker command; a missing or hung docker CLI looks like a failure."""
    try:
        return subprocess.run(["docker", *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout)
    except (subprocess.TimeoutExpired, OSError) as e:
        return subprocess.CompletedProcess(["docker", *args], returncode=1, stdout="", stderr=str(e))
