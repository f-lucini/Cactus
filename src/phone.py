"""
The cactus chat as a remote control (`channel.commands`, off by default): from
the mobile device, resume a local session waiting for its agent's usage
limit, continue a remote session on its stopped instance, or start a remote
session on a new folder, whose files come to this computer only when its
work is brought back.

Who reads it: this computer, while a cactus process keeps running here (the
Web UI's server or `cactus schedule run`: schedule.py runs it between the
scheduled jobs). The cactus bot's token never leaves the computer, and
nothing in AWS listens for the chat (docs/design/remote.md: no webhook, no
Lambda): with the computer off or asleep, the chat waits.

What it lets the chat do, by risk, as a remote session's chat does:

- **Resume a local session** at its agent's limit, now or at a time, or cancel
  it: by a button. Nothing new starts: the session already runs, its agent
  gets the instruction the user configured (resume.message).
- **Start an instance**, continuing a session or on a new folder: it spends
  money and sends the user's AWS credentials to it, so only with a code from
  the authenticator app (`channel.totp`), sent in reply to the plan the chat
  shows, which it approves and nothing else. No authenticator: refused. Five
  wrong codes and this process takes none.

The plan of what starts is the settings', exactly as a start on the computer
takes them: the chat chooses a remote session, a template of
`remote.templates` and a task, never profiles, policies or permissions.
Everything the chat sends is the user's text; everything shown back from a
session (an error, a folder's name) is shown as untrusted text.
"""

import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from .channel import (CHAT_RULES, Buttons, ChannelError, ChannelStore, Event, Messenger, cactus_bot_updates, connect,
                      message, untrusted)
from .config import Config, Layout

POLL_SECONDS = 10
CONFIRM_SECONDS = 10 * 60
MAX_CODE_FAILURES = 5
CODE = re.compile(r"^\d{6}$")
REF = re.compile(r"^([LRlr])(\d{1,3})$")

HELP = ("cactus on this computer:\n"
        "/sessions: what runs, and what waits for its agent's usage limit\n"
        "/resume L1 [HH:MM | +2h | now]: resume a local session's agent, or the editor's CLI in its container\n"
        "/continue R1 [HH:MM | +2h] [task]: carry a remote session on, on its instance (now, or at that time)\n"
        "/new [template] task: a remote session on a new folder, which comes to this computer when you bring it "
        "back\n"
        "/schedule: what is scheduled; /cancel <job>\n"
        "Starting an instance needs a code from your authenticator app, in reply to its plan.\n\n" + CHAT_RULES)


@dataclass
class PendingStart:
    """A start the chat asked for, shown with its plan, waiting for an authenticator code in reply."""

    alias: str
    kind: str  # "continue" or "new"
    target: str  # a remote session's id, or a template's name ("" for none)
    task: str
    at: Optional[datetime] = None
    since: float = field(default_factory=time.monotonic)
    message_id: Optional[str] = None


class PhoneCommands:
    """The cactus chat's commands, read between the scheduled jobs (schedule.Runner)."""

    def __init__(self, layout: Layout, load_config: Callable[[], Config], say: Callable[[str], None] = print,
                 messenger: Optional[Messenger] = None, starter: Optional[Callable[..., Any]] = None):
        self.layout = layout
        self.load_config = load_config
        self.say = say
        self._messenger = messenger
        self._identity: Optional[tuple[float, float]] = None
        self.buttons = Buttons()
        self.pending: dict[str, PendingStart] = {}
        self._count = 0
        self.code_failures = 0
        # The last /sessions listing: what L1, R1 mean.
        self.local_refs: dict[str, str] = {}
        self.remote_refs: dict[str, str] = {}
        self.busy: set[str] = set()
        self._starter = starter

    # --- the chat ----------------------------------------------------------------------

    def messenger(self) -> Optional[Messenger]:
        """The cactus bot's chat, connected again when its token or pairing changed (a new pairing)."""
        from .channel import provider

        store = ChannelStore(self.layout.channel)
        try:
            service = provider(self.load_config().channel.type)
        except (ChannelError, ValueError):
            return None
        identity = tuple(_mtime(store.dir / name) for name in (service.secret_file, service.pairing_file))
        if self._messenger is None or identity != self._identity:
            try:
                self._messenger = connect(self.load_config().channel.type, store)
            except (ChannelError, ValueError) as e:
                self.say(f"phone commands: {e}")
                self._messenger = None
            self._identity = identity  # type: ignore[assignment]
        return self._messenger

    def send(self, text: str, buttons: Optional[list[tuple[str, str]]] = None) -> Optional[str]:
        messenger = self._messenger
        if messenger is None:
            return None
        try:
            return messenger.send(text, buttons if messenger.supports_buttons else None)
        except ChannelError as e:
            self.say(f"phone commands: {e}")
            return None

    def poll(self, stop: threading.Event) -> bool:
        """One long poll of the chat, and what came; False when it could not read (another reader, no pairing)."""
        messenger = self.messenger()
        if messenger is None:
            return False
        with cactus_bot_updates(self.layout.channel, wait=False) as mine:
            if not mine:
                return False
            try:
                events = messenger.receive(POLL_SECONDS)
            except ChannelError as e:
                self.say(f"phone commands: {e}")
                stop.wait(POLL_SECONDS)
                return True
        for event in events:
            try:
                self.on_event(event)
            except Exception as e:  # one command's failure is said in the chat, never the runner's end
                self.send(f"That did not work: {untrusted(str(e), 300)[2:]}")
        self.expire()
        return True

    def stop(self) -> None:
        self.pending.clear()

    def expire(self) -> None:
        for alias in [a for a, p in self.pending.items() if time.monotonic() - p.since > CONFIRM_SECONDS]:
            del self.pending[alias]

    # --- commands --------------------------------------------------------------------------

    def on_event(self, event: Event) -> None:
        if event.kind == "button":
            self.on_button(event)
            return
        text = event.text.strip()
        if event.reply_to and self.on_reply(event):
            return
        if CODE.match(text):
            self.forget(event.message_id)
            self.check_code(text)  # spent: a code left in the chat approves nothing later
            self.send("A code approves only the plan it answers: reply to that plan's message with it.")
            return
        if not text.startswith("/"):
            self.send(HELP)
            return
        words = text.split()
        command, args = words[0][1:].split("@", 1)[0].lower(), words[1:]
        if command in ("start", "help"):
            self.send(HELP)
        elif command == "sessions":
            self.list_sessions()
        elif command == "continue":
            self.ask_continue(args)
        elif command == "new":
            self.ask_new(args)
        elif command == "resume" and args:
            self.resume_local(args)
        elif command == "schedule":
            self.list_jobs()
        elif command == "cancel" and args:
            self.cancel(args[0])
        else:
            self.send(f"Unknown command.\n\n{HELP}")

    def list_sessions(self) -> None:
        from .limits import hhmm, load_state as resume_state
        from .remote import OPEN_STATUSES, list_states
        from .schedule import waiting_for
        from .session import live_sessions

        self.local_refs, self.remote_refs = {}, {}
        lines, buttons = [], []
        for number, (active, meta) in enumerate(live_sessions(self.layout), 1):
            session_id = str(active.get("session_id", ""))
            ref = f"L{number}"
            self.local_refs[ref] = session_id
            folder = Path(str(active.get("workspace") or (meta.workspace_path if meta else "") or "?")).name
            resume = resume_state(self.layout.session_dir(session_id)) or {}
            line = f"{ref} · {folder} (local)"
            limit = resume.get("limit") or {}
            if resume.get("status") == "scheduled" and resume.get("at"):
                line += f": resumes at {hhmm(datetime.fromisoformat(resume['at']))}"
                buttons.append((f"{ref}: cancel resume", self.buttons.issue("resume-cancel", session_id)))
            elif resume.get("status") == "waiting":
                at = limit.get("resets_at")
                line += ": at its agent's usage limit" + (f", resets {hhmm(datetime.fromisoformat(at))}" if at else "")
                buttons.append((f"{ref}: resume then", self.buttons.issue("resume-reset", session_id)))
                buttons.append((f"{ref}: resume now", self.buttons.issue("resume-now", session_id)))
            lines.append(untrusted(line, 200)[2:])
        remote = [s for s in list_states(self.layout) if s.status in OPEN_STATUSES and s.instance_id]
        for number, state in enumerate(remote, 1):
            ref = f"R{number}"
            self.remote_refs[ref] = state.id
            job = waiting_for(self.layout, state.id)
            line = (f"{ref} · {Path(state.workspace).name} ({state.id}{', new folder' if state.new_folder else ''}): "
                    f"its work is on its instance")
            if job:
                line += f"; continues at {hhmm(job.when)}"
                buttons.append((f"{ref}: cancel", self.buttons.issue("cancel-job", job.id)))
            else:
                buttons.append((f"{ref}: continue", self.buttons.issue("continue", state.id)))
            lines.append(untrusted(line, 200)[2:])
        if not lines:
            self.send("No session runs on this computer, and no remote session has work on its instance.")
            return
        self.send(message("Sessions:", "\n".join(lines),
                          "/continue R1 18:30 carries one on at a time; /new [template] task starts one on a new "
                          "folder."), buttons[:12])

    def resume_local(self, args: list[str]) -> None:
        """/resume L1 [HH:MM | +2h | now]: a local session's agent (or the editor's CLI in its container) resumed then."""
        from .limits import hhmm, parse_when, write_request

        session_id = self.local_refs.get(args[0].upper())
        if session_id is None or not self.layout.session_dir(session_id).is_dir():
            self.send("/resume L1 [HH:MM | +2h | now]: /sessions lists them.")
            return
        try:
            at = parse_when(" ".join(args[1:]) or "now")
        except ValueError as e:
            self.send(f"/resume: {e}.")
            return
        write_request(self.layout.session_dir(session_id), "schedule", at, by="phone")
        self.send(f"{args[0].upper()} resumes at {hhmm(at)}.")

    def list_jobs(self) -> None:
        from .limits import hhmm
        from .schedule import load_jobs

        jobs = [j for j in load_jobs(self.layout) if j.status == "scheduled"]
        if not jobs:
            self.send("Nothing is scheduled.")
            return
        self.send(message("Scheduled:", "\n".join(f"{j.id} · continue {j.target} at {hhmm(j.when)}" for j in jobs)),
                  [(f"Cancel {j.id}", self.buttons.issue("cancel-job", j.id)) for j in jobs[:6]])

    def cancel(self, name: str) -> None:
        from .schedule import cancel_job

        target = self.remote_refs.get(name.upper(), name)
        job = cancel_job(self.layout, target)
        self.send(f"Cancelled: {job.id} (continue {job.target})." if job else "No such scheduled job.")

    # --- buttons ---------------------------------------------------------------------------

    def on_button(self, event: Event) -> None:
        from .limits import LimitHit, _now, write_request

        meaning = self.buttons.redeem(event.data)
        messenger = self._messenger
        if messenger is not None:
            try:
                messenger.acknowledge(event, "" if meaning else "This button has expired: /sessions again.")
            except ChannelError:
                pass
        if meaning is None:
            return
        action, target = meaning
        if action.startswith("resume-"):
            session_dir = self.layout.session_dir(target)
            if not session_dir.is_dir():
                self.send("That session is gone.")
                return
            if action == "resume-cancel":
                write_request(session_dir, "cancel", by="phone")
                self.send("The resume is cancelled.")
            elif action == "resume-now":
                write_request(session_dir, "now", by="phone")
                self.send("Resuming it now.")
            else:
                from .limits import load_state as resume_state
                limit = (resume_state(session_dir) or {}).get("limit") or {}
                try:
                    resets = datetime.fromisoformat(limit["resets_at"]) if limit.get("resets_at") else None
                except ValueError:
                    resets = None
                at = LimitHit(agent=str(limit.get("agent", "")), resets_at=resets).resume_at(_now())
                write_request(session_dir, "schedule", at, by="phone")
                from .limits import hhmm
                self.send(f"It resumes at {hhmm(at)}.")
        elif action == "continue":
            self.ask_continue([target])
        elif action == "cancel-job":
            self.cancel(target)
        elif action == "drop" and self.pending.pop(target, None) is not None:
            self.send(f"{target}: not started.")

    # --- starts, approved with a code ---------------------------------------------------

    def _code_ready(self) -> bool:
        config = self.load_config()
        store = ChannelStore(self.layout.channel)
        # The starts' entry, never the sessions': an instance holds that seed, and a code typed in a session's
        # chat is good for 30 seconds in any chat that has not seen it.
        has_starts = store.totp_seed(starts=True) is not None
        if not config.channel.totp_on(has_starts) or not has_starts:
            self.send("Starting an instance from here needs your authenticator app's entry for starts, never shared "
                      "with the instances: set it up on your computer (Settings › Mobile, or cactus setup channel "
                      "--totp-starts).")
            return False
        if self.code_failures >= MAX_CODE_FAILURES:
            self.send(f"No more codes are taken here after {MAX_CODE_FAILURES} wrong ones: start it on your computer.")
            return False
        return True

    def ask_continue(self, args: list[str]) -> None:
        from .limits import hhmm, parse_when
        from .remote import OPEN_STATUSES, RemoteError, load_state

        if not args:
            self.send("/continue R1 [HH:MM | +2h] [task]: /sessions lists them.")
            return
        target = self.remote_refs.get(args[0].upper(), args[0])
        try:
            state = load_state(self.layout, target)
        except RemoteError:
            self.send("No such remote session: /sessions lists them.")
            return
        if state.status not in OPEN_STATUSES or not state.instance_id:
            self.send(f"{state.id} has no work on its instance to continue.")
            return
        rest, at = args[1:], None
        if rest:
            try:
                at = parse_when(rest[0])
                rest = rest[1:]
            except ValueError:
                at = None
        if not self._code_ready():
            return
        pending = self._pending("continue", state.id, " ".join(rest), at)
        when = f"at {hhmm(at)}" if at else "now"
        pending.message_id = self.send(message(
            f"{pending.alias} · continue {Path(state.workspace).name} ({state.id}) {when}",
            "Its instance starts again, gets your temporary AWS credentials and a new token for its bot, and its "
            "agent carries on the same conversation" + (f", with: {untrusted(pending.task, 300)[2:]}" if pending.task
                                                        else "") + ".",
            "To approve, reply to this message with a code from your authenticator app (cactus)."),
            [("Cancel", self.buttons.issue("drop", pending.alias))])

    def ask_new(self, args: list[str]) -> None:
        config = self.load_config()
        if not config.remote.enabled:
            self.send("Remote sessions are not set up on this computer (remote.profile).")
            return
        template = None
        if args and args[0] in config.remote.templates:
            template, args = args[0], args[1:]
        elif config.remote.template:
            template = config.remote.template
        chosen = config.remote.templates.get(template) if template else None
        task = " ".join(args).strip() or (chosen.task if chosen and chosen.task else "")
        if not task:
            names = ", ".join(config.remote.templates) or "none in remote.templates"
            self.send(f"/new [template] task: the agent's first instruction is needed (templates: {names}).")
            return
        if not self._code_ready():
            return
        pending = self._pending("new", template or "", task, None)
        repos = ", ".join(r.url for r in chosen.repos) if chosen and chosen.repos else "none: an empty folder"
        pending.message_id = self.send(message(
            f"{pending.alias} · a remote session on a new folder" + (f", template {template}" if template else ""),
            f"Repositories: {repos}. Instance: {(chosen.instance_type if chosen and chosen.instance_type else None) or config.remote.instance_type}"
            f"{' spot' if (chosen.spot if chosen and chosen.spot is not None else config.remote.spot) else ''}; "
            f"profiles: {', '.join(config.profiles) or 'none'} (your settings). It gets your temporary AWS "
            f"credentials; the work comes to {config.remote.folders} when you bring it back.",
            f"Task: {untrusted(task, 300)[2:]}",
            "To approve, reply to this message with a code from your authenticator app (cactus)."),
            [("Cancel", self.buttons.issue("drop", pending.alias))])

    def _pending(self, kind: str, target: str, task: str, at: Optional[datetime]) -> PendingStart:
        self._count += 1
        pending = PendingStart(alias=f"s{self._count}", kind=kind, target=target, task=task, at=at)
        self.pending[pending.alias] = pending
        return pending

    def forget(self, message_id: Optional[str]) -> None:
        """A message with a code goes from the chat, whatever its fate: one seed serves every session."""
        messenger = self._messenger
        if message_id and messenger is not None:
            try:
                messenger.delete(message_id)
            except ChannelError:
                pass

    def on_reply(self, event: Event) -> bool:
        pending = next((p for p in self.pending.values() if p.message_id and p.message_id == event.reply_to), None)
        if pending is None:
            return False
        answer = event.text.strip()
        if not CODE.match(answer):
            self.send(f"{pending.alias}: reply with a code from your authenticator app to approve it.")
            return True
        self.forget(event.message_id)
        if not self._code_ready():
            return True
        verdict = self.check_code(answer)
        if verdict == "used":
            self.send("That code was already used: wait for the next one.")
            return True
        if verdict != "ok":
            self.code_failures += 1
            self.send(f"That code is wrong or expired: nothing was started. "
                      f"{MAX_CODE_FAILURES - self.code_failures} more wrong codes and none is taken here.")
            return True
        del self.pending[pending.alias]
        self.approved(pending)
        return True

    def check_code(self, code: str) -> str:
        from . import totp

        store = ChannelStore(self.layout.channel)
        seed = store.totp_seed(starts=True)
        if not seed:
            return "wrong"
        last = store.totp_last_step(starts=True)
        step = totp.verify(seed, code, last)
        if step is not None:
            store.save_totp_step(step, starts=True)
            return "ok"
        if last is not None and (earlier := totp.verify(seed, code)) is not None and earlier <= last:
            return "used"
        return "wrong"

    def approved(self, pending: PendingStart) -> None:
        """What the code approved: scheduled, or started in a thread of its own (the chat goes on meanwhile)."""
        from .limits import hhmm
        from .schedule import add_job

        if pending.kind == "continue" and pending.at is not None:
            job = add_job(self.layout, pending.target, pending.at, pending.task, by="phone")
            self.send(f"{pending.alias}: {pending.target} continues at {hhmm(job.when)} ({job.id}); /schedule to see "
                      f"or cancel it.")
            return
        key = pending.target or f"new:{pending.alias}"
        if key in self.busy:
            self.send(f"{pending.alias}: that is being started already.")
            return
        self.busy.add(key)
        self.send(f"{pending.alias}: starting. This takes some minutes; its chat says when it runs.")
        threading.Thread(target=self._start, args=(pending, key), name="cactus-phone-start", daemon=True).start()

    def _start(self, pending: PendingStart, key: str) -> None:
        from .remote import continue_session, launch, new_folder_path

        lines: list[str] = []
        try:
            config = self.load_config()
            if self._starter is not None:
                self._starter(pending, config)
            elif pending.kind == "continue":
                continue_session(config, self.layout, pending.target, pending.task, say=lines.append)
            else:
                name = f"{pending.target or 'session'}-{datetime.now():%Y%m%d-%H%M%S}"
                folder = new_folder_path(config, name)
                launch(config, self.layout, folder, pending.task,
                       {"remote": True, "new_folder": name, "template": pending.target or None, "by": "phone"},
                       confirm_send=lambda _plan: True, say=lines.append, template=pending.target or None,
                       new_folder=True)
            self.send(f"{pending.alias}: running." + (f" Its chat: {lines[-1][-200:]}" if lines else ""))
        except Exception as e:  # said in the chat: the start's end, whatever ended it
            self.send(f"{pending.alias}: it did not start: {untrusted(str(e), 400)[2:]}")
        finally:
            self.busy.discard(key)


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0
