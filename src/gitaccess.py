"""
Git inside the container (Low priority L1): identity, HTTPS tokens, allowed remotes.

Git in the container reads one config file, written here on the host and
mounted read-only (`GIT_CONFIG_GLOBAL`, with the system file switched off by
`GIT_CONFIG_NOSYSTEM`). That makes what git does in a session deterministic:

- the identity is the one the config names (by default user.name and
  user.email copied from the host's global git config - nothing else of it);
- VS Code's Dev Containers extension copies the host's ~/.gitconfig into the
  container and installs a credential helper that forwards to the host's own
  git credentials. Neither is read any more, so the host's tokens are not what
  a `git push` in the container uses;
- git's ssh runs without an agent (`IdentityAgent=none`), so a forwarded SSH
  agent is not used by git either;
- with `git.credentials`, a dedicated HTTPS token per host is delivered in a
  read-only file next to a small credential helper (container-bin/
  cactus-git-credential), which hands it out only for the `owner/repo` globs
  listed for it. SSH remotes on those hosts are rewritten to HTTPS;
- with `git.ssh_key` (off by default), one private key is copied into the
  session for SSH remotes. Whatever runs in the container can read it, so it is
  a deliberate, second-best choice: a deploy key with the narrowest access, not
  a personal key.

VS Code brings a second way to authenticate, and it is switched off too: its
git extension can answer a credential prompt in a container terminal from the
account signed in on the host (GIT_ASKPASS and the GitHub account). The
devcontainer sets `git.terminalAuthentication` and `github.gitAuthentication`
to false, and GIT_TERMINAL_PROMPT=0, so a push either uses this session's own
token or fails. An extension the user adds (`-w ext=`) can still ask for the host's
GitHub session on its own.

The helper's remote check keeps an honest agent and a careless command on the
listed repositories; it is not a boundary, because a process that can use a
token can read it. The boundary is the token itself: a fine-grained,
repository-scoped, short-lived token, and branch protection on the server.
Tokens are deleted at stop, and when the user revokes the session.
"""

import os
import shutil
import stat
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from .config import GIT_IDENTITY_HOST, GIT_IDENTITY_SET, GitConfig, restrict
from .credentials import atomic_write

GIT_MOUNT = "/run/cactus/git"
GITCONFIG_FILE = "gitconfig"
CREDENTIALS_FILE = "credentials"
SSH_KEY_FILE = "ssh-key"
HELPER = "cactus-git-credential"
HELPER_SOURCE = Path(__file__).resolve().parent / "container-bin" / HELPER
TOKEN_MAX_BYTES = 4096


class GitAccessError(Exception):
    """A git token cannot be used: missing, unreadable or malformed file."""


@dataclass
class GitSetup:
    """What a session's git got, for the terminal and meta.json (never the tokens)."""

    name: Optional[str] = None
    email: Optional[str] = None
    # host -> owner/repo globs the helper serves the token for
    remotes: dict[str, list[str]] = field(default_factory=dict)
    # Whether this session carries a private key for SSH remotes (git.ssh_key).
    ssh_key: bool = False
    # The keys of the host's git config carried over (git.host_config).
    host_config: list[str] = field(default_factory=list)
    # The hosts whose credential came from the host's own git (git.credentials from_host).
    from_host: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"identity": {"name": self.name, "email": self.email} if self.name or self.email else None,
                "remotes": self.remotes, "ssh_key": self.ssh_key, "host_config": self.host_config,
                "from_host": self.from_host}

    def describe(self) -> str:
        who = f"{self.name} <{self.email}>" if self.name and self.email else "no identity"
        key = "; an SSH key for its remotes" if self.ssh_key else ""
        key += f"; {len(self.host_config)} setting(s) from your git config" if self.host_config else ""
        if not self.remotes:
            return f"Git: {who}; no token (pushes and private clones need git.credentials){key}"
        where = "; ".join(f"{host} ({', '.join(globs)}){', your own git credential' if host in self.from_host else ''}"
                          for host, globs in self.remotes.items())
        return f"Git: {who}; HTTPS tokens for {where}{key}"


def _clean(value: Optional[str], limit: int) -> Optional[str]:
    """A value fit for a git config line, or None."""
    if not value:
        return None
    value = value.strip()
    if not value or len(value) > limit or any(not ch.isprintable() for ch in value):
        return None
    return value


def host_identity(run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> tuple[Optional[str], Optional[str]]:
    """user.name and user.email from the host's global git config; (None, None) without git."""
    values = []
    for key in ("user.name", "user.email"):
        try:
            result = run(["git", "config", "--global", "--get", key], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            return None, None
        values.append(_clean(result.stdout, 254) if result.returncode == 0 else None)
    return values[0], values[1]


def host_config_values(keys: list[str],
                       run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> list[tuple[str, str]]:
    """
    The values of `git.host_config` keys in the host's global git config, as
    (key, value) pairs in the order asked for; a key that is not set is left
    out, and a key with several values contributes one pair each.

    The keys were checked when the config was read (`_git_config_key`): nothing
    here can make git run a command. Values are cleaned like the identity is,
    because they end up in a file the container reads.
    """
    pairs: list[tuple[str, str]] = []
    for key in keys:
        try:
            result = run(["git", "config", "--global", "--get-all", key],
                         capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            return pairs
        if result.returncode != 0:
            continue
        for line in (result.stdout or "").splitlines():
            value = _clean(line, 512)
            if value:
                pairs.append((key, value))
    return pairs


def read_token(path: Path) -> str:
    """
    The token in a user's token file: one line, no whitespace, not readable
    by others (like ~/.cactus/analyzer-token).

    Raises:
        GitAccessError: missing, a symlink, too large, group/world readable, or not one token.
    """
    try:
        st = os.lstat(path)
    except OSError as e:
        raise GitAccessError(f"git token file {path} cannot be read ({e.strerror})") from e
    if not stat.S_ISREG(st.st_mode):
        raise GitAccessError(f"git token file {path} is not a regular file")
    if st.st_size > TOKEN_MAX_BYTES:
        raise GitAccessError(f"git token file {path} is too large to be a token")
    if os.name == "posix" and stat.S_IMODE(st.st_mode) & 0o077:
        raise GitAccessError(f"git token file {path} is readable by others; run: chmod 600 {path}")
    token = path.read_text(encoding="utf-8").strip()
    if not token or any(ch.isspace() or not ch.isprintable() for ch in token):
        raise GitAccessError(f"git token file {path} must contain a single token")
    return token


def host_credential(host: str, run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> tuple[str, str]:
    """
    (username, password) the host's own git has for https://<host>, from its
    credential helpers (`git credential fill`): whatever the user configured,
    the same on every platform (osxkeychain on macOS, libsecret, `store`, Git
    Credential Manager, `gh auth git-credential`...). Never interactive: no
    terminal prompt, no askpass program, Git Credential Manager told not to
    open a window. A helper that cannot answer without asking fails instead.

    Raises:
        GitAccessError: no credential for that host, or git could not be asked.
    """
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_ASKPASS", "SSH_ASKPASS")}
    env.update({"GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never", "GIT_ASKPASS": "", "SSH_ASKPASS": ""})
    try:
        result = run(["git", "credential", "fill"], input=f"protocol=https\nhost={host}\n\n", capture_output=True,
                     text=True, encoding="utf-8", errors="replace", timeout=60, env=env)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise GitAccessError(f"git.credentials: your git could not be asked for {host}'s credential ({e})") from e
    values: dict[str, str] = {}
    for line in (result.stdout or "").splitlines():
        key, _, value = line.partition("=")
        values.setdefault(key, value)
    password = values.get("password", "").strip()
    if result.returncode != 0 or not password:
        raise GitAccessError(f"git.credentials: your git has no credential for {host} that it gives without asking "
                             f"(git credential fill). Sign in to {host} with git once, or give a token_file instead")
    if len(password) > TOKEN_MAX_BYTES or any(ch.isspace() or not ch.isprintable() for ch in password):
        raise GitAccessError(f"git.credentials: the credential your git has for {host} is not a single token")
    username = _clean(values.get("username"), 128) or ""
    return username, password


def resolve_token(credential: Any, run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> tuple[str, str]:
    """(username, token) of a git.credentials entry: from its file, or from the host's git (from_host)."""
    if credential.from_host:
        username, token = host_credential(credential.host, run)
        return credential.username or username or "x-access-token", token
    return credential.username, read_token(credential.token_file)


def _quote(value: str) -> str:
    """A git config value in double quotes."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render_gitconfig(name: Optional[str], email: Optional[str], hosts: list[str], ssh_key: bool = False,
                     host_config: Optional[list[tuple[str, str]]] = None) -> str:
    """The only git config the container reads (GIT_CONFIG_GLOBAL)."""
    lines = [
        "# Written by cactus on the host and mounted read-only: git in this container reads",
        "# only this file (GIT_CONFIG_GLOBAL, GIT_CONFIG_NOSYSTEM) plus the repository's own.",
    ]
    if name or email:
        lines.append("[user]")
        if name:
            lines.append(f"\tname = {_quote(name)}")
        if email:
            lines.append(f"\temail = {_quote(email)}")
    lines += _host_config_lines(host_config or [])
    # git's ssh must not use an SSH agent VS Code may have forwarded from the host,
    # and uses this session's key only, when there is one (git.ssh_key).
    identity = f" -i {GIT_MOUNT}/{SSH_KEY_FILE}" if ssh_key else ""
    lines += ["[core]", f"\tsshCommand = ssh -o IdentityAgent=none -o IdentitiesOnly=yes{identity}"]
    # No inherited credential helper, whatever the container's environment says:
    # a prompt must not be answered by the host's git or VS Code account.
    lines += ["[credential]", "\thelper ="]
    if hosts:
        lines += [f"\thelper = {GIT_MOUNT}/{HELPER}", "\tuseHttpPath = true"]
        for host in hosts:
            if ":" in host:
                continue  # a custom port: its SSH form cannot be derived
            lines += [f'[url "https://{host}/"]', f"\tinsteadOf = git@{host}:", f"\tinsteadOf = ssh://git@{host}/"]
    return "\n".join(lines) + "\n"


def _host_config_lines(pairs: list[tuple[str, str]]) -> list[str]:
    """
    `git.host_config` values as git config sections: `pull.rebase` becomes
    `[pull] rebase = ...`, `url.https://x/.insteadof` becomes
    `[url "https://x/"] insteadof = ...`. A key outside a section header is not
    valid git config, so the grouping is not cosmetic.
    """
    sections: dict[str, list[str]] = {}
    for key, value in pairs:
        section, _, name = key.rpartition(".")
        head, _, subsection = section.partition(".")
        header = f'[{head} {_quote(subsection)}]' if subsection else f"[{head}]"
        sections.setdefault(header, []).append(f"\t{name} = {_quote(value)}")
    return [line for header, entries in sections.items() for line in (header, *entries)]


def prepare(git: GitConfig, git_dir: Path,
            run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> GitSetup:
    """
    Write the session's git directory: the config, and with credentials the
    token file and the helper. Tokens are read now, so a broken token file
    stops the session before anything else happens.

    Raises:
        GitAccessError: a token file cannot be used.
    """
    setup = GitSetup()
    if git.identity == GIT_IDENTITY_HOST:
        setup.name, setup.email = host_identity(run)
    elif git.identity == GIT_IDENTITY_SET:
        setup.name, setup.email = git.name, git.email

    key = _read_ssh_key(git.ssh_key)
    carried = host_config_values(git.host_config, run) if git.host_config else []
    setup.host_config = [key for key, _ in carried]
    entries = []
    for credential in git.credentials:
        username, token = resolve_token(credential, run)
        entries.append(f"{credential.host}\t{username}\t{token}\t{' '.join(credential.remotes)}")
        setup.remotes.setdefault(credential.host, []).extend(credential.remotes)
        if credential.from_host:
            setup.from_host.append(credential.host)

    git_dir.mkdir(parents=True, exist_ok=True)
    restrict(git_dir)
    atomic_write(git_dir / GITCONFIG_FILE,
                 render_gitconfig(setup.name, setup.email, git.hosts, bool(key), carried), 0o600)
    if key:
        atomic_write(git_dir / SSH_KEY_FILE, key, 0o600)
        setup.ssh_key = True
    if entries:
        atomic_write(git_dir / CREDENTIALS_FILE, "\n".join(entries) + "\n", 0o600)
        helper = git_dir / HELPER
        shutil.copyfile(HELPER_SOURCE, helper)
        helper.chmod(0o700)
    return setup


def _read_ssh_key(path: Optional[Path]) -> Optional[str]:
    """
    The private key of `git.ssh_key`, or None. Read on the host so a missing or
    unreadable file stops the session instead of failing at the first push.

    Raises:
        GitAccessError: the file cannot be read, or is not a private key.
    """
    if path is None:
        return None
    try:
        key = path.read_text(encoding="utf-8")
    except OSError as e:
        raise GitAccessError(f"git.ssh_key: cannot read {path}: {e}") from e
    if "PRIVATE KEY" not in key:
        raise GitAccessError(f"git.ssh_key: {path} does not look like a private key (use the key, not the .pub)")
    return key if key.endswith("\n") else key + "\n"


def remove_tokens(git_dir: Path) -> bool:
    """Delete the session's git tokens and key; True if there were any."""
    existed = False
    for name in (CREDENTIALS_FILE, SSH_KEY_FILE):
        path = git_dir / name
        existed = path.exists() or existed
        path.unlink(missing_ok=True)
    return existed
