"""
The messaging channel: the user's mobile device, through Telegram.

What it carries:

- local sessions, when `channel.notify` turns it on (localchat.py): a bot of
  their own, with their permission requests to answer (requestchat.py) and
  their alerts;
- remote sessions (remotehost.py): the agent's replies at the end of each turn,
  new input in reply, permission requests with their answers, the session's
  commands (/status, /stop, /revoke, /signin), and the sealed AWS sign-in
  the companion makes on the mobile device (companion.py).

Nothing here is Telegram's own: a service is a `Provider` (how to pair it,
`cactus setup channel`) and a `Messenger` for one paired conversation, with
five operations (send, receive, acknowledge a button, clear a message's
buttons, delete a message); channel_telegram.py is the one there is.

The channel is a transport, not an authority. The host reaches the service
over connections it opens itself (Telegram's long polling): no listener, no
webhook, on the computer or on the instance. Who wrote a message is what the service says, and only the account
paired with `cactus setup channel`, in its private conversation with the bot,
is listened to; everything else is dropped. Whoever holds that account, the
bot's token or the service itself can still write as the user, so the answers
that widen a session are tiered (remotehost.py): low-risk ones by a button,
high-risk ones only with a code from an authenticator app (totp.py) when
`channel.totp` is on, never otherwise.

Everything the container wrote (a request's reason, the agent's reply) is
hostile input on its way to a person: control characters go, links are
defanged so the app does not make them tappable, what looks like a credential
is masked, every line is marked as the agent's, and only messages the host
writes carry buttons. A button holds a random nonce the host maps to the
request, so a forged or replayed button names nothing.

The service's secrets and the pairing are kept in ~/.cactus/channel/ (0600),
never in the config file, and never sent to an instance: a remote session
gets a conversation of its own (`Provider.lease`), whose secret is on its
instance's memory-only file system for as long as it runs, and the
authenticator's seed. Starting an instance from the cactus chat (phone.py)
takes a code from a second entry, whose seed stays on this computer: every
instance holds the sessions' seed and remembers only the codes it took
itself, so a code typed in one chat would otherwise start an instance from
another within its 30 seconds.
"""

import fcntl
import json
import re
import secrets
import sys
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from .credentials import atomic_write

TOTP_SEED_FILE = "totp-seed"  # the sessions' entry; the starts' (phone.py), kept here only:
TOTP_STARTS_SEED_FILE = "totp-seed-starts"
TOTP_STARTS_STATE_FILE = "totp-state-starts.json"
# One reader of the cactus bot's updates at a time on this computer: the phone's commands (phone.py), a pairing,
# the making of a session bot. Telegram answers one getUpdates at a time, and what one reader acknowledges is
# gone for the others.
CACTUS_BOT_LOCK = ".cactus-bot-updates.lock"
TOTP_STATE_FILE = "totp-state.json"
MAX_MESSAGE_CHARS = 4000  # within every service's limit for one message (Telegram: 4096)
MAX_UNTRUSTED_CHARS = 3000  # what an agent's text may take of it
# A tool call or a request too long for one message is shown over several, up to this many (about 15,000
# characters): beyond that it cannot be read on a phone, and it is never approved there.
MAX_PARTS = 5
MAX_BUTTON_DATA_BYTES = 64
MAX_AUDIO_BYTES = 20 * 1024 * 1024
MAX_AUDIO_SECONDS = 300

# (U+0085 among them, and the line and paragraph separators: a line break to some apps, without the │ mark.)
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u2028\u2029\u202a-\u202e\u2066-\u2069]")
# What a messaging app turns into a link or a tappable command: a scheme, any
# name with a dot before letters (every top-level domain, short-link services
# included: file names become main[.]py, the price of never missing one), an
# IP address, and a slash that starts a word (Telegram's /commands, also after a bracket or a quote).
# Letters are any script's: a top-level domain need not be ASCII.
_SCHEME = re.compile(r"(?i)\b([a-z][a-z0-9+.-]{1,15})://")
_DOMAIN_DOT = re.compile(r"([\w-])\.(?=[^\W\d_])")
_IP_DOT = re.compile(r"(\d)\.(?=\d)")
_COMMAND = re.compile(r"(?<![\w/])/(?=[A-Za-z])")
_MENTION = re.compile(r"(?<![\w@])@(\w)")
# What a credential looks like when an agent prints one: masked before it
# leaves, whatever the agent was told (the managed instructions ask it not to).
# (pattern, the group kept before the marker: a key's name, for context).
_SECRETS: list[tuple[re.Pattern, int]] = [
    (re.compile(r"\b(?:A3T[A-Z0-9]|AKIA|ASIA|AGPA|AIDA|AROA|ANPA|ANVA|AIPA)[A-Z0-9]{16}\b"), 0),  # AWS key ids
    (re.compile(r"(?i)(\b(?:aws_secret_access_key|secret_access_key|secretaccesskey)\b\W{1,4})[A-Za-z0-9/+=]{40}"), 1),
    (re.compile(r"(?i)(\b(?:aws_session_token|sessiontoken)\b\W{1,4})[A-Za-z0-9/+=]{100,}"), 1),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"), 0),
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{50,})\b"), 0),
    (re.compile(r"\b(?:xox[abposr]-[A-Za-z0-9-]{10,}|xapp-[A-Za-z0-9-]{10,})"), 0),
    (re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{20,}"), 0),
    (re.compile(r"\b\d{5,16}:[A-Za-z0-9_-]{35}\b"), 0),  # a Telegram bot token
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"), 0),  # a JWT
]


# Said when the chat is paired, in /help and with every sign-in request: what cactus never asks
# for here, so a message that does is recognised as someone else's.
CHAT_RULES = ("cactus never asks you in this chat for a password, a sign-in code, or an MFA code of AWS or of "
              "your company, and never sends you a link to sign in to AWS. The only code you type here is one "
              "from the \"cactus\" entry of your authenticator app, in /approve, for a request cactus has just "
              "shown you. AWS sign-ins happen only in your companion, which shows your phrase.")

# What belongs in the companion only (companion.py): the address the sign-in ends on, which holds its
# code, and AWS sign-in links (an authorization or a device code page). Pasted in a chat, it is deleted.
_SIGNIN_SECRET = re.compile(r"(?i)https?://(?:127\.0\.0\.1|localhost)(?::\d+)?/[^\s]*[?&]code=|"
                            r"oidc\.[a-z0-9-]+\.amazonaws\.com/authorize|device\.sso\.[a-z0-9-]+\.amazonaws\.com|"
                            r"/start/?#/device")


@contextmanager
def cactus_bot_updates(directory: Path, wait: bool = True) -> Iterator[bool]:
    """
    Hold the reading of the cactus bot's updates (flock: across processes,
    and across opens in one). With `wait` False, yields False at once when
    another reader holds it (the phone's commands then skip a turn).
    """
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle = open(directory / CACTUS_BOT_LOCK, "a")  # noqa: SIM115 (closed below)
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except OSError:
            yield False
            return
        yield True
    finally:
        handle.close()


def looks_like_signin_secret(text: str) -> bool:
    """A message that should never be in a chat: the sign-in's callback address, or an AWS sign-in link."""
    return bool(_SIGNIN_SECRET.search(text or ""))


class ChannelError(Exception):
    """The channel could not be reached or refused the call. Never carries a secret."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001 (urllib's signature)
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused: the token stays with the service",
                                     headers, fp)


def no_redirect_opener(request: urllib.request.Request, timeout: float) -> Any:
    """
    urlopen without redirects: a request carries the service's token (in its
    URL, or as a bearer urllib would copy to the next host), so it goes to
    the address it was made for and nowhere else.
    """
    return urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout)  # nosec B310: https only


# --- what is sent ----------------------------------------------------------------


def mask_secrets(text: str) -> str:
    """What looks like a credential, replaced by a marker (a key's name stays, for context)."""
    for pattern, keep in _SECRETS:
        text = pattern.sub(lambda m, keep=keep: (m.group(keep) if keep else "") + "[masked]", text)
    return text


def untrusted(text: str, limit: int = MAX_UNTRUSTED_CHARS) -> str:
    """
    Text the container wrote, ready to be shown on the mobile device as what it is:
    control and direction-changing characters removed, credentials masked,
    links and @mentions defanged (`https[:]//example[.]com`), capped, and
    every line marked `│`.
    """
    cleaned = _CONTROL.sub("", text or "").replace("\r\n", "\n").replace("\r", "\n")
    cleaned = mask_secrets(cleaned)
    cleaned = _SCHEME.sub(r"\1[:]//", cleaned)
    cleaned = _DOMAIN_DOT.sub(r"\1[.]", cleaned)
    cleaned = _IP_DOT.sub(r"\1[.]", cleaned)
    cleaned = _COMMAND.sub("\u2215", cleaned)  # a division slash: reads as one, is not a command
    cleaned = _MENTION.sub("@\u200c\\1", cleaned)  # a zero-width non-joiner: no mention, still readable
    if len(cleaned) > limit:
        cleaned = cleaned[:limit].rstrip() + "\n[... cut]"
    lines = cleaned.strip("\n").split("\n") if cleaned.strip() else ["(empty)"]
    return "\n".join(f"│ {line}" for line in lines)


def _units(text: str) -> int:
    """A text's length as Telegram counts it: in UTF-16 units, where a letter outside the basic plane takes two."""
    return len(text.encode("utf-16-le", errors="surrogatepass")) // 2


def _pieces(line: str, budget: int) -> list[str]:
    """One marked line (`│ ...`) longer than `budget` units, split into lines of at most that, each marked again."""
    body, pieces, current, size = line[2:], [], "", 0
    for char in body:
        width = 2 if ord(char) > 0xFFFF else 1
        if current and size + width > budget - 2:
            pieces.append("│ " + current)
            current, size = "", 0
        current += char
        size += width
    return pieces + ["│ " + current]


def masked(text: str) -> bool:
    """
    Whether untrusted() would mask part of the container's `text`: then it
    is never shown whole, since what a mask hides is the container's choice
    (a private key's BEGIN line with no END masks all that follows it).
    """
    cleaned = _CONTROL.sub("", text or "")
    return mask_secrets(cleaned) != cleaned


def untrusted_parts(text: str, budget: int = MAX_UNTRUSTED_CHARS, max_parts: int = MAX_PARTS) -> Optional[list[str]]:
    """
    The container's `text` as untrusted() shows it, whole, in at most
    `max_parts` pieces of at most `budget` UTF-16 units each, split at line
    ends (a longer line is split too, each piece marked `│`). None when it
    does not fit, or when part of it is masked (masked()): then it is never
    approved from the phone.
    """
    if masked(text):
        return None
    parts: list[str] = []
    current: list[str] = []
    size = 0
    for line in untrusted(text, sys.maxsize).split("\n"):
        for piece in _pieces(line, budget) if _units(line) > budget else [line]:
            width = _units(piece) + (1 if current else 0)
            if current and size + width > budget:
                parts.append("\n".join(current))
                current, width = [], _units(piece)
                size = 0
            current.append(piece)
            size += width
        if len(parts) > max_parts:
            return None
    if current:
        parts.append("\n".join(current))
    return parts if len(parts) <= max_parts else None


def part_messages(head: str, parts: list[str], tail: str = "", label: str = "") -> Optional[list[str]]:
    """
    The messages that show `parts` (untrusted_parts) in order: the first
    after `head`, the others after `label (2/3)`, `tail` after the last.
    None when one of them would be cut: what was shown must be all of it.
    """
    if len(parts) == 1:
        texts = [message(head, parts[0], tail)]
    else:
        texts = [message(head if i == 0 else f"{label} ({i + 1}/{len(parts)}), continued:", part,
                         tail if i == len(parts) - 1 else f"Continued in the next message ({i + 2}/{len(parts)}).")
                 for i, part in enumerate(parts)]
    return texts if all(part in text for part, text in zip(parts, texts, strict=True)) else None


def message(*parts: str) -> str:
    """
    The host's own text, its parts one per paragraph, within one message.
    Its length as Telegram counts it: in UTF-16 units, where an emoji or a
    letter outside the basic plane takes two.
    """
    text = "\n\n".join(p for p in parts if p)
    encoded = text.encode("utf-16-le", errors="surrogatepass")
    if len(encoded) // 2 <= MAX_MESSAGE_CHARS:
        return text
    cut = "\n[... cut]"
    kept = encoded[:(MAX_MESSAGE_CHARS - len(cut)) * 2].decode("utf-16-le", errors="ignore")  # no half a pair
    return kept + cut


# --- what comes back -------------------------------------------------------------


@dataclass
class Event:
    """One message or button press from the paired account, whatever the service."""

    kind: str  # "text", "button" or "voice" (a voice message: `data` says where to fetch it, `Messenger.download`)
    text: str = ""
    data: str = ""
    message_id: Optional[str] = None
    callback_id: Optional[str] = None
    reply_to: Optional[str] = None  # the id of the host's message this one answers (a reply in the app)


def clean_input(text: str) -> str:
    """A message the paired user typed: control characters out, one message's length at most."""
    return _CONTROL.sub("", text).strip()[:MAX_MESSAGE_CHARS]


# --- one paired conversation, any service ------------------------------------------


@dataclass
class Pairing:
    """The one account and conversation the host listens to (ids as the service writes them)."""

    chat: str
    user: str
    username: str = ""
    bot: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"chat": self.chat, "user": self.user, "username": self.username, "bot": self.bot}

    @classmethod
    def from_dict(cls, data: Any) -> "Pairing":
        if not isinstance(data, dict):
            raise ChannelError("the channel's pairing file is not valid: run cactus setup channel again")
        chat, user = data.get("chat"), data.get("user")
        if not all(isinstance(v, str) and v for v in (chat, user)):
            raise ChannelError("the channel's pairing file is not valid: run cactus setup channel again")
        return cls(chat=str(chat)[:64], user=str(user)[:64], username=str(data.get("username", ""))[:64],
                   bot=str(data.get("bot", ""))[:64])


class Messenger(ABC):
    """One paired conversation on a messaging service: all the host asks of any service."""

    title = "the channel"
    # Without buttons every action is a text command, which every message names.
    supports_buttons = True

    def __init__(self, pairing: Pairing):
        self.pairing = pairing

    @abstractmethod
    def send(self, text: str, buttons: Optional[list[tuple[str, str]]] = None) -> Optional[str]:
        """Plain text, no markup; buttons as (label, data). Returns the message's id."""

    @abstractmethod
    def receive(self, timeout: int) -> list[Event]:
        """What the paired account wrote or pressed since the last call (waits up to `timeout` s)."""

    def ask(self, text: str, placeholder: str = "") -> Optional[str]:
        """
        A message the user answers by replying to it: where the service can, the app opens the reply to it at
        once (`placeholder` in the empty field), so the answer cannot go astray. Returns the message's id.
        """
        return self.send(text)  # a service without it: a plain message, replied to by hand

    def acknowledge(self, event: Event, text: str = "") -> None:
        """A button press answered, so the app stops waiting."""
        return None  # a service without it has nothing to do

    def clear_buttons(self, message_id: str) -> None:
        """A message's buttons taken away once used."""
        return None  # a service without it has nothing to do

    def delete(self, message_id: str) -> None:
        """A message removed from the conversation (the user's code, once read)."""
        return None  # a service without it has nothing to do

    def download(self, event: Event) -> bytes:
        """A voice message's audio (MAX_AUDIO_BYTES at most)."""
        raise ChannelError(f"{self.title}: voice messages are not supported")


@dataclass
class PairingStart:
    """What the user does on the mobile device to pair: `instructions`, sending `code` to the bot `bot` (`link` opens it)."""

    code: str
    link: str
    bot: str
    instructions: str = ""


@dataclass(frozen=True)
class Provider:
    """
    A messaging service: its files in the store, and how to pair it in two
    steps, so the terminal and the Web UI share them: `begin` checks and keeps
    the service's secret and says what to do on the mobile device; `finish` waits for
    it and keeps the pairing.
    """

    type: str
    title: str
    secret_file: str
    secret_label: str  # what the secret is called where it is asked for
    setup_help: str  # where the user gets the secret: shown as is, holds none
    open: Callable[["ChannelStore", Any], Messenger]
    begin: Callable[..., PairingStart]  # (store, secret or None: the kept one, opener=None)
    finish: Callable[..., Pairing]  # (store, start, seconds=..., opener=None)
    # A remote session's own conversation (Telegram: a session bot, sessionbots.py), so the service's secret
    # never goes to an instance: lease(store, session_id, workspace, busy, say) gives the files its instance
    # gets; release(store, bot_id, session_id) ends it. None: the service has no remote sessions.
    lease: Optional[Callable[..., Any]] = None
    release: Optional[Callable[..., Any]] = None
    # A local session's own conversation (channel.notify), read on this computer: the leased files
    # (lease(..., local=True).files) opened as a Messenger.
    open_lease: Optional[Callable[..., Messenger]] = None

    @property
    def pairing_file(self) -> str:
        return f"{self.type}.json"


def providers() -> dict[str, Provider]:
    """The services, by `channel.type`. Each lives in a module of its own, imported when used."""
    from . import channel_telegram
    return {p.type: p for p in (channel_telegram.PROVIDER,)}


def provider(kind: Optional[str]) -> Provider:
    found = providers().get(kind or "")
    if found is None:
        raise ChannelError(f"no messaging service {kind!r}: channel.type is one of {', '.join(providers())}")
    return found


# --- storage --------------------------------------------------------------------


class ChannelStore:
    """The channel's files in one directory: ~/.cactus/channel/, or the instance's memory-only copy."""

    def __init__(self, directory: Path):
        self.dir = directory

    def read(self, name: str, limit: int = 4096) -> Optional[str]:
        path = self.dir / name
        if not path.is_file() or path.is_symlink():
            return None
        return path.read_text(encoding="utf-8")[:limit].strip() or None

    def write(self, name: str, text: str) -> None:
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        atomic_write(self.dir / name, text, 0o600)

    def secret(self, service: Provider) -> Optional[str]:
        return self.read(service.secret_file)

    def save_secret(self, service: Provider, value: str) -> None:
        self.write(service.secret_file, value + "\n")

    def pairing(self, service: Provider) -> Optional[Pairing]:
        text = self.read(service.pairing_file)
        if text is None:
            return None
        try:
            return Pairing.from_dict(json.loads(text))
        except ValueError as e:
            raise ChannelError("the channel's pairing file is not valid: run cactus setup channel again") from e

    def save_pairing(self, service: Provider, pairing: Pairing) -> None:
        self.write(service.pairing_file, json.dumps(pairing.to_dict(), indent=2) + "\n")

    def paired(self, service: Provider) -> bool:
        return all((self.dir / name).is_file() and not (self.dir / name).is_symlink()
                   for name in (service.secret_file, service.pairing_file))

    @staticmethod
    def _totp_files(starts: bool) -> tuple[str, str]:
        """The seed and state files of an entry: the sessions' (copied to every instance), or the starts' (never)."""
        return (TOTP_STARTS_SEED_FILE, TOTP_STARTS_STATE_FILE) if starts else (TOTP_SEED_FILE, TOTP_STATE_FILE)

    def totp_seed(self, starts: bool = False) -> Optional[str]:
        return self.read(self._totp_files(starts)[0])

    def save_totp_seed(self, seed: str, starts: bool = False) -> None:
        seed_file, state_file = self._totp_files(starts)
        self.write(seed_file, seed + "\n")
        (self.dir / state_file).unlink(missing_ok=True)

    def totp_last_step(self, starts: bool = False) -> Optional[int]:
        text = self.read(self._totp_files(starts)[1])
        try:
            step = json.loads(text).get("last_step") if text else None
        except ValueError:
            return None
        return step if isinstance(step, int) else None

    def save_totp_step(self, step: int, starts: bool = False) -> None:
        self.write(self._totp_files(starts)[1], json.dumps({"last_step": step}) + "\n")

    def totp_seed_file(self) -> Optional[Path]:
        """The authenticator's seed, which a remote session's instance gets a copy of (its own bot's files apart)."""
        path = self.dir / TOTP_SEED_FILE
        return path if path.is_file() and not path.is_symlink() else None


def connect(kind: Optional[str], store: ChannelStore, opener: Any = None) -> Messenger:
    """The paired conversation of `channel.type`, or a ChannelError that says to run setup."""
    service = provider(kind)
    if not store.paired(service):
        raise ChannelError(f"{service.title} is not set up: run cactus setup channel")
    return service.open(store, opener)


# --- buttons --------------------------------------------------------------------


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


# --- local sessions: their notifications -------------------------------------------


class NotificationFeed:
    """
    What a local session publishes for the Web UI (notifications.jsonl, this
    session's only), for its own chat (localchat.py): what is worth reading
    on a phone, so not the `info` ones (a login renewed, a resume done), and
    each record once.
    """

    def __init__(self, notifications: Path, session_id: str):
        self._notifications, self._session_id = notifications, session_id
        self._seen: set[str] = {str(r.get("id")) for r in self._records()}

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

    def pending(self) -> list[dict[str, Any]]:
        """The records not taken yet, `info` left out; marks them taken."""
        found = []
        for record in self._records():
            if str(record.get("id")) in self._seen:
                continue
            self._seen.add(str(record.get("id")))
            if str(record.get("severity", "info")) != "info":
                found.append(record)
        return found


def notification_text(record: dict[str, Any], workspace: str) -> str:
    """A notification as the phone shows it: the host's header, then its title and reasons as untrusted text."""
    reasons = [str(r) for r in (record.get("reasons") or [])][:5]
    return message(f"cactus · {Path(workspace).name} · {str(record.get('severity', 'info'))}",
                   untrusted(str(record.get("title", "")), 300),
                   untrusted("\n".join(reasons), 900) if reasons else "")
