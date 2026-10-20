"""
Editors that attach over SSH (the default; Kiro's only way): everything but
the editor's own window.

For them cactus does what the Dev Containers extension does for VS Code and
Cursor, with trusted, maintained pieces, and without its bridges to the host
(its SSH agent and credential helpers, which no setting turns off):

1. The container is started by cactus with the Dev Containers CLI
   (`devcontainer up`, Microsoft's MIT reference implementation of the spec,
   the same code the extensions run), from the same devcontainer.json. The
   container is named after its SSH host, `cactus-<workspace hash>`.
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
   marketplace, all downloaded inside the container.

The key sshd accepts is cactus's own (~/.cactus/ssh/id_ed25519), made once
with ssh-keygen; being able to run `docker exec` is the real authentication.
DevPod was considered and not used: it has had no stable release since March
2025 and no change since November 2025, and it forwards the host's git
credentials and SSH agent into the container by default.
"""

import getpass
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Optional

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
    return changed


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


def start_container(workspace: Path) -> str:
    """
    `devcontainer up` on the workspace's generated devcontainer.json, as the
    Dev Containers extension would. Returns the container id.
    """
    command = [*devcontainer_cli(), "up", "--workspace-folder", str(workspace)]
    print(f"Starting the container with the Dev Containers CLI ({' '.join(command[:-2])})...")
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


def prepare_editor_server(container: str, editor: Editor, extensions: list[str],
                          settings: Optional[dict] = None) -> str:
    """
    Install the editor's server (the release that matches the editor on the
    host) and the session's extensions in the container, before the editor
    connects: its SSH extension would otherwise start a server with no
    extensions. Everything is downloaded inside the container, through the
    egress proxy when there is one. `settings` become the server's machine
    settings: what the Dev Containers extensions take from devcontainer.json
    (no askpass for git, no GitHub session), which an SSH remote never reads.

    Returns:
        A line for the terminal.

    Raises:
        SSHRemoteError: the server or an extension could not be installed.
    """
    version, commit = editor_version(editor)
    if not commit:
        raise SSHRemoteError(f"cannot read the version of {editor.name} on this machine ({editor.command} --version)")
    ids = [e for e in extensions if EXTENSION_ID.match(e)]
    # Values are passed as arguments, never pasted into the script.
    script = r'''
set -eu
commit="$1"; data="$HOME/$2"; server="$3"; settings="$4"
server_url="$5"; server_path="$6"; cli_url="$7"; cli_path="$8"; shift 8
mkdir -p "$data/data/Machine"
printf '%s\n' "$settings" > "$data/data/Machine/settings.json"
case "$(uname -m)" in x86_64) arch=x64 ;; aarch64|arm64) arch=arm64 ;; *) arch="$(uname -m)" ;; esac
fill() { printf '%s' "$1" | sed -e "s/\${commit}/$commit/g" -e "s/\${os}/linux/g" -e "s/\${arch}/$arch/g"; }
fetch() {  # fetch <url> <directory>: a tar.gz unpacked there
  mkdir -p "$2"
  tmp="$(mktemp)"
  curl -fsSL --retry 3 --connect-timeout 20 -o "$tmp" "$1"
  tar -xzf "$tmp" -C "$2" "${@:3}"
  rm -f "$tmp"
}
dir="$data/$(fill "$server_path")"
[ -x "$dir/bin/$server" ] || fetch "$(fill "$server_url")" "$dir" --strip-components 1
if [ -n "$cli_url" ] && [ ! -x "$data/$(fill "$cli_path")" ]; then
  # One binary, `code`, in the archive.
  fetch "$(fill "$cli_url")" "$data/.cli-download"
  mv "$data/.cli-download/code" "$data/$(fill "$cli_path")"
  rm -rf "$data/.cli-download"
fi
args=()
for ext in "$@"; do args+=(--install-extension "$ext"); done
if [ ${#args[@]} -gt 0 ]; then "$dir/bin/$server" "${args[@]}"; fi
'''
    command = ["docker", "exec", "-u", CONTAINER_USER, container, "bash", "-c", script, "cactus-prepare",
               commit, editor.server_dir, editor.server_command, json.dumps(settings or {}),
               editor.server_download, editor.server_path, editor.cli_download, editor.cli_path, *ids]
    print(f"Installing the {editor.name} {version} server and {len(ids)} extension(s) in the container...")
    try:
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                timeout=PREPARE_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError) as e:
        raise SSHRemoteError(f"installing the {editor.name} server failed: {e}") from e
    if result.returncode != 0:
        raise SSHRemoteError(f"installing the {editor.name} server failed: "
                             f"{(result.stderr or result.stdout).strip()[-1500:]}")
    installed = [line for line in result.stdout.splitlines() if "successfully installed" in line]
    return f"{editor.name} server {version} ready in the container; {len(installed)} extension(s) installed."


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
