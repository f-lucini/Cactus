"""
What the Dev Containers extensions forward from this computer, said before a
session with `attach: dev-container` opens.

VS Code's Dev Containers forwards the SSH agent of the editor's process into
the container (a socket, /tmp/vscode-ssh-auth-*.sock) and answers git and
Docker credential requests from it with the host's helpers (Git Credential
Manager, the macOS keychain, docker-credential-*), through its IPC socket
(REMOTE_CONTAINERS_IPC). No setting turns them off: the ones that exist only
leave the helpers out of the container's git and Docker config, and the
sockets still answer. Cursor's forwards the SSH agent only, with a setting
of its own. Cactus keeps git in the container from using any of them
(gitaccess.py), but any other program there can ask the sockets directly:
sign in as the user with the agent's keys while the session runs, and read
the tokens and passwords, which outlive it. `attach: ssh` has none of this
(sshremote.py).

So before the editor opens, the start looks at what those bridges would
reach now, and says so. The tool warns, the user decides: nothing is
refused.

- **The SSH agent**: `ssh-add -l` on the agent of cactus's own environment,
  the one an editor started from the same desktop inherits; on WSL also the
  Windows OpenSSH Authentication Agent (`ssh-add.exe`), which the editor on
  Windows forwards.
- **Git**: `git credential fill` for the well-known hosts, the workspace's
  remotes and the hosts of `git.credentials`, the way the extension asks,
  but never interactively (no prompt, no browser sign-in): a helper that
  answers holds a credential the container could get. On WSL, Windows' git
  too. Only the host and the user name are kept; the secret is dropped at
  once and never printed.
- **Docker**: the registries of the Docker config (`auths` with a
  credential, `credsStore` entries as its helper lists them, `credHelpers`),
  never the credentials themselves.

Everything here runs on the host, on the user's own files and helpers; the
container is not involved.
"""

import json
import os
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from .host import WSL, detect_platform, windows_home
from .launcher import Editor

# Hosts a developer's git most often holds a token for, asked whatever the workspace.
KNOWN_GIT_HOSTS = ("github.com", "gitlab.com", "bitbucket.org", "dev.azure.com")
MAX_GIT_HOSTS = 12
# A host name (with a port) as git's credential protocol takes it, one line: a remote's URL is the workspace's to write.
GIT_HOST = re.compile(r"[a-z0-9][a-z0-9.-]{0,252}(:\d{1,5})?")
TIMEOUT = 15
# A Docker config larger than this is not a user's.
MAX_DOCKER_CONFIG = 1024 * 1024
# What an editor's terminal sets for git to ask the editor: dropped, so the
# check never reaches an editor's sign-in or pops up one of its prompts.
EDITOR_GIT_ENV = ("GIT_ASKPASS", "SSH_ASKPASS", "VSCODE_GIT_ASKPASS_NODE", "VSCODE_GIT_ASKPASS_MAIN",
                  "VSCODE_GIT_ASKPASS_EXTRA_ARGS", "VSCODE_GIT_IPC_HANDLE")
NO_PROMPT_ENV = {"GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}


@dataclass
class Exposure:
    """What the bridges reach on this computer. Never a secret: key comments, hosts, user names."""

    # (where, "ED25519 jane@laptop"): the agent's keys, per agent.
    agent_keys: list[tuple[str, str]] = field(default_factory=list)
    # (host, user name, where): git credentials a helper hands out.
    git: list[tuple[str, str, str]] = field(default_factory=list)
    # (registry, how): Docker credentials.
    docker: list[tuple[str, str]] = field(default_factory=list)
    git_hosts: list[str] = field(default_factory=list)

    def any(self) -> bool:
        return bool(self.agent_keys or self.git or self.docker)

    def summary(self) -> list[str]:
        """Short lines without key comments or user names: for a notification, which may leave the computer."""
        lines = []
        for where in dict.fromkeys(w for w, _ in self.agent_keys):
            count = sum(1 for w, _ in self.agent_keys if w == where)
            lines.append(f"SSH agent ({where}): {count} key{'s' if count > 1 else ''}")
        if self.git:
            lines.append("Git credentials: " + ", ".join(dict.fromkeys(host for host, _, _ in self.git)))
        if self.docker:
            lines.append("Docker credentials: " + ", ".join(dict.fromkeys(r for r, _ in self.docker)))
        return lines


def exposure(editor: Editor, workspace: Path, git_hosts: list[str]) -> Exposure:
    """What `editor`'s Dev Containers would forward from this computer now."""
    found = Exposure()
    jobs = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        if "ssh-agent" in editor.forwards:
            jobs["agent"] = pool.submit(agent_keys)
        if "git" in editor.forwards:
            found.git_hosts = hosts_to_ask(workspace, git_hosts)
            jobs["git"] = pool.submit(git_credentials, found.git_hosts)
        if "docker" in editor.forwards:
            jobs["docker"] = pool.submit(docker_credentials)
        if "agent" in jobs:
            found.agent_keys = jobs["agent"].result()
        if "git" in jobs:
            found.git = jobs["git"].result()
        if "docker" in jobs:
            found.docker = jobs["docker"].result()
    return found


def warning(editor: Editor, found: Exposure) -> str:
    """The terminal's text: what is forwarded, what it reaches now, and how to avoid it."""
    what = {"ssh-agent": "SSH agent", "git": "git credential helpers", "docker": "Docker credential helpers"}
    bridges = [what[b] for b in editor.forwards]
    listed = bridges[0] if len(bridges) == 1 else ", ".join(bridges[:-1]) + " and " + bridges[-1]
    off = (f"no setting turns {'it' if len(bridges) == 1 else 'them'} off" if not editor.agent_setting
           else f"\"{editor.agent_setting}\": false in {editor.name}'s settings turns it off")
    lines = [f"{editor.name} attaches with its Dev Containers extension (attach: dev-container), which forwards "
             f"this computer's {listed} into the container; {off}."]
    if not found.any():
        asked = f" for {', '.join(found.git_hosts)}" if found.git_hosts else ""
        lines.append(f"Nothing there holds a key or a credential{asked} now; what you add while the session "
                     f"runs is reachable too.")
        return "\n".join(lines)
    lines.append("What the container can reach through it now:")
    for where in dict.fromkeys(w for w, _ in found.agent_keys):
        keys = [k for w, k in found.agent_keys if w == where]
        lines.append(f"  - SSH agent ({where}): {', '.join(keys)}: anything in the container can sign in with "
                     f"them (git servers, SSH hosts) while the session runs")
    for host, user, where in found.git:
        lines.append(f"  - git credential for {host}{f' ({user})' if user else ''}{f', from {where}' if where else ''}: "
                     f"a token or password that outlives the session")
    for registry, how in found.docker:
        lines.append(f"  - Docker credential for {registry} ({how})")
    lines.append("Git in the container does not use them, but any other program there can ask the extension's "
                 "sockets directly, and a prompt injection can make the agent do it.")
    lines.append("To avoid it: attach: ssh (the default; --ide attach=ssh), or take them off this computer while "
                 "the session runs (ssh-add -D; sign out of the helpers).")
    return "\n".join(lines)


# --- the SSH agent -------------------------------------------------------------------


def agent_keys() -> list[tuple[str, str]]:
    """The keys of this computer's SSH agent and, on WSL, of Windows' own."""
    wsl = detect_platform() == WSL
    keys = [("WSL" if wsl else "this computer", key) for key in _listed_keys(shutil.which("ssh-add"))] \
        if os.environ.get("SSH_AUTH_SOCK") else []
    if wsl:
        keys += [("Windows", key) for key in _listed_keys(_windows_program("ssh-add.exe", "OpenSSH"), cwd="/mnt/c")]
    return keys


def _listed_keys(ssh_add: Optional[str], cwd: Optional[str] = None) -> list[str]:
    """`ssh-add -l`: "256 SHA256:... comment (ED25519)" lines, as "ED25519 comment"; [] with no agent or no key."""
    if not ssh_add:
        return []
    output = _output([ssh_add, "-l"], cwd=cwd)
    keys = []
    for line in (output or "").splitlines():
        match = re.match(r"^\d+\s+\S+\s+(.*?)\s*\((\w+)\)\s*$", line.strip())
        if match:
            comment = match.group(1).strip()
            keys.append(f"{match.group(2)} {comment}" if comment else match.group(2))
    return keys


# --- git -----------------------------------------------------------------------------


def hosts_to_ask(workspace: Path, configured: list[str]) -> list[str]:
    """The well-known hosts, the workspace's remotes' and the configured ones, without duplicates."""
    hosts = [*KNOWN_GIT_HOSTS, *remote_hosts(workspace), *configured]
    return list(dict.fromkeys(h.lower() for h in hosts if GIT_HOST.fullmatch(h.lower())))[:MAX_GIT_HOSTS]


def remote_hosts(workspace: Path) -> list[str]:
    """
    The hosts of the workspace's git remotes, from .git/config read as a file
    (git config --file: nothing in the repository runs).
    """
    config = workspace / ".git" / "config"
    git = shutil.which("git")
    if not git or not config.is_file() or config.is_symlink():
        return []
    output = _output([git, "config", "--file", str(config), "--get-regexp", r"^remote\..*\.url$"]) or ""
    hosts = []
    for line in output.splitlines():
        _, _, url = line.partition(" ")
        host = url_host(url.strip())
        if host:
            hosts.append(host)
    return hosts


def url_host(url: str) -> str:
    """The host of a git remote: https://host/..., ssh://user@host:port/..., or user@host:path."""
    if "://" in url:
        try:
            return (urlsplit(url).hostname or "").lower()
        except ValueError:
            return ""
    match = re.match(r"^(?:[^@/]+@)?([A-Za-z0-9.-]+):", url)
    return match.group(1).lower() if match else ""


def git_credentials(hosts: list[str]) -> list[tuple[str, str, str]]:
    """(host, user name, where) for each host a credential helper answers for, here and, on WSL, on Windows."""
    askers = [("", shutil.which("git"), None)]
    if detect_platform() == WSL:
        askers.append(("Windows", _windows_program("git.exe"), "/mnt/c"))
    jobs = [(host, where, git, cwd) for where, git, cwd in askers if git for host in hosts]
    with ThreadPoolExecutor(max_workers=8) as pool:
        users = list(pool.map(lambda job: _credential_user(job[2], job[0], job[3]), jobs))
    return [(host, user or "", where) for (host, where, _, _), user in zip(jobs, users, strict=True) if user is not None]


def _credential_user(git: str, host: str, cwd: Optional[str]) -> Optional[str]:
    """
    The user name a credential helper hands out for https://host, "" when it
    gives a secret with no name, None when none answers. Never interactive:
    no terminal prompt, no askpass (an editor's terminal would otherwise
    answer with its own sign-in), Git Credential Manager told not to open a
    window. The secret is read and dropped here.
    """
    env = {k: v for k, v in os.environ.items() if k not in EDITOR_GIT_ENV}
    env.update(NO_PROMPT_ENV)
    if cwd:  # a Windows program: the variables cross through WSLENV
        env["WSLENV"] = ":".join([*NO_PROMPT_ENV, *(p for p in env.get("WSLENV", "").split(":") if p)])
    command = [git, "-c", "credential.interactive=never", "-c", "core.askPass=", "credential", "fill"]
    output = _output(command, stdin=f"protocol=https\nhost={host}\n\n", env=env, cwd=cwd)
    if not output:
        return None
    values = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
    if not values.get("password"):
        return None
    return values.get("username", "")


# --- Docker --------------------------------------------------------------------------


def docker_credentials() -> list[tuple[str, str]]:
    """(registry, how) for every credential the Docker configs hold or name a helper for."""
    found = []
    configs = [Path(os.environ["DOCKER_CONFIG"]) if os.environ.get("DOCKER_CONFIG") else Path.home() / ".docker"]
    if detect_platform() == WSL and (home := windows_home()):
        configs.append(home / ".docker")
    for directory in configs:
        found += _config_credentials(directory / "config.json")
    return list(dict.fromkeys(found))


def _config_credentials(path: Path) -> list[tuple[str, str]]:
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_DOCKER_CONFIG:
            return []
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    found = []
    auths = data.get("auths") if isinstance(data.get("auths"), dict) else {}
    for registry, entry in auths.items():
        if isinstance(entry, dict) and (entry.get("auth") or entry.get("identitytoken")):
            found.append((str(registry), f"saved in {path}"))
    store = data.get("credsStore")
    if isinstance(store, str) and re.fullmatch(r"[\w.-]+", store):
        listed = _helper_list(store)
        if listed is None:
            found.append(("every registry you sign in to", f"in docker-credential-{store}, which could not be listed"))
        found += [(registry, f"in docker-credential-{store}") for registry in listed or []]
    helpers = data.get("credHelpers") if isinstance(data.get("credHelpers"), dict) else {}
    for registry, helper in helpers.items():
        note = ", ECR tokens from your AWS credentials, valid 12 hours" if helper == "ecr-login" else ""
        found.append((str(registry), f"through docker-credential-{helper}{note}"))
    return found


def _helper_list(store: str) -> Optional[list[str]]:
    """The registries a Docker credential store holds (`list`: URLs and user names, no secrets), or None."""
    helper = shutil.which(f"docker-credential-{store}") or shutil.which(f"docker-credential-{store}.exe")
    if not helper:
        return None
    output = _output([helper, "list"], cwd="/mnt/c" if helper.endswith(".exe") else None)
    try:
        listed = json.loads(output or "")
    except ValueError:
        return None
    return sorted(str(k) for k in listed) if isinstance(listed, dict) else None


# --- running the host's programs -------------------------------------------------------


def _windows_program(name: str, system_dir: str = "") -> Optional[str]:
    """A Windows program, through WSL's interop: on the PATH, or in System32."""
    found = shutil.which(name)
    if found:
        return found
    candidate = Path("/mnt/c/Windows/System32") / system_dir / name
    return str(candidate) if candidate.is_file() else None


def _output(command: list[str], stdin: str = "", env: Optional[dict] = None, cwd: Optional[str] = None) -> Optional[str]:
    """The command's standard output when it succeeds, else None. Never waits on a prompt (no terminal)."""
    try:
        result = subprocess.run(command, input=stdin, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=TIMEOUT, env=env, cwd=cwd,
                                start_new_session=True)  # no controlling terminal to prompt on
    except (subprocess.TimeoutExpired, OSError):
        return None
    return result.stdout.replace("\r\n", "\n") if result.returncode == 0 else None
