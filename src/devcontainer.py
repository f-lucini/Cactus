"""
devcontainer.json generation and the few Docker calls the tool needs.

This module is the single definition of what the container can see. The
agent's home (~/.claude, ~/.codex) is per workspace; its login is shared
between workspaces by the host (see login.py), not through the container.
"""

import base64
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path
from typing import Optional, Sequence, Union

from .agents import (
    CLAUDE_CODE, CLAUDE_SHIM, CLAUDE_WRAPPER, RECORD_COMMAND, Agent, agents_title, as_agents, editor_ai_files,
)
from . import credsd
from .config import BASE_DIR_NAME, added, removed, session_extensions
from .credentials import AWS_MOUNT
from .gitaccess import GIT_MOUNT, GITCONFIG_FILE
from .host import host_timezone
from .launcher import ATTACH_SSH, VSCODE, Editor, ssh_host
from .login import EDITOR_LOGINS


# The agent in the container is an argument (agents.py): its state directory,
# and where it loads managed instructions and settings, which user or project
# settings cannot override. These are Claude Code's, the default.
AGENT = CLAUDE_CODE
CLAUDE_HOME = AGENT.home
CONTEXT_MOUNT = AGENT.managed_dir
CONTEXT_FILE = AGENT.instructions_file
MANAGED_SETTINGS_FILE = AGENT.managed_settings_file
# The journal's channel (journal.py): the agent's hooks run cactus-record,
# which drops what it was given in RECORD_MOUNT and waits for the host's
# acknowledgement in RECORD_ACK_MOUNT (read-only), so a tool call runs only
# once the host holds its record.
RECORD_MOUNT = "/run/cactus/record"
RECORD_ACK_MOUNT = "/run/cactus/record-ack"
RECORD_COMMAND_NAME = RECORD_COMMAND.rsplit("/", 1)[-1]
# What starts Claude Code with the journal's hooks as --settings (container-bin/cactus-claude, agents.py).
CLAUDE_WRAPPER_NAME = CLAUDE_WRAPPER.rsplit("/", 1)[-1]
# Editors that attach over SSH (Kiro): the public key sshd accepts, mounted
# read-only; sshd itself and its configuration are in the tools image.
SSH_MOUNT = "/run/cactus/ssh"
SSH_AUTHORIZED_KEYS = "authorized_keys"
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
FORWARDED_SOCKETS = ("/tmp/.X11-unix/X0", "/home/vscode/.gnupg/S.gpg-agent")  # paths inside the container  # nosec B108
SOCKET_BLOCK_FILE = "blocked-socket"
# Set in the container so the editor forwards no display at all (see containerEnv).
NO_DISPLAY = ":0"
NO_WAYLAND_DISPLAY = "cactus-no-display"

# The tools image is built once by the tool from this Dockerfile (aws + terraform,
# the agent's CLI with agent_cli, AWS's MCP proxy with mcp_only, and the config's
# `tools` packages), then reused:
# `devcontainer.json` references it by name with no features, so nothing is
# downloaded or compiled when the container starts. The name carries the variant
# (which agent's CLI, if any, the MCP proxy, and a hash of the extra packages)
# so different sets never rebuild over each other.
DEVCONTAINER_IMAGE_DIR = Path(__file__).resolve().parent / "devcontainer-image"
DEVCONTAINER_IMAGE = "cactus-devcontainer"
DEVCONTAINER_IMAGE_CLI = "cactus-devcontainer-cli"
CLAUDE_CODE_EXTENSION = AGENT.vscode_extension

DOCKER_TIMEOUT = 30
IMAGE_BUILD_TIMEOUT = 20 * 60

# The DNS server of a container on an internal network (egress: allowlist),
# which needs none: the proxy resolves the names it lets through. Docker
# answers the names of the containers on the network itself and forwards the
# others; engines before 26.0.0, 25.0.4 and 23.0.11 forwarded them even from
# an internal network, through the host (CVE-2024-29018), and a query is a
# way out (data in the name). A server of our own makes Docker forward from
# the container's network, which has no route out, and this one (TEST-NET-1,
# RFC 5737) leads nowhere from any network: never a loopback address, which
# the engines that leak would query on the host itself.
NO_DNS = "192.0.2.1"
# Where a name blocked with `--add-host` leads (egress.signin_blocklist): nowhere, at once. A connection to
# 0.0.0.0 is one to the container itself, refused, where TEST-NET-1 would make the client wait out a timeout.
BLOCKED_ADDRESS = "0.0.0.0"  # nosec B104  # not a listener: the address /etc/hosts gives blocked names

# The image carries the digest of the build context it was built from (the
# Dockerfile and the files it copies), so a tool upgrade that changes either
# rebuilds it instead of silently reusing an image that is missing the new layers.
DOCKERFILE_LABEL = "cactus.dockerfile-sha256"


# Extra certificate authorities, for a company proxy that inspects TLS (Zscaler
# and the like): ~/.cactus/ca-certificates.pem (Layout.ca_file), on this computer
# only. Built into the tools image and the analysis sandboxes, whose tools trust
# the system's store (their Dockerfiles); the image label carries their digest,
# so a change rebuilds them. The cap keeps the file, base64 in one build arg,
# under Linux's limit on a single argument (128 KiB): dozens of certificates.
MAX_CA_BYTES = 64 * 1024


def extra_ca(path: Path) -> str:
    """
    The extra CAs as PEM text, "" without the file.

    Raises:
        ValueError: the file is not PEM certificates (or holds a private key).
    """
    if not path.is_file():
        return ""
    data = path.read_bytes()
    if len(data) > MAX_CA_BYTES:
        raise ValueError(f"{path}: larger than {MAX_CA_BYTES // 1024} KiB, more than a few certificates")
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError:
        raise ValueError(f"{path}: not PEM text (a DER .cer needs converting: "
                         f"openssl x509 -inform der -in ca.cer -out ca.pem)") from None
    if "-----BEGIN CERTIFICATE-----" not in text or "PRIVATE KEY" in text:
        raise ValueError(f"{path}: expected PEM certificates (-----BEGIN CERTIFICATE-----) and nothing else")
    return text


def ca_build_args(ca: str) -> list[str]:
    """The extra CAs for a Dockerfile's EXTRA_CA_CERTS, base64 so the PEM's lines survive the build arg."""
    return ["--build-arg", f"EXTRA_CA_CERTS={base64.b64encode(ca.encode()).decode()}"] if ca else []


def with_ca(digest: str, ca: str) -> str:
    """An image's label: what it was built from, the extra CAs included."""
    return f"{digest}+ca-{hashlib.sha256(ca.encode()).hexdigest()[:16]}" if ca else digest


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


def devcontainer_image(agent_cli: bool = False, tools: Optional[list[str]] = None,
                       agents: Union[Agent, Sequence[Agent]] = CLAUDE_CODE, aws_mcp: bool = False) -> str:
    """
    The tools image name for this session: with or without the agents' CLIs
    (Claude Code's alone keeps the name it always had; otherwise the agents'
    names, sorted), `-aws-mcp` with AWS's MCP proxy (mcp_only), and with a
    suffix for the extra `tools` packages (a hash of the sorted set).
    """
    agents = as_agents(agents)
    name = DEVCONTAINER_IMAGE
    if agent_cli:
        name = DEVCONTAINER_IMAGE_CLI if agents == (CLAUDE_CODE,) else \
            f"{DEVCONTAINER_IMAGE_CLI}-{'-'.join(sorted(a.name for a in agents))}"
    if aws_mcp:
        name += "-aws-mcp"
    if tools:
        name += "-" + hashlib.sha256(" ".join(sorted(tools)).encode()).hexdigest()[:8]
    return name


class WorkspaceSafetyError(Exception):
    """A workspace path the tool must write to cannot be trusted."""


# Host directories a workspace must neither be, be inside, nor contain. The
# workspace is mounted read-write: with one of these in it the container would
# read the SSO cache, keys and logins, or rewrite the tool's own configuration.
PROTECTED_HOME_DIRS = (".aws", ".cactus", ".ssh", ".claude", ".gnupg", ".config")


def check_workspace_location(workspace: Path, home: Path, what: str = "the workspace is mounted read-write") -> None:
    """
    Refuse a workspace that is the home directory or one of its parents (`/`,
    `/home`), a Windows user's home seen from WSL (`/mnt/c/Users/me`) or one
    of its parents, or a directory under one of the protected ones. `what`:
    how it would be mounted, as the refusal says it (a read-only folder is
    refused the same way: reading is enough to take the credentials).

    Raises:
        WorkspaceSafetyError: with the reason, for the terminal or the UI.
    """
    parts = workspace.parts
    lowered = [p.lower() for p in parts]
    # A Windows user's home seen from WSL, and anyone's home on this machine:
    # /home/x, /Users/x (macOS).
    windows_home = len(parts) <= 5 and parts[:2] == ("/", "mnt") and (len(parts) < 4 or lowered[3] == "users")
    someones_home = len(parts) <= 3 and len(parts) >= 2 and lowered[1] in ("home", "users")
    if len(parts) <= 1 or workspace == home or workspace in home.parents or windows_home or someones_home:
        raise WorkspaceSafetyError(
            f"{workspace} is or contains a home directory, and {what} into the "
            f"container: your AWS, SSH and cactus files would be exposed to the agent. Pick a project directory.")
    if set(lowered) & set(PROTECTED_HOME_DIRS):
        raise WorkspaceSafetyError(
            f"{workspace} is inside one of {', '.join(PROTECTED_HOME_DIRS)}, which must not be mounted into the "
            f"container. Pick a project directory.")
    daemon = credsd.exposed_by(workspace, home)
    if daemon is not None:
        raise WorkspaceSafetyError(
            f"{workspace} is, holds or sits in {daemon}, where the AWS Credential Daemon keeps its socket or its "
            f"credentials: through it the agent could ask for every credential it holds. Pick a project directory.")


READ_ONLY_ROOT = "/read-only"


def read_only_mounts(folders: Sequence[str], workspace: Path, home: Path, cactus_home: Path) -> list[tuple[Path, str]]:
    """
    `read_only_folders`, checked where each resolves to: (the folder on the
    host, where the container sees it, /read-only/<its name>). Read-only, so
    nothing the agent does there runs on the host later (no git hook, no
    config), and nothing needs bringing back or reviewing; but the agent
    reads all of it, so the places a workspace may not be are refused here
    too, and so are the workspace (mounted already) and folders around it.

    Raises:
        WorkspaceSafetyError: a folder missing, not a directory, or refused, with the reason.
    """
    found: list[tuple[Path, str]] = []
    names: set[str] = set()
    workspace, cactus = workspace.resolve(), cactus_home.resolve()
    for given in folders:
        try:
            folder = Path(given).expanduser().resolve(strict=True)
        except (OSError, RuntimeError) as e:
            raise WorkspaceSafetyError(f"read_only_folders: {given} does not exist ({e})") from e
        if not folder.is_dir():
            raise WorkspaceSafetyError(f"read_only_folders: {folder} is not a directory")
        if "," in str(folder) or '"' in str(folder):
            raise WorkspaceSafetyError(f"read_only_folders: {folder} has a character a mount cannot take")
        try:
            check_workspace_location(folder, home, what="read_only_folders are mounted")
        except WorkspaceSafetyError as e:
            raise WorkspaceSafetyError(f"read_only_folders: {e}") from e
        if folder == workspace or workspace in folder.parents or folder in workspace.parents:
            raise WorkspaceSafetyError(f"read_only_folders: {folder} is the workspace, inside it or around it: "
                                       f"the workspace is mounted already")
        if folder == cactus or cactus in folder.parents or folder in cactus.parents:
            raise WorkspaceSafetyError(f"read_only_folders: {folder} holds cactus's own files ({cactus})")
        name = re.sub(r"[^A-Za-z0-9._-]", "-", folder.name).strip(".-") or "folder"
        unique, n = name, 2
        while unique in names:
            unique, n = f"{name}-{n}", n + 1
        names.add(unique)
        found.append((folder, f"{READ_ONLY_ROOT}/{unique}"))
    return found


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
    agent_cli: bool = False,
    extensions: Optional[list[str]] = None,
    tools: Optional[list[str]] = None,
    aws_credentials: bool = True,
    bedrock: bool = False,
    proxy_env: Optional[dict[str, str]] = None,
    cactus_home: Optional[Path] = None,
    agents: Union[Agent, Sequence[Agent]] = CLAUDE_CODE,
    editor: Editor = VSCODE,
    record: bool = True,
    lock_installs: bool = False,
    image: Optional[str] = None,
    read_only: Sequence[tuple[Path, str]] = (),
    blocked_hosts: Sequence[str] = (),
) -> dict:
    """
    Build the devcontainer configuration for one session on a workspace.

    Args:
        network: Docker network to pin the container to. None means Docker's
            default bridge (only when the network could not be created).
        ask_access: the `cactus-perm` command with its request channel (the
            agent's managed instructions say how to use it).
        agent_cli: use the tools image that has the agent's CLI baked in.
        extensions: extra VS Code extension ids to install besides the built-in ones.
        tools: extra packages baked into the tools image (they pick its name).
        aws_credentials: mount this session's ~/.aws. False for a session
            started with no AWS access at all (`-p none`): there is no
            credential file to mount, unless the agent's own (bedrock).
        bedrock: the agent signs in to Amazon Bedrock (auth `bedrock`) with
            the agent profile of the session's ~/.aws: ~/.aws is mounted and,
            for Claude Code, the extension's login prompt is turned off.
        proxy_env: the egress proxy's variables (egress: allowlist); the
            network is then an internal one whose only way out is that proxy.
        agents: the coding agent, or agents (agents.py): each one's home,
            managed directory (always mounted: it holds at least the
            journal's hooks) and extension. The session's managed files
            have a different name for each agent, so one directory serves
            them all.
        editor: the editor that attaches (launcher.py). One that attaches over
            SSH gets a container named after its SSH host, and the public key
            sshd accepts.
        record: the journal's channel and command (journal.py).
        lock_installs: config `lock_installs`: the editor's own AI gets
            its read-only MCP files too (agents.editor_ai_files).
        image: the image to start from instead of the tools image: the
            editor's, the tools image with its server and the session's
            extensions installed (sshremote.ensure_editor_image).
        read_only: `read_only_folders`, checked (read_only_mounts): each
            mounted read-only where the container sees it.
        blocked_hosts: names the container resolves to nowhere (egress.signin_blocklist: AWS sign-in with
            `egress: open`).

    VS Code's gpg-agent and X11 forwarding is always blocked (see
    FORWARDED_SOCKETS): both are container-to-host bridges a session never
    needs, and Cursor's Dev Containers forwards them too.
    """
    # Absolute host paths, written by the tool that knows them: the tool's
    # home need not be under $HOME (cactus_home).
    agents = as_agents(agents)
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
    editor_login = EDITOR_LOGINS.get(editor.key)
    if editor_login:
        # The editor's own AI signs in with the files in there (Kiro's, under
        # ~/.aws/sso/cache: inside the read-only ~/.aws, where the session
        # creates the mount point), kept in step with the shared copy by the
        # host (login.py). Only the login's own files are ever copied in.
        mounts.append(f"source={base}/workspaces/{ws_hash}/{editor_login.data_dir},target={editor_login.home},type=bind")
    for agent in agents:
        # The whole agent home is per workspace: history, IDE lock files (which
        # carry the IDE websocket auth token), MCP config, agents and hooks. The
        # login inside it is kept in step with the shared copy by the host.
        mounts.append(f"source={base}/workspaces/{ws_hash}/{agent.data_dir},target={agent.home},type=bind")
    if editor.attach != ATTACH_SSH:
        # The container must not edit its own confinement. Over SSH the file is on the host only
        # (devcontainer_file), and a mount point here would make Docker create the folder in the workspace.
        mounts.append(f"source={workspace_source}/.devcontainer,target={in_container}/.devcontainer,type=bind,readonly")
    for agent in agents:
        # Managed instructions (ask_access) and settings: the journal's hooks,
        # Bedrock, and for Codex its sandbox mode.
        mounts.append(f"source={session}/context,target={agent.managed_dir},type=bind,readonly")
    for path, (name, _content) in editor_ai_files(editor.key, "" if ask_access else None, record,
                                                    lock_installs).items():
        # The same for the editor's own AI, one file each where it reads them
        # (agents.py): Kiro's steering and hooks, Cursor's administrator hooks.
        mounts.append(f"source={session}/context/{name},target={path},type=bind,readonly")
    if ask_access:
        mounts += [
            f"source={session}/bin/{PERM_COMMAND},target={PERM_COMMAND_MOUNT},type=bind,readonly",
            # Requests go one way, answers the other: the container can never
            # plant a symlink where the host writes.
            f"source={session}/requests,target={REQUESTS_MOUNT},type=bind",
            f"source={session}/responses,target={RESPONSES_MOUNT},type=bind,readonly",
        ]
    if record:
        mounts += [
            f"source={session}/bin/{RECORD_COMMAND_NAME},target={RECORD_COMMAND},type=bind,readonly",
            f"source={session}/record,target={RECORD_MOUNT},type=bind",
            f"source={session}/record-ack,target={RECORD_ACK_MOUNT},type=bind,readonly",
        ]
        if CLAUDE_CODE in agents:
            # Claude Code started with the hooks as --settings: by the extension (the process wrapper, in the
            # settings below) and by `claude` on PATH (a terminal, a remote session's `claude -p`).
            mounts += [f"source={session}/bin/{CLAUDE_WRAPPER_NAME},target={target},type=bind,readonly"
                       for target in (CLAUDE_WRAPPER, CLAUDE_SHIM)]
    if editor.attach == ATTACH_SSH:
        mounts.append(f"source={session}/ssh,target={SSH_MOUNT},type=bind,readonly")
    for socket_path in FORWARDED_SOCKETS:
        mounts.append(f"source={session}/{SOCKET_BLOCK_FILE},target={socket_path},type=bind,readonly")
    mounts.append(f"source={session}/{CONTROL_DIR},target={CONTROL_MOUNT},type=bind,readonly")
    for host, target in read_only:
        mounts.append(f"source={host.as_posix()},target={target},type=bind,readonly")
    # The only git config git reads in the container (gitaccess.py): identity,
    # and the session's HTTPS tokens with their helper when there are any.
    mounts.append(f"source={session}/git,target={GIT_MOUNT},type=bind,readonly")
    # Git hooks and config are executed by the *host* when you later run git here.
    if git_dir.is_dir() and not git_dir.is_symlink():
        # .git bound onto itself, read-write: a mount point cannot be renamed or removed (EBUSY), so the
        # container cannot move the repository aside and put a .git of its own, with its own config and
        # hooks, where the host's git looks. Docker mounts parents before children whatever the order here,
        # so the read-only binds below stay on top of this one.
        mounts.append(f"source={workspace_source}/.git,target={in_container}/.git,type=bind")
    for git_path in ("hooks", "config"):
        if (git_dir / git_path).exists():
            mounts.append(
                f"source={workspace_source}/.git/{git_path},target={in_container}/.git/{git_path},type=bind,readonly"
            )

    run_args = [
        # How the tool finds this container again: Dev Containers' own
        # local_folder label holds the path as the editor spells it (a UNC path
        # on WSL).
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
    if editor.attach == ATTACH_SSH:
        # The SSH host is the container's name: the ProxyCommand runs
        # `docker exec -i %n`, so one static entry serves every session.
        run_args.append(f"--name={ssh_host(ws_hash)}")
    if network:
        # Own network namespace, so sessions cannot reach each other's IDE
        # websocket or any other container on the default bridge.
        run_args.append(f"--network={network}")
    if proxy_env:
        # On the internal network no name outside it resolves (see NO_DNS).
        run_args.append(f"--dns={NO_DNS}")
    # In /etc/hosts, ahead of any DNS answer.
    run_args += [f"--add-host={name}:{BLOCKED_ADDRESS}" for name in blocked_hosts]

    container_env = {
        "AWS_SDK_LOAD_CONFIG": "1",
        "AWS_EC2_METADATA_DISABLED": "true",
        **{agent.home_env: agent.home for agent in agents},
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
        # Dev Containers forwards the host's display only into a container whose
        # environment has none: with X0 blocked (FORWARDED_SOCKETS) it would take
        # the next free one, X1, and Wayland has no fixed path to block. These
        # point at nothing a client can reach (X0 is the blocked file).
        "DISPLAY": NO_DISPLAY,
        "WAYLAND_DISPLAY": NO_WAYLAND_DISPLAY,
    }
    timezone = host_timezone()
    if timezone:
        # The host's local time instead of UTC, so timestamps in the container
        # (shell, git, logs) match the host's clock.
        container_env["TZ"] = timezone
    if proxy_env:
        container_env.update(proxy_env)
    if agent_cli and CLAUDE_CODE in agents:
        # The CLI was baked into the image; it must not download a newer copy of
        # itself at run time (rebuild the tools image to update). Codex's check
        # is off in its requirements.
        container_env["DISABLE_AUTOUPDATER"] = "1"

    # The built-in extensions (the agents' first, then Live Preview unless the
    # config leaves it out); the config's `extensions` are added after them.
    extension_ids = session_extensions(agents, editor, extensions or [])

    # No postStartCommand: every tool is already in the image and the login needs
    # no wiring inside the container, so nothing runs at start.
    return {
        # The name ends up in the editor's window title ("[Dev Container: ...]"),
        # which is how the tool finds this session's window to close it at stop.
        "name": f"{agents_title(agents) if agents else editor.name} Session {ws_hash}",
        "image": image or devcontainer_image(agent_cli, tools, agents),
        "init": True,
        "updateRemoteUserUID": True,
        "customizations": {"vscode": {
            "extensions": extension_ids,
            "settings": {
                # The editor must not answer git in the container with the account
                # signed in on the host: no askpass in terminals, no GitHub
                # session for git operations (gitaccess.py).
                "git.terminalAuthentication": False,
                "github.gitAuthentication": False,
                # Bedrock needs no claude.ai sign-in; the extension must not ask for one.
                **({"claudeCode.disableLoginPrompt": True} if bedrock and CLAUDE_CODE in agents else {}),
                # The extension starts Claude Code through cactus-claude, which adds the journal's hooks: a
                # machine setting, which a workspace's .vscode/settings.json cannot override.
                **({"claudeCode.claudeProcessWrapper": CLAUDE_WRAPPER} if record and CLAUDE_CODE in agents else {}),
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
    file mounted over the sockets VS Code forwards (see FORWARDED_SOCKETS),
    the control directory and the journal's two directories. They must exist
    before the container starts: Docker makes a missing bind source into a
    *directory*, which would not shadow a socket, and one owned by root.
    """
    path = session_dir / SOCKET_BLOCK_FILE
    if not path.exists():
        path.touch(mode=0o400)
    # Readable by anyone: they hold no secret, and the container user may not
    # map to the host user (colima, podman). The record directory is the
    # container's to write to, like the permission requests one.
    for name in (CONTROL_DIR, "record-ack", "context"):
        (session_dir / name).mkdir(mode=0o755, exist_ok=True)
    # 0700 with chmod, not with mkdir's mode, which the umask can narrow.
    record = session_dir / "record"
    record.mkdir(exist_ok=True)
    try:
        record.chmod(0o700)
    except OSError:
        pass


def devcontainer_file(workspace_path: Path, session_id: str, editor: Editor = VSCODE,
                      cactus_home: Optional[Path] = None) -> Path:
    """
    Where the session's devcontainer.json goes. With Dev Containers, in the
    workspace's `.devcontainer/`, where the editor's extension looks for it.
    An editor that attaches over SSH never reads it: cactus starts the
    container itself (sshremote.start_container, `--config`), so the file
    stays in the session's directory on the host and the workspace gets no
    `.devcontainer` at all.
    """
    if editor.attach == ATTACH_SSH:
        base = cactus_home or Path.home() / BASE_DIR_NAME
        return base / "sessions" / session_id / "devcontainer" / "devcontainer.json"
    return workspace_path / ".devcontainer" / "devcontainer.json"


def write_devcontainer_json(
    workspace_path: Path,
    ws_hash: str,
    session_id: str,
    network: Optional[str] = None,
    ask_access: bool = False,
    agent_cli: bool = False,
    extensions: Optional[list[str]] = None,
    tools: Optional[list[str]] = None,
    aws_credentials: bool = True,
    bedrock: bool = False,
    proxy_env: Optional[dict[str, str]] = None,
    cactus_home: Optional[Path] = None,
    agents: Union[Agent, Sequence[Agent]] = CLAUDE_CODE,
    editor: Editor = VSCODE,
    record: bool = True,
    lock_installs: bool = False,
    image: Optional[str] = None,
    read_only: Sequence[tuple[Path, str]] = (),
    blocked_hosts: Sequence[str] = (),
) -> list[str]:
    """
    Write the session's devcontainer.json where devcontainer_file says.

    Refuses to write through symlinks: the previous session had write access to
    the workspace, and following a `.devcontainer` symlink would turn that into
    an arbitrary write on the host.

    Returns:
        The git paths that were mounted read-only, for reporting.
    """
    target = devcontainer_file(workspace_path, session_id, editor, cactus_home)
    for path in (target.parent, target):
        if path.is_symlink():
            raise WorkspaceSafetyError(f"{path} is a symlink. Refusing to write through it - remove it and re-run.")

    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    config = generate_devcontainer_json(
        workspace_path, ws_hash, session_id, network, ask_access, agent_cli, extensions, tools,
        aws_credentials, bedrock, proxy_env, cactus_home, agents, editor, record, lock_installs, image, read_only,
        blocked_hosts,
    )
    target.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")

    return [f".git/{p}" for p in ("hooks", "config") if any(f"/.git/{p}," in m for m in config["mounts"])]


# --- Docker -----------------------------------------------------------------


def image_exists(image: str) -> bool:
    """True when the engine has the image (a build that failed leaves none)."""
    return _docker("image", "inspect", "--format", "{{.Id}}", image).returncode == 0


def ensure_devcontainer_image(
    image: str, agent_cli: bool = False, tools: Optional[list[str]] = None,
    agents: Union[Agent, Sequence[Agent]] = CLAUDE_CODE, aws_mcp: bool = False, ca: str = "",
) -> tuple[bool, str]:
    """
    Build the tools image if it is not present, so the container start is a plain
    run with nothing to download. Reused across sessions.

    Args:
        tools: extra Ubuntu packages to install (the config's `tools`; already
            validated as package names, so they are passed as one build arg),
            and `-<tool>` for a built-in one to leave out.
        aws_mcp: also AWS's MCP proxy (mcp_only).
        ca: the extra CAs (extra_ca), trusted from the build's first download.

    Returns:
        (built, message). `built` is True when a build ran, False when the image
        was already there or Docker was unreachable; the message is for the user.
    """
    digest = with_ca(dockerfile_digest(), ca)
    existing = _docker("image", "inspect", "--format", f"{{{{index .Config.Labels \"{DOCKERFILE_LABEL}\"}}}}", image)
    if existing.returncode == 0:
        if existing.stdout.strip() == digest and digest:
            return False, f"Tools image {image}: ready."
        reason = "rebuilding it (the Dockerfile or the extra CAs changed)"
        print(f"Tools image {image} was built from a different Dockerfile; {reason}...")
    else:
        print(f"Building the tools image {image} from {DEVCONTAINER_IMAGE_DIR} (first time only; a few minutes)...")
    result = _docker(
        "build", "--pull",
        # The CLIs' npm packages, separated by spaces (validated names: agents.py).
        "--build-arg", f"AGENT_CLI_PACKAGE={' '.join(a.cli_package for a in as_agents(agents)) if agent_cli else ''}",
        "--build-arg", f"EXTRA_APT_PACKAGES={' '.join(sorted(added(tools or [])))}",
        # The built-in tools the config leaves out (validated: config.REMOVABLE_TOOLS).
        "--build-arg", f"WITHOUT_TOOLS={' '.join(sorted(removed(tools or [])))}",
        "--build-arg", f"AWS_MCP_PROXY={'1' if aws_mcp else ''}",
        *ca_build_args(ca),
        "--label", f"{DOCKERFILE_LABEL}={digest}",
        "-t", image, str(DEVCONTAINER_IMAGE_DIR),
        timeout=IMAGE_BUILD_TIMEOUT,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "unreachable").strip()[-400:]
        if existing.returncode == 0:  # a failed build leaves the image it would have replaced
            return False, (f"Warning: could not rebuild the tools image {image} (docker: {detail}). "
                           f"This session starts from the one built before.")
        return False, (f"Could not build the tools image {image} (docker: {detail}). Its first build downloads "
                       f"the AWS CLI, Terraform and Ubuntu packages; behind a proxy that inspects TLS, put its CA "
                       f"in ~/.cactus/ca-certificates.pem (docs/troubleshooting.md).")
    return True, f"Tools image {image}: built."


# --- the user's own layer (`dockerfile:`) --------------------------------------
#
# What the user's Dockerfile says runs as root while the image is built, and
# the agent then works in the result, so the file must be out of every
# container's reach: it is named, never given as a path, and lives in
# ~/.cactus/dockerfiles, which nothing mounts; a symbolic link, or a file
# another user may write, is refused. The build has no context besides the
# Dockerfile itself (no COPY of the host's files, which the agent would then
# read), and cactus writes its FROM: the layer always sits on the tools image,
# whose user it gives back at the end. The editor's image goes on top of it.

USER_IMAGE_LABEL = "cactus.user-image"
USER_KEY_LABEL = "cactus.user-key"
MAX_DOCKERFILE_BYTES = 64 * 1024
_FROM = re.compile(r"^\s*FROM(\s|$)", re.IGNORECASE)


class DockerfileError(Exception):
    """The user's Dockerfile cannot be read or built; the session does not start without it."""


def read_user_dockerfile(path: Path) -> str:
    """
    The text of the user's Dockerfile at `path` (Layout.dockerfile), checked:
    a regular file in a real directory, both owned by this user and writable
    by no one else, at most MAX_DOCKERFILE_BYTES of UTF-8, with no FROM.

    Raises:
        DockerfileError: with what to do.
    """
    # Inside a ~/.cactus that is ours and closed to everyone else (Layout makes it 0700), group or
    # other write bits below it reach no one: Ubuntu's default umask (002) must not refuse the file.
    try:
        base = os.lstat(path.parent.parent)
        private = stat.S_ISDIR(base.st_mode) and not base.st_mode & 0o077 and \
            (not hasattr(os, "getuid") or base.st_uid == os.getuid())
    except OSError:
        private = False
    for target, kind in ((path.parent, "directory"), (path, "file")):
        try:
            st = os.lstat(target)
        except FileNotFoundError:
            raise DockerfileError(f"{path} does not exist: write it there (a Dockerfile without FROM: cactus "
                                  f"builds it on the tools image)") from None
        except OSError as e:
            raise DockerfileError(f"{target}: {e.strerror}") from e
        if stat.S_ISLNK(st.st_mode) or not (stat.S_ISDIR(st.st_mode) if kind == "directory" else stat.S_ISREG(st.st_mode)):
            raise DockerfileError(f"{target} must be a {kind}, not a symbolic link or anything else")
        if hasattr(os, "getuid") and (st.st_uid != os.getuid() or (not private and st.st_mode & 0o022)):
            raise DockerfileError(f"{target} must be yours and writable by you alone: chmod go-w {target}")
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as handle:
            data = handle.read(MAX_DOCKERFILE_BYTES + 1)
    except OSError as e:
        raise DockerfileError(f"{path}: {e.strerror}") from e
    if len(data) > MAX_DOCKERFILE_BYTES:
        raise DockerfileError(f"{path} is larger than {MAX_DOCKERFILE_BYTES // 1024} KiB")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise DockerfileError(f"{path} is not UTF-8 text") from None
    continued = False
    for number, line in enumerate(text.splitlines(), 1):
        if not continued and _FROM.match(line):
            raise DockerfileError(f"{path}, line {number}: no FROM: the layer is built on the tools image, and "
                                  f"cactus writes its FROM")
        stripped = line.rstrip()
        continued = stripped.endswith("\\") or (continued and (not stripped or stripped.lstrip().startswith("#")))
    if continued:  # the USER line cactus adds after it would become part of the last instruction
        raise DockerfileError(f"{path} ends inside an instruction (a line continued with \\)")
    return text


def user_image_name(tools_image: str, name: str) -> str:
    """The tools image's name with the layer's: one image per tools image and Dockerfile name."""
    return f"{tools_image}-user-{name}"


def user_dockerfile(tools_image: str, user: str, content: str) -> str:
    """The Dockerfile built: the tools image, the user's instructions, then the tools image's user back."""
    return "\n".join([
        "# Generated by cactus (devcontainer.py): the user's Dockerfile on the tools image.",
        f"FROM {tools_image}",
        content.rstrip("\n"),
        f"USER {user or 'root'}",
        "",
    ])


def ensure_user_image(tools_image: str, name: str, content: str) -> tuple[str, str]:
    """
    The user's layer on `tools_image`, built when missing or when the
    Dockerfile or the tools image changed (its key); an older image of the
    same name is then removed (one a container still uses stays). No --pull:
    the base is the local tools image.

    Returns:
        (image, message).

    Raises:
        DockerfileError: the tools image is missing or the build failed.
    """
    base = _docker("image", "inspect", "--format", "{{.Id}} {{.Config.User}}", tools_image)
    fields = base.stdout.split()
    if base.returncode != 0 or not fields:
        raise DockerfileError(f"the tools image {tools_image} is not there to build on")
    tools_id, user = fields[0], (fields[1] if len(fields) > 1 else "root")
    key = hashlib.sha256(json.dumps([tools_id, content]).encode()).hexdigest()
    image = user_image_name(tools_image, name)
    found = _docker("image", "inspect", "--format", f'{{{{index .Config.Labels "{USER_KEY_LABEL}"}}}}', image)
    if found.returncode == 0 and found.stdout.strip() == key:
        return image, f"Your image {image}: ready."
    print(f"Building your image {image} from ~/.cactus/dockerfiles/{name}.Dockerfile on {tools_image}...")
    with tempfile.TemporaryDirectory(prefix="cactus-user-image-") as context:
        Path(context, "Dockerfile").write_text(user_dockerfile(tools_image, user, content), encoding="utf-8")
        result = _docker("build", "--label", f"{USER_IMAGE_LABEL}={image}", "--label", f"{USER_KEY_LABEL}={key}",
                         "-t", image, context, timeout=IMAGE_BUILD_TIMEOUT)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "docker unreachable").strip()[-600:]
        raise DockerfileError(f"its build failed:\n{detail}")
    removed = remove_older_images(image, USER_IMAGE_LABEL)
    return image, f"Your image {image}: built" + (f" ({removed} older image(s) removed)." if removed else ".")


def remove_older_images(name: str, label: str) -> int:
    """
    Remove the images an earlier build of `name` left (those whose `label`
    is `name`), and what the Dev Containers CLI derived from them (its
    per-workspace user-id images inherit the labels): children before
    parents, by retrying what failed once. Never forced: an image a container
    still uses stays. Returns how many went.
    """
    current = _docker("image", "inspect", "--format", "{{.Id}}", name).stdout.strip()
    listed = _docker("image", "ls", "-a", "--no-trunc", "--filter", f"label={label}={name}", "--format", "{{.ID}}")
    if listed.returncode != 0 or not current:
        return 0
    pending = [i for i in dict.fromkeys(listed.stdout.split()) if i != current]
    removed = 0
    for _attempt in range(2):
        left = []
        for image in pending:
            if _docker("image", "rm", image).returncode == 0:
                removed += 1
            else:
                left.append(image)
        pending = left
    return removed


def image_identity(image: str) -> Optional[dict[str, str]]:
    """{name, id, created} of a local image, for a session's record; None when Docker does not have it."""
    found = _docker("image", "inspect", "--format", "{{.Id}} {{.Created}}", image)
    fields = found.stdout.split()
    if found.returncode != 0 or len(fields) < 2:
        return None
    return {"name": image, "id": fields[0], "created": fields[1]}


def container_image(container_id: str) -> Optional[str]:
    """The id of the image a container was made from (Dev Containers' per-workspace one), or None."""
    found = _docker("container", "inspect", "--format", "{{.Image}}", container_id)
    return found.stdout.strip() or None if found.returncode == 0 else None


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
    """Find the devcontainer by the tool's own WORKSPACE_LABEL."""
    result = _docker("ps", "-aq", "--filter", f"label={WORKSPACE_LABEL}={workspace_hash(workspace_path)}")
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout.split()[0]
    return None


def running_container(workspace_path: str) -> Optional[str]:
    """The workspace's devcontainer when it runs (find_container_by_workspace also finds a stopped one)."""
    result = _docker("ps", "-q", "--filter", f"label={WORKSPACE_LABEL}={workspace_hash(workspace_path)}")
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout.split()[0]
    return None


def container_folder(container_id: str) -> Optional[str]:
    """
    The folder the session opens in the container (/workspaces/<name>): the
    workspace, or with git.clone the session's copy, whose name differs.
    """
    result = _docker("inspect", "--format", "{{range .Mounts}}{{println .Destination}}{{end}}", container_id)
    if result.returncode != 0:
        return None
    return next((line for line in result.stdout.split() if line.startswith("/workspaces/")
                 and line.count("/") == 2), None)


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
    `docker run` arguments for a bind mount. --mount, not -v: -v reads a
    colon in the source path as its separator.
    """
    return ["--mount", f"type=bind,source={Path(source).as_posix()},target={target}" + (",readonly" if readonly else "")]


def _docker(*args: str, timeout: int = DOCKER_TIMEOUT, env: Optional[dict[str, str]] = None) -> subprocess.CompletedProcess:
    """
    Run a docker command; a missing or hung docker CLI looks like a failure.
    `env` adds to the CLI's environment: a secret that `-e NAME` passes on
    stays off the command line, where any local process could read it.
    """
    try:
        return subprocess.run(["docker", *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, env={**os.environ, **env} if env else None)
    except (subprocess.TimeoutExpired, OSError) as e:
        return subprocess.CompletedProcess(["docker", *args], returncode=1, stdout="", stderr=str(e))
