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
  listed for it. SSH remotes on those hosts are rewritten to HTTPS.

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

    def to_dict(self) -> dict[str, Any]:
        return {"identity": {"name": self.name, "email": self.email} if self.name or self.email else None,
                "remotes": self.remotes}

    def describe(self) -> str:
        who = f"{self.name} <{self.email}>" if self.name and self.email else "no identity"
        if not self.remotes:
            return f"Git: {who}; no token (pushes and private clones need git.credentials)"
        where = "; ".join(f"{host} ({', '.join(globs)})" for host, globs in self.remotes.items())
        return f"Git: {who}; HTTPS tokens for {where}"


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
            result = run(["git", "config", "--global", "--get", key], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            return None, None
        values.append(_clean(result.stdout, 254) if result.returncode == 0 else None)
    return values[0], values[1]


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


def _quote(value: str) -> str:
    """A git config value in double quotes."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render_gitconfig(name: Optional[str], email: Optional[str], hosts: list[str]) -> str:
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
    # git's ssh must not use an SSH agent VS Code may have forwarded from the host.
    lines += ["[core]", "\tsshCommand = ssh -o IdentityAgent=none -o IdentitiesOnly=yes"]
    if hosts:
        lines += ["[credential]", "\thelper =", f"\thelper = {GIT_MOUNT}/{HELPER}", "\tuseHttpPath = true"]
        for host in hosts:
            if ":" in host:
                continue  # a custom port: its SSH form cannot be derived
            lines += [f'[url "https://{host}/"]', f"\tinsteadOf = git@{host}:", f"\tinsteadOf = ssh://git@{host}/"]
    return "\n".join(lines) + "\n"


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

    entries = []
    for credential in git.credentials:
        token = read_token(credential.token_file)
        entries.append(f"{credential.host}\t{credential.username}\t{token}\t{' '.join(credential.remotes)}")
        setup.remotes.setdefault(credential.host, []).extend(credential.remotes)

    git_dir.mkdir(parents=True, exist_ok=True)
    restrict(git_dir)
    atomic_write(git_dir / GITCONFIG_FILE, render_gitconfig(setup.name, setup.email, git.hosts), 0o600)
    if entries:
        atomic_write(git_dir / CREDENTIALS_FILE, "\n".join(entries) + "\n", 0o600)
        helper = git_dir / HELPER
        shutil.copyfile(HELPER_SOURCE, helper)
        helper.chmod(0o700)
    return setup


def remove_tokens(git_dir: Path) -> bool:
    """Delete the session's git tokens; True if there were any."""
    path = git_dir / CREDENTIALS_FILE
    existed = path.exists()
    path.unlink(missing_ok=True)
    return existed
