"""
Telegram, as a messaging service of the channel (channel.py).

A bot of the user's own (from @BotFather), reached over HTTPS with the
standard library: Telegram's Bot API with long polling (getUpdates), so the
host opens every connection and nothing listens. The connection to Telegram
is TLS; what Telegram does not do is end-to-end encryption for bots: its
servers read and keep the messages, which is why `channel.agent_replies` can
leave the agent's words out.

Telegram allows one reader of a bot's updates at a time. The cactus bot
(the user's, from @BotFather) is read only by the computer, while it pairs
or makes a session bot; a local session only sends. Each remote session
reads a bot of its own, made and re-keyed by the cactus bot (sessionbots.py),
so the cactus bot's token never leaves the computer.

Pairing: `cactus setup channel` shows a code on the computer; the user opens
the bot's link on the mobile device, which sends `/start <code>`, and that private
chat and account are the only ones listened to from then on.
"""

import http.client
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
    CHAT_RULES,
    no_redirect_opener,
    MAX_AUDIO_BYTES,
    MAX_AUDIO_SECONDS,
    MAX_BUTTON_DATA_BYTES,
    PairingStart,
    ChannelError,
    ChannelStore,
    Event,
    Messenger,
    Pairing,
    Provider,
    clean_input,
    message,
)

API_BASE = "https://api.telegram.org"
TOKEN_FILE = "telegram-token"  # nosec B105: a file name
POLL_SECONDS = 25  # long polling: Telegram holds the request until a message comes
PAIRING_SECONDS = 180
MAX_RETRY_AFTER = 5.0  # the longest Telegram's "retry after" a message waits for, once

# A bot token: <bot id>:<35 characters>. Checked before it is ever put in a URL.
TOKEN_PATTERN = re.compile(r"^\d{5,16}:[A-Za-z0-9_-]{30,64}$")

Opener = Callable[[urllib.request.Request, float], Any]


_default_opener = no_redirect_opener


class TelegramAPI:
    """The few calls of Telegram's Bot API the channel needs."""

    def __init__(self, token: str, opener: Optional[Opener] = None, sleep: Callable[[float], None] = time.sleep):
        if not TOKEN_PATTERN.match(token or ""):
            raise ChannelError("this is not a Telegram bot token (from @BotFather: digits, a colon, then letters)")
        self._token = token
        self._open = opener or _default_opener
        self._sleep = sleep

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
                body = json.loads(e.read(4096).decode("utf-8", errors="replace"))
            except (ValueError, OSError):
                body = {}
            body = body if isinstance(body, dict) else {}
            detail = str(body.get("description", ""))
            error = ChannelError(self._scrub(f"Telegram refused {method}: HTTP {e.code} {detail}".strip()))
            wait = (body.get("parameters") or {}).get("retry_after") if isinstance(body.get("parameters"), dict) else None
            if e.code == 429 and isinstance(wait, (int, float)) and not isinstance(wait, bool):
                error.retry_after = float(wait)  # several messages in a row (a long request): send() waits once
            raise error from None
        # HTTPException: a reply cut short or a malformed status line, which urllib does not wrap in URLError.
        except (urllib.error.URLError, http.client.HTTPException, socket.timeout, TimeoutError, OSError, ValueError) as e:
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

    def fetch_file(self, path: str) -> bytes:
        """A file of the bot's, by the path getFile gave (Telegram's file host, the token in the URL)."""
        request = urllib.request.Request(f"{API_BASE}/file/bot{self._token}/{urllib.parse.quote(path)}")
        try:
            with self._open(request, 60) as response:
                data = response.read(MAX_AUDIO_BYTES + 1)
        except (urllib.error.URLError, http.client.HTTPException, socket.timeout, TimeoutError, OSError) as e:
            raise ChannelError(self._scrub(f"cannot fetch the voice message ({getattr(e, 'reason', None) or e})")) from None
        if len(data) > MAX_AUDIO_BYTES:
            raise ChannelError("the voice message is too large")
        return data

    def send(self, chat: str, text: str, buttons: Optional[list[tuple[str, str]]] = None,
             markup: Optional[dict[str, Any]] = None) -> Optional[str]:
        """
        Plain text (no parse mode: nothing the agent wrote can turn into
        markup), with buttons in one row, or the host's own `markup` (a
        keyboard, a link or a Mini App button).
        """
        params: dict[str, Any] = {"chat_id": int(chat), "text": message(text),
                                  "link_preview_options": {"is_disabled": True}}
        if buttons:
            params["reply_markup"] = {"inline_keyboard": [[{"text": label, "callback_data": data}
                                                           for label, data in buttons]]}
        elif markup:
            params["reply_markup"] = markup
        try:
            result = self.call("sendMessage", params)
        except ChannelError as e:
            # Telegram limits how fast a bot writes to one chat: a request shown over several messages may meet
            # it. Waited for once, briefly; a longer wait is left to the caller (the request is then not shown whole).
            wait = getattr(e, "retry_after", None)
            if wait is None or wait > MAX_RETRY_AFTER:
                raise
            self._sleep(wait)
            result = self.call("sendMessage", params)
        return str(result["message_id"]) if isinstance(result, dict) and "message_id" in result else None

    def updates(self, offset: Optional[int], timeout: int = POLL_SECONDS,
                allowed: Optional[list[str]] = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"timeout": timeout, "allowed_updates": allowed or ["message", "callback_query"]}
        if offset is not None:
            params["offset"] = offset
        result = self.call("getUpdates", params, timeout=timeout + 15)
        return result if isinstance(result, list) else []


def parse_update(update: dict[str, Any], pairing: Pairing) -> Optional[Event]:
    """The update as an Event when it comes from the paired account in its private chat; None otherwise."""
    if "callback_query" in update:
        query = update["callback_query"] or {}
        sender, msg = query.get("from") or {}, query.get("message") or {}
        if str(sender.get("id")) != pairing.user or str((msg.get("chat") or {}).get("id")) != pairing.chat:
            return None
        data = query.get("data")
        if not isinstance(data, str) or len(data.encode("utf-8")) > MAX_BUTTON_DATA_BYTES:
            return None
        return Event(kind="button", data=data, message_id=_id(msg.get("message_id")),
                     callback_id=str(query.get("id", "")))
    msg = update.get("message") or {}
    sender, chat = msg.get("from") or {}, msg.get("chat") or {}
    if str(sender.get("id")) != pairing.user or str(chat.get("id")) != pairing.chat or chat.get("type") != "private":
        return None
    voice = msg.get("voice") or msg.get("audio")
    if isinstance(voice, dict) and isinstance(voice.get("file_id"), str):
        if int(voice.get("duration") or 0) > MAX_AUDIO_SECONDS or int(voice.get("file_size") or 0) > MAX_AUDIO_BYTES:
            return Event(kind="text", text="(a voice message too long to transcribe)", message_id=_id(msg.get("message_id")))
        return Event(kind="voice", data=voice["file_id"][:256], message_id=_id(msg.get("message_id")))
    text = msg.get("text")
    if not isinstance(text, str) or not text.strip():
        return None
    return Event(kind="text", text=clean_input(text), message_id=_id(msg.get("message_id")),
                 reply_to=_id((msg.get("reply_to_message") or {}).get("message_id")))


def _id(value: Any) -> Optional[str]:
    return str(value) if isinstance(value, int) and not isinstance(value, bool) else None


class TelegramMessenger(Messenger):
    """The paired private chat with the user's bot."""

    title = "Telegram"
    supports_buttons = True

    def __init__(self, api: TelegramAPI, pairing: Pairing):
        super().__init__(pairing)
        self.api = api
        self._offset: Optional[int] = None

    def send(self, text: str, buttons: Optional[list[tuple[str, str]]] = None) -> Optional[str]:
        return self.api.send(self.pairing.chat, text, buttons)

    def ask(self, text: str, placeholder: str = "") -> Optional[str]:
        # ForceReply: the app opens a reply to this message, the keyboard up, as if Reply had been pressed.
        markup: dict[str, Any] = {"force_reply": True}
        if placeholder:
            markup["input_field_placeholder"] = placeholder[:64]
        return self.api.send(self.pairing.chat, text, markup=markup)

    def receive(self, timeout: int = POLL_SECONDS) -> list[Event]:
        events = []
        for update in self.api.updates(self._offset, timeout):
            self._offset = max(self._offset or 0, int(update.get("update_id", 0)) + 1)
            event = parse_update(update, self.pairing)
            if event is not None:
                events.append(event)
        return events

    def acknowledge(self, event: Event, text: str = "") -> None:
        if event.callback_id:
            self.api.call("answerCallbackQuery", {"callback_query_id": event.callback_id, "text": text[:180]})

    def clear_buttons(self, message_id: str) -> None:
        self.api.call("editMessageReplyMarkup", {"chat_id": int(self.pairing.chat), "message_id": int(message_id),
                                                 "reply_markup": {"inline_keyboard": []}})

    def delete(self, message_id: str) -> None:
        self.api.call("deleteMessage", {"chat_id": int(self.pairing.chat), "message_id": int(message_id)})

    def download(self, event: Event) -> bytes:
        found = self.api.call("getFile", {"file_id": event.data})
        path = found.get("file_path") if isinstance(found, dict) else None
        if not isinstance(path, str) or ".." in path or path.startswith("/"):
            raise ChannelError("Telegram gave no file for the voice message")
        return self.api.fetch_file(path)


def pair(api: TelegramAPI, code: str, seconds: int = PAIRING_SECONDS,
         clock: Callable[[], float] = time.monotonic) -> Pairing:
    """
    Wait for `/start <code>` (what the bot's link sends) in a private chat with
    the bot, and pair that chat and account. The code is shown only on the
    computer, so whoever sends it is the person at the computer.
    """
    me = api.get_me()
    deadline = clock() + seconds
    offset: Optional[int] = None
    while clock() < deadline:
        for update in api.updates(offset, timeout=10):
            offset = max(offset or 0, int(update.get("update_id", 0)) + 1)
            msg = update.get("message") or {}
            chat, sender = msg.get("chat") or {}, msg.get("from") or {}
            words = str(msg.get("text", "")).split()
            if chat.get("type") == "private" and words and words[-1] == code and isinstance(sender.get("id"), int):
                pairing = Pairing(chat=str(chat["id"]), user=str(sender["id"]),
                                  username=str(sender.get("username") or sender.get("first_name") or "")[:64],
                                  bot=str(me.get("username", ""))[:64])
                api.updates(offset, timeout=0)  # acknowledged: the next reader does not see it again
                return pairing
    raise ChannelError(f"no message with the code in {seconds // 60} minutes; run cactus setup channel again")


def open_messenger(store: ChannelStore, opener: Any = None) -> TelegramMessenger:
    pairing = store.pairing(PROVIDER)
    token = store.secret(PROVIDER)
    if not token or pairing is None:
        raise ChannelError("Telegram is not set up: run cactus setup channel")
    return TelegramMessenger(TelegramAPI(token, opener), pairing)


def begin(store: ChannelStore, secret: Optional[str] = None, opener: Any = None) -> PairingStart:
    """The bot's token checked (getMe) and kept, and the link the user opens on the mobile device."""
    token = (secret or "").strip() or store.secret(PROVIDER)
    if not token:
        raise ChannelError("no bot token yet: " + SETUP_HELP)
    api = TelegramAPI(token, opener)
    me = api.get_me()
    old = store.secret(PROVIDER)
    if old and old != token and store.pairing(PROVIDER) is not None:
        _retire_for(store, old, int(me.get("id", 0)), opener)
    store.save_secret(PROVIDER, token)
    code = secrets.token_hex(4)
    bot = str(me.get("username", ""))
    link = f"https://t.me/{bot}?start={code}"
    management = "" if me.get("can_manage_bots") else (
        " For remote sessions, also turn on Bot Management Mode: in @BotFather's Mini App, choose the bot, Bot "
        "Settings, Bot Management Mode (the bot then makes a bot for each remote session).")
    return PairingStart(code=code, link=link, bot=bot, instructions=(
        f"On your mobile device, open {link} and tap Start (or send /start {code} to @{bot} in Telegram)."
        + management))


def _retire_for(store: ChannelStore, old_token: str, new_bot: int, opener: Any = None) -> None:
    """
    Another cactus bot replacing this one: its session bots are managed by
    the old one only, so they are retired with its token now (sessionbots.py),
    or the change is refused while a remote session still talks through one.
    """
    from . import sessionbots
    from .config import Layout
    from .remote import bot_holders

    if old_token.split(":", 1)[0] == str(new_bot):
        # The same bot with a new token (a token starts with its bot's id): its session bots stay its own.
        # Known without asking Telegram, which refuses the old token once it was replaced in @BotFather.
        return
    if not sessionbots.bots(store):
        return
    open_now = bot_holders(Layout(store.dir.parent))
    try:
        _retired, kept = sessionbots.retire(store, lambda s: s in open_now, opener, token=old_token)
    except ChannelError:
        _retired, kept = [], [b for b in sessionbots.bots(store) if b.session in open_now]
        sessionbots.forget(store, keep=kept)
    if kept:
        raise ChannelError(f"session {kept[0].session} still talks through @{kept[0].username}: end it (a remote "
                           f"one: bring it back) before you change the cactus bot")


def finish(store: ChannelStore, start: PairingStart, seconds: int = PAIRING_SECONDS, opener: Any = None) -> Pairing:
    """Wait for the mobile device, then keep the pairing and say so in the chat."""
    token = store.secret(PROVIDER)
    if not token:
        raise ChannelError("no bot token: start the pairing again")
    api = TelegramAPI(token, opener)
    from .channel import cactus_bot_updates
    with cactus_bot_updates(store.dir):
        pairing = pair(api, start.code, seconds)
    store.save_pairing(PROVIDER, pairing)
    api.send(pairing.chat, "cactus: this chat is now paired with your computer. Only this account, in this chat, "
                           "is listened to.\n\n" + CHAT_RULES)
    return pairing


SETUP_HELP = ("create a bot for cactus in Telegram: talk to @BotFather, send /newbot, and copy the token it gives "
              "you. For remote sessions, also turn on its Bot Management Mode (BotFather's Mini App, Bot "
              "Settings). The token is kept in ~/.cactus/channel/ (0600), never in the config file, and never "
              "leaves this computer.")


def _lease(*args: Any, **kwargs: Any) -> Any:
    from .sessionbots import lease
    return lease(*args, **kwargs)


def _release(*args: Any, **kwargs: Any) -> Any:
    from .sessionbots import release
    return release(*args, **kwargs)


def _open_lease(files: dict[str, bytes], opener: Optional[Opener] = None) -> TelegramMessenger:
    """A session bot's chat from its leased files (a local session's, read on this computer)."""
    token = files.get(TOKEN_FILE, b"").decode("utf-8", errors="replace").strip()
    try:
        pairing = Pairing.from_dict(json.loads(files.get(f"{PROVIDER.type}.json", b"{}")))
    except ValueError as e:
        raise ChannelError("the session bot's pairing is not valid") from e
    return TelegramMessenger(TelegramAPI(token, opener), pairing)


PROVIDER = Provider(type="telegram", title="Telegram", secret_file=TOKEN_FILE, secret_label="Bot token",  # nosec B106  # pragma: allowlist secret (a label)
                    setup_help=SETUP_HELP, open=open_messenger, begin=begin, finish=finish,
                    lease=_lease, release=_release, open_lease=_open_lease)
