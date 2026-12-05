"""
AWS Credential Daemon (credsd, preview) as the source of a host profile.

A profile whose `credential_process` runs `creds get --credential NAME` takes
its credentials from the daemon, which keeps the long-term secret sealed and
serves short sessions: nothing changes for Cactus there, botocore runs the
command like any credential_process. Four things do, and live here:

- **The layers.** credsd narrows every session it serves for a credential with
  that credential's boundary (`creds boundary`), and a `--policy` in the
  command narrows each fetch once more: each is one GetScopedCredentials layer
  on the session Cactus then scopes, and STS takes three in all. So Cactus
  reads the boundary at the start and leaves itself the rest
  (ResolvedPolicy.guard_room: its guard layers shrink first), and the boundary
  must allow the call Cactus makes on those credentials (sts:GetScopedCredentials,
  sts:AssumeRole on a cactus role). A role's session is a new one: none of the
  daemon's layers count there.
- **Short sessions.** An `aws login` credential is served in 15-minute sessions,
  renewed on use: the session's own credentials are then cut to that, and renewed
  halfway through their life instead of at a fixed threshold
  (credentials.renewal_threshold), which would otherwise be due at every tick.
- **The sign-in.** Only the daemon knows when its sign-in can no longer renew
  itself: `creds list --format json` says so (`sign in required`, `expired`, ...),
  read on the rotator's ticks and told to the user, who runs
  `creds login --credential NAME`.
- **Its socket** is a door to every credential it holds: no folder mounted into
  the container may be, hold or sit in one of its directories
  (devcontainer.check_workspace_location).

The daemon's own CLI is run on the host, with the options the profile's
command gives it (--socket, --config-dir); what it prints is read as data,
with a size cap and a timeout.
"""

import json
import os
import re
import shlex
import subprocess  # nosec B404  # the daemon's own CLI, an argument list, never a shell
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from .escalation import broad_iam_actions

CREDS = "creds"
# The global options of `creds` a profile's command may carry, passed on to the commands run here.
GLOBAL_OPTIONS = ("--socket", "--config-dir")
TIMEOUT = 15
MAX_OUTPUT = 64 * 1024

# What `creds list` says when the daemon can serve no session until the user acts (credsd's SessionStatus,
# as its STATUS column spells it): `expired` can still renew itself for some sources, the others never.
ENDED = ("sign in required", "no session", "expired")
BROKEN = ("corrupt", "unreadable", "decrypt failed")


class CredsdError(Exception):
    """The daemon could not be asked (not running, not reachable), or said something unreadable."""


@dataclass
class CredsdSource:
    """A host profile served by credsd: its credential, and how to reach the daemon as its command does."""

    profile: str
    credential: str
    executable: str
    options: list[str]
    # `creds get --policy`: one more layer on every fetch (its text when inline or a readable file, else None).
    policy: Optional[str] = None
    narrowed: bool = False

    def command(self, *args: str) -> list[str]:
        return [self.executable, *self.options, *args]

    def quiet(self, *args: str) -> list[str]:
        """The command with its log down to errors: what it prints on failure is the reason, not its INFO lines."""
        return [self.executable, "--quiet", *self.options, *args]

    def login_command(self) -> str:
        return shlex.join(self.command("login", "--credential", self.credential))


def source_of(profile: str, profile_config: dict[str, Any]) -> Optional[CredsdSource]:
    """The credsd credential behind a profile's `credential_process`, or None for any other source."""
    command = profile_config.get("credential_process")
    if not isinstance(command, str):
        return None
    try:
        argv = shlex.split(command)
    except ValueError:
        return None
    if not argv or os.path.basename(argv[0]) != CREDS or "get" not in argv:
        return None
    options, credential, policy, narrowed = [], None, None, False
    i = 1
    while i < len(argv):
        arg = argv[i]
        name, eq, inline = arg.partition("=")
        value = inline if eq else (argv[i + 1] if i + 1 < len(argv) else None)
        step = 1 if eq else 2
        if name in GLOBAL_OPTIONS and value is not None:
            options += [name, value]
            i += step
        elif name in ("--credential", "--name") and value is not None:
            credential, i = value, i + step
        elif name == "--policy" and value is not None:
            narrowed, policy, i = True, _policy_text(value), i + step
        else:
            i += 1
    if not credential:
        return None
    return CredsdSource(profile=profile, credential=credential, executable=argv[0], options=options,
                        policy=policy, narrowed=narrowed)


def _policy_text(value: str) -> Optional[str]:
    """A `--policy` value as `creds` takes it: inline JSON, or file:// / fileb:// (read here; None if unreadable)."""
    for prefix in ("file://", "fileb://"):
        if value.startswith(prefix):
            try:
                path = Path(value[len(prefix):]).expanduser()
                return path.read_text(encoding="utf-8")[:MAX_OUTPUT] if path.stat().st_size <= MAX_OUTPUT else None
            except (OSError, UnicodeDecodeError):
                return None
    return value


def _run(source: CredsdSource, *args: str) -> str:
    try:
        result = subprocess.run(source.quiet(*args), capture_output=True, text=True, timeout=TIMEOUT,  # nosec B603
                                check=False, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise CredsdError(f"cannot run {source.executable} ({e})") from e
    if result.returncode != 0:
        why = without_log(result.stderr or result.stdout)
        raise CredsdError(f"`{shlex.join(source.command(*args))}` failed: {why[:300] or result.returncode}")
    return result.stdout[:MAX_OUTPUT]


def without_log(text: str) -> str:
    """What `creds` printed, without its own INFO and DEBUG log lines, on one printable line."""
    lines = (re.sub(r"\s*\d{4}-\d\d-\d\dT[\d:.]+Z\s+(INFO|DEBUG|TRACE)\s.*$", "", line).strip()
             for line in text.splitlines())
    return "".join(ch for ch in " ".join(line for line in lines if line) if ch.isprintable())


def boundary(source: CredsdSource) -> Optional[dict[str, Any]]:
    """
    The credential's boundary policy, or None when it has none. `creds boundary show` prints a heading
    (`Boundary for 'NAME'  sha256:...`) and the policy, or that there is none.

    Raises:
        CredsdError: the daemon could not be asked, or printed no readable policy.
    """
    text = _run(source, "boundary", "show", "--credential", source.credential)
    if "has no boundary" in text.split("\n", 1)[0]:
        return None
    try:
        document = json.loads(text.split("\n", 1)[1] if "\n" in text else "")
    except ValueError as e:
        raise CredsdError(f"credsd printed a boundary for {source.credential!r} that is not a policy") from e
    if not isinstance(document, dict):
        raise CredsdError(f"credsd printed a boundary for {source.credential!r} that is not a policy")
    return document


def layers(source: CredsdSource, boundary_document: Optional[dict[str, Any]]) -> int:
    """The scoped layers the daemon puts on every session it serves for this profile."""
    return int(boundary_document is not None) + int(source.narrowed)


def refusals(source: CredsdSource, boundary_document: Optional[dict[str, Any]], action: str) -> list[str]:
    """
    Why Cactus could not work on what the daemon serves: a policy of the daemon's that does not allow
    `action` (the call Cactus makes on those credentials), read as escalation.broad_iam_actions reads one
    (an Allow that matches, no unconditional Deny). A `--policy` file that cannot be read is left to STS.
    """
    found = []
    for what, text in (("its boundary", json.dumps(boundary_document) if boundary_document else None),
                       ("the --policy of its command", source.policy)):
        if text is None:
            continue
        try:
            document = json.loads(text)
        except ValueError:
            continue
        if isinstance(document, dict) and not broad_iam_actions([document], (action,)):
            found.append(f"{what} does not allow {action}")
    return found


def status(source: CredsdSource) -> Optional[str]:
    """
    The credential's session status as `creds list --format json` gives it (`active`, `expiring`,
    `sign in required`, ...), lower case; None when the daemon does not list it.

    Raises:
        CredsdError: the daemon could not be asked, or printed something that is not its list.
    """
    try:
        listed = json.loads(_run(source, "list", "--format", "json"))
    except ValueError as e:
        raise CredsdError("credsd printed a list that is not JSON") from e
    if not isinstance(listed, list):
        raise CredsdError("credsd printed a list that is not JSON")
    for entry in listed:
        if isinstance(entry, dict) and entry.get("name") == source.credential and isinstance(entry.get("status"), str):
            return entry["status"].strip().replace("_", " ").lower()[:40]
    return None


def exposed_by(folder: Path, home: Path, environ: Optional[dict[str, str]] = None) -> Optional[Path]:
    """
    The credsd socket or directory a mount of `folder` would hand the container, or None. Its own
    directories (the system service's /run/credsd, /var/lib/credsd and /Library/Application
    Support/credsd, a user install's $XDG_DATA_HOME/credsd or ~/Library/Application Support/credsd, the
    client's ~/.credsd, CREDSD_DATA_DIR and CREDSD_CONFIG_DIR) may be neither the folder, nor around it,
    nor inside it; a socket named by CREDSD_SOCKET or AWS_CREDENTIAL_DAEMON_SOCKET may not be inside it
    (it may sit in a shared directory, /tmp, beside projects). The AWS CLI's link,
    ~/.aws/credential-daemon.sock, is under ~/.aws, refused already.
    """
    environ = os.environ if environ is None else environ
    data_home = Path(environ.get("XDG_DATA_HOME") or home / ".local" / "share")
    dirs = [Path("/run/credsd"), Path("/var/lib/credsd"), Path("/Library/Application Support/credsd"),
            data_home / "credsd", home / "Library" / "Application Support" / "credsd", home / ".credsd"]
    dirs += [Path(environ[n]).expanduser() for n in ("CREDSD_DATA_DIR", "CREDSD_CONFIG_DIR") if environ.get(n)]
    sockets = [Path(environ[n]).expanduser() for n in ("CREDSD_SOCKET", "AWS_CREDENTIAL_DAEMON_SOCKET")
               if environ.get(n)]
    for path in (folder, _resolved(folder)):
        for directory in (d for d in dirs for d in (d, _resolved(d)) if d.is_absolute()):
            if path == directory or directory in path.parents or path in directory.parents:
                return directory
        for socket in (s for s in sockets for s in (s, _resolved(s)) if s.is_absolute()):
            if path in socket.parents:
                return socket
    return None


def _resolved(path: Path) -> Path:
    """The path with its links followed, when it is a real one (a pure path, as checked before a start, is kept)."""
    try:
        return path.resolve() if hasattr(path, "resolve") else path
    except (OSError, RuntimeError):
        return path
