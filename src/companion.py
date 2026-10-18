"""
Signing in on the mobile device (`remote.mobile_signin`): the Telegram companion.

A remote session whose credentials from the computer are about to end gets
new ones from the user's mobile device, the way `aws sso login` gets them on
a computer: the companion (companion/, the cactus bot's Mini App, its page
hosted by cactus in the account of remote.profile, deploy.py) registers an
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
  (`pairing_text`) with a secret key shared with this computer and the
  portals it may open (start URL and region of the profiles' Identity
  Center). Nothing of it travels in a chat.
- The companion opens only from the cactus bot's buttons, which the computer
  sends: the cactus bot's token never leaves it, so no other page can be
  opened with the cactus bot's storage, where the pairing is (sessionbots.py).
  Before any such button the computer checks that the page at
  the hosted page is this release's (`check_page`, remotesetup.companion_page).
- A request (`request_payload`, in the address of the session's Sign in
  button) is authenticated with the shared key: a nonce of the session, its
  end, which portal and the session's bot, with an HMAC. The companion
  refuses any other, opens only the portal it was paired with, and says the
  user's own phrase so a look-alike is told apart.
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

VERSION = 2
KEY_FILE = "companion.json"  # in ~/.cactus/channel: the shared key and the portals it was paired with
NONCE_BYTES = 16
MAC_BYTES = 16
SEAL_INFO = b"cactus companion seal v1"
REQUEST_LABEL = b"cactus companion request v1"
PAIR_PREFIX = "cactus-pair:"
REPLY_PREFIX = "cactus-signin:"
REDIRECT_URI = "http://127.0.0.1/oauth/callback"  # the companion's too: Identity Center allows only loopback
MAX_REPLY_CHARS = 4096
# The page: its two source files, made one self-contained file (`page`), which is what the user hosts.
PAGE_DIR = Path(__file__).resolve().parents[1] / "companion"
PAGE_SCRIPT_TAG = '<script src="companion.js"></script>'
PAGE_SCRIPT_SOURCE = "script-src 'self' https://telegram.org;"
MAX_PAGE_BYTES = 256 * 1024
BOT_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
MAX_CACHE_BYTES = 32 * 1024
# The CLI's cache entry, as the companion writes it; capped, since the chat is not trusted.
CACHE_FIELDS = {"startUrl": 512, "region": 32, "accessToken": 8192, "expiresAt": 32, "clientId": 1024,
                "clientSecret": 8192, "registrationExpiresAt": 32, "refreshToken": 8192}
REFRESH_BEFORE = timedelta(minutes=10)
ROLE_CREDENTIALS_MARGIN = timedelta(minutes=5)


class CompanionError(Exception):
    """A pairing, a request or a reply that cannot be used. Never carries a secret."""


class PageMismatch(CompanionError):
    """The page served is not this release's companion (an update of cactus, or a change made since)."""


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
    """This computer's side of the companion: the shared key and the portals paired with it (KEY_FILE, 0600)."""

    def __init__(self, key: bytes, portals: list[tuple[str, str]], paired_at: str):
        self.key, self.portals, self.paired_at = key, portals, paired_at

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
        return cls(key, found, str(data.get("paired_at", "")))

    @classmethod
    def create(cls, directory: Path, portals: list[tuple[str, str]]) -> "Pairing":
        """A new key, replacing the one before: the companion has to scan the new code."""
        pairing = cls(secrets.token_bytes(32), list(portals), _iso(datetime.now(timezone.utc)))
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        atomic_write(directory / KEY_FILE, json.dumps({"key": b64u(pairing.key), "portals": pairing.portals,
                                                       "paired_at": pairing.paired_at}) + "\n", 0o600)
        return pairing

    @classmethod
    def ensure(cls, directory: Path, portals: list[tuple[str, str]], new_key: bool = False) -> tuple["Pairing", bool]:
        """
        The pairing to show: the one kept while it still matches the portals,
        else a new one (True: the companion has to scan again).
        """
        kept = None if new_key else cls.load(directory)
        if kept is not None and kept.portals == list(portals):
            return kept, False
        return cls.create(directory, portals), True

    def text(self) -> str:
        """What the pairing QR code holds: shown on this computer's screen only, scanned in the companion."""
        return PAIR_PREFIX + json.dumps({"v": VERSION, "k": b64u(self.key), "p": [list(p) for p in self.portals]},
                                        separators=(",", ":"))

    def fingerprint(self) -> str:
        """Four groups the companion shows too, to compare after scanning."""
        digest = hashlib.sha256(REQUEST_LABEL + self.key).hexdigest()[:16].upper()
        return " ".join(digest[i:i + 4] for i in range(0, 16, 4))


# --- the page --------------------------------------------------------------------------


def page() -> bytes:
    """
    The companion as the one file the user hosts: companion.js inline, allowed
    by its hash in the page's content security policy (the only script of the
    page's own; Telegram's comes from telegram.org). Made the same way every
    time, so the computer can tell the hosted page is this release's.
    """
    html = (PAGE_DIR / "index.html").read_text(encoding="utf-8")
    script = "\n" + (PAGE_DIR / "companion.js").read_text(encoding="utf-8")
    if html.count(PAGE_SCRIPT_TAG) != 1 or html.count(PAGE_SCRIPT_SOURCE) != 1 or "</script" in script:
        raise CompanionError("companion/index.html is not the page this module knows how to make")
    digest = base64.b64encode(hashlib.sha256(script.encode("utf-8")).digest()).decode()
    html = html.replace(PAGE_SCRIPT_SOURCE, f"script-src 'sha256-{digest}' https://telegram.org;")
    return html.replace(PAGE_SCRIPT_TAG, f"<script>{script}</script>").encode("utf-8")


def check_page(url: str, opener: Optional[Any] = None) -> None:
    """
    The page at `url` (its hosting, remotesetup.companion_page) is this release's companion, byte
    for byte: checked before any button that opens it is sent. A
    CompanionError says what to do otherwise. No redirect is followed.
    """
    import urllib.error
    import urllib.request

    from .channel import no_redirect_opener

    request = urllib.request.Request(url, headers={"Accept-Encoding": "identity"})
    try:
        with (opener or no_redirect_opener)(request, 20) as response:
            served = response.read(MAX_PAGE_BYTES + 1)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise CompanionError(f"the companion's page could not be read at {url} "
                             f"({getattr(e, 'reason', None) or type(e).__name__})") from None
    if hashlib.sha256(served).digest() != hashlib.sha256(page()).digest():
        raise PageMismatch(f"the page at {url} is not this release's companion: Set up (Settings › Remote) sends "
                           f"it again")


# The buttons that open the companion: sent by the cactus bot only (its API, `sessionbots.cactus_bot`), after
# `check_page`, so the page opens with the cactus bot's storage, where the pairing is.

def open_from_chat(api: Any, chat: str, url: str) -> None:
    """The cactus chat's menu button opens the companion; a message with a button to pair it."""
    api.call("setChatMenuButton", {"chat_id": int(chat), "menu_button": {
        "type": "web_app", "text": "Companion", "web_app": {"url": url}}})
    api.send(chat, "cactus: your companion signs you in to AWS for remote sessions. To pair it, tap Pair below "
                   "(or Companion in this chat's menu), then scan the code your computer shows.",
             markup={"inline_keyboard": [[{"text": "Pair", "web_app": {"url": url}}]]})


def send_signin_button(api: Any, chat: str, url: str, payload: str, remote_id: str, workspace: str) -> Optional[str]:
    """The Sign in button of one session, in the cactus chat: its request in the address. Returns its message's id."""
    return api.send(chat, f"cactus · {workspace}: remote session {remote_id}. When its chat asks for your AWS "
                          f"sign-in, tap Sign in here: the companion opens with your phrase.",
                    markup={"inline_keyboard": [[{"text": "Sign in", "web_app": {"url": request_url(url, payload)}}]]})


def session_key(key: bytes, nonce: bytes) -> bytes:
    """HKDF-SHA256 (RFC 5869, one block): the key a session's replies are sealed with, all its instance gets."""
    prk = hmac.new(nonce, key, hashlib.sha256).digest()
    return hmac.new(prk, SEAL_INFO + b"\x01", hashlib.sha256).digest()


def request_payload(key: bytes, nonce: bytes, ends: datetime, portal: int, bot: str) -> str:
    """
    A sign-in request, base64url, for the address of the session's Sign in
    button: version, the session's nonce, its end (Unix seconds), the
    portal's index in the pairing, the session bot the reply goes to, and an
    HMAC of all of it with the shared key.
    """
    if len(nonce) != NONCE_BYTES or not 0 <= portal < 256 or not BOT_PATTERN.match(bot or ""):
        raise CompanionError("invalid request")
    data = (bytes([VERSION]) + nonce + int(ends.timestamp()).to_bytes(4, "big") + bytes([portal, len(bot)])
            + bot.encode("ascii"))
    mac = hmac.new(key, REQUEST_LABEL + data, hashlib.sha256).digest()[:MAC_BYTES]
    return b64u(data + mac)


def request_url(page_url: str, payload: str) -> str:
    """The address the session's Sign in button opens: the companion's page, with the request."""
    return f"{page_url}?r={payload}"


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
        # Under the lock a refresh holds, so one in flight cannot write the token before over this one.
        handle = self._locked()
        try:
            atomic_write(self.path, json.dumps(cache) + "\n", 0o600)
            for old in self.dir.glob("role-*.json"):  # credentials of the token before
                old.unlink(missing_ok=True)
        finally:
            handle.close()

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
        """
        A role's credentials, as credential_process prints them. Kept for
        reuse only while the token they came from is still the one saved: a
        logout or a new sign-in meanwhile (under the lock) is not undone.
        The lock is taken only after access_token, which holds it itself
        (flock does not nest).
        """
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
        handle = self._locked()
        try:
            if (self.read() or {}).get("accessToken") == token:
                atomic_write(cached, json.dumps(data) + "\n", 0o600)
        finally:
            handle.close()
        return data

    def renewable(self, now: Optional[datetime] = None) -> bool:
        """Whether the session has AWS access now (refreshing the token if it has to)."""
        try:
            self.access_token(now)
        except CompanionError:
            return False
        return True

    def logout(self) -> bool:
        """
        The token invalidated (it and its refresh token stop working), then
        forgotten. True if it was. Under the lock, so a refresh in flight
        cannot write the token back once it is gone.
        """
        handle = self._locked()
        try:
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
        finally:
            handle.close()


def caller_arn(credentials: dict[str, Any], region: str) -> str:
    """Who those credentials are (GetCallerIdentity)."""
    import boto3

    session = boto3.session.Session(aws_access_key_id=credentials["AccessKeyId"],
                                    aws_secret_access_key=credentials["SecretAccessKey"],
                                    aws_session_token=credentials["SessionToken"], region_name=region)
    return session.client("sts").get_caller_identity()["Arn"]
