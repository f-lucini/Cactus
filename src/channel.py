"""
The messaging channel: the user's phone, through a messaging app (Telegram).

What it carries:

- local sessions: their notifications, sent only (`channel.notify`);
- remote sessions (remotehost.py): the agent's replies at the end of each turn,
  new input in reply, permission requests with their answers, the session's
  commands (/status, /stop, /revoke, /renew).

The channel is a transport, not an authority. The host talks to it over
HTTPS it opens itself (Telegram's long polling): no listener, no webhook, on
the computer or on the instance. Who wrote a message is what the messaging
service says, and only the account paired with `cactus channel setup` is
listened to, in its private chat with the bot; everything else is dropped.
Whoever holds that account, the bot's token or the service itself can still
write as the user, so the answers that widen a session are tiered
(remotehost.py): low-risk ones by a button, high-risk ones only with a code
from an authenticator app (totp.py) when `channel.totp` is on, never
otherwise.

Everything the container wrote (a request's reason, the agent's reply) is
hostile input on its way to a person: control characters go, links are
defanged so the app does not make them clickable, every line is marked as
the agent's, and only messages the host writes carry buttons. A button holds a
random nonce the host maps to the request and its hash, so a forged or
replayed button names nothing.

Telegram only allows one reader of a bot's updates at a time: only a remote
session reads them, so a local session's notifications are sent and never
read back.

The token and the pairing are kept in ~/.cactus/channel/ (0600), never in the
config file, and a remote session gets copies on its instance's memory-only
file system for as long as it runs.
"""

import json
import re
import secrets
import socket
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from .credentials import atomic_write

API_BASE = "https://api.telegram.org"
TOKEN_FILE = "telegram-token"  # nosec B105: a file name
PAIRING_FILE = "telegram.json"
TOTP_SEED_FILE = "totp-seed"
TOTP_STATE_FILE = "totp-state.json"

# A bot token: <bot id>:<35 characters>. Checked before it is ever put in a URL.
TOKEN_PATTERN = re.compile(r"^\d{5,16}:[A-Za-z0-9_-]{30,64}$")
MAX_MESSAGE_CHARS = 4096  # Telegram's limit for one message
MAX_UNTRUSTED_CHARS = 3000  # what an agent's text may take of it
MAX_CALLBACK_BYTES = 64
POLL_SECONDS = 25  # long polling: Telegram holds the request until a message comes
REQUEST_TIMEOUT = POLL_SECONDS + 15
PAIRING_SECONDS = 180

_CONTROL = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")
# What a messaging app turns into a link: a scheme, or a host name under a
# top-level domain. Only the common ones are defanged, so file names (main.py,
# README.md) stay readable; a link written to deceive needs a domain people
# trust, and those are here.
_SCHEME = re.compile(r"(?i)\b([a-z][a-z0-9+.-]{1,15})://")
_LINK_TLDS = ("com", "net", "org", "io", "ai", "dev", "app", "co", "me", "info", "biz", "xyz", "site", "online",
              "link", "click", "top", "cloud", "aws", "eu", "it", "uk", "de", "fr", "es", "us", "ru", "cn", "in",
              "ly", "gl", "gg", "to", "cc", "tk", "page", "live", "tech", "gov", "edu")
_DOMAIN_DOT = re.compile(r"(?i)([a-z0-9-])\.(" + "|".join(_LINK_TLDS) + r")\b")
_MENTION = re.compile(r"(?<![\w@])@(\w)")


class ChannelError(Exception):
    """The channel could not be reached or refused the call. Never carries the token."""


# --- what is sent ----------------------------------------------------------------


def untrusted(text: str, limit: int = MAX_UNTRUSTED_CHARS) -> str:
    """
    Text the container wrote, ready to be shown on the phone as what it is:
    control and direction-changing characters removed, links and @mentions
    defanged (`https[:]//example[.]com`), capped, and every line marked `│`.
    """
    cleaned = _CONTROL.sub("", text or "").replace("\r\n", "\n").replace("\r", "\n")
    cleaned = _SCHEME.sub(r"\1[:]//", cleaned)
    cleaned = _DOMAIN_DOT.sub(r"\1[.]\2", cleaned)
    cleaned = _MENTION.sub("@\u200c\\1", cleaned)  # a zero-width non-joiner: no mention, still readable
    if len(cleaned) > limit:
        cleaned = cleaned[:limit].rstrip() + "\n[... cut]"
    lines = cleaned.strip("\n").split("\n") if cleaned.strip() else ["(empty)"]
    return "\n".join(f"│ {line}" for line in lines)


def message(*parts: str) -> str:
    """The host's own text, its parts one per paragraph, within one message."""
    text = "\n\n".join(p for p in parts if p)
    cut = "\n[... cut]"
    return text if len(text) <= MAX_MESSAGE_CHARS else text[:MAX_MESSAGE_CHARS - len(cut)] + cut


# --- the transport ---------------------------------------------------------------


Opener = Callable[[urllib.request.Request, float], Any]


def _default_opener(request: urllib.request.Request, timeout: float) -> Any:
    return urllib.request.urlopen(request, timeout=timeout)  # nosec B310: https only, fixed host


class Telegram:
    """The few calls of Telegram's Bot API the channel needs, over HTTPS from the standard library."""

    def __init__(self, token: str, opener: Optional[Opener] = None):
        if not TOKEN_PATTERN.match(token or ""):
            raise ChannelError("this is not a Telegram bot token (from @BotFather: digits, a colon, then letters)")
        self._token = token
        self._open = opener or _default_opener

    def call(self, method: str, params: Optional[dict[str, Any]] = None, timeout: float = 20) -> Any:
        body = json.dumps(params or {}).encode("utf-8")
        request = urllib.request.Request(f"{API_BASE}/bot{self._token}/{method}", data=body, method="POST",
                                         headers={"Content-Type": "application/json"})
        try:
            with self._open(request, timeout) as response:
                data = json.loads(response.read(1024 * 1024).decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as e:
            # The error's body says why (a 409: another reader of the same bot); its URL has the token.
            try:
                detail = json.loads(e.read(4096).decode("utf-8", errors="replace")).get("description", "")
            except (ValueError, OSError):
                detail = ""
            raise ChannelError(self._scrub(f"Telegram refused {method}: HTTP {e.code} {detail}".strip())) from None
        except (urllib.error.URLError, socket.timeout, TimeoutError, OSError, ValueError) as e:
            reason = getattr(e, "reason", None) or type(e).__name__
            raise ChannelError(self._scrub(f"cannot reach Telegram ({reason})")) from None
        if not isinstance(data, dict) or not data.get("ok"):
            detail = data.get("description", "") if isinstance(data, dict) else ""
            raise ChannelError(self._scrub(f"Telegram refused {method}: {detail}"))
        return data.get("result")

    def _scrub(self, text: str) -> str:
        """An error's text, which may quote the URL, without the token in it."""
        return text.replace(self._token, "<token>")

    def get_me(self) -> dict[str, Any]:
        return self.call("getMe")

    def send(self, chat_id: int, text: str, buttons: Optional[list[tuple[str, str]]] = None) -> Optional[int]:
        """Plain text (no parse mode: nothing the agent wrote can turn into markup), with buttons in one row."""
        params: dict[str, Any] = {"chat_id": chat_id, "text": message(text),
                                  "link_preview_options": {"is_disabled": True}}
        if buttons:
            params["reply_markup"] = {"inline_keyboard": [[{"text": label, "callback_data": data}
                                                           for label, data in buttons]]}
        result = self.call("sendMessage", params)
        return result.get("message_id") if isinstance(result, dict) else None

    def updates(self, offset: Optional[int], timeout: int = POLL_SECONDS) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"timeout": timeout, "allowed_updates": ["message", "callback_query"]}
        if offset is not None:
            params["offset"] = offset
        result = self.call("getUpdates", params, timeout=timeout + 15)
        return result if isinstance(result, list) else []

    def answer_button(self, callback_id: str, text: str = "") -> None:
        self.call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:180]})

    def drop_buttons(self, chat_id: int, message_id: int) -> None:
        self.call("editMessageReplyMarkup", {"chat_id": chat_id, "message_id": message_id,
                                             "reply_markup": {"inline_keyboard": []}})

    def delete(self, chat_id: int, message_id: int) -> None:
        self.call("deleteMessage", {"chat_id": chat_id, "message_id": message_id})


# --- pairing and storage ---------------------------------------------------------


@dataclass
class Pairing:
    """The one account and chat the host listens to, set by `cactus channel setup`."""

    chat_id: int
    user_id: int
    username: str = ""
    bot: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"chat_id": self.chat_id, "user_id": self.user_id, "username": self.username, "bot": self.bot}

    @classmethod
    def from_dict(cls, data: Any) -> "Pairing":
        if not isinstance(data, dict) or not all(isinstance(data.get(k), int) and not isinstance(data.get(k), bool)
                                                 for k in ("chat_id", "user_id")):
            raise ChannelError("the channel's pairing file is not valid: run cactus channel setup again")
        return cls(chat_id=data["chat_id"], user_id=data["user_id"], username=str(data.get("username", ""))[:64],
                   bot=str(data.get("bot", ""))[:64])


class ChannelStore:
    """The channel's files in one directory: ~/.cactus/channel/, or the instance's memory-only copy."""

    def __init__(self, directory: Path):
        self.dir = directory

    def _read(self, name: str, limit: int = 4096) -> Optional[str]:
        path = self.dir / name
        if not path.is_file() or path.is_symlink():
            return None
        return path.read_text(encoding="utf-8")[:limit].strip() or None

    def _write(self, name: str, text: str) -> None:
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        atomic_write(self.dir / name, text, 0o600)

    def token(self) -> Optional[str]:
        return self._read(TOKEN_FILE)

    def save_token(self, token: str) -> None:
        if not TOKEN_PATTERN.match(token):
            raise ChannelError("this is not a Telegram bot token (from @BotFather: digits, a colon, then letters)")
        self._write(TOKEN_FILE, token + "\n")

    def pairing(self) -> Optional[Pairing]:
        text = self._read(PAIRING_FILE)
        if text is None:
            return None
        try:
            return Pairing.from_dict(json.loads(text))
        except ValueError as e:
            raise ChannelError("the channel's pairing file is not valid: run cactus channel setup again") from e

    def save_pairing(self, pairing: Pairing) -> None:
        self._write(PAIRING_FILE, json.dumps(pairing.to_dict(), indent=2) + "\n")

    def totp_seed(self) -> Optional[str]:
        return self._read(TOTP_SEED_FILE)

    def save_totp_seed(self, seed: str) -> None:
        self._write(TOTP_SEED_FILE, seed + "\n")
        (self.dir / TOTP_STATE_FILE).unlink(missing_ok=True)

    def totp_last_step(self) -> Optional[int]:
        text = self._read(TOTP_STATE_FILE)
        try:
            step = json.loads(text).get("last_step") if text else None
        except ValueError:
            return None
        return step if isinstance(step, int) else None

    def save_totp_step(self, step: int) -> None:
        self._write(TOTP_STATE_FILE, json.dumps({"last_step": step}) + "\n")

    def files(self) -> dict[str, Path]:
        """What a remote session's instance gets a copy of: the token, the pairing, the seed if any."""
        return {name: self.dir / name for name in (TOKEN_FILE, PAIRING_FILE, TOTP_SEED_FILE)
                if (self.dir / name).is_file() and not (self.dir / name).is_symlink()}


def connect(store: ChannelStore, opener: Optional[Opener] = None) -> tuple[Telegram, Pairing]:
    """The client and the pairing, or a ChannelError that says to run setup."""
    token, pairing = store.token(), store.pairing()
    if not token or pairing is None:
        raise ChannelError("the channel is not set up: run cactus channel setup")
    return Telegram(token, opener), pairing


def pair(client: Telegram, code: str, seconds: int = PAIRING_SECONDS,
         clock: Callable[[], float] = time.monotonic) -> Pairing:
    """
    Wait for `/start <code>` (what the bot's link sends) in a private chat with
    the bot, and pair that chat and account. The code is shown only on the
    computer, so whoever sends it is the person at the computer.
    """
    me = client.get_me()
    deadline = clock() + seconds
    offset: Optional[int] = None
    while clock() < deadline:
        for update in client.updates(offset, timeout=10):
            offset = max(offset or 0, int(update.get("update_id", 0)) + 1)
            msg = update.get("message") or {}
            chat, sender = msg.get("chat") or {}, msg.get("from") or {}
            words = str(msg.get("text", "")).split()
            if chat.get("type") == "private" and words and words[-1] == code and isinstance(sender.get("id"), int):
                pairing = Pairing(chat_id=int(chat["id"]), user_id=int(sender["id"]),
                                  username=str(sender.get("username") or sender.get("first_name") or "")[:64],
                                  bot=str(me.get("username", ""))[:64])
                client.updates(offset, timeout=0)  # acknowledged: the next reader does not see it again
                return pairing
    raise ChannelError(f"no message with the code in {seconds // 60} minutes; run cactus channel setup again")


# --- what comes back -------------------------------------------------------------


@dataclass
class Event:
    """One message or button press from the paired account."""

    kind: str  # "text" or "button"
    text: str = ""
    data: str = ""
    message_id: Optional[int] = None
    callback_id: Optional[str] = None


def parse_update(update: dict[str, Any], pairing: Pairing) -> Optional[Event]:
    """The update as an Event when it comes from the paired account in its private chat; None otherwise."""
    if "callback_query" in update:
        query = update["callback_query"] or {}
        sender, msg = query.get("from") or {}, query.get("message") or {}
        if sender.get("id") != pairing.user_id or (msg.get("chat") or {}).get("id") != pairing.chat_id:
            return None
        data = query.get("data")
        if not isinstance(data, str) or len(data.encode("utf-8")) > MAX_CALLBACK_BYTES:
            return None
        return Event(kind="button", data=data, message_id=msg.get("message_id"), callback_id=str(query.get("id", "")))
    msg = update.get("message") or {}
    sender, chat = msg.get("from") or {}, msg.get("chat") or {}
    if sender.get("id") != pairing.user_id or chat.get("id") != pairing.chat_id or chat.get("type") != "private":
        return None
    text = msg.get("text")
    if not isinstance(text, str) or not text.strip():
        return None
    return Event(kind="text", text=_CONTROL.sub("", text).strip()[:MAX_MESSAGE_CHARS],
                 message_id=msg.get("message_id"))


@dataclass
class Buttons:
    """The host's side of the buttons it sent: a random nonce per button, mapped to what it means."""

    ttl_seconds: float = 6 * 3600
    _issued: dict[str, tuple[str, str, float]] = field(default_factory=dict)

    def issue(self, action: str, target: str) -> str:
        nonce = secrets.token_urlsafe(12)
        self._issued[nonce] = (action, target, time.monotonic() + self.ttl_seconds)
        return nonce

    def redeem(self, nonce: str) -> Optional[tuple[str, str]]:
        """What the button stands for, once: an unknown, expired or used nonce is None."""
        entry = self._issued.pop(nonce, None)
        if entry is None or time.monotonic() > entry[2]:
            return None
        return entry[0], entry[1]

    def revoke(self, target: str) -> None:
        """Every button about `target` (a request answered elsewhere, or gone)."""
        for nonce in [n for n, (_, t, _) in self._issued.items() if t == target]:
            del self._issued[nonce]


# --- local sessions: notifications, sent only ------------------------------------


class NotificationForwarder:
    """
    A local session's notifications on the phone (`channel.notify`): what the
    session publishes for the Web UI (notifications.jsonl, this session's
    only), and a line when a permission request waits on the computer. Sent
    only; the phone answers on the computer.
    """

    def __init__(self, client: Telegram, pairing: Pairing, notifications: Path, session_id: str,
                 requests_dir: Optional[Path], workspace: str, interval: float = 5.0):
        self._client, self._pairing = client, pairing
        self._notifications, self._session_id = notifications, session_id
        self._requests_dir, self._workspace = requests_dir, workspace
        self._interval = interval
        self._seen: set[str] = set(self._notification_ids())
        self._requests: set[str] = set(self._request_names())
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.failures = 0

    def _records(self) -> list[dict[str, Any]]:
        path = self._notifications
        if not path.is_file() or path.is_symlink():
            return []
        records = []
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines()[-200:]:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, dict) and record.get("session_id") == self._session_id:
                records.append(record)
        return records

    def _notification_ids(self) -> list[str]:
        return [str(r.get("id")) for r in self._records()]

    def _request_names(self) -> list[str]:
        directory = self._requests_dir
        if directory is None or not directory.is_dir():
            return []
        return sorted(p.name for p in directory.iterdir() if re.match(r"^req-\d{1,20}\.json$", p.name))[:50]

    def pending(self) -> list[str]:
        """The texts not sent yet; marks them sent."""
        texts = []
        for record in self._records():
            if str(record.get("id")) in self._seen:
                continue
            self._seen.add(str(record.get("id")))
            reasons = [str(r) for r in (record.get("reasons") or [])][:5]
            texts.append(message(f"cactus · {Path(self._workspace).name} · {str(record.get('severity', 'info'))}",
                                 untrusted(str(record.get("title", "")), 300),
                                 untrusted("\n".join(reasons), 900) if reasons else ""))
        for name in self._request_names():
            if name not in self._requests:
                self._requests.add(name)
                texts.append(message(f"cactus · {Path(self._workspace).name}",
                                     f"A permission request ({name[:-5]}) is waiting for your answer on your "
                                     f"computer."))
        return texts

    def run_once(self) -> None:
        for text in self.pending():
            try:
                self._client.send(self._pairing.chat_id, text)
            except ChannelError:
                self.failures += 1

    def start(self) -> None:
        def loop() -> None:
            while not self._stop.wait(self._interval):
                try:
                    self.run_once()
                except OSError:
                    self.failures += 1
        self._thread = threading.Thread(target=loop, name="cactus-channel", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        try:
            self.run_once()  # what the stop itself published
        except OSError:
            pass
