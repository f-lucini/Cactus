"""
Editors that attach over SSH (the default; Kiro's only way): everything but
the editor's own window.

For them cactus does what the Dev Containers extension does for VS Code and
Cursor, with trusted, maintained pieces, and without its bridges to the host
(its SSH agent and credential helpers, which no setting turns off):

1. The container is started by cactus with the Dev Containers CLI
   (`devcontainer up`, Microsoft's MIT reference implementation of the spec,
   the same code the extensions run), from the same devcontainer.json, kept
   in the session's directory on the host: the workspace gets no
   `.devcontainer`. The container is named after its SSH host,
   `cactus-<workspace hash>`.
2. The editor attaches with its SSH extension: Microsoft's Remote - SSH (VS
   Code), Cursor's own Remote - SSH, Open Remote - SSH (jeanp413.open-remote-ssh,
   MIT, on Open VSX; 0.4.0 or later, earlier releases lack a security fix)
   for Kiro, which may not use Microsoft's. Its host entry, one static
   `Host cactus-????????????` block in ~/.ssh/cactus.conf included from
   ~/.ssh/config, has a ProxyCommand that runs sshd on the stdin and stdout
   of `docker exec`: no daemon, no port, on the host or in the container.
   The entry refuses the agent and X11 on the client's side (IdentityAgent
   none, ForwardAgent no, ForwardX11 no), which is what holds whatever runs
   in the container; sshd is OpenSSH from the image's distribution, with a
   root-owned configuration (devcontainer-image/ssh) that refuses them too,
   with remote forwards and tunnels, and lets the editor forward only to the
   container's loopback. It is started by a wrapper there that hands it the
   container's environment (devcontainer.json's containerEnv): sshd's
   sessions would start without. None of the three extensions forwards git
   or Docker credentials of its own.
3. The editor's server and the session's extensions are installed in the
   container before the editor opens: the server from the address the editor
   itself publishes, where its SSH extension looks for it (VS Code also gets
   the CLI Remote - SSH starts it with), the extensions from the editor's
   marketplace, all downloaded inside the container. They are installed
   first in an image of the editor's, built on the tools image the first
   time (ensure_editor_image), so a session's container already has them;
   the same script, run in the container, then only adds what is missing.
   With lock_installs the extensions folder is then made read-only.

The key sshd accepts is cactus's own (~/.cactus/ssh/id_ed25519), made once
with ssh-keygen; being able to run `docker exec` is the real authentication.
DevPod was considered and not used: it has had no stable release since March
2025 and no change since November 2025, and it forwards the host's git
credentials and SSH agent into the container by default.
"""

import getpass
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from . import devcontainer
from .credentials import atomic_write
from .host import WSL, detect_platform, windows_home, wsl_distro
from .launcher import Editor, editor_cli_env, editor_version, host_editor_cli

KEY_NAME = "id_ed25519"
# On WSL, the key's copy beside the Windows user's SSH config (editor_key).
WINDOWS_KEY_NAME = "cactus_ed25519"
SSH_CONFIG_NAME = "cactus.conf"
INCLUDE_LINE = f"Include {SSH_CONFIG_NAME}"
INCLUDE_COMMENT = "# cactus: the SSH hosts of cactus sessions, for editors that attach over SSH"
# sshd -i with the container's environment (devcontainer-image/ssh/sshd): sshd
# alone would start the editor's server without containerEnv.
SSHD_COMMAND = ("/etc/cactus/sshd",)
CONTAINER_USER = "vscode"
DEVCONTAINER_CLI = "@devcontainers/cli@0.89.0"
UP_TIMEOUT = 15 * 60
PREPARE_TIMEOUT = 15 * 60
EXTENSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,63}\.[A-Za-z0-9][A-Za-z0-9-]{0,63}$")


class SSHRemoteError(Exception):
    """The container or the SSH entry could not be set up; the message says what to do."""


def client_key(cactus_home: Path) -> Path:
    """
    cactus's own SSH key (~/.cactus/ssh/id_ed25519), made once. Only cactus
    session containers accept it, and only through `docker exec`.
    """
    key = cactus_home / "ssh" / KEY_NAME
    if key.exists() and key.with_suffix(".pub").exists():
        return key
    keygen = shutil.which("ssh-keygen")
    if keygen is None:
        raise SSHRemoteError("ssh-keygen was not found: install the OpenSSH client")
    key.parent.mkdir(parents=True, exist_ok=True)
    try:
        key.parent.chmod(0o700)
    except OSError:
        pass
    result = subprocess.run([keygen, "-q", "-t", "ed25519", "-N", "", "-C", "cactus", "-f", str(key)],
                            capture_output=True, text=True, timeout=30)
    if result.returncode != 0:
        raise SSHRemoteError(f"ssh-keygen failed: {result.stderr.strip()}")
    return key


def write_authorized_key(key: Path, session_ssh_dir: Path) -> None:
    """The public key sshd accepts, in the session's directory mounted read-only at /run/cactus/ssh."""
    session_ssh_dir.mkdir(parents=True, exist_ok=True)
    public = key.with_suffix(".pub").read_text(encoding="utf-8").strip()
    target = session_ssh_dir / "authorized_keys"
    target.write_text(public + "\n", encoding="utf-8")
    target.chmod(0o644)  # read by sshd as the container user, who may not map to the host user


# --- the SSH entry ------------------------------------------------------------------


def editor_ssh_dir() -> Path:
    """Where the editor looks for its SSH config: the Windows user's ~/.ssh when cactus runs in WSL."""
    if detect_platform() == WSL:
        home = windows_home()
        if home is None:
            raise SSHRemoteError("cannot find your Windows home directory (USERPROFILE) for the editor's SSH config")
        return home / ".ssh"
    return Path.home() / ".ssh"


def proxy_command() -> str:
    """
    The ProxyCommand, as the editor runs it: through wsl.exe when the editor
    is on Windows and Docker in WSL. Forward slashes: the editor splits the
    line as OpenSSH does, and a backslash is an escape there.
    """
    exec_sshd = f"docker exec -i -u {CONTAINER_USER} %n {' '.join(SSHD_COMMAND)}"
    if detect_platform() == WSL:
        # As this user: wsl.exe would run as the distro's default one, whose
        # docker context and group may not be cactus's.
        return f"C:/Windows/System32/wsl.exe -d {wsl_distro()} -u {getpass.getuser()} -e {exec_sshd}"
    return exec_sshd


def editor_key(key: Path, ssh_dir: Optional[Path] = None) -> Path:
    """
    The key as the editor's ssh reads it. On WSL, a copy in the Windows
    user's ~/.ssh: Windows' OpenSSH refuses a private key whose permissions
    look open, as every file under \\\\wsl.localhost does, while there it
    takes the profile's (the user, SYSTEM, Administrators). The key only lets
    the editor through `docker exec`, which needs this machine's Docker
    anyway. Elsewhere, the key itself.
    """
    if detect_platform() != WSL:
        return key
    target = (ssh_dir or editor_ssh_dir()) / WINDOWS_KEY_NAME
    content = key.read_text(encoding="utf-8")
    if not target.is_file() or target.read_text(encoding="utf-8", errors="replace") != content:
        atomic_write(target, content, 0o600)
    return target


def identity_file(key: Path) -> str:
    """
    The key's path as the editor sees it (on WSL, the Windows form of the
    copy under /mnt/<drive>), quoted when it has a space (C:/Users/John
    Smith): OpenSSH reads every included file whole, and a bad line there
    breaks every ssh on the machine.
    """
    path = key.as_posix()
    if detect_platform() == WSL:
        drive = re.match(r"^/mnt/([a-zA-Z])(/.*)$", path)
        path = f"{drive.group(1).upper()}:{drive.group(2)}" if drive else f"//wsl.localhost/{wsl_distro()}{path}"
    return f'"{path}"' if " " in path else path


def host_entry(key: Path) -> str:
    """
    The one block every session's SSH host uses: `cactus-` and the 12
    characters of a workspace hash. OpenSSH reads `?` as one character;
    Open Remote - SSH's parser (ssh-config 5.3) as at most one, so there the
    pattern is only narrower than `cactus-*`. Nothing of the host's reaches
    the container through it: no agent, no X11, and the session's sshd
    refuses remote forwards (the editor's own forwards, to its server, go
    the other way).
    """
    null = "NUL" if detect_platform() == WSL else "/dev/null"
    return "\n".join([
        "# Written by cactus: the containers of cactus sessions, for editors that attach",
        "# over SSH. The ProxyCommand runs sshd on the stdin and stdout of",
        "# `docker exec`: nothing listens. The host key is not checked, because the",
        "# transport is docker exec into a container named here, not the network.",
        "Host cactus-????????????",
        f"  User {CONTAINER_USER}",
        f"  ProxyCommand {proxy_command()}",
        f"  IdentityFile {identity_file(key)}",
        "  IdentitiesOnly yes",
        "  IdentityAgent none",
        "  ForwardAgent no",
        "  ForwardX11 no",
        "  StrictHostKeyChecking no",
        f"  UserKnownHostsFile {null}",
        "",
    ])


def ensure_ssh_config(key: Path, ssh_dir: Optional[Path] = None) -> list[str]:
    """
    Write ~/.ssh/cactus.conf and include it from the top of ~/.ssh/config
    (first match wins in SSH config, so the entry must come before a
    `Host *` that, say, forwards an agent); on WSL, with the key's copy
    beside it (editor_key). Idempotent.

    Returns:
        What was changed, for the terminal.
    """
    ssh_dir = ssh_dir or editor_ssh_dir()
    changed = []
    ssh_dir.mkdir(parents=True, exist_ok=True)
    conf = ssh_dir / SSH_CONFIG_NAME
    entry = host_entry(editor_key(key, ssh_dir))
    newline = "\r\n" if detect_platform() == WSL else "\n"
    if not conf.exists() or conf.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n") != entry:
        with open(conf, "w", encoding="utf-8", newline=newline) as f:
            f.write(entry)
        changed.append(f"wrote {conf}")
    main = ssh_dir / "config"
    current = main.read_text(encoding="utf-8", errors="replace") if main.exists() else ""
    if not any(line.strip() == INCLUDE_LINE for line in current.splitlines()):
        # Replaced whole, never left half-written: it is the user's own file.
        # A symlinked config (dotfiles) is written where it points.
        target = main.resolve() if main.is_symlink() else main
        mode = os.stat(target).st_mode & 0o777 if target.exists() else 0o600
        atomic_write(target, f"{INCLUDE_COMMENT}\n{INCLUDE_LINE}\n\n{current}".replace("\n", newline), mode)
        changed.append(f"added `{INCLUDE_LINE}` at the top of {main}")
    if detect_platform() == WSL:
        changed += windows_permissions(ssh_dir)
    return changed



# The editors whose SSH extension asks a new host's platform on Windows, their
# user settings folder under %APPDATA%, and whether its setting takes a `*`
# (Remote - SSH does, Cursor's takes only host names).
PLATFORM_PROMPT = {"vscode": ("Code", True), "cursor": ("Cursor", False)}
REMOTE_PLATFORM = "remote.SSH.remotePlatform"
# The SSH extension's wait for the first connection (its default: 15 seconds). On WSL the first one
# starts ssh.exe, wsl.exe and `docker exec` cold, each scanned by an endpoint protection on a corporate
# machine: "connecting with SSH timed out", where Retry, with all of it warm, works.
CONNECT_TIMEOUT = "remote.SSH.connectTimeout"
CONNECT_TIMEOUT_SECONDS = 60


def ensure_remote_platform(editor: Editor, host: str, home: Optional[Path] = None) -> list[str]:
    """
    On WSL, tell the editor on Windows that cactus's hosts are Linux, in its
    user settings (remote.SSH.remotePlatform): its SSH extension otherwise
    asks for each new host, and waits until you answer. VS Code gets one
    `cactus-*` entry, Cursor the session's host. A connect timeout under
    CONNECT_TIMEOUT_SECONDS (or none: the extension's 15 seconds) is raised
    to it, for the first connection's cold start; a longer one the user set
    is kept. The settings are changed only when they are plain JSON: a file
    with comments is the user's to edit, and the lines to add are printed
    instead.

    Returns:
        What was changed, or what to add by hand, for the terminal.
    """
    if detect_platform() != WSL or editor.key not in PLATFORM_PROMPT:
        return []
    folder, wildcard = PLATFORM_PROMPT[editor.key]
    key = "cactus-*" if wildcard else host
    home = home or windows_home()
    if home is None:
        return []
    settings = home / "AppData" / "Roaming" / folder / "User" / "settings.json"
    by_hand = [f'{editor.name} asks the remote platform: choose Linux, or add "{REMOTE_PLATFORM}": '
               f'{{"{key}": "linux"}} and "{CONNECT_TIMEOUT}": {CONNECT_TIMEOUT_SECONDS} to its user settings '
               f'({settings})']
    try:
        text = settings.read_text(encoding="utf-8-sig") if settings.is_file() else ""
        current = json.loads(text) if text.strip() else {}
    except (OSError, ValueError):
        return by_hand
    platforms = current.get(REMOTE_PLATFORM, {}) if isinstance(current, dict) else None
    if not isinstance(platforms, dict):
        return by_hand
    changes = []
    if not (platforms.get(key) == "linux" or (not wildcard and platforms.get("cactus-*") == "linux")):
        current[REMOTE_PLATFORM] = {**platforms, key: "linux"}
        changes.append(f'"{REMOTE_PLATFORM}": {{"{key}": "linux"}}, so {editor.name} does not ask')
    timeout = current.get(CONNECT_TIMEOUT)
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout < CONNECT_TIMEOUT_SECONDS:
        current[CONNECT_TIMEOUT] = CONNECT_TIMEOUT_SECONDS
        changes.append(f'"{CONNECT_TIMEOUT}": {CONNECT_TIMEOUT_SECONDS}, so the first connection has time to start')
    if not changes:
        return []
    try:
        settings.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(settings, json.dumps(current, indent=4, ensure_ascii=False) + "\n", 0o644)
    except OSError:
        return by_hand
    return [f"added {change} (in {settings})" for change in changes]

# Windows' OpenSSH, as the editors run it; what it says of a file other accounts may open.
WINDOWS_SSH = "ssh.exe"
WINDOWS_SSH_KEYGEN = "ssh-keygen.exe"
BAD_PERMISSIONS = re.compile(r"bad (owner or )?permissions|unprotected private key", re.IGNORECASE)
# SYSTEM and Administrators, which Windows' OpenSSH accepts beside the user, as
# icacls takes them in every language.
WINDOWS_TRUSTED_SIDS = ("S-1-5-18", "S-1-5-32-544")


def windows_permissions(ssh_dir: Path) -> list[str]:
    """
    On WSL, make sure Windows' OpenSSH accepts the files the editor's ssh
    reads: ~/.ssh/config, cactus.conf and the key. Files written from WSL
    take the permissions of the Windows profile, and some profiles let
    another account in (a local account a company adds, say): then ssh.exe
    refuses them ("Bad owner or permissions") and no SSH host works, cactus's
    or any other. ssh.exe and ssh-keygen.exe are asked, as they are the
    judges; when they refuse, the three files are kept to the user, SYSTEM
    and Administrators (as Microsoft's OpenSSH documentation says), which
    changes nothing they could do before.

    Returns:
        What was changed, for the terminal.

    Raises:
        SSHRemoteError: the files are still refused.
    """
    files = [ssh_dir / "config", ssh_dir / SSH_CONFIG_NAME, ssh_dir / WINDOWS_KEY_NAME]
    files = [f for f in files if f.is_file()]
    refused = _windows_ssh_refuses(ssh_dir)
    if not refused:
        return []
    user = _windows_user_sid(ssh_dir)
    if not user:
        raise SSHRemoteError(f"Windows' OpenSSH refuses your SSH files ({refused}); cannot read your Windows "
                             f"account (whoami.exe) to restrict their permissions")
    grants = [f"*{sid}:F" for sid in (*WINDOWS_TRUSTED_SIDS, user)]
    for file in files:
        _windows_run(["icacls.exe", _windows_path(file), "/inheritance:r", "/grant:r", *grants], ssh_dir)
    still = _windows_ssh_refuses(ssh_dir)
    if still:
        raise SSHRemoteError(f"Windows' OpenSSH refuses your SSH files: {still}")
    return [f"Windows' OpenSSH refused your SSH files ({refused}): {', '.join(f.name for f in files)} in "
            f"{ssh_dir} kept to your Windows account, SYSTEM and Administrators"]


def _windows_ssh_refuses(ssh_dir: Path) -> Optional[str]:
    """ssh.exe's complaint about the config or the key ("" when none), or None when ssh.exe cannot be run."""
    if not shutil.which(WINDOWS_SSH):
        return None
    out = _windows_run([WINDOWS_SSH, "-G", "cactus-000000000000"], ssh_dir)
    key = ssh_dir / WINDOWS_KEY_NAME
    if key.is_file() and shutil.which(WINDOWS_SSH_KEYGEN):
        out += "\n" + _windows_run([WINDOWS_SSH_KEYGEN, "-y", "-P", "", "-f", _windows_path(key)], ssh_dir)
    found = [line.strip() for line in out.splitlines() if BAD_PERMISSIONS.search(line)]
    return found[-1] if found else ""


def _windows_user_sid(ssh_dir: Path) -> str:
    """The Windows user's SID, from `whoami /user` ("domain\\user","S-1-...")."""
    fields = _windows_run(["whoami.exe", "/user", "/fo", "csv", "/nh"], ssh_dir).strip().split(",")
    sid = fields[-1].strip().strip('"') if fields else ""
    return sid if re.fullmatch(r"S-1-[0-9-]+", sid) else ""


def _windows_path(path: Path) -> str:
    return subprocess.run(["wslpath", "-w", str(path)], capture_output=True, text=True).stdout.strip()


def _windows_run(command: list[str], cwd: Path) -> str:
    """A Windows program's output (stdout and stderr), run from a Windows folder: a WSL one makes some of them warn."""
    try:
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                timeout=30, cwd=cwd)
    except (subprocess.SubprocessError, OSError) as e:
        return str(e)
    return f"{result.stdout}\n{result.stderr}"


# --- the container ----------------------------------------------------------------------


def devcontainer_cli() -> list[str]:
    """`devcontainer`, or the pinned release through npx."""
    found = shutil.which("devcontainer")
    if found:
        return [found]
    npx = shutil.which("npx")
    if npx:
        return [npx, "-y", DEVCONTAINER_CLI]
    raise SSHRemoteError("sessions that attach over SSH need the Dev Containers CLI, which needs Node.js: "
                         "npm install -g @devcontainers/cli")


def start_container(workspace: Path, config: Optional[Path] = None) -> str:
    """
    `devcontainer up` on the workspace's generated devcontainer.json, as the
    Dev Containers extension would. Returns the container id.

    `config`: the file's place when it is not the workspace's
    `.devcontainer/` (an SSH session's, in its directory on the host:
    devcontainer.devcontainer_file). The workspace folder is still given, for
    the variables and the labels it sets.
    """
    command = [*devcontainer_cli(), "up", "--workspace-folder", str(workspace),
               *(["--config", str(config)] if config else [])]
    print(f"Starting the container with the Dev Containers CLI ({' '.join(devcontainer_cli())} up)...")
    try:
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                timeout=UP_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError) as e:
        raise SSHRemoteError(f"devcontainer up failed: {e}") from e
    outcome = _last_json(result.stdout)
    if result.returncode != 0 or outcome.get("outcome") != "success" or not outcome.get("containerId"):
        detail = outcome.get("message") or (result.stderr or result.stdout).strip()[-1500:]
        raise SSHRemoteError(f"devcontainer up failed: {detail}")
    return str(outcome["containerId"])


# The editor's server and the session's extensions, installed in the container
# user's home: in the container before the editor connects (prepare_editor_server),
# or once in an image derived from the tools image (ensure_editor_image). One
# script for both, so the session's run finds what the image holds and skips it.
# Values are passed as arguments, never pasted into the script.
PREPARE_SCRIPT = r'''
set -eu
commit="$1"; data="$HOME/$2"; server="$3"; settings="$4"
server_url="$5"; server_path="$6"; cli_url="$7"; cli_path="$8"; latest_url="$9"; shift 9
mkdir -p "$data/data/Machine"
printf '%s\n' "$settings" > "$data/data/Machine/settings.json"
case "$(uname -m)" in x86_64) arch=x64 ;; aarch64|arm64) arch=arm64 ;; *) arch="$(uname -m)" ;; esac
fill() {  # fill <template> [commit]
  printf '%s' "$1" | sed -e "s/\${commit}/${2:-$commit}/g" -e "s/\${os}/linux/g" -e "s/\${arch}/$arch/g"
}
fetch() {  # fetch <url> <directory> [tar options]: a tar.gz unpacked there
  mkdir -p "$2"
  tmp="$(mktemp)"
  status=0
  { curl -fsSL --retry 3 --connect-timeout 20 -o "$tmp" "$1" && tar -xzf "$tmp" -C "$2" "${@:3}"; } || status=$?
  rm -f "$tmp"
  return $status
}
dir="$data/$(fill "$server_path")"
[ -x "$dir/bin/$server" ] || fetch "$(fill "$server_url")" "$dir" --strip-components 1
if [ -n "$latest_url" ]; then
  # The latest release too, when it is another (latest_server); without it
  # the editor waits for its download. Best effort.
  latest="$(curl -fsSL --retry 2 --connect-timeout 20 "$(fill "$latest_url")" \
            | grep -o '"version": *"[0-9a-f]\{40\}"' | grep -o '[0-9a-f]\{40\}' | head -n 1)" || latest=""
  other="$data/$(fill "$server_path" "$latest")"
  if [ -n "$latest" ] && [ "$latest" != "$commit" ] && [ ! -x "$other/bin/$server" ] \
     && ! fetch "$(fill "$server_url" "$latest")" "$other" --strip-components 1; then
    rm -rf "$other"
    rmdir "$(dirname "$other")" 2> /dev/null || true  # VS Code's Stable-<commit>, left empty
  fi
fi
if [ -n "$cli_url" ] && [ ! -x "$data/$(fill "$cli_path")" ]; then
  # One binary, `code`, in the archive.
  fetch "$(fill "$cli_url")" "$data/.cli-download"
  mv "$data/.cli-download/code" "$data/$(fill "$cli_path")"
  rm -rf "$data/.cli-download"
fi
# What the server's own list holds (from the image) is not asked again: the
# server would start, and look each one up in the marketplace, to say so.
listed="$data/extensions/extensions.json"
args=()
for ext in "$@"; do
  if [ -f "$listed" ] && grep -qiF "\"id\":\"$ext\"" "$listed"; then echo "cactus: $ext already installed"; continue; fi
  args+=(--install-extension "$ext")
done
if [ ${#args[@]} -gt 0 ]; then "$dir/bin/$server" "${args[@]}"; fi
# The list made now, not at the server's first start: in a folder locked
# since (lock_extensions) it could not write it, and would drop the
# extensions it finds there (the session window's).
[ -f "$listed" ] || "$dir/bin/$server" --list-extensions > /dev/null
'''
ALREADY_INSTALLED = re.compile(r"^cactus: \S+ already installed$")


def _prepare_args(editor: Editor, commit: str, extensions: list[str], settings: Optional[dict],
                  latest: bool = False) -> list[str]:
    """
    PREPARE_SCRIPT's arguments: the editor's layout, the machine settings,
    the latest release's address (for the image only: in the container its
    download would only move the wait), the valid extension ids.
    """
    return [commit, editor.server_dir, editor.server_command, json.dumps(settings or {}),
            editor.server_download, editor.server_path, editor.cli_download, editor.cli_path,
            editor.latest_server if latest else "", *valid_extensions(extensions)]


def valid_extensions(extensions: list[str]) -> list[str]:
    """The extension ids that are ids (publisher.name), the only ones ever passed on."""
    return [e for e in extensions if EXTENSION_ID.match(e)]


def prepare_editor_server(container: str, editor: Editor, extensions: list[str],
                          settings: Optional[dict] = None) -> str:
    """
    Install the editor's server (the release that matches the editor on the
    host) and the session's extensions in the container, before the editor
    connects: its SSH extension would otherwise start a server with no
    extensions. Everything is downloaded inside the container, through the
    egress proxy when there is one; from the editor's image
    (ensure_editor_image) nothing is, but an extension it does not hold.
    `settings` become the server's machine settings: what the Dev Containers
    extensions take from devcontainer.json (no askpass for git, no GitHub
    session), which an SSH remote never reads.

    Returns:
        A line for the terminal.

    Raises:
        SSHRemoteError: the server or an extension could not be installed.
    """
    version, commit = editor_version(editor)
    if not commit:
        raise SSHRemoteError(f"cannot read the version of {editor.name} on this machine ({editor.command} --version)")
    args = _prepare_args(editor, commit, extensions, settings)
    count = len(valid_extensions(extensions))
    command = ["docker", "exec", "-u", CONTAINER_USER, container, "bash", "-c", PREPARE_SCRIPT, "cactus-prepare",
               *args]
    print(f"Installing the {editor.name} {version} server and {count} extension(s) in the container...")
    try:
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                timeout=PREPARE_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError) as e:
        raise SSHRemoteError(f"installing the {editor.name} server failed: {e}") from e
    if result.returncode != 0:
        raise SSHRemoteError(f"installing the {editor.name} server failed: "
                             f"{(result.stderr or result.stdout).strip()[-1500:]}")
    lines = result.stdout.splitlines()
    installed = sum("successfully installed" in line for line in lines)
    present = sum(bool(ALREADY_INSTALLED.match(line)) for line in lines)
    return (f"{editor.name} server {version} ready in the container; {installed} extension(s) installed"
            + (f", {present} already there." if present else "."))


def lock_extensions(container: str, editor: Editor) -> str:
    """
    lock_installs: the server's extensions folder, once the session's are in,
    made root's and read-only, so nothing in the session (the editor's
    Extensions view, an auto-update, `--install-extension` in a terminal)
    adds, updates or removes an extension. The server then only reads it:
    it writes extensions.json when the list changes, or when there is none
    yet (PREPARE_SCRIPT has it made first), and .obsolete when an extension
    goes. On overlayfs (the engines' default) the folder cannot be moved
    aside either: its files are in the image's layers, and moving it means
    deleting them.

    Returns:
        A line for the terminal.

    Raises:
        SSHRemoteError: the folder could not be locked.
    """
    script = r'''
set -eu
home="$(getent passwd "$1" | cut -d: -f6)"
dir="$home/$2/extensions"
mkdir -p "$dir"
chown -R root:root "$dir"
chmod -R a-w,a+rX "$dir"
'''
    command = ["docker", "exec", "-u", "root", container, "bash", "-c", script, "cactus-lock", CONTAINER_USER,
               editor.server_dir]
    try:
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                timeout=PREPARE_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError) as e:
        raise SSHRemoteError(f"locking the {editor.name} extensions failed: {e}") from e
    if result.returncode != 0:
        raise SSHRemoteError(f"locking the {editor.name} extensions failed: "
                             f"{(result.stderr or result.stdout).strip()[-800:]}")
    return f"{editor.name} extensions locked (lock_installs): none can be added, updated or removed in the session."


# --- the editor's image ------------------------------------------------------------------
#
# The server and the session's extensions are most of the time before the
# editor opens (a VS Code server is a 200 MB download, 600 MB unpacked; Claude
# Code's extension 300 MB), and every container is new. So they are installed
# once, by PREPARE_SCRIPT itself, in an image derived from the tools image, and
# devcontainer.json names that image: the session's run of the script finds
# them and skips them. The image is keyed by everything that changes what the
# script would put there; a new editor release or a rebuilt tools image makes
# a new one, which replaces the old.

EDITOR_IMAGE_LABEL = "cactus.editor-image"
EDITOR_KEY_LABEL = "cactus.editor-key"
# Extensions publish often (Claude Code's several times a week) and the image
# would keep the release it was built with: after a week the first session
# builds it again, and gets the current ones. VS Code updates its extensions
# itself, too, once the window is open.
EDITOR_IMAGE_MAX_AGE = 7 * 24 * 3600
# What an engine without BuildKit (the classic builder, Podman) says of --output.
NO_OUTPUT_FLAG = re.compile(r"--output|buildkit|unknown (flag|option)", re.IGNORECASE)


def editor_image_name(tools_image: str, editor: Editor) -> str:
    """The tools image's name with the editor's: one image per tools image and editor."""
    return f"{tools_image}-{editor.key}"


def ensure_editor_image(tools_image: str, editor: Editor, extensions: list[str]) -> tuple[Optional[str], str]:
    """
    The editor's image for this session, built when missing, keyed by
    something else (an editor or tools image update, other extensions), or
    older than EDITOR_IMAGE_MAX_AGE. The build runs on this machine's Docker
    with its network, like the tools image's; every older image of the same
    name is then removed (an image a container still uses stays).

    Returns:
        (image, message): image None when there is none to use (no editor
        on this machine, Docker or the download failed), and the session
        starts from the tools image, the server installed in the container
        as before.
    """
    version, commit = editor_version(editor)
    if not commit:
        return None, f"{editor.name} is not on this machine: no image of its server."
    base = devcontainer._docker("image", "inspect", "--format", "{{.Id}} {{.Architecture}} {{.Config.User}}", tools_image)
    fields = base.stdout.split()
    if base.returncode != 0 or len(fields) < 2:
        return None, f"Warning: tools image {tools_image} not found: {editor.name}'s server is installed in the container."
    tools_id, arch, user = fields[0], fields[1], (fields[2] if len(fields) > 2 else "root")
    ids = sorted(set(valid_extensions(extensions)))
    args = _prepare_args(editor, commit, ids, None, latest=True)
    key = hashlib.sha256(json.dumps([PREPARE_SCRIPT, tools_id, arch, args]).encode()).hexdigest()
    name = editor_image_name(tools_image, editor)

    found = devcontainer._docker("image", "inspect", "--format",
                    f'{{{{index .Config.Labels "{EDITOR_KEY_LABEL}"}}}} {{{{.Created}}}}', name)
    if found.returncode == 0:
        have, _, created = found.stdout.strip().partition(" ")
        age = _age_seconds(created)
        if have == key and age is not None and age < EDITOR_IMAGE_MAX_AGE:
            return name, f"{editor.name} image {name}: ready ({editor.name} {version}, {len(ids)} extension(s))."
        reason = "a week old: refreshing its extensions" if have == key else "for another release or extensions"
        print(f"{editor.name} image {name} is {reason}; building it again (a minute or two)...")
    else:
        print(f"Building the {editor.name} image {name}: its {version} server and {len(ids)} extension(s), "
              f"installed once instead of in every session (a minute or two)...")
    labels = {EDITOR_IMAGE_LABEL: name, EDITOR_KEY_LABEL: key, "cactus.editor": editor.key,
              "cactus.editor-commit": commit, "cactus.arch": arch, "cactus.tools-image-id": tools_id,
              "cactus.extensions": " ".join(ids)}
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="cactus-editor-image-") as context:
        Path(context, "prepare.sh").write_text(PREPARE_SCRIPT, encoding="utf-8")
        Path(context, "Dockerfile").write_text(editor_dockerfile(tools_image, user, args), encoding="utf-8")
        build = ["build", "--no-cache", *[f"--label={k}={v}" for k, v in labels.items()]]
        # Layers stored uncompressed: compressing a gigabyte (BuildKit with
        # containerd's image store) took longer than downloading it. An engine
        # without BuildKit has no --output, and stores layers as they are.
        result = devcontainer._docker(*build, "--output", f"type=image,name={name},compression=uncompressed",
                                      context, timeout=PREPARE_TIMEOUT)
        if result.returncode != 0 and NO_OUTPUT_FLAG.search(result.stderr or ""):
            result = devcontainer._docker(*build, "-t", name, context, timeout=PREPARE_TIMEOUT)
    if result.returncode != 0:
        return None, (f"Warning: could not build the {editor.name} image ("
                      f"{(result.stderr or result.stdout or 'docker unreachable').strip()[-400:]}); its server is "
                      f"installed in the container instead.")
    removed = _remove_older(name)
    return name, (f"{editor.name} image {name}: built in {time.monotonic() - started:.0f} s; the next sessions "
                  f"start from it" + (f" ({removed} older image(s) removed)." if removed else "."))


def editor_dockerfile(tools_image: str, user: str, args: list[str]) -> str:
    """
    The editor image's Dockerfile: PREPARE_SCRIPT run as the container user,
    in exec form (no shell between Docker and the arguments, which reach the
    script as they are). The tools image's user is put back (root, the base
    image's): the Dev Containers CLI drives the image as it would the tools
    image.
    """
    script = "/tmp/cactus-prepare.sh"  # a path inside the image, removed by the build  # nosec B108
    run = ["bash", "-c", 'bash "$0" "$@" && rm -f "$0"', script, *args]
    return "\n".join([
        "# Generated by cactus (sshremote.py): the editor's server and the session's extensions.",
        f"FROM {tools_image}",
        f"COPY --chown={CONTAINER_USER}:{CONTAINER_USER} prepare.sh {script}",
        f"USER {CONTAINER_USER}",
        f"RUN {json.dumps(run)}",
        f"USER {user or 'root'}",
        "",
    ])


def _remove_older(name: str) -> int:
    """
    Remove the images an earlier build of `name` left, and what the Dev
    Containers CLI derived from them (its per-workspace user-id images carry
    the labels): children before parents, by retrying what failed once.
    Images a container still uses fail, and stay. Returns how many went.
    """
    current = devcontainer._docker("image", "inspect", "--format", "{{.Id}}", name).stdout.strip()
    listed = devcontainer._docker("image", "ls", "-a", "--no-trunc", "--filter", f"label={EDITOR_IMAGE_LABEL}={name}",
                     "--format", "{{.ID}}")
    if listed.returncode != 0 or not current:
        return 0
    pending = [i for i in dict.fromkeys(listed.stdout.split()) if i != current]
    removed = 0
    for _attempt in range(2):
        left = []
        for image in pending:
            if devcontainer._docker("image", "rm", image).returncode == 0:
                removed += 1
            else:
                left.append(image)
        pending = left
    return removed


def _age_seconds(created: str) -> Optional[float]:
    """Seconds since Docker's `.Created` (RFC 3339 with nanoseconds), None when it cannot be read."""
    match = re.match(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?(Z|[+-]\d\d:\d\d)$", created.strip())
    if not match:
        return None
    zone = "+00:00" if match.group(2) == "Z" else match.group(2)
    try:
        moment = datetime.fromisoformat(match.group(1) + zone)
    except ValueError:
        return None
    return (datetime.now(timezone.utc) - moment).total_seconds()


def editor_has_extension(editor: Editor) -> Optional[bool]:
    """
    Whether the editor on the host has its SSH extension, in the lowest
    version cactus accepts or later (remote_extension_min); None when that
    cannot be told.
    """
    found = host_editor_cli(editor, editor_cli_env())
    if found is None:
        return None
    command, env = found
    try:
        result = subprocess.run([*command, "--list-extensions", "--show-versions"], capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=60, env=env)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if result.returncode != 0:
        return None
    for line in result.stdout.splitlines():
        name, _, version = line.strip().partition("@")
        if name.lower() == editor.remote_extension.lower() and _version(version) >= _version(editor.remote_extension_min):
            return True
    return False


def _version(text: str) -> tuple[int, ...]:
    """`0.3.2` -> (0, 3, 2); what is not a number counts as 0 (a pre-release suffix)."""
    return tuple(int(part) if part.isdigit() else 0 for part in re.split(r"[.-]", text.strip())[:3] if text.strip())


def _last_json(output: str) -> dict:
    """The last JSON object line of `devcontainer up`'s output (its result)."""
    for line in reversed(output.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict):
                return value
    return {}
