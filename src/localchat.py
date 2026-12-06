"""
A local session's own chat on the mobile device (`channel.notify`, off by
default): a session bot of its own (sessionbots.py), as a remote session
has, read by the process that runs the session on this computer.

What it carries:

- the session's permission requests, answered there or on the computer,
  whichever comes first (requestchat.py: low risk by a button, high risk
  only with a code from the authenticator app). An answer from the chat goes
  through the same path as the Web UI's (session_manager.py), so the other
  side sees it at once; a request answered on the computer loses its buttons
  in the chat;
- the session's alerts (what it publishes for the Web UI, without the `info`
  ones): the monitor's and the budget's with Revoke and End buttons;
- /status, /stop, /revoke and /help. Nothing typed there reaches the agent:
  a local agent's instructions are typed in the editor.

Only a session the Web UI's server runs (VS Code's included) has one: a
session started in a terminal answers its requests at the terminal's
prompt, which nothing else can answer meanwhile.

The bot is leased when the session starts, in the background (the first
time it may wait for a tap in the cactus chat), and released when it ends;
its token never leaves this computer, so it is kept, not replaced.
"""

import json
import queue
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .channel import (CHAT_RULES, Buttons, ChannelError, ChannelStore, Event, Messenger, NotificationFeed, message,
                      notification_text, provider, untrusted)
from .credentials import atomic_write
from .requestchat import CODE, Pending, RequestAnswers

TICK_SECONDS = 2.0
# Long polling, short: a session's chat stops (and its bot goes back to the pool) within this.
POLL_SECONDS = 5
STOP_SECONDS = POLL_SECONDS + 3
DECISIONS_FILE = "channel-decisions.jsonl"
# The alerts that offer to take the session's AWS access away, or to end it.
ACTION_KINDS = {"monitor", "budget"}

HELP = ("This chat is one cactus session on your computer.\n"
        "Request r1: its buttons; high risk: reply to it with a code from your authenticator app "
        "(or /approve r1 <code>, /deny r1). Answering on the computer works too: the first answer counts.\n"
        "/status, /stop (end the session), /revoke (its AWS access, for good)\n"
        "The agent's instructions are typed in the editor, not here.\n\n" + CHAT_RULES)


@dataclass
class PhoneHooks:
    """
    How the chat acts on a session the Web UI's server runs: through the
    server's own paths, so the Web UI and VS Code see it (session_manager.py).
    `answer(request_id, approve, checks, shown)` returns None, or why the
    answer was not applied; `shown` is the fingerprint of the version the
    chat showed (requestchat.request_digest), which the server refuses when
    its own copy differs. `listed(request_id)` is the server's copy of a
    request (listed first if its poll had not yet), or None when it is not
    one to ask about (answered, being answered, returned to the agent).
    """

    answer: Callable[[str, bool, Any, str], Optional[str]]
    revoke: Callable[[], list[str]]
    stop: Callable[[], None]
    listed: Optional[Callable[[str], Any]] = None


class LocalChat(RequestAnswers):
    """One local session's chat: leased, read and released by its own thread."""

    def __init__(self, session: Any, hooks: PhoneHooks, say: Callable[[str], None] = print,
                 opener: Any = None):
        self.session = session
        self.hooks = hooks
        self.say = say
        self.opener = opener
        self.config = session.config
        self.store = ChannelStore(session.layout.channel)
        self.messenger: Optional[Messenger] = None
        self.buttons = Buttons()
        self.sent: dict[str, Pending] = {}
        self._request_count = 0
        self.code_failures = 0
        self.workspace = Path(session.workspace_path).name
        self.feed = NotificationFeed(session.layout.notifications, session.session_id)
        self.events: "queue.SimpleQueue[Event]" = queue.SimpleQueue()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lease: Any = None

    # --- what RequestAnswers needs -------------------------------------------------

    def send(self, text: str, buttons: Optional[list[tuple[str, str]]] = None) -> Optional[str]:
        if self.messenger is None:
            return None
        try:
            return self.messenger.send(text, buttons if self.messenger.supports_buttons else None)
        except ChannelError as e:
            print(f"channel: {e}", flush=True)
            return None

    def _quietly(self, action: Callable[[], Any]) -> None:
        try:
            action()
        except ChannelError as e:
            print(f"channel: {e}", flush=True)

    def log_decision(self, **record: Any) -> None:
        """What the chat answered, beside the session's permission log (host only)."""
        path = self.session.layout.session_dir(self.session.session_id) / DECISIONS_FILE
        line = json.dumps({"time": datetime.now(timezone.utc).isoformat(timespec="seconds"), **record})
        existing = path.read_text(encoding="utf-8") if path.is_file() and not path.is_symlink() else ""
        atomic_write(path, existing + line + "\n", 0o600)

    @property
    def buttons_shown(self) -> bool:
        return self.messenger is not None and self.messenger.supports_buttons

    @property
    def totp_on(self) -> bool:
        return self.config.channel.totp_on(self.store.totp_seed() is not None)

    @property
    def channel_user(self) -> Optional[str]:
        return self.messenger.pairing.user if self.messenger else None

    # --- a local session's choices --------------------------------------------------

    def classify(self, incoming: Any) -> Optional[Pending]:
        """
        The server's copy, not this chat's own read of the file: the version
        the Web UI shows and an answer applies, even when the container
        rewrites the file in between. None (asked again next tick) while the
        server has none to ask about.
        """
        if self.hooks.listed is not None:
            incoming = self.hooks.listed(incoming.id)
            if incoming is None:
                return None
        return super().classify(incoming)

    def request_checks(self, incoming: Any, state: Any, request: Any, warnings: list[str]) -> Any:
        """The checks the Web UI shows too: run once for both (Session.checks_for); advisory, as the server's."""
        try:
            return self.session.checks_for(incoming.id, state, request, warnings)
        except Exception as e:  # a check that could not run makes the request high risk, never ends the chat
            from .policycheck import CheckOutcome

            return CheckOutcome(errors=[f"the check could not run: {e}"])

    def reject_unreadable(self, incoming: Any) -> None:
        """The Web UI's server returns it to the agent: answering it here too would answer it twice."""

    def give_back(self, incoming: Any) -> None:
        """The Web UI's server applies it, and shows it given back: applying it here too would do it twice."""

    def shown_here(self, incoming: Any) -> bool:
        """A git push is reviewed with its diff on the computer: not in the chat."""
        from .permissions import TYPE_GIT_PUSH, request_type

        return request_type(incoming.data) != TYPE_GIT_PUSH

    def still_waiting(self, incoming: Any) -> bool:
        """Unanswered while its file waits (an answer, wherever it came from, removes it)."""
        return Path(incoming.path).is_file()

    def apply_answer(self, pending: Pending, approve: bool) -> Optional[str]:
        try:
            return self.hooks.answer(pending.incoming.id, approve, pending.checks, pending.digest)
        except Exception as e:  # said in the chat; the request stays answerable on the computer
            return f"not applied ({untrusted(str(e), 200)[2:]}): answer it on the computer"

    # --- the chat ------------------------------------------------------------------

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="cactus-local-chat", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Said in the chat, and the bot back in the pool (by the chat's thread, once its last poll returned)."""
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=STOP_SECONDS + 2)

    def _open(self) -> None:
        """The session's bot leased and opened (may wait for a tap in the cactus chat, the first time)."""
        from .remote import bot_holders

        service = provider(self.config.channel.type)
        if not self.store.paired(service):
            raise ChannelError(f"{service.title} is not set up: run cactus setup channel")
        if service.lease is None or service.open_lease is None:
            raise ChannelError(f"{service.title} has no conversation of its own for a session")
        layout, session_id = self.session.layout, self.session.session_id
        self._lease = service.lease(self.store, session_id, self.workspace,
                                    busy=lambda other: other in bot_holders(layout), say=self.say, local=True)
        self.messenger = service.open_lease(self._lease.files, self.opener)

    def _close(self) -> None:
        lease, self._lease = self._lease, None
        if lease is None:
            return
        service = provider(self.config.channel.type)
        token = next((v for k, v in lease.files.items() if k == service.secret_file), b"").decode().strip() or None
        try:
            if service.release:
                service.release(self.store, lease.bot.id, self.session.session_id, keep=token)
        except ChannelError as e:
            print(f"channel: {e}", flush=True)

    def _run(self) -> None:
        try:
            self._open()
        except Exception as e:  # Telegram, the pool or the network: the session goes on, answered on the computer
            self.say(f"Channel: {e}; this session's requests are answered on the computer only.")
            self._close()
            return
        self.say(f"Channel: this session's requests and alerts also go to @{self._lease.bot.username}, "
                 f"where you can answer them.")
        poller = threading.Thread(target=self._poll, name="cactus-local-chat-poll", daemon=True)
        poller.start()
        try:
            next_tick = 0.0
            while not self._stop.is_set():
                if time.monotonic() >= next_tick:
                    self._safely(self.tick)
                    next_tick = time.monotonic() + TICK_SECONDS
                try:
                    event = self.events.get(timeout=0.5)
                except queue.Empty:
                    continue
                self._safely(self.on_event, event)
            self.forward_notifications()  # what the stop itself published
            for request_id in list(self.sent):
                self.dropped(request_id, "the session ended before an answer")
            self.send(f"cactus · {self.workspace}: the session ended.")
        except Exception as e:  # the chat goes quiet, and says so; the session and the computer's answers go on
            print(f"channel: {type(e).__name__}: {e}", flush=True)
            self.send(f"cactus · {self.workspace}: this chat stopped ({type(e).__name__}): answer this session's "
                      f"requests on the computer.")
        finally:
            poller.join(timeout=STOP_SECONDS)
            self._close()

    def _safely(self, action: Callable[..., Any], *args: Any) -> None:
        """One tick, or one message: whatever goes wrong is logged, and the chat goes on with the next."""
        try:
            action(*args)
        except Exception as e:
            print(f"channel: {type(e).__name__}: {e}", flush=True)

    def _poll(self) -> None:
        messenger = self.messenger
        while messenger is not None and not self._stop.is_set():
            try:
                for event in messenger.receive(POLL_SECONDS):
                    self.events.put(event)
            except Exception as e:  # whatever the service sent, the chat must not go quiet
                print(f"channel: {type(e).__name__}: {e}", flush=True)
                self._stop.wait(10)

    def tick(self) -> None:
        self.scan_requests()
        for request_id, pending in list(self.sent.items()):
            if not self.still_waiting(pending.incoming):
                self.dropped(request_id, "answered on the computer")
        self.forward_notifications()

    def forward_notifications(self) -> None:
        for record in self.feed.pending():
            buttons = None
            if record.get("kind") in ACTION_KINDS and not self.session.credentials_revoked:
                buttons = [("Revoke AWS credentials", self.buttons.issue("revoke", "")),
                           ("End the session", self.buttons.issue("stop", ""))]
            self.send(notification_text(record, self.session.workspace_path), buttons)

    def on_event(self, event: Event) -> None:
        if event.kind == "button":
            self.on_button(event)
            return
        if event.kind == "voice":
            self.send("This chat takes no voice messages: the agent's instructions are typed in the editor.")
            return
        text = event.text
        if event.reply_to and self.on_request_reply(event):
            return
        if CODE.match(text.strip()):
            # A code on its own: deleted and spent as every code is, never left in the chat, still valid.
            self.forget_code(event.message_id)
            self.check_code(text.strip())
            self.send("A code approves only the request it answers: reply to that request's message with it.")
            return
        if not text.startswith("/"):
            self.send("This chat answers this session's requests; the agent's instructions are typed in the "
                      "editor on your computer. /help lists what it takes.")
            return
        words = text.split()
        command, args = "/" + words[0][1:].split("@", 1)[0].lower(), words[1:]
        if command in ("/start", "/help"):
            self.send(HELP)
        elif command == "/status":
            self.send(self.status_text())
        elif command == "/stop":
            self.stop_session()
        elif command == "/revoke":
            self.revoke()
        elif command in ("/approve", "/deny") and args:
            self.answer_command(command == "/approve", args, event.message_id)
        else:
            self.send(f"Unknown command.\n\n{HELP}")

    def on_button(self, event: Event) -> None:
        meaning = self.buttons.redeem(event.data)
        messenger = self.messenger
        if messenger is not None:
            self._quietly(lambda: messenger.acknowledge(event, "" if meaning else "This button has expired."))
            if event.message_id:
                self._quietly(lambda: messenger.clear_buttons(event.message_id))
        if meaning is None:
            return
        action, target = meaning
        if action in ("approve", "deny"):
            self.answer(target, approve=action == "approve", code=None)
        elif action == "code":
            self.ask_code(target)
        elif action == "revoke":
            self.revoke()
        elif action == "stop":
            self.stop_session()

    def status_text(self) -> str:
        session = self.session
        waiting = ", ".join(p.alias for p in self.sent.values()) or "none"
        return message(f"{self.workspace}: running on your computer since {str(session.metadata.start_time)[:16]} "
                       f"(UTC).", f"Requests waiting here: {waiting}.",
                       "AWS credentials revoked." if session.credentials_revoked else "")

    def revoke(self) -> None:
        try:
            notes = self.hooks.revoke()
        except Exception as e:  # said; the session can still be stopped
            self.send(f"Revoking failed: {untrusted(str(e), 300)[2:]}")
            return
        self.log_decision(action="revoke", channel_user=self.channel_user)
        self.send(message("The session's AWS credentials are revoked.", "\n".join(notes[:5])))

    def stop_session(self) -> None:
        self.log_decision(action="stop", channel_user=self.channel_user)
        self.send("Ending the session on your computer...")
        self.hooks.stop()
