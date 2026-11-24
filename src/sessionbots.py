"""
Session bots: a Telegram bot of its own for each remote session, made and
re-keyed by the cactus bot (Telegram's managed bots).

The cactus bot is the one the user made in BotFather, with Bot Management
Mode on. Its token never leaves the computer: whoever has a bot's token can
open any page as that bot's Mini App, where the bot's device storage is
readable, and the companion's pairing is in the cactus bot's storage
(companion.py). An instance gets a session bot's token instead, worth that
session's chat only:

- made by a tap in the cactus chat (a `request_managed_bot` button: Telegram
  shows its own window, which the user confirms), the first time no free
  one is left, and kept in a pool (~/.cactus/channel/session-bots.json),
  since the Bot API makes and re-keys managed bots but deletes none;
- when a session's work is back or its instance gone (`release`): its token
  replaced (the copy the instance had stops working) and the new one kept
  in the pool, where only this computer reads it: a token no instance ever
  had. A bot whose session is no longer open is free anyway, so a release
  the computer missed costs nothing but a rotation at the next lease;
- before each session (`lease`): the kept token, or a replacement when
  there is none (a first lease, a missed release); what an old token could
  have set reset (webhook, menu button, name, description), access
  restricted to its owner, and the user's private chat with it checked (a
  bot writes first only to someone who started it). Telegram limits how
  often a bot's token is replaced (HTTP 429 for hours after a few in a
  row), so each session costs one replacement, not two; `add` makes bots
  ahead of time, for sessions run at once.

A local session with `channel.notify` takes a bot from the same pool for its
own chat (localchat.py): its token stays on this computer, so it is kept
as it is at the release, not replaced.

Bot Management Mode lets anyone make a bot managed by the cactus bot, with a
link: only bots the paired account made join the pool.
"""

import fcntl
import json
import re
import secrets
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Optional

from .channel import ChannelError, ChannelStore, Pairing
from .channel_telegram import PROVIDER, TOKEN_FILE, TOKEN_PATTERN, TelegramAPI

POOL_FILE = "session-bots.json"
LOCK_FILE = ".session-bots.lock"
CREATE_SECONDS = 180
START_SECONDS = 180
MAX_BOTS = 10  # a person may own a limited number of bots: a pool never needs more than the sessions run at once
USERNAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
COMMANDS = [("status", "how the session is doing"), ("stop", "end the session"),
            ("revoke", "take its AWS access away, for good"), ("signin", "sign in to AWS again"),
            ("help", "the commands")]
LOCAL_COMMANDS = [c for c in COMMANDS if c[0] != "signin"]  # a local session signs in on the computer
MANAGEMENT_HELP = ("turn on Bot Management Mode for your cactus bot: in Telegram, open @BotFather's Mini App, "
                   "choose the bot, Bot Settings, Bot Management Mode. Just turned on? Telegram takes up to "
                   "about 20 minutes to tell cactus: start again then")
RETIRED_NAME = "cactus (not used)"
RETIRED_TEXT = "This bot is not used by cactus any more: its owner can delete it in @BotFather (/deletebot)."

Say = Callable[[str], None]


@dataclass
class SessionBot:
    id: int
    username: str
    session: Optional[str] = None  # the session (remote, or local with channel.notify) that has it
    token: Optional[str] = None  # from its last release, given to no instance yet: the next lease's, unrotated


@dataclass
class Lease:
    """A session bot for one session: what its instance gets, as the channel's files."""

    bot: SessionBot
    files: dict[str, bytes] = field(default_factory=dict)


# --- the pool ------------------------------------------------------------------------


def _load(store: ChannelStore) -> list[SessionBot]:
    text = store.read(POOL_FILE, limit=65536)
    try:
        data = json.loads(text) if text else []
    except ValueError:
        return []
    bots = []
    for item in data if isinstance(data, list) else []:
        if (isinstance(item, dict) and isinstance(item.get("id"), int) and not isinstance(item.get("id"), bool)
                and USERNAME.match(str(item.get("username", "")))):
            session, token = item.get("session"), item.get("token")
            bots.append(SessionBot(item["id"], item["username"], session if isinstance(session, str) else None,
                                   token if isinstance(token, str) and TOKEN_PATTERN.match(token) else None))
    return bots


def _save(store: ChannelStore, bots: list[SessionBot]) -> None:
    store.write(POOL_FILE, json.dumps([asdict(b) for b in bots], indent=2) + "\n")


class _Locked:
    """The pool, read and written under a file lock: two starts never take the same bot."""

    def __init__(self, store: ChannelStore):
        self.store = store
        self._handle: Any = None
        self.bots: list[SessionBot] = []

    def __enter__(self) -> "_Locked":
        self.store.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._handle = open(self.store.dir / LOCK_FILE, "a")  # noqa: SIM115 (closed in __exit__)
        fcntl.flock(self._handle, fcntl.LOCK_EX)
        self.bots = _load(self.store)
        return self

    def save(self) -> None:
        _save(self.store, self.bots)

    def __exit__(self, *exc: Any) -> None:
        self._handle.close()


def bots(store: ChannelStore) -> list[SessionBot]:
    """The pool as it is (the Web UI and `cactus setup channel test` show it)."""
    return _load(store)


# --- the cactus bot ------------------------------------------------------------------


def cactus_bot(store: ChannelStore, opener: Any = None) -> tuple[TelegramAPI, Pairing]:
    """The cactus bot's API and its paired chat, as only the computer has them."""
    token, pairing = store.secret(PROVIDER), store.pairing(PROVIDER)
    if not token or pairing is None:
        raise ChannelError("Telegram is not set up: run cactus setup channel")
    return TelegramAPI(token, opener), pairing


def check_management(api: TelegramAPI) -> dict[str, Any]:
    """getMe, with Bot Management Mode on (the cactus bot makes the session bots)."""
    me = api.get_me()
    if not me.get("can_manage_bots"):
        raise ChannelError(f"remote sessions (and local ones with channel.notify) talk to you through bots your cactus bot makes: {MANAGEMENT_HELP}")
    return me


def _suggested_username(cactus: str, number: int) -> str:
    base = re.sub(r"_?bot$", "", cactus, flags=re.IGNORECASE)
    name = f"{base}_s{number}_bot"
    return name if USERNAME.match(name) else f"cactus_{secrets.token_hex(3)}_bot"


def create(api: TelegramAPI, pairing: Pairing, number: int, say: Say, seconds: int = CREATE_SECONDS,
           clock: Optional[Callable[[], float]] = None) -> SessionBot:
    """
    A new session bot: a button in the cactus chat that asks Telegram to make
    one managed by the cactus bot, and the update that says the paired account
    made it (anyone else's is ignored).
    """
    import time

    clock = clock or time.monotonic
    me = api.get_me()
    request_id = secrets.randbelow(2 ** 31 - 1) + 1
    api.send(pairing.chat, "cactus: a session needs a bot of its own. Tap the button below, check the "
                           "name, and confirm: this is done once per bot, and later sessions use it again.",
             markup={"keyboard": [[{"text": "New session bot",
                                    "request_managed_bot": {
                                        "request_id": request_id, "suggested_name": "cactus session",
                                        "suggested_username": _suggested_username(str(me.get("username", "")),
                                                                                  number)}}]],
                     "one_time_keyboard": True, "resize_keyboard": True})
    say("  In your cactus chat on your mobile device: tap New session bot, then confirm. Waiting up to "
        f"{seconds // 60} minutes...")
    deadline = clock() + seconds
    offset: Optional[int] = None
    while clock() < deadline:
        for update in api.updates(offset, timeout=10, allowed=["managed_bot", "message"]):
            offset = max(offset or 0, int(update.get("update_id", 0)) + 1)
            made = _made_by(update, pairing)
            if made is not None:
                api.updates(offset, timeout=0, allowed=["managed_bot", "message"])  # acknowledged
                api.send(pairing.chat, f"cactus: @{made.username} is ready for sessions.",
                         markup={"remove_keyboard": True})
                return made
    api.send(pairing.chat, "cactus: no session bot was made.", markup={"remove_keyboard": True})
    raise ChannelError(f"no session bot was made in {seconds // 60} minutes: start the session again, and tap "
                       f"New session bot in your cactus chat")


def _made_by(update: dict[str, Any], pairing: Pairing) -> Optional[SessionBot]:
    """The bot an update says the paired account made, managed by the cactus bot; None for anything else."""
    managed = update.get("managed_bot")
    if isinstance(managed, dict):
        user, bot = managed.get("user") or {}, managed.get("bot") or {}
    else:
        msg = update.get("message") or {}
        if str((msg.get("chat") or {}).get("id")) != pairing.chat:
            return None
        user, bot = msg.get("from") or {}, (msg.get("managed_bot_created") or {}).get("bot") or {}
    if str(user.get("id")) != pairing.user or not isinstance(bot.get("id"), int) or isinstance(bot.get("id"), bool):
        return None
    username = str(bot.get("username", ""))
    return SessionBot(bot["id"], username) if USERNAME.match(username) else None


# --- retiring session bots ------------------------------------------------------------


def retire(store: ChannelStore, busy: Callable[[str], bool], opener: Any = None,
           token: Optional[str] = None) -> tuple[list[SessionBot], list[SessionBot]]:
    """
    The session bots no session runs with, given up: the Bot API cannot
    delete a bot, so each gets a token nobody has (the copy an instance had
    stops working), cactus's name and menu taken off, its use restricted to
    its owner, and is forgotten; the user deletes it in BotFather. A bot
    whose session still runs is kept. Returns (retired, kept). `token` is
    the cactus bot's, when it is about to be replaced by another bot's.
    """
    pairing = store.pairing(PROVIDER)
    cactus = TelegramAPI(token or store.secret(PROVIDER) or "", opener)
    if pairing is None:
        raise ChannelError("Telegram is not set up: run cactus setup channel")
    retired: list[SessionBot] = []
    with _Locked(store) as pool:
        kept = [b for b in pool.bots if b.session is not None and busy(b.session)]
        for bot in [b for b in pool.bots if b not in kept]:
            try:
                bot_api = TelegramAPI(str(cactus.call("replaceManagedBotToken", {"user_id": bot.id})), opener)
                _reset(bot_api, pairing.chat, RETIRED_NAME)
                bot_api.call("setMyCommands", {"commands": []})
                bot_api.call("setMyDescription", {"description": RETIRED_TEXT})
                cactus.call("setManagedBotAccessSettings", {"user_id": bot.id, "is_access_restricted": True})
            except ChannelError as e:
                if not re.search(r"not found|BOT_INVALID|USER_ID_INVALID", str(e), re.IGNORECASE):
                    raise  # Telegram unreachable: kept, to retire again; a bot already deleted is just forgotten
            retired.append(bot)
        pool.bots = kept
        pool.save()
    return retired, kept


def forget(store: ChannelStore, keep: list[SessionBot]) -> None:
    """The pool down to `keep`: bots the cactus bot can no longer reach (its token is gone) are only forgotten."""
    with _Locked(store) as pool:
        pool.bots = [b for b in pool.bots if any(b.id == k.id for k in keep)]
        pool.save()


def deletion_help(retired: list[SessionBot]) -> str:
    """What the user does to delete them: only the owner can, in BotFather."""
    names = ", ".join(f"@{b.username}" for b in retired)
    return (f"To delete {names}: in Telegram, @BotFather, /deletebot, choose each one. Nothing of cactus is left in "
            f"them; kept, they cost nothing.")


# --- a session's bot -----------------------------------------------------------------


def _reset(bot_api: TelegramAPI, chat: str, name: str,
           commands: Optional[list[tuple[str, str]]] = None) -> list[str]:
    """
    What an earlier token could have set, put back: no webhook (nor its waiting
    updates), the default menu button (no page opened from it), the name,
    commands and descriptions cactus gives. The first two must work; the rest
    is said when it does not.
    """
    bot_api.call("deleteWebhook", {"drop_pending_updates": True})
    bot_api.call("setChatMenuButton", {"menu_button": {"type": "commands"}})
    try:
        bot_api.call("setChatMenuButton", {"chat_id": int(chat), "menu_button": {"type": "commands"}})
    except ChannelError:  # nosec B110: no chat with the user yet (a bot nobody started), so it has the default one
        pass
    notes = []
    for method, params in (("setMyName", {"name": name[:64]}),
                           ("setMyDescription", {"description": ""}),
                           ("setMyShortDescription", {"short_description": ""}),
                           ("setMyCommands", {"commands": [{"command": c, "description": d}
                                                           for c, d in (COMMANDS if commands is None else commands)]})):
        try:
            bot_api.call(method, params)
        except ChannelError as e:
            notes.append(str(e))
    return notes


def _started(bot_api: TelegramAPI, cactus: TelegramAPI, pairing: Pairing, bot: SessionBot, text: str, say: Say,
             seconds: int, clock: Callable[[], float]) -> None:
    """
    The session bot's first message to the user; a bot writes first only to
    someone who started it, so the cactus chat links to it until the paired
    account does.
    """
    try:
        bot_api.send(pairing.user, text)
        return
    except ChannelError as e:
        if not re.search(r"403|forbidden|blocked|initiate", str(e), re.IGNORECASE):
            raise
    code = secrets.token_hex(4)
    cactus.send(pairing.chat, f"cactus: open @{bot.username} and tap Start: a session will talk to you "
                              f"there.", markup={"inline_keyboard": [[{"text": f"Open @{bot.username}",
                                                                       "url": f"https://t.me/{bot.username}?start={code}"}]]})
    say(f"  In Telegram: open @{bot.username} (the cactus chat links to it) and tap Start. Waiting up to "
        f"{seconds // 60} minutes...")
    deadline = clock() + seconds
    offset: Optional[int] = None
    while clock() < deadline:
        for update in bot_api.updates(offset, timeout=10):
            offset = max(offset or 0, int(update.get("update_id", 0)) + 1)
            msg = update.get("message") or {}
            if (str((msg.get("from") or {}).get("id")) == pairing.user
                    and (msg.get("chat") or {}).get("type") == "private"):
                bot_api.updates(offset, timeout=0)  # acknowledged: the instance does not see it again
                bot_api.send(pairing.user, text)
                return
    raise ChannelError(f"@{bot.username} was not started in {seconds // 60} minutes: open it in Telegram, tap Start, "
                       f"and start the session again")


def rate_limited(error: str, username: str) -> Optional[str]:
    """
    Telegram's refusal to replace a bot's token too often (HTTP 429, "retry
    after N" seconds), said as what to do: every session replaces its bot's
    token twice (at its start and when its work is back), so a few starts in a
    row reach the limit. None for any other error.
    """
    from datetime import datetime, timedelta

    found = re.search(r"(?:HTTP 429\b|Too Many Requests).*?retry after (\d{1,7})", error)
    if not found:
        return None
    when = datetime.now() + timedelta(seconds=int(found.group(1)))
    return (f"Telegram will not give @{username} a new token before {when:%H:%M}"
            f"{'' if when.date() == datetime.now().date() else f' on {when:%d %b}'} (it limits how often a bot's "
            f"token is replaced, and each remote session replaces its bot's once, when its work is back). Start "
            f"then, with another session bot (cactus setup channel bots --add), or now without the chat "
            f"(-s channel.type=, with remote.agent_permissions edits or all, since nobody can answer)")


def _make(pool: _Locked, cactus: TelegramAPI, pairing: Pairing, say: Say, seconds: int,
          clock: Callable[[], float]) -> SessionBot:
    """One more bot in the pool, made by a tap in the cactus chat; the pool is held locked by the caller."""
    if len(pool.bots) >= MAX_BOTS:
        raise ChannelError(f"all {MAX_BOTS} session bots are in use: bring a remote session back first")
    from .channel import cactus_bot_updates
    with cactus_bot_updates(pool.store.dir):
        bot = create(cactus, pairing, len(pool.bots) + 1, say, seconds, clock)
    pool.bots.append(bot)
    return bot


def add(store: ChannelStore, say: Say, opener: Any = None, seconds: int = CREATE_SECONDS,
        clock: Optional[Callable[[], float]] = None) -> SessionBot:
    """
    A session bot made now (`cactus setup channel bots --add`), not at a
    start: a second one lets two remote sessions run at once without a tap
    at the second start, and spreads the token replacements Telegram counts.
    """
    import time

    cactus, pairing = cactus_bot(store, opener)
    check_management(cactus)
    with _Locked(store) as pool:
        bot = _make(pool, cactus, pairing, say, seconds, clock or time.monotonic)
        pool.save()
    return bot


def _token_for(cactus: TelegramAPI, bot: SessionBot, kept: Optional[str], opener: Any) -> str:
    """
    The bot's token for a session: the one its last release kept, while
    Telegram still honours it (replaced in BotFather meanwhile: a new one),
    else a replacement, which Telegram may refuse for a while.
    """
    if kept:
        try:
            TelegramAPI(kept, opener).get_me()
            return kept
        except ChannelError:  # refused (401): a replacement is asked for, as without one kept
            pass
    try:
        return str(cactus.call("replaceManagedBotToken", {"user_id": bot.id}))
    except ChannelError as e:
        raise ChannelError(rate_limited(str(e), bot.username) or str(e)) from None


def lease(store: ChannelStore, session_id: str, workspace: str, busy: Callable[[str], bool], say: Say,
          opener: Any = None, seconds: int = CREATE_SECONDS, clock: Optional[Callable[[], float]] = None,
          local: bool = False) -> Lease:
    """
    A session bot for `session_id`: a free one of the pool (its session is
    gone, or `busy` says it no longer runs), else a new one; its token the
    one its last release kept (no instance had it) or a replacement, and
    what it could have been given reset. Returns what the instance gets:
    that bot's token and the pairing of the user's chat with it. `local`: a
    local session's chat, read on this computer (its commands, its words).
    """
    import time

    clock = clock or time.monotonic
    cactus, pairing = cactus_bot(store, opener)
    check_management(cactus)
    with _Locked(store) as pool:
        # The session's own bot first (a remote session continued on its instance keeps its chat), else a free one.
        free = [b for b in pool.bots if b.session == session_id] or \
            [b for b in pool.bots if b.session is None or not busy(b.session)]
        bot = free[0] if free else _make(pool, cactus, pairing, say, seconds, clock)
        bot.session = session_id  # taken now: a start running at the same time picks another
        kept, bot.token = bot.token, None  # given to this session's instance: no longer a token nobody has
        pool.save()
    try:
        token = _token_for(cactus, bot, kept, opener)
        bot_api = TelegramAPI(token, opener)
        notes = _reset(bot_api, pairing.chat, f"cactus · {workspace}", LOCAL_COMMANDS if local else COMMANDS)
        try:
            cactus.call("setManagedBotAccessSettings", {"user_id": bot.id, "is_access_restricted": True})
        except ChannelError as e:
            notes.append(f"access not restricted to you ({e})")
        for note in notes:
            say(f"  Note: @{bot.username}: {note}")
        _started(bot_api, cactus, pairing, bot,
                 f"cactus · {workspace}: this chat is local session {session_id}, on your computer: its "
                 f"permission requests, to answer here or there, and its alerts." if local else
                 f"cactus · {workspace}: this chat is remote session {session_id}. It starts in a few minutes.",
                 say, START_SECONDS, clock)
    except BaseException:
        release(store, bot.id, session_id, opener)
        raise
    session_pairing = Pairing(chat=pairing.user, user=pairing.user, username=pairing.username, bot=bot.username)
    return Lease(bot=bot, files={TOKEN_FILE: (token + "\n").encode(),
                                 PROVIDER.pairing_file: (json.dumps(session_pairing.to_dict()) + "\n").encode()})


def release(store: ChannelStore, bot_id: int, session_id: str, opener: Any = None,
            keep: Optional[str] = None) -> bool:
    """
    The session's bot back in the pool, its token replaced (its instance's copy
    stops working) and the new one kept for the bot's next lease. False when
    Telegram could not be reached: the next lease replaces it instead. Only
    while the pool still gives the bot to this session, under the pool's
    lock: once another session leased it, its token is that session's, and
    replacing it would cut that one off (the lease replaced this session's
    token already). `keep`: a local session's token, which never left this
    computer: kept as it is, not replaced.
    """
    with _Locked(store) as pool:
        mine = [b for b in pool.bots if b.id == bot_id and b.session == session_id]
        if not mine:
            return True
        token: Optional[str] = keep
        try:
            if token is None:
                cactus, _pairing = cactus_bot(store, opener)
                token = str(cactus.call("replaceManagedBotToken", {"user_id": bot_id}))
        except ChannelError:  # not rotated now (the return value says so): the next lease does it
            pass
        for bot in mine:
            bot.session, bot.token = None, token if token and TOKEN_PATTERN.match(token) else None
        pool.save()
    return token is not None

