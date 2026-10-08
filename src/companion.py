"""
Signing in on the mobile device (`remote.mobile_signin`): the Telegram companion.

A remote session whose credentials from the computer are about to end gets
new ones from the user's mobile device, the way `aws sso login` gets them on
a computer: the companion (companion/index.html, a Telegram Mini App the
user hosts) registers an
OAuth client with IAM Identity Center, signs in with the authorization code
and PKCE (its verifier never leaves the device), takes the token, and seals
the AWS CLI's token cache for the instance. The user pastes the sealed text
in the session's chat; the instance reads it over its own connection to
Telegram (nothing comes in), opens it, and from then on behaves as the CLI:
role credentials from the token (GetRoleCredentials), the token refreshed
while the user's Identity Center session lasts, a logout at the end.

Why it is safe to ask for a sign-in on the mobile device, where a sign-in code sent
by the instance was not: the user starts nothing that came in a message.

- Pairing, once, from the computer's screen: the companion scans a QR code
  (`pairing_text`) with a secret key shared with this computer, the portals
  it may open (start URL and region of the profiles' Identity Center) and
  the session chat's bot. Nothing of it travels in a chat.
- A request (`request_payload`, the 64 characters a Mini App link carries)
  is authenticated with that key: a nonce of the session, its end and which
  portal, with an HMAC. The companion refuses any other, opens only the
  portal it was paired with, and says the user's own phrase so a look-alike
  is told apart.
- The reply is sealed (AES-256-GCM) with a key only that session's instance
  has: derived from the shared key and the session's nonce (`session_key`)
  by the computer, which sends the derived key, never the shared one.
  Copied to the wrong chat, it is unreadable; the token in it still needs
  the instance to use it.
- The instance checks the token is the user's: the role credentials it gives
  must be those of the identity each profile had on the computer.

The access token is the CLI's: every account and role the user has in that
Identity Center (`sso:account:access`). It stays on the instance's host, in
memory, out of the container, and is logged out when the session ends or
on /revoke. The role way (`remote.credentials: role`) needs no token at all.

Only the standard library here, except opening the reply (AES-GCM, the
`cryptography` package the instance installs).
"""

import base64
import fcntl
import hashlib
import hmac
import json
import re
import secrets
import sys
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from .credentials import atomic_write

VERSION = 1
KEY_FILE = "companion.json"  # in ~/.cactus/channel: the shared key, the portals and the bot it was paired with
NONCE_BYTES = 16
MAC_BYTES = 12
SEAL_INFO = b"cactus companion seal v1"
REQUEST_LABEL = b"cactus companion request v1"
PAIR_PREFIX = "cactus-pair:"
REPLY_PREFIX = "cactus-signin:"
REDIRECT_URI = "http://127.0.0.1/oauth/callback"  # the companion's too: Identity Center allows only loopback
MAX_REPLY_CHARS = 4096
MAX_CACHE_BYTES = 32 * 1024
# The CLI's cache entry, as the companion writes it; capped, since the chat is not trusted.
CACHE_FIELDS = {"startUrl": 512, "region": 32, "accessToken": 8192, "expiresAt": 32, "clientId": 1024,
                "clientSecret": 8192, "registrationExpiresAt": 32, "refreshToken": 8192}
REFRESH_BEFORE = timedelta(minutes=10)
ROLE_CREDENTIALS_MARGIN = timedelta(minutes=5)


class CompanionError(Exception):
    """A pairing, a request or a reply that cannot be used. Never carries a secret."""


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64u(text: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (ValueError, TypeError) as e:
        raise CompanionError("not base64url") from e


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_time(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


# --- the computer's side -----------------------------------------------------------


def sso_of(full_config: dict[str, Any], profile: str) -> Optional[dict[str, str]]:
    """
    A profile's IAM Identity Center sign-in, from the AWS config as botocore
    reads it: {start_url, region, account, role}, with an sso-session or the
    older keys on the profile itself; None for any other profile.
    """
    section = (full_config.get("profiles") or {}).get(profile) or {}
    account, role = section.get("sso_account_id"), section.get("sso_role_name")
    if not account or not role:
        return None
    sso = section
    if section.get("sso_session"):
        sso = (full_config.get("sso_sessions") or {}).get(section["sso_session"]) or {}
    start_url, region = sso.get("sso_start_url"), sso.get("sso_region")
    if not start_url or not region:
        return None
    return {"start_url": str(start_url), "region": str(region), "account": str(account), "role": str(role)}


def portals(full_config: dict[str, Any]) -> list[tuple[str, str]]:
    """Every (start URL, region) of the AWS config's Identity Center profiles, in a stable order."""
    found = {(s["start_url"], s["region"]) for p in (full_config.get("profiles") or {})
             if (s := sso_of(full_config, p))}
    return sorted(found)


class Pairing:
    """This computer's side of the companion: the shared key and what was paired with it (KEY_FILE, 0600)."""

    def __init__(self, key: bytes, portals: list[tuple[str, str]], bot: str, paired_at: str):
        self.key, self.portals, self.bot, self.paired_at = key, portals, bot, paired_at

    @classmethod
    def load(cls, directory: Path) -> Optional["Pairing"]:
        path = directory / KEY_FILE
        if not path.is_file() or path.is_symlink():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8")[:16384])
            key = unb64u(data["key"])
            found = [(str(u), str(r)) for u, r in data["portals"]]
        except (ValueError, KeyError, TypeError, CompanionError):
            return None
        if len(key) != 32:
            return None
        return cls(key, found, str(data.get("bot", "")), str(data.get("paired_at", "")))

    @classmethod
    def create(cls, directory: Path, portals: list[tuple[str, str]], bot: str) -> "Pairing":
        """A new key, replacing the one before: the companion has to scan the new code."""
        pairing = cls(secrets.token_bytes(32), list(portals), bot, _iso(datetime.now(timezone.utc)))
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        atomic_write(directory / KEY_FILE, json.dumps({"key": b64u(pairing.key), "portals": pairing.portals,
                                                       "bot": bot, "paired_at": pairing.paired_at}) + "\n", 0o600)
        return pairing

    @classmethod
    def ensure(cls, directory: Path, portals: list[tuple[str, str]], bot: str,
               new_key: bool = False) -> tuple["Pairing", bool]:
        """
        The pairing to show: the one kept while it still matches the portals
        and the bot, else a new one (True: the companion has to scan again).
        """
        kept = None if new_key else cls.load(directory)
        if kept is not None and kept.portals == list(portals) and kept.bot == bot:
            return kept, False
        return cls.create(directory, portals, bot), True

    def text(self) -> str:
        """What the pairing QR code holds: shown on this computer's screen only, scanned in the companion."""
        return PAIR_PREFIX + json.dumps({"v": VERSION, "k": b64u(self.key), "b": self.bot,
                                         "p": [list(p) for p in self.portals]}, separators=(",", ":"))

    def fingerprint(self) -> str:
        """Four groups the companion shows too, to compare after scanning."""
        digest = hashlib.sha256(REQUEST_LABEL + self.key).hexdigest()[:16].upper()
        return " ".join(digest[i:i + 4] for i in range(0, 16, 4))


def companion_bot(link: str) -> str:
    """The bot of a Mini App link (https://t.me/<bot>/<app>)."""
    return link.split("/")[3] if link.count("/") >= 4 else ""


def check_two_bots(link: Optional[str], chat_bot: str) -> None:
    """
    The companion must be another bot's Mini App than the chat's: the chat's
    bot token is on every remote instance, and a bot's token can make it open
    any page as its Mini App, where the companion's storage would be readable.
    """
    if link and chat_bot and companion_bot(link).lower() == chat_bot.lower():
        raise CompanionError(f"channel.companion is a Mini App of @{chat_bot}, the chat's own bot: make the "
                             f"companion the Mini App of a second bot (docs/telegram.md)")


def session_key(key: bytes, nonce: bytes) -> bytes:
    """HKDF-SHA256 (RFC 5869, one block): the key a session's replies are sealed with, all its instance gets."""
    prk = hmac.new(nonce, key, hashlib.sha256).digest()
    return hmac.new(prk, SEAL_INFO + b"\x01", hashlib.sha256).digest()


def request_payload(key: bytes, nonce: bytes, ends: datetime, portal: int) -> str:
    """
    A sign-in request in the 64 base64url characters of a Mini App link's
    `startapp`: version, the session's nonce, its end (Unix seconds), the
    portal's index in the pairing, and an HMAC of all of it with the shared key.
    """
    if len(nonce) != NONCE_BYTES or not 0 <= portal < 256:
        raise CompanionError("invalid request")
    data = bytes([VERSION]) + nonce + int(ends.timestamp()).to_bytes(4, "big") + bytes([portal])
    mac = hmac.new(key, REQUEST_LABEL + data, hashlib.sha256).digest()[:MAC_BYTES]
    return b64u(data + mac)


def request_link(companion: str, payload: str) -> str:
    return f"{companion}?startapp={payload}"


# --- the instance's side -----------------------------------------------------------


def open_reply(key: bytes, nonce: bytes, text: str) -> dict[str, str]:
    """
    The token cache the companion sealed: decrypted with the session's key
    (the nonce authenticated with it), inflated within MAX_CACHE_BYTES, its
    fields checked. A CompanionError for anything else.
    """
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    body = text.strip()
    if not body.startswith(REPLY_PREFIX) or len(body) > MAX_REPLY_CHARS:
        raise CompanionError("not a sign-in from the companion")
    raw = unb64u(re.sub(r"\s", "", body[len(REPLY_PREFIX):]))
    if len(raw) < 1 + 12 + 16 or raw[0] not in (0, 1):
        raise CompanionError("not a sign-in from the companion")
    flag, iv, sealed = raw[0], raw[1:13], raw[13:]
    try:
        plain = AESGCM(key).decrypt(iv, sealed, nonce + bytes([flag]))
    except InvalidTag as e:
        raise CompanionError("this sign-in is not for this session (sealed with another key)") from e
    if flag == 1:
        inflater = zlib.decompressobj(-15)
        plain = inflater.decompress(plain, MAX_CACHE_BYTES + 1)
        if len(plain) > MAX_CACHE_BYTES or inflater.unconsumed_tail:
            raise CompanionError("the sign-in is too large")
    try:
        cache = json.loads(plain)
    except ValueError as e:
        raise CompanionError("the sign-in could not be read") from e
    if not isinstance(cache, dict):
        raise CompanionError("the sign-in could not be read")
    for name, limit in CACHE_FIELDS.items():
        value = cache.get(name, "")
        # Without a refresh token the sign-in lasts as long as its access token (an hour).
        if not isinstance(value, str) or (not value and name != "refreshToken") or len(value) > limit:
            raise CompanionError(f"the sign-in has no valid {name}")
    try:
        for name in ("expiresAt", "registrationExpiresAt"):
            _parse_time(cache[name])
    except ValueError as e:
        raise CompanionError("the sign-in has an invalid date") from e
    return {name: cache.get(name, "") for name in CACHE_FIELDS}


def _unsigned(service: str, region: str) -> Any:
    """Identity Center's portal and OIDC calls are authorized by the token itself: no AWS credentials."""
    import boto3
    from botocore import UNSIGNED
    from botocore.config import Config as BotoConfig

    return boto3.session.Session().client(service, region_name=region, config=BotoConfig(signature_version=UNSIGNED))


class Tokens:
    """
    The token cache on the instance (one Identity Center per session), in
    the memory-only directory, and the role credentials it gives, as the AWS
    CLI keeps them: refreshed REFRESH_BEFORE the token's end, role
    credentials reused until ROLE_CREDENTIALS_MARGIN before theirs. Callers
    in other processes (credential_process) share it under a file lock.
    """

    def __init__(self, directory: Path, client: Any = None):
        self.dir = directory
        self._client = client or _unsigned

    @property
    def path(self) -> Path:
        return self.dir / "token.json"

    def read(self) -> Optional[dict[str, str]]:
        if not self.path.is_file() or self.path.is_symlink():
            return None
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def save(self, cache: dict[str, str]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        atomic_write(self.path, json.dumps(cache) + "\n", 0o600)
        for old in self.dir.glob("role-*.json"):  # credentials of the token before
            old.unlink(missing_ok=True)

    def _locked(self) -> Any:
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        handle = open(self.dir / ".lock", "a")  # noqa: SIM115 (closed by the caller)
        fcntl.flock(handle, fcntl.LOCK_EX)
        return handle

    def access_token(self, now: Optional[datetime] = None) -> str:
        """The current access token, refreshed when it is about to end. CompanionError when there is none."""
        now = now or datetime.now(timezone.utc)
        handle = self._locked()
        try:
            cache = self.read()
            if cache is None:
                raise CompanionError("no sign-in yet: sign in from the companion")
            left = _parse_time(cache["expiresAt"]) - now
            if left > REFRESH_BEFORE:
                return cache["accessToken"]
            renewable = cache.get("refreshToken") and _parse_time(cache["registrationExpiresAt"]) > now
            fresh = None
            if renewable:
                oidc = self._client("sso-oidc", cache["region"])
                try:
                    fresh = oidc.create_token(clientId=cache["clientId"], clientSecret=cache["clientSecret"],
                                              grantType="refresh_token", refreshToken=cache["refreshToken"])
                except Exception as e:  # botocore's errors, the network: what is left of the token, then a new sign-in
                    print(f"companion: refresh: {type(e).__name__}", file=sys.stderr)  # stdout is credential_process's
            if fresh is None:
                if left > timedelta(0):
                    return cache["accessToken"]
                raise CompanionError("the sign-in ended: sign in again")
            cache["accessToken"] = fresh["accessToken"]
            cache["expiresAt"] = _iso(now + timedelta(seconds=int(fresh.get("expiresIn", 3600))))
            if fresh.get("refreshToken"):
                cache["refreshToken"] = fresh["refreshToken"]
            atomic_write(self.path, json.dumps(cache) + "\n", 0o600)
            return cache["accessToken"]
        finally:
            handle.close()

    def role_credentials(self, account: str, role: str, now: Optional[datetime] = None) -> dict[str, Any]:
        """A role's credentials, as credential_process prints them."""
        now = now or datetime.now(timezone.utc)
        name = hashlib.sha256(f"{account}/{role}".encode()).hexdigest()[:16]
        cached = self.dir / f"role-{name}.json"
        if cached.is_file() and not cached.is_symlink():
            try:
                data = json.loads(cached.read_text(encoding="utf-8"))
                if _parse_time(data["Expiration"]) - now > ROLE_CREDENTIALS_MARGIN:
                    return data
            except (OSError, ValueError, KeyError):
                pass
        token = self.access_token(now)
        cache = self.read() or {}
        try:
            issued = self._client("sso", cache.get("region", "us-east-1")).get_role_credentials(
                roleName=role, accountId=account, accessToken=token)["roleCredentials"]
        except Exception as e:  # unauthorized (signed out, revoked), the network
            raise CompanionError(f"no credentials for {role} in {account} ({type(e).__name__})") from e
        data = {"Version": 1, "AccessKeyId": issued["accessKeyId"], "SecretAccessKey": issued["secretAccessKey"],
                "SessionToken": issued["sessionToken"],
                "Expiration": _iso(datetime.fromtimestamp(issued["expiration"] / 1000, timezone.utc))}
        atomic_write(cached, json.dumps(data) + "\n", 0o600)
        return data

    def renewable(self, now: Optional[datetime] = None) -> bool:
        """Whether the session has AWS access now (refreshing the token if it has to)."""
        try:
            self.access_token(now)
        except CompanionError:
            return False
        return True

    def logout(self) -> bool:
        """The token invalidated (it and its refresh token stop working), then forgotten. True if it was."""
        cache = self.read()
        done = False
        if cache:
            try:
                self._client("sso", cache["region"]).logout(accessToken=cache["accessToken"])
                done = True
            except Exception as e:  # already ended, the network: it is forgotten either way
                print(f"companion: logout: {type(e).__name__}", file=sys.stderr)
        for path in [self.path, *self.dir.glob("role-*.json")]:
            path.unlink(missing_ok=True)
        return done


def caller_arn(credentials: dict[str, Any], region: str) -> str:
    """Who those credentials are (GetCallerIdentity)."""
    import boto3

    session = boto3.session.Session(aws_access_key_id=credentials["AccessKeyId"],
                                    aws_secret_access_key=credentials["SecretAccessKey"],
                                    aws_session_token=credentials["SessionToken"], region_name=region)
    return session.client("sts").get_caller_identity()["Arn"]
