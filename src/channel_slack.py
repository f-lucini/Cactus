"""
Slack, as a messaging service of the channel (channel.py).

A Slack app of the user's own, with a bot token (xoxb-) and these bot
scopes only: chat:write (send), im:read and im:history (find and read the
direct messages with the bot), files:read (voice messages, with
channel.voice). The host reaches the Web API over HTTPS it opens itself and
reads the direct conversation every few seconds: no Events API endpoint, no
Socket Mode, so no listener and no WebSocket client; and no buttons, which
need one of the two. Every message names its text commands instead.

Slack reads `<...>` in a message as markup: a link with any label, a
mention of everyone. So `&`, `<` and `>` are always escaped, and links do not
unfurl: whatever the agent wrote stays text.

Pairing: the user sends the code shown on the computer to the bot in a
direct message; that conversation and that member are the only ones read
from then on. A bot can delete only its own messages, so an authenticator
code typed in the conversation stays there (it is accepted once, and is
worthless after its 30 seconds).
"""

import json
import re
import secrets
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Optional

from .channel import (
    MAX_AUDIO_BYTES,
    ChannelError,
    ChannelStore,
    Event,
    Messenger,
    Pairing,
    PairingStart,
    Provider,
    clean_input,
    message,
)

API_BASE = "https://slack.com/api"
TOKEN_FILE = "slack-token"  # nosec B105: a file name
TOKEN_PATTERN = re.compile(r"^xoxb-[A-Za-z0-9-]{20,200}$")
POLL_SECONDS = 3
PAIRING_SECONDS = 180
# Where a voice message may be fetched from: the token goes nowhere else.
FILE_HOSTS = ("files.slack.com",)
SECRET_HELP = ("create a Slack app for cactus (api.slack.com/apps, From scratch, in your workspace), give its bot "
               "the scopes chat:write, im:read, im:history (and files:read for voice messages), install it, and "
               "copy the Bot User OAuth Token (xoxb-...). It is kept in ~/.cactus/channel/ (0600), never in the "
               "config file.")  # nosec B105: help text

Opener = Callable[[urllib.request.Request, float], Any]


def _default_opener(request: urllib.request.Request, timeout: float) -> Any:
    return urllib.request.urlopen(request, timeout=timeout)  # nosec B310: https only, fixed hosts


def escape(text: str) -> str:
    """Slack's three control characters, as entities: nothing in a message becomes a link or a mention."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class SlackAPI:
    """The few Web API methods the channel needs, with the bot token as a bearer."""

    def __init__(self, token: str, opener: Optional[Opener] = None):
        if not TOKEN_PATTERN.match(token or ""):
            raise ChannelError("this is not a Slack bot token (xoxb-..., from the app's OAuth & Permissions page)")
        self._token = token
        self._open = opener or _default_opener

    def call(self, method: str, params: Optional[dict[str, Any]] = None, timeout: float = 20) -> dict[str, Any]:
        body = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v is not None}).encode("utf-8")
        request = urllib.request.Request(f"{API_BASE}/{method}", data=body, method="POST", headers={
            "Content-Type": "application/x-www-form-urlencoded", "Authorization": f"Bearer {self._token}"})
        try:
            with self._open(request, timeout) as response:
                data = json.loads(response.read(2 * 1024 * 1024).decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as e:
            wait = e.headers.get("Retry-After") if e.headers else None
            raise ChannelError(f"Slack refused {method}: HTTP {e.code}" + (f", retry in {wait} s" if wait else "")) \
                from None
        except (urllib.error.URLError, socket.timeout, TimeoutError, OSError, ValueError) as e:
            raise ChannelError(f"cannot reach Slack ({getattr(e, 'reason', None) or type(e).__name__})") from None
        if not isinstance(data, dict) or not data.get("ok"):
            raise ChannelError(f"Slack refused {method}: {data.get('error', '') if isinstance(data, dict) else ''}")
        return data

    def fetch(self, url: str) -> bytes:
        """A file of the workspace (a voice message), only from Slack's file host: the token goes nowhere else."""
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "https" or parsed.hostname not in FILE_HOSTS:
            raise ChannelError("the voice message is not on Slack's file host")
        request = urllib.request.Request(url, headers={"Authorization": f"Bearer {self._token}"})
        try:
            with self._open(request, 60) as response:
                data = response.read(MAX_AUDIO_BYTES + 1)
        except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as e:
            raise ChannelError(f"cannot fetch the voice message ({getattr(e, 'reason', None) or e})") from None
        if len(data) > MAX_AUDIO_BYTES:
            raise ChannelError("the voice message is too large")
        return data


def parse_message(item: dict[str, Any], pairing: Pairing) -> Optional[Event]:
    """A message of the paired member in the paired conversation; a bot's own, an edit or a join is None."""
    if item.get("user") != pairing.user or item.get("bot_id") or item.get("subtype") not in (None, "file_share"):
        return None
    ts = str(item.get("ts", ""))
    audio = [f for f in item.get("files") or [] if isinstance(f, dict)
             and str(f.get("mimetype", "")).startswith(("audio/", "video/"))
             and int(f.get("size") or 0) <= MAX_AUDIO_BYTES and isinstance(f.get("url_private_download"), str)]
    if audio:
        return Event(kind="voice", data=audio[0]["url_private_download"], message_id=ts)
    text = item.get("text")
    if not isinstance(text, str) or not text.strip():
        return None
    # What Slack itself escaped, back to what the user typed.
    text = text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
    return Event(kind="text", text=clean_input(text), message_id=ts)


class SlackMessenger(Messenger):
    """The paired direct conversation with the user's Slack app."""

    title = "Slack"
    supports_buttons = False

    def __init__(self, api: SlackAPI, pairing: Pairing, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep):
        super().__init__(pairing)
        self.api = api
        self._sleep = sleep
        self._oldest = f"{clock():.6f}"  # what was there before is not read

    def send(self, text: str, buttons: Optional[list[tuple[str, str]]] = None) -> Optional[str]:
        sent = self.api.call("chat.postMessage", {"channel": self.pairing.chat, "text": escape(message(text)),
                                                  "unfurl_links": "false", "unfurl_media": "false"})
        return str(sent.get("ts")) if sent.get("ts") else None

    def receive(self, timeout: int = POLL_SECONDS) -> list[Event]:
        deadline = time.monotonic() + timeout
        while True:
            found = self.api.call("conversations.history", {"channel": self.pairing.chat, "oldest": self._oldest,
                                                            "inclusive": "false", "limit": 50})
            items = sorted((m for m in found.get("messages") or [] if isinstance(m, dict)),
                           key=lambda m: float(m.get("ts", 0)))
            if items:
                self._oldest = str(items[-1].get("ts", self._oldest))
            events = [e for e in (parse_message(m, self.pairing) for m in items) if e is not None]
            if events or time.monotonic() >= deadline:
                return events
            self._sleep(POLL_SECONDS)

    def download(self, event: Event) -> bytes:
        return self.api.fetch(event.data)


def open_messenger(store: ChannelStore, opener: Any = None) -> SlackMessenger:
    pairing, token = store.pairing(PROVIDER), store.secret(PROVIDER)
    if not token or pairing is None:
        raise ChannelError("Slack is not set up: pair it in Settings, or cactus channel setup --type slack")
    return SlackMessenger(SlackAPI(token, opener), pairing)


def begin(store: ChannelStore, secret: Optional[str] = None, opener: Any = None) -> PairingStart:
    """The bot token checked (auth.test) and kept, and what to send the bot."""
    token = (secret or "").strip() or store.secret(PROVIDER)
    if not token:
        raise ChannelError("no bot token yet: " + SECRET_HELP)
    me = SlackAPI(token, opener).call("auth.test")
    store.save_secret(PROVIDER, token)
    code = secrets.token_hex(4)
    bot = str(me.get("user", "the bot"))[:64]
    link = f"slack://user?team={me.get('team_id', '')}&id={me.get('user_id', '')}"
    return PairingStart(code=code, link=link, bot=bot, instructions=(
        f"In Slack, on your phone or here, send {code} to @{bot} in a direct message (Apps, then {bot})."))


def finish(store: ChannelStore, start: PairingStart, seconds: int = PAIRING_SECONDS, opener: Any = None,
           clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> Pairing:
    """Wait for the code in a direct message to the bot, then keep that conversation and member."""
    token = store.secret(PROVIDER)
    if not token:
        raise ChannelError("no bot token: start the pairing again")
    api = SlackAPI(token, opener)
    deadline = clock() + seconds
    while clock() < deadline:
        for conversation in api.call("conversations.list", {"types": "im", "limit": 200}).get("channels") or []:
            history = api.call("conversations.history", {"channel": conversation.get("id"), "limit": 10})
            for item in history.get("messages") or []:
                words = str(item.get("text", "")).split()
                if words and words[-1] == start.code and item.get("user") and not item.get("bot_id"):
                    pairing = Pairing(chat=str(conversation["id"]), user=str(item["user"]), bot=start.bot)
                    store.save_pairing(PROVIDER, pairing)
                    api.call("chat.postMessage", {"channel": pairing.chat, "text": escape(
                        "cactus: this conversation is now paired with your computer. Only you, here, are read.")})
                    return pairing
        sleep(POLL_SECONDS)
    raise ChannelError(f"no message with the code in {seconds // 60} minutes; pair again")


PROVIDER = Provider(type="slack", title="Slack", secret_file=TOKEN_FILE, secret_label="Bot token",  # nosec B106
                    secret_help=SECRET_HELP, open=open_messenger, begin=begin, finish=finish)
