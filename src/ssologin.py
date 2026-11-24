"""
The host's AWS SSO logins behind a session's profiles: when each ends, a
warning half an hour before, and a renewal of the session's credentials as
soon as the user has signed in again.

The session's credentials are renewed every 45 minutes from the host
profiles, and that works only while the user's IAM Identity Center login
lasts (8 or 12 hours, typically). When it ends, renewal fails and the agent's
credentials lapse within the hour; warned in time, the user runs
`aws sso login` and nothing lapses.

What the host's SSO cache (~/.aws/sso/cache, read on the host only, never
copied) says about a login:

- A profile with `sso_start_url` of its own (the legacy form): the cached
  token's `expiresAt` is the end of the login.
- A profile with `sso_session`: the access token lasts about an hour and
  botocore refreshes it (in its last 15 minutes) while the login is valid, so
  its `expiresAt` says little. Half an hour before it, the refresh is asked
  for early: when it succeeds the time moves on and no warning is due; when
  it fails the login is really ending.

Profiles that do not come from SSO (a role, a credential_process) have no
such end here and are left alone.
"""

import hashlib
import json
import re
import subprocess
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

WARN_BEFORE = 30 * 60
# A token further in the future than the one warned about by more than this
# is a new login, not the hourly refresh drifting by a few seconds.
NEW_LOGIN_MARGIN = 5 * 60
MAX_SOURCE_PROFILE_HOPS = 5
SSO_CACHE_DIR = Path.home() / ".aws" / "sso" / "cache"


@dataclass(frozen=True)
class SsoLogin:
    """One IAM Identity Center login, as the cache has it."""

    key: str  # the sso-session name, or the start URL of a legacy profile
    profile: str  # the profile that carries the SSO settings (after source_profile)
    sso_session: Optional[str]
    expires_at: datetime
    refreshable: bool


def sso_login(profile: str, full_config: dict[str, Any], cache_dir: Optional[Path] = None,
              now: Optional[datetime] = None) -> Optional[SsoLogin]:
    """The SSO login `profile` depends on, or None (not an SSO profile, or never signed in)."""
    profiles = full_config.get("profiles", {})
    name, hops = profile, 0
    settings = profiles.get(name, {})
    while "source_profile" in settings and hops < MAX_SOURCE_PROFILE_HOPS:
        name, hops = settings["source_profile"], hops + 1
        settings = profiles.get(name, {})
    session_name = settings.get("sso_session")
    if session_name:
        start_url = full_config.get("sso_sessions", {}).get(session_name, {}).get("sso_start_url")
        cache_key = session_name
    else:
        start_url = settings.get("sso_start_url")
        cache_key = start_url
    if not start_url:
        return None
    token = _cached_token(cache_dir or SSO_CACHE_DIR, cache_key)
    expires_at = _parse_time(token.get("expiresAt")) if token else None
    if expires_at is None:
        return None
    now = now or datetime.now(timezone.utc)
    registration = _parse_time(token.get("registrationExpiresAt"))
    refreshable = bool(session_name and token.get("refreshToken") and token.get("clientId")
                       and token.get("clientSecret") and registration and registration > now)
    return SsoLogin(key=session_name or start_url, profile=name, sso_session=session_name,
                    expires_at=expires_at, refreshable=refreshable)


def _cached_token(cache_dir: Path, key: str) -> Optional[dict[str, Any]]:
    """The cache file botocore and the AWS CLI write for this key (sha1 of it, as JSON)."""
    # The name botocore gives the file, not a security use of SHA-1.
    # nosemgrep: insecure-hash-algorithm-sha1
    path = cache_dir / (hashlib.sha1(key.encode("utf-8"), usedforsecurity=False).hexdigest() + ".json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _parse_time(value: Any) -> Optional[datetime]:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00").replace("UTC", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def refresh_early(botocore_session: Any, profile: str) -> None:
    """
    Ask botocore to refresh an sso-session token now, half an hour before it
    runs out rather than in its last 15 minutes: while the login is valid the
    token then moves on, and only a login that is really ending is left.
    Best effort: any failure just leaves the token as it was.
    """
    try:
        from botocore.config import Config
        from botocore.tokens import SSOTokenProvider

        # It runs in the rotator's thread: a network that drops packets must not
        # hold the renewals up for minutes (botocore's defaults, with retries).
        botocore_session.set_default_client_config(
            Config(connect_timeout=5, read_timeout=10, retries={"max_attempts": 1}))

        class EarlyRefresh(SSOTokenProvider):
            _REFRESH_WINDOW = WARN_BEFORE + 5 * 60

        token = EarlyRefresh(botocore_session, profile_name=profile).load_token()
        if token is not None:
            token.get_frozen_token()
    except Exception:  # best effort: the renewal reports an expired login itself  # nosec B110
        pass


@dataclass
class _Seen:
    expires_at: datetime
    warned: bool = False
    refresh_tried_for: Optional[datetime] = None


@dataclass
class LoginWatch:
    """
    Called on every tick of the credential rotator: warns once per login,
    WARN_BEFORE its end, and calls `renewed` when a login that was warned
    about has been replaced by a new one (the user ran `aws sso login`).

    `warn(profiles, command, expires_at)` and `renewed(profiles)` are the
    session's: the terminal, the UI's notifications, the rotation.
    """

    profiles: list[str]
    config: Callable[[], dict[str, Any]]  # the host's AWS config, read again each time
    warn: Callable[[list[str], str, datetime], None]
    renewed: Callable[[list[str]], None]
    botocore_session: Callable[[str], Any]
    cache_dir: Optional[Path] = None
    _seen: dict[str, _Seen] = field(default_factory=dict)

    def check(self, now: Optional[datetime] = None) -> None:
        now = now or datetime.now(timezone.utc)
        config = self.config()
        groups: dict[str, tuple[SsoLogin, list[str]]] = {}
        for profile in self.profiles:
            login = sso_login(profile, config, self.cache_dir, now)
            if login:
                groups.setdefault(login.key, (login, []))[1].append(profile)
        for key, (login, names) in groups.items():
            seen = self._seen.setdefault(key, _Seen(expires_at=login.expires_at))
            if (login.refreshable and _left(login, now) < WARN_BEFORE
                    and seen.refresh_tried_for != login.expires_at):
                seen.refresh_tried_for = login.expires_at  # once per token: a failed refresh is not retried
                refresh_early(self.botocore_session(login.profile), login.profile)
                login = sso_login(names[0], config, self.cache_dir, now) or login
            if seen.warned and (login.expires_at - seen.expires_at).total_seconds() > NEW_LOGIN_MARGIN:
                seen.warned = False
                self.renewed(names)
            seen.expires_at = login.expires_at
            if not seen.warned and _left(login, now) < WARN_BEFORE:
                seen.warned = True
                # The profile with the SSO settings: `aws sso login` on a chained one fails.
                self.warn(names, f"aws sso login --profile {login.profile}", login.expires_at)


def _left(login: SsoLogin, now: datetime) -> float:
    return (login.expires_at - now).total_seconds()


# --- signing in again from the Web UI -------------------------------------------------

SIGNIN_TIMEOUT = 30  # seconds to wait for the CLI to print the verification address
_URL = re.compile(r"https://[^\s\"'<>]+")
_CODE = re.compile(r"\b[A-Z0-9]{4}-[A-Z0-9]{4}\b")
_signins: dict[str, tuple[subprocess.Popen, dict[str, str]]] = {}
_signins_lock = threading.Lock()


def sso_profile(profile: str, full_config: dict[str, Any]) -> Optional[str]:
    """The profile that carries `profile`'s SSO settings (after source_profile), or None: not an SSO profile."""
    profiles = full_config.get("profiles", {})
    name, hops = profile, 0
    settings = profiles.get(name, {})
    while "source_profile" in settings and hops < MAX_SOURCE_PROFILE_HOPS:
        name, hops = settings["source_profile"], hops + 1
        settings = profiles.get(name, {})
    return name if settings.get("sso_session") or settings.get("sso_start_url") else None


def sso_region(profile: str, full_config: dict[str, Any]) -> Optional[str]:
    """
    The region of `profile`'s SSO sign-in (its sso-session's, or the legacy
    profile's own `sso_region`, after source_profile), or None. A profile
    with no `region` of its own works there rather than in us-east-1: it is
    where the user's IAM Identity Center lives, the region they chose.
    """
    name = sso_profile(profile, full_config)
    if name is None:
        return None
    settings = full_config.get("profiles", {}).get(name, {})
    session_name = settings.get("sso_session")
    if session_name:
        return full_config.get("sso_sessions", {}).get(session_name, {}).get("sso_region") or None
    return settings.get("sso_region") or None


def start_sso_login(profile: str, full_config: dict[str, Any], aws: str = "aws") -> dict[str, str]:
    """
    `aws sso login --no-browser` for the SSO login behind `profile`, on the
    host: the address (and code) to open in a browser, as the CLI prints it.
    The CLI then waits for the approval and writes the host's SSO cache; the
    session's LoginWatch sees the new login within half a minute and rotates.
    A login already waiting gives its address again. Nothing is read from or
    written to the session's container.

    Raises:
        ValueError: not an SSO profile, or the CLI printed no address in time.
    """
    name = sso_profile(profile, full_config)
    if name is None:
        raise ValueError(f"profile {profile!r} does not sign in with IAM Identity Center")
    with _signins_lock:
        running = _signins.get(name)
        if running and running[0].poll() is None and running[1].get("url"):
            return running[1]
        process = subprocess.Popen([aws, "sso", "login", "--profile", name, "--no-browser"],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   text=True)
        found: dict[str, str] = {"profile": name}
        ready = threading.Event()

        def read() -> None:
            for line in process.stdout or []:
                if "url" not in found and (url := _URL.search(line)):
                    found["url"] = url.group(0).rstrip(".,")
                if "code" not in found and (code := _CODE.search(line)):
                    found["code"] = code.group(0)
                if "url" in found and ("code" in found or "user_code=" in found["url"]):
                    ready.set()
            ready.set()
            process.wait()

        threading.Thread(target=read, daemon=True).start()
        ready.wait(SIGNIN_TIMEOUT)
        if "url" not in found:
            process.kill()
            raise ValueError(f"`aws sso login --profile {name}` printed no address to sign in at")
        _signins[name] = (process, found)
        return found


# --- the CLI's credential cache ------------------------------------------------------

CLI_CACHE_DIR = Path.home() / ".aws" / "cli" / "cache"


def profile_session(profile: str, region: Optional[str] = None) -> Any:
    """
    A boto3 session on a host profile whose credentials resolve as the AWS
    CLI's do: the role credentials the CLI keeps in ~/.aws/cli/cache (an SSO
    profile's from GetRoleCredentials, a role_arn profile's from AssumeRole)
    are used while they last, and what botocore fetches is kept there for
    the CLI. boto3 alone keeps no such cache on disk, so an SSO profile
    stopped working here the moment its sign-in token ended, while `aws`
    went on for hours with the role credentials it had cached: "SSO session
    expired" with a CLI that still worked. The cache is the host's, read and
    written on the host only, never delivered.
    """
    import boto3
    from botocore.exceptions import BotoCoreError, UnknownCredentialError
    from botocore.utils import JSONFileCache

    session = boto3.Session(profile_name=profile, region_name=region)
    try:
        chain = session._session.get_component("credential_provider")  # the botocore session behind boto3's
    except (AttributeError, BotoCoreError):  # a stand-in session (tests), or a config botocore cannot read
        return session
    cache = JSONFileCache(str(CLI_CACHE_DIR))
    for name in ("sso", "assume-role"):
        try:
            chain.get_provider(name).cache = cache
        except (UnknownCredentialError, AttributeError):
            continue
    return session
