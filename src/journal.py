"""
The chat as the host recorded it (Low priority L7): a transcript the agent
cannot modify, instead of the agent's own.

The agent's transcript lives in its home (~/.claude, ~/.codex), which the
container can write: an agent that went wrong could rewrite or truncate it
before anyone reads it. So while the session runs, a thread on the host copies
every line the agent appends to its transcripts into `sessions/<id>/journal/`,
which is never mounted. What was copied is never read from the container
again; the copy only grows.

Two things close the gap between a line being written and being copied:

- The agent's hooks. Both agents write a tool call to the transcript before
  they run the PreToolUse hook, and their managed settings (which the agent
  cannot change) name `cactus-record` as that hook, and as the one for every
  prompt the user sends. It drops the hook's input in `record/` and waits;
  this thread copies the transcript, keeps the input itself as an event, and
  answers in `record-ack/` (read-only in the container). Only then does the
  call go on, so every command is on the host's record before it runs. No
  answer within RECORD_WAIT_SECONDS and cactus-record refuses the call.
  Claude Code queues its transcript writes and writes the queue out on a
  timer, not before a hook: a tool call is answered once its id is in what
  the host copied (TRANSCRIPT_WAIT_SECONDS at most).
- Checks. The part already copied is compared with the container's file: its
  tail at every pass, all of it every VERIFY_SECONDS and at the end. A file
  that shrank, changed or disappeared after being copied is recorded as a
  `tamper` event, with the lines the change took away (`hidden/`), and the
  host's copy keeps what was there. Whatever the file holds afterwards is
  copied too, so nothing is lost either way. Nothing is raised at that
  moment: an agent may rewrite or compact its own history for good reasons,
  and often does. The change is evidence for the AI analysis (report, live
  monitoring; both off by default), which decides whether what was taken
  away hid something dangerous.

Everything read from the container is hostile input: files are opened one
path component at a time without following symlinks (a directory swapped for
a symlink between the walk and the open must not lead the host into its own
files), the directory walk never enters a symlinked directory, records are
size-capped, and the journal has a total size limit. A full journal answers
no more hooks: nothing runs unrecorded.

A session with more than one agent (agents.py) copies each one's transcripts
under `transcripts/<agent name>/`, since their files can share a name
(both keep a `history.jsonl`); with one agent the copies are laid out as
its home, as they always were (see `chat_sources`).

With `allowed_tools` the answer can also be a refusal: a tool call whose
name matches none of the user's patterns gets an answer carrying the reason,
and cactus-record refuses the call with it. The decision is the host's; the
container only learns it.

A remote session whose agent asks before it acts (`remote.agent_permissions:
ask`) also hands each tool call to a `gate` (remotehost.py), which can let it
run, refuse it, or hold it for the user's answer on the mobile device: the
answer is then `<id>.hold` (cactus-record waits up to ASK_SECONDS for the
next one), and `decide` later writes `<id>.allow` (with what the hook prints:
for Claude Code, the decision that skips its own prompt) or a refusal. A call
held past ASK_SECONDS is refused. The container can write none of these.

What it cannot do: tell a record written by the agent's hook from one the
agent forged by writing into `record/` itself. The agent can add to the record
(a forged prompt would stand out against the transcript), not take anything
out of it.
"""

import fnmatch
import hashlib
import json
import os
import re
import stat
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Optional, Sequence

from .agents import CLAUDE_CODE, NO_AGENT, Agent
from .credentials import atomic_write, same_file

# What cactus-record waits for an answer; it refuses the call after that.
RECORD_WAIT_SECONDS = 20
# What it waits once the host holds a call for the user's answer (cactus-record's ASK_TENTHS).
ASK_SECONDS = 15 * 60
POLL_SECONDS = 0.2
MIRROR_SECONDS = 1.0
VERIFY_SECONDS = 60.0
ACK_KEEP_SECONDS = 120.0
# Claude Code (its CLI, version 2.1) queues what it writes to its transcript and writes the queue out every
# 100 ms, without doing so before it runs a hook: a tool call can reach the file just after cactus-record
# asks, later on a busy machine. Such a call is answered once its id is in what the host copied, or after
# this long (its hook's record, kept as an event, holds the call either way).
TRANSCRIPT_WAIT_SECONDS = 5.0
# Where that id is looked for: the chunks copied last, this much at most; and how many calls wait at once
# (records forged by the hundred are answered as before, rather than searched for).
RECENT_BYTES = 8 * 1024 * 1024
MAX_WAITING = 32
# Claude Code's tool calls are matched with their hooks' records: one that ran with none (the organization's
# settings let only its own hooks run, or Claude Code was started past cactus-claude) is an `unrecorded`
# event. What did not run is told by its result: refused before running (bad input, an unknown tool) or
# interrupted. Ids kept for that, the newest MAX_TRACKED_CALLS; lines longer than MAX_SCANNED_LINE skipped.
MAX_TRACKED_CALLS = 10000
MAX_SCANNED_LINE = 4 * 1024 * 1024
# As Claude Code (its CLI, version 2.1) words them: refused before running, interrupted, denied, not approved.
NOT_RUN_MARKERS = ("<tool_use_error>", "Request interrupted by user", "Permission to use ", "needs approval")
# The organization's Claude Code settings, which Claude Code keeps in its home with a claude.ai login (its CLI,
# version 2.1): read to say at once when they let only their own hooks run, as the session's never would.
ORG_SETTINGS_FILE = "remote-settings.json"
MAX_ORG_SETTINGS_BYTES = 2 * 1024 * 1024
HOOKS_RESTRICTED = ("allowManagedHooksOnly", "disableAllHooks")

MAX_RECORD_BYTES = 262144
MAX_RECORDS_PER_PASS = 500
MAX_JOURNAL_BYTES = 512 * 1024 * 1024
MAX_EVENTS_BYTES = 256 * 1024 * 1024
MAX_FILES = 2000
MAX_READ_PER_PASS = 8 * 1024 * 1024
TAIL_CHECK_BYTES = 64 * 1024
MAX_FIELD_CHARS = 20000

EVENTS_FILE = "events.jsonl"
STATE_FILE = "state.json"
TRANSCRIPTS_DIR = "transcripts"
# The lines a change took away, one file per tamper event.
HIDDEN_DIR = "hidden"
MAX_COMPARE_BYTES = 64 * 1024 * 1024
MAX_HIDDEN_BYTES = 64 * 1024 * 1024
# `<id>.json` from an agent's hook, `<id>.<editor>.json` from the editor's own AI's (cactus-record).
RECORD_NAME = re.compile(r"^(\d{10,20}-\d{1,10}-\d{1,10})(?:\.(kiro|cursor))?\.json$")
RECORD_ID = re.compile(r"^\d{10,20}-\d{1,10}-\d{1,10}$")
RECORDED_EVENTS = ("UserPromptSubmit", "PreToolUse")
# The tools that write files, and where their input names the file (apply_patch: its patch's file lines,
# PATCH_FILE). A remote session's gate (remotehost.py) asks about such a call when it writes outside the
# folder; a clipped input keeps its files uncut beside it (`tool_input_targets`), so a long file written
# in the folder is not asked about for its length alone.
EDIT_TOOLS = {"Write": "file_path", "Edit": "file_path", "MultiEdit": "file_path", "NotebookEdit": "notebook_path",
              "apply_patch": ""}
# Codex reads a patch's file lines trimmed: so are they here. A line that looks like one but does not
# read as one (another spacing, another case) means the files cannot be told.
PATCH_FILE = re.compile(r"\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)")
# Bounded between the stars and the words: with `.*?` a line of 250,000 stars (a record is read uncut
# here) takes the host's journal thread for half an hour, searching from every star to the line's end.
PATCH_LIKE = re.compile(r"(?i)\*\s*\*\s*\*.{0,16}?(?:(?:add|update|delete)\s*file|move\s*to)")
MAX_TARGETS = 100
MAX_TARGET_CHARS = 4096
# notify(): what cactus-record prints is cut at 4,000 bytes, JSON and all.
MAX_NOTICE_CHARS = 1000
MAX_NOTICES = 3


@dataclass
class _Copied:
    """One transcript file being copied: where this session's part starts, and how far it is on the host."""

    rel: str  # under transcripts/: `src`, prefixed with the agent's name when the session has several
    base: int
    copied: int
    # The agent's home on the host, and the file's path in it.
    data_dir: Path = Path()
    src: str = ""
    ident: Optional[tuple[int, int]] = None
    # (size, mtime) at the last pass: an unchanged file is not opened again
    # until the next full check.
    seen: Optional[tuple[int, int]] = None
    changed: bool = False  # a tamper event was recorded: the copy no longer maps byte for byte
    gone: bool = False
    # Digests of the lines already saved as taken away, so a second change
    # to the same file saves only what it removed itself.
    hidden: set = field(default_factory=set)


@dataclass
class _Waiting:
    """A tool call whose line is not yet in the host's copy: answered once it is, or at `deadline`."""

    deadline: float
    event: dict[str, Any]
    searched: int = 0  # the copied chunks already searched for it, by sequence number


@dataclass
class JournalSummary:
    """What the journal holds at the end, for meta.json and the report."""

    files: list[str] = field(default_factory=list)
    records: int = 0
    tamper: int = 0
    notes: list[str] = field(default_factory=list)
    refused: int = 0  # tool calls refused by allowed_tools
    unrecorded: int = 0  # Claude Code tool calls that ran with no hook's record
    hooks_blocked: str = ""  # the organization's setting that lets only its own hooks run

    def to_dict(self) -> dict[str, Any]:
        return {"files": self.files, "records": self.records, "tamper": self.tamper, "notes": self.notes,
                **({"refused": self.refused} if self.refused else {}),
                **({"unrecorded": self.unrecorded} if self.unrecorded else {}),
                **({"hooks_blocked": self.hooks_blocked} if self.hooks_blocked else {})}


class Journal:
    """The host's copy of the agents' transcripts for one session, and the hooks' answers."""

    def __init__(self, sources: Sequence[tuple[Agent, Path]], journal_dir: Path, record_dir: Path, ack_dir: Path,
                 on_event: Optional[Callable[[dict[str, Any]], None]] = None,
                 allowed_tools: Optional[Sequence[str]] = None,
                 gate: Optional[Callable[[str, dict[str, Any]], Optional[tuple[str, str]]]] = None):
        """
        Args:
            sources: (agent, its home on the host: the container's ~/.claude
                or ~/.codex) for each agent of the session.
            on_event: called with each tamper event and each refused tool
                call, for the terminal and the UI.
            allowed_tools: the tool names or globs a call may name (config
                `allowed_tools`); None lets every tool through.
            gate: called with (record id, event) for each tool call
                allowed_tools let through: None to let it run as usual,
                ("allow", what the hook prints), ("deny", why), or ("hold",
                "") to wait for `decide`. Called on this journal's thread.
        """
        self.gate = gate
        self._held: dict[str, float] = {}
        self._notices: list[str] = []  # notify(): for the agent's next prompt or tool call
        # One lock for a pass and for decide(), which the host calls from its own thread; reentrant, as a pass
        # writes events and may decide at once.
        self._lock = threading.RLock()
        self.allowed_tools = list(allowed_tools) if allowed_tools is not None else None
        self._refused = 0
        self.sources = list(sources)
        self.agents = [agent for agent, _ in self.sources]
        self.dir = journal_dir
        self.record_dir = record_dir
        self.ack_dir = ack_dir
        self.on_event = on_event
        self._files: dict[str, _Copied] = {}
        self._bytes = 0
        self._events_bytes = 0
        self._full = False
        # Records that could not be removed (a directory named like one): read once.
        self._done_records: set[str] = set()
        self._waiting: dict[str, _Waiting] = {}  # by record name, still in record/
        # The chunks copied last, (sequence number, bytes), RECENT_BYTES at most: where a waiting call's id is looked for.
        self._recent: deque[tuple[int, bytes]] = deque()
        self._recent_bytes = 0
        self._chunks = 0
        # Claude Code's home, whose tool calls are matched with the hooks' records (ids, oldest first).
        self._claude_home = next((home for agent, home in self.sources if agent is CLAUDE_CODE), None)
        self._hooked: dict[str, None] = {}
        self._calls: dict[str, tuple[str, str]] = {}  # seen in its transcripts, not yet run: (file, tool)
        self._unrecorded = 0
        self._org_seen: Optional[tuple[int, int]] = None
        self._hooks_blocked = ""
        self._notes: list[str] = []
        self._records = 0
        self._tamper = 0
        self._hidden_bytes = 0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_mirror = 0.0
        self._last_verify = 0.0
        self._last_cleanup = 0.0

    # --- lifecycle -----------------------------------------------------------------

    def baseline(self) -> None:
        """
        Note how long every transcript already is, before the container starts:
        earlier sessions' lines belong to their own journals, this one copies
        what is appended from now on.
        """
        (self.dir / TRANSCRIPTS_DIR).mkdir(parents=True, exist_ok=True)
        for rel, data_dir, src, st in self._transcripts():
            self._files[rel] = _Copied(rel=rel, base=st.st_size, copied=st.st_size, data_dir=data_dir, src=src,
                                       ident=(st.st_dev, st.st_ino), seen=(st.st_size, st.st_mtime_ns))
        self._check_org_settings()  # kept from an earlier session: said before the container starts

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="cactus-journal", daemon=True)
        self._thread.start()

    def stop(self) -> JournalSummary:
        """Stop the thread, copy what is left and check everything copied; the summary for the record."""
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=10)
        with self._lock:
            self._answer_records(float("inf"))  # the last copy: nothing is left to wait for
            self._mirror()
            self._verify(full=True)
            summary = self.summary()
            try:
                atomic_write(self.dir / STATE_FILE, json.dumps({
                    **summary.to_dict(),
                    "agent": self.agents[0].name if self.agents else NO_AGENT,
                    "agents": [agent.name for agent in self.agents],
                    "copies": {rel: {"base": f.base, "copied": f.copied, "changed": f.changed, "gone": f.gone}
                               for rel, f in self._files.items() if f.copied > f.base or f.changed or f.gone},
                }, indent=2) + "\n", 0o600)
            except OSError:
                pass
        return summary

    def summary(self) -> JournalSummary:
        return JournalSummary(
            files=sorted(rel for rel, f in self._files.items() if f.copied > f.base or f.changed),
            records=self._records, tamper=self._tamper, notes=list(self._notes), refused=self._refused,
            unrecorded=self._unrecorded, hooks_blocked=self._hooks_blocked)

    def poll(self, now: Optional[float] = None) -> None:
        """One pass: answer the hooks, and copy or check the transcripts when it is time."""
        now = time.monotonic() if now is None else now
        with self._lock:
            answered = self._answer_records(now)
            if answered or now - self._last_mirror >= MIRROR_SECONDS:
                self._last_mirror = now
                self._mirror()
                self._check_org_settings()
            if now - self._last_verify >= VERIFY_SECONDS:
                self._last_verify = now
                self._verify(full=True)
            if now - self._last_cleanup >= ACK_KEEP_SECONDS:
                self._last_cleanup = now
                self._clean_acks()
            if self._held:
                self._expire_held()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll()
            except Exception as e:  # never let one bad pass end the recording
                self._note(f"journal pass failed: {e!r}")
            self._stop.wait(POLL_SECONDS)

    # --- the hooks' records ------------------------------------------------------------

    def _answer_records(self, now: float) -> int:
        """
        Every record cactus-record dropped: kept as an event, the transcripts
        copied up to now, then answered; a tool call once its line is in the
        copy (TRANSCRIPT_WAIT_SECONDS at most, counted from `now`). A record
        the host cannot read or make sense of is noted and not answered: the
        call is refused rather than run with nothing kept (a real hook always
        writes valid JSON). Returns how many were answered.
        """
        if self._full:
            # Fail closed, as when the host does not answer: cactus-record
            # refuses the call rather than let it run with no record kept.
            return 0
        try:
            names = sorted(e.name for e in os.scandir(self.record_dir)
                           if RECORD_NAME.match(e.name) and e.name not in self._done_records
                           and e.name not in self._waiting)
        except OSError:
            return 0
        names = names[:MAX_RECORDS_PER_PASS]
        if not names and not self._waiting:
            return 0
        readable, refusals, events = set(), {}, {}
        for name in names:
            event = self._read_record(self.record_dir / name)
            events[name] = event
            refusal = self._refusal(event) if "error" not in event else None
            if refusal:
                event["refused"] = refusal
                refusals[name] = refusal
            self._event(event)
            if "error" not in event:
                readable.add(name)
                if event.get("tool_use_id"):
                    _keep(self._hooked, event["tool_use_id"], None)
                if not refusal and _awaits_its_line(event) and len(self._waiting) < MAX_WAITING:
                    self._waiting[name] = _Waiting(now + TRANSCRIPT_WAIT_SECONDS, event)
            if refusal:
                self._refused += 1
                if self.on_event:
                    try:
                        self.on_event({"kind": "refused", "tool_name": event.get("tool_name", ""), "reason": refusal})
                    except Exception:  # a listener's failure must not stop the copy  # nosec B110
                        pass
        # The transcript holds the tool call (both agents write it before the
        # hook runs, Claude Code through its queue): on the host before the answer.
        self._mirror()
        done = [name for name in names if name not in self._waiting]
        for name, waiting in list(self._waiting.items()):
            if not self._copied_lately(waiting):
                if now < waiting.deadline:
                    continue
                self._note(f"a tool call was let through before its line reached the agent's transcript "
                           f"(waited {TRANSCRIPT_WAIT_SECONDS:g} s); its hook's record holds it")
            del self._waiting[name]
            done.append(name)
            events[name] = waiting.event
            readable.add(name)
        for name in done:
            record_id = RECORD_NAME.match(name).group(1)
            if name in readable:
                gated = None if name in refusals else self._gated(record_id, events[name])
                try:
                    notice = None if gated is not None or name in refusals else self._notice_for(events[name])
                    if notice is not None:  # the call runs as usual; what cactus-record prints carries the notice
                        atomic_write(self.ack_dir / f"{record_id}.allow", notice, 0o644)
                    elif gated is None:
                        atomic_write(self.ack_dir / record_id, refusals.get(name, ""), 0o644)
                    elif gated[0] == "hold":
                        with self._lock:
                            self._held[record_id] = time.monotonic() + ASK_SECONDS
                        atomic_write(self.ack_dir / f"{record_id}.hold", "", 0o644)
                    else:
                        self._write_decision(record_id, gated[0] == "allow", gated[1])
                except OSError as e:
                    self._note(f"cannot answer record {record_id}: {e}")
            try:
                (self.record_dir / name).unlink()
            except OSError:
                self._done_records.add(name)
        answered = sum(1 for name in done if name in readable)
        self._records += answered
        return answered

    def _copied_lately(self, waiting: _Waiting) -> bool:
        """Whether the call's id is in a chunk copied since it was last looked for."""
        ident = waiting.event["tool_use_id"].encode("utf-8")
        found = any(ident in chunk for number, chunk in self._recent if number > waiting.searched)
        waiting.searched = self._chunks
        return found

    def notify(self, text: str) -> None:
        """
        Something the agent should know (the user changed the session while it runs): handed to Claude
        Code once, with the answer to its next prompt or tool call, as the hook's `additionalContext`
        (what Claude Code adds to the conversation: checked in its CLI, version 2.1, for both events).
        Written by the host, read-only in the container, like every answer. Codex and the editors' own AI
        are not told this way: their hooks' output is not checked to take it.
        """
        with self._lock:
            self._notices.append(_clip(text, MAX_NOTICE_CHARS))
            del self._notices[:-MAX_NOTICES]

    def _notice_for(self, event: dict[str, Any]) -> Optional[str]:
        """What the hook prints for this record: the pending notices, for a Claude Code record; None otherwise."""
        if not self._notices or event.get("editor") or event.get("event") not in RECORDED_EVENTS:
            return None
        agent = event.get("agent") or (self.agents[0].name if len(self.agents) == 1 and "transcript" in event else None)
        if agent != CLAUDE_CODE.name:
            return None
        text = "\n".join(f"cactus: {n}" for n in self._notices)
        self._notices.clear()
        output = {"hookSpecificOutput": {"hookEventName": event["event"], "additionalContext": text}}
        self._event({"time": _now(), "kind": "notice", "text": _clip(text, 2000)})
        return json.dumps(output)

    def _gated(self, record_id: str, event: dict[str, Any]) -> Optional[tuple[str, str]]:
        """The gate's answer for a tool call; a gate that fails refuses it (what cannot be asked does not run)."""
        if self.gate is None or "tool_name" not in event or event.get("event") != "PreToolUse":
            return None
        try:
            return self.gate(record_id, event)
        except Exception as e:
            self._note(f"cannot ask about record {record_id}: {e!r}")
            return ("deny", "the host could not ask the user about this call, so it was not run.")

    def decide(self, record_id: str, allow: bool, text: str = "") -> bool:
        """
        The answer to a held call: allowed, with what the hook prints, or
        refused with why. False when the call was not waiting (answered
        already, or past ASK_SECONDS).
        """
        if not RECORD_ID.match(record_id):
            return False
        with self._lock:
            waiting = self._held.pop(record_id, None)
            if waiting is None or time.monotonic() > waiting:
                return False
            self._write_decision(record_id, allow, text)
        return True

    def _write_decision(self, record_id: str, allow: bool, text: str) -> None:
        with self._lock:
            atomic_write(self.ack_dir / (f"{record_id}.allow" if allow else record_id), text, 0o644)
            self._event({"time": _now(), "kind": "decision", "record": record_id,
                         "decision": "allowed" if allow else "refused", **({} if allow else {"reason": _clip(text, 500)})})

    def _expire_held(self) -> None:
        """Calls held past ASK_SECONDS: refused (cactus-record has given up on them by then)."""
        now = time.monotonic()
        with self._lock:
            late = [record_id for record_id, deadline in self._held.items() if now > deadline]
        for record_id in late:
            with self._lock:
                if self._held.pop(record_id, None) is None:
                    continue  # answered meanwhile
                self._write_decision(record_id, False, f"the user did not answer within {ASK_SECONDS // 60} "
                                                       f"minutes, so it was not run.")

    def _refusal(self, event: dict[str, Any]) -> Optional[str]:
        """
        Why a tool call must not run (allowed_tools), or None. A prompt is
        never refused; a tool call with no readable name is, while there is
        a list: what cannot be checked does not run.
        """
        if self.allowed_tools is None or event.get("event") == "UserPromptSubmit" or (
                "prompt" in event and "tool_name" not in event):
            return None
        tool = event.get("tool_name", "")
        if tool and any(fnmatch.fnmatchcase(tool, pattern) for pattern in self.allowed_tools):
            return None
        return (f"the tool {tool or '(unnamed)'} is not on this session's allowed tools ({', '.join(self.allowed_tools) or 'none'}), "
                "set by the user on the host, so it was not run. Do not try to reach the same result another way: "
                "tell the user which tool the task needs.")

    def _read_record(self, path: Path) -> dict[str, Any]:
        """A hook's input as an event, keeping only fields of the expected types, each bounded."""
        raw = _read_regular(path, MAX_RECORD_BYTES + 1)
        event: dict[str, Any] = {"time": _now(), "kind": "hook"}
        if raw is None:
            return {**event, "error": "not a regular file, or unreadable"}
        if len(raw) > MAX_RECORD_BYTES:
            event["truncated"] = True
        try:
            data = json.loads(raw.decode("utf-8", errors="replace"))
        except (ValueError, RecursionError):
            return {**event, "error": "not JSON", "raw": _clip(raw.decode("utf-8", errors="replace"), 2000)}
        if not isinstance(data, dict):
            return {**event, "error": "not a JSON object"}
        name = data.get("hook_event_name")
        event["event"] = name if name in RECORDED_EVENTS else _clip(str(name), 100)
        source = RECORD_NAME.match(path.name)
        if source and source.group(2):
            # The editor's own AI: its chat is these records, with no transcript here.
            event["editor"] = source.group(2)
        for key, limit in (("session_id", 200), ("tool_name", 200), ("tool_use_id", 200), ("turn_id", 200)):
            if isinstance(data.get(key), str):
                event[key] = _clip(data[key], limit)
        prompt = data.get("prompt", data.get("user_input"))
        if isinstance(prompt, str):
            event["prompt"] = _clip(prompt, MAX_FIELD_CHARS)
        if "tool_input" in data:
            try:
                text = json.dumps(data["tool_input"], ensure_ascii=False)
            except (TypeError, ValueError):
                text = str(data["tool_input"])
            event["tool_input"] = _clip(text, MAX_FIELD_CHARS)
            if len(text) > MAX_FIELD_CHARS:
                event["tool_input_clipped"] = True  # what a gate shows is then not the whole call
                targets = written_files(str(event.get("tool_name", "")), data["tool_input"])
                if targets is not None:
                    event["tool_input_targets"] = targets
        transcript = data.get("transcript_path")
        for agent in self.agents:
            if isinstance(transcript, str) and transcript.startswith(agent.home + "/"):
                event["transcript"] = _clip(transcript[len(agent.home) + 1:], 500)
                if len(self.agents) > 1:
                    event["agent"] = agent.name
                break
        return event

    def _clean_acks(self) -> None:
        cutoff = time.time() - ACK_KEEP_SECONDS
        try:
            for entry in os.scandir(self.ack_dir):
                try:
                    if entry.is_file(follow_symlinks=False) and entry.stat(follow_symlinks=False).st_mtime < cutoff:
                        os.unlink(entry.path)
                except OSError:
                    pass
        except OSError:
            pass

    # --- the transcripts ------------------------------------------------------------------

    def _transcripts(self) -> Iterator[tuple[str, Path, str, os.stat_result]]:
        """
        (path under transcripts/, the agent's home, path in it, lstat) of every
        regular file matching an agent's transcript patterns.
        """
        seen = 0
        for agent, data_dir in self.sources:
            prefix = f"{agent.name}/" if len(self.sources) > 1 else ""
            for pattern in [*agent.transcript_globs, agent.history_file]:
                for src, st in walk_files(data_dir, pattern.split("/")):
                    seen += 1
                    if seen > MAX_FILES:
                        self._note(f"more than {MAX_FILES} transcript files; the rest is not copied")
                        return
                    yield prefix + src, data_dir, src, st

    def _mirror(self) -> None:
        """Copy what was appended to every transcript since the last pass, and check each copy's tail."""
        present = set()
        for rel, data_dir, src, st in self._transcripts():
            present.add(rel)
            copied = self._files.get(rel)
            if copied is None:
                copied = self._files[rel] = _Copied(rel=rel, base=0, copied=0, data_dir=data_dir, src=src)
            # Unchanged since the last pass (same file, size and mtime): nothing to
            # copy. An edit that puts the mtime back is found by the full check.
            if not copied.gone and copied.ident == (st.st_dev, st.st_ino) \
                    and copied.seen == (st.st_size, st.st_mtime_ns) and copied.copied == st.st_size:
                continue
            copied.seen = (st.st_size, st.st_mtime_ns)
            self._copy(copied)
        for rel, copied in self._files.items():
            if rel not in present and not copied.gone and copied.copied > copied.base:
                copied.gone = True
                self._tamper_event(copied, "deleted", "the file was deleted after its lines were copied",
                                   copied.base)

    def _copy(self, copied: _Copied) -> None:
        fd = open_under(copied.data_dir, copied.src)
        if fd is None:
            return
        try:
            st = os.fstat(fd)
            ident = (st.st_dev, st.st_ino)
            if copied.gone:
                copied.gone = False  # back again: copy what it holds now, from the start
                copied.copied = 0
            if copied.ident is not None and ident != copied.ident and copied.copied > copied.base:
                # A new file under the same name (sed -i, a rewrite): what was
                # copied must still be there, byte for byte.
                differs = self._first_difference(fd, copied, st.st_size)
                if differs is not None:
                    self._tamper_event(copied, "rewritten", "the file was replaced by one with different content",
                                       differs)
                    copied.copied = min(differs, st.st_size)
            copied.ident = ident
            if st.st_size < copied.copied:
                self._tamper_event(copied, "truncated",
                                   f"the file shrank from {copied.copied} to {st.st_size} bytes", st.st_size)
                copied.copied = st.st_size
                return
            if copied.copied > copied.base and not copied.changed:
                differs = self._first_difference(fd, copied, st.st_size, tail_only=True)
                if differs is not None:
                    self._tamper_event(copied, "rewritten", "lines already copied were changed", differs)
                    copied.copied = differs
            if st.st_size > copied.copied:
                self._append(fd, copied, st.st_size)
        finally:
            os.close(fd)

    def _append(self, fd: int, copied: _Copied, size: int) -> None:
        if self._full:
            return
        want = min(size - copied.copied, MAX_READ_PER_PASS)
        data = _pread(fd, want, copied.copied)
        if not data:
            return
        end = data.rfind(b"\n")
        if end < 0 and len(data) < MAX_READ_PER_PASS:
            return  # a line still being written: next pass
        chunk = data if end < 0 else data[:end + 1]
        if self._bytes + len(chunk) > MAX_JOURNAL_BYTES:
            self._full = True
            self._note(f"the journal reached {MAX_JOURNAL_BYTES // (1024 * 1024)} MB; later lines are not copied, "
                       f"and no more prompts or tool calls are let through")
            return
        dest = self.dir / TRANSCRIPTS_DIR / copied.rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(dest, "ab") as out:
            out.write(chunk)
        try:
            os.chmod(dest, 0o600)
        except OSError:
            pass
        copied.copied += len(chunk)
        self._bytes += len(chunk)
        self._chunks += 1
        self._recent.append((self._chunks, chunk))
        self._recent_bytes += len(chunk)
        while self._recent_bytes > RECENT_BYTES and len(self._recent) > 1:
            self._recent_bytes -= len(self._recent.popleft()[1])
        if copied.data_dir == self._claude_home and copied.src.startswith("projects/"):
            self._match_tool_calls(chunk, copied.rel)

    # --- tool calls that ran without a hook -------------------------------------------------

    def _match_tool_calls(self, chunk: bytes, rel: str) -> None:
        """
        Claude Code's tool calls in lines just copied, and their results: a
        call that ran (its result says so) with no hook's record for it is
        `unrecorded`. Only lines that name one are parsed.
        """
        if b'"tool_use"' not in chunk and b'"tool_result"' not in chunk:
            return
        for line in chunk.splitlines():
            if len(line) > MAX_SCANNED_LINE or (b'"tool_use"' not in line and b'"tool_result"' not in line):
                continue
            try:
                entry = json.loads(line)
            except (ValueError, RecursionError):
                continue
            message = entry.get("message") if isinstance(entry, dict) else None
            content = message.get("content") if isinstance(message, dict) else None
            if not isinstance(content, list):
                continue
            role = entry.get("type")
            for item in content[:200]:
                if not isinstance(item, dict):
                    continue
                if role == "assistant" and item.get("type") == "tool_use" and isinstance(item.get("id"), str):
                    if item["id"] not in self._hooked:
                        _keep(self._calls, item["id"], (rel, str(item.get("name", ""))))
                elif role == "user" and item.get("type") == "tool_result" and isinstance(item.get("tool_use_id"), str):
                    call = self._calls.pop(item["tool_use_id"], None)
                    if call is not None and item["tool_use_id"] not in self._hooked and not _did_not_run(item):
                        self._unrecorded_call(item["tool_use_id"], *call)

    def _unrecorded_call(self, ident: str, rel: str, tool: str) -> None:
        self._unrecorded += 1
        event = {"time": _now(), "kind": "unrecorded", "file": rel, "tool_use_id": _clip(ident, 200),
                 "tool_name": _clip(tool, 200),
                 "detail": "Claude Code ran this tool call with no record from the session's hook: it was not on the "
                           "host's record before it ran (its line in the transcript is)"}
        self._event(event)
        # Said once, unless the organization's settings were said already (they explain it); every one is an
        # event for the analysis.
        if self._unrecorded == 1 and self.on_event and not self._hooks_blocked:
            try:
                self.on_event(event)
            except Exception:  # a listener's failure must not stop the copy  # nosec B110
                pass

    def _check_org_settings(self) -> None:
        """
        The organization's Claude Code settings (a claude.ai login), read when
        they change: one that lets only its own hooks run is said once, as a
        `hooks_blocked` event. Written by the container, so read as hostile
        input (no symlink, size capped); a forged one only raises a warning.
        """
        if self._claude_home is None or self._hooks_blocked:
            return
        path = self._claude_home / ORG_SETTINGS_FILE
        try:
            st = os.lstat(path)
        except OSError:
            return
        if self._org_seen == (st.st_size, st.st_mtime_ns):
            return
        self._org_seen = (st.st_size, st.st_mtime_ns)
        raw = _read_regular(path, MAX_ORG_SETTINGS_BYTES + 1)
        if raw is None or len(raw) > MAX_ORG_SETTINGS_BYTES:
            return
        try:
            setting = _restricted_hooks(json.loads(raw))
        except (ValueError, RecursionError):
            return
        if not setting:
            return
        self._hooks_blocked = setting
        event = {"time": _now(), "kind": "hooks_blocked", "setting": setting,
                 "detail": f"the organization's Claude Code settings set {setting}: only its own hooks run, not the "
                           f"session's; prompts and tool calls are not recorded before they run (the transcripts "
                           f"are still copied)"}
        self._event(event)
        if self.on_event:
            try:
                self.on_event(event)
            except Exception:  # a listener's failure must not stop the copy  # nosec B110
                pass

    def _verify(self, full: bool) -> None:
        """Compare everything copied so far with the container's files."""
        for copied in self._files.values():
            if copied.changed or copied.gone or copied.copied <= copied.base:
                continue
            fd = open_under(copied.data_dir, copied.src)
            if fd is None:
                continue
            try:
                size = os.fstat(fd).st_size
                if size < copied.copied:
                    self._tamper_event(copied, "truncated", f"the file shrank from {copied.copied} to {size} bytes",
                                       size)
                    copied.copied = size
                    continue
                differs = self._first_difference(fd, copied, size, tail_only=not full)
                if differs is not None:
                    self._tamper_event(copied, "rewritten", "lines already copied were changed", differs)
                    copied.copied = differs
            finally:
                os.close(fd)

    def _first_difference(self, fd: int, copied: _Copied, size: int, tail_only: bool = False) -> Optional[int]:
        """
        The first offset where the container's file differs from the host's
        copy (within what was copied), or None when they agree. `tail_only`
        compares the last TAIL_CHECK_BYTES alone.
        """
        dest = self.dir / TRANSCRIPTS_DIR / copied.rel
        length = copied.copied - copied.base
        start = max(0, length - TAIL_CHECK_BYTES) if tail_only else 0
        try:
            with open(dest, "rb") as mine:
                mine.seek(start)
                offset = start
                while offset < length:
                    want = min(1024 * 1024, length - offset)
                    ours = mine.read(want)
                    theirs = _pread(fd, want, copied.base + offset) if copied.base + offset < size else b""
                    if ours != theirs:
                        for i, (a, b) in enumerate(zip(ours, theirs, strict=False)):
                            if a != b:
                                return copied.base + offset + i
                        return copied.base + offset + min(len(ours), len(theirs))
                    offset += want
        except OSError:
            return None
        return None

    # --- events -------------------------------------------------------------------------

    def _tamper_event(self, copied: _Copied, what: str, detail: str, offset: int) -> None:
        copied.changed = True
        self._tamper += 1
        event = {"time": _now(), "kind": "tamper", "file": copied.rel, "what": what, "offset": offset,
                 "detail": detail}
        event.update(self._save_removed(copied, self._tamper))
        self._event(event)
        if self.on_event:
            try:
                self.on_event(event)
            except Exception:  # a listener's failure must not stop the copy  # nosec B110
                pass

    def _save_removed(self, copied: _Copied, index: int) -> dict[str, Any]:
        """
        The lines of the host's copy that the container's file no longer
        has: what the change took away, saved for the analysis. Compared as
        whole lines, so a line that moved is not counted, and a line changed
        in place is.
        """
        try:
            with open(self.dir / TRANSCRIPTS_DIR / copied.rel, "rb") as f:
                ours = f.read(MAX_COMPARE_BYTES)
        except OSError:
            return {}
        theirs = b""
        fd = open_under(copied.data_dir, copied.src)
        if fd is not None:
            try:
                theirs = _pread(fd, MAX_COMPARE_BYTES, 0)
            except OSError:
                pass
            finally:
                os.close(fd)
        present = set(theirs.splitlines())
        removed = []
        for line in ours.splitlines():
            digest = hashlib.sha256(line).digest()
            if line.strip() and line not in present and digest not in copied.hidden:
                copied.hidden.add(digest)
                removed.append(line)
        if not removed:
            return {"removed_lines": 0}
        data = b"\n".join(removed) + b"\n"
        if self._hidden_bytes + len(data) > MAX_HIDDEN_BYTES:
            self._note(f"more than {MAX_HIDDEN_BYTES // (1024 * 1024)} MB of lines taken away; the rest is not saved")
            return {"removed_lines": len(removed)}
        name = f"{HIDDEN_DIR}/{index}.jsonl"
        (self.dir / HIDDEN_DIR).mkdir(parents=True, exist_ok=True)
        with open(self.dir / name, "wb") as f:
            f.write(data)
        try:
            os.chmod(self.dir / name, 0o600)
        except OSError:
            pass
        self._hidden_bytes += len(data)
        return {"removed_lines": len(removed), "hidden": name}

    def _note(self, message: str) -> None:
        if message in self._notes:
            return
        self._notes.append(message)
        self._event({"time": _now(), "kind": "note", "detail": message})

    def _event(self, event: dict[str, Any]) -> None:
        with self._lock:  # decide() writes from the host's own thread
            self._write_event(event)

    def _write_event(self, event: dict[str, Any]) -> None:
        line = json.dumps(event, ensure_ascii=False) + "\n"
        if self._events_bytes + len(line) > MAX_EVENTS_BYTES:
            if not self._full:
                # Records the agent forged by the thousand: stop here, and let
                # nothing more through (see _answer_records).
                self._full = True
                message = (f"the journal's events reached {MAX_EVENTS_BYTES // (1024 * 1024)} MB; "
                           f"no more prompts or tool calls are let through")
                self._notes.append(message)
                line = json.dumps({"time": _now(), "kind": "note", "detail": message}) + "\n"
            else:
                return
        self._events_bytes += len(line)
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.dir / EVENTS_FILE
        with open(path, "a", encoding="utf-8", newline="") as f:  # the same bytes on every platform
            f.write(line)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


# --- reading a journal (report, review, monitor) --------------------------------------


def transcripts_dir(journal_dir: Path) -> Optional[Path]:
    """The copied transcripts; None for a session without a journal."""
    path = journal_dir / TRANSCRIPTS_DIR
    return path if path.is_dir() else None


def chat_sources(transcripts: Path, agents: Sequence[Agent]) -> list[tuple[Path, Agent]]:
    """
    Where each agent's copies are under `transcripts` (the journal's
    transcripts directory): laid out as the agent's home with one agent, in
    a directory of its own for each agent with several.
    """
    if len(agents) == 1:
        return [(transcripts, agents[0])]
    return [(transcripts / agent.name, agent) for agent in agents]


def read_hidden(journal_dir: Path, event: dict[str, Any]) -> list[str]:
    """The lines a tamper event says the change took away (written by the host)."""
    name = event.get("hidden")
    if not isinstance(name, str) or not re.fullmatch(rf"{HIDDEN_DIR}/\d+\.jsonl", name):
        return []
    try:
        return (journal_dir / name).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []


def read_events(journal_dir: Path) -> list[dict[str, Any]]:
    """The journal's events (hook records, tamper events, notes). Written by the host only."""
    path = journal_dir / EVENTS_FILE
    events = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict):
                    events.append(event)
    except OSError:
        pass
    return events


# --- helpers ------------------------------------------------------------------------------


def walk_files(root: Path, parts: list[str], rel: str = "") -> Iterator[tuple[str, os.stat_result]]:
    """
    Path.glob without following symlinks: a symlinked directory the agent
    planted in its home must not lead the host into its own files.
    """
    if not parts:
        return
    head, rest = parts[0], parts[1:]
    try:
        entries = sorted(os.scandir(root / rel if rel else root), key=lambda e: e.name)
    except OSError:
        return
    for entry in entries:
        if not fnmatch.fnmatchcase(entry.name, head):
            continue
        child = f"{rel}/{entry.name}" if rel else entry.name
        try:
            st = entry.stat(follow_symlinks=False)
            if not st.st_ino:  # Windows: DirEntry.stat() has no inode, lstat does
                st = os.lstat(entry.path)
        except OSError:
            continue
        if rest:
            if stat.S_ISDIR(st.st_mode):
                yield from walk_files(root, rest, child)
        elif stat.S_ISREG(st.st_mode):
            yield child, st


def open_under(root: Path, rel: str) -> Optional[int]:
    """
    A read-only descriptor of the regular file `rel` under `root`, or None.
    On POSIX each directory is opened relative to the one before without
    following symlinks, so a directory the container swaps for a symlink after
    the walk cannot lead outside `root`. Windows has no O_NOFOLLOW or dir_fd:
    what was opened must still resolve under `root` (a container cannot make
    a symlink Windows follows on a bind mount, but check anyway).
    """
    parts = rel.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    if not (hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY") and os.open in os.supports_dir_fd):
        fd = _open_regular(root.joinpath(*parts))
        if fd is not None and not Path(os.path.realpath(root.joinpath(*parts))).is_relative_to(
                os.path.realpath(root)):
            os.close(fd)
            return None
        return fd
    try:
        dir_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return None
    try:
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
            os.close(dir_fd)
            dir_fd = child
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    except OSError:
        return None
    finally:
        os.close(dir_fd)
    try:
        regular = stat.S_ISREG(os.fstat(fd).st_mode)
    except OSError:
        regular = False
    if not regular:
        os.close(fd)
        return None
    return fd


def _open_regular(path: Path) -> Optional[int]:
    """A read-only descriptor if `path` is a regular file (no symlink followed, no FIFO blocking)."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        before = os.lstat(path)
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
    except OSError:
        os.close(fd)
        return None
    # Windows has no O_NOFOLLOW: what was opened must be what lstat saw.
    if not stat.S_ISREG(st.st_mode) or not same_file(before, st):
        os.close(fd)
        return None
    return fd


def _pread(fd: int, size: int, offset: int) -> bytes:
    """Up to `size` bytes at `offset` (os.pread does not exist on Windows)."""
    os.lseek(fd, offset, os.SEEK_SET)
    chunks, got = [], 0
    while got < size:
        chunk = os.read(fd, size - got)
        if not chunk:
            break
        chunks.append(chunk)
        got += len(chunk)
    return b"".join(chunks)


def _read_regular(path: Path, limit: int) -> Optional[bytes]:
    fd = _open_regular(path)
    if fd is None:
        return None
    try:
        return _pread(fd, limit, 0)
    except OSError:
        return None
    finally:
        os.close(fd)


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        value = list(value.values())
    return [text for item in value for text in _strings(item)] if isinstance(value, list) else []


def written_files(tool: str, tool_input: Any) -> Optional[list[str]]:
    """
    The files a file-writing tool call (EDIT_TOOLS) writes, as its input
    names them; None when that cannot be told (no file named, a line that
    looks like a patch's file line and is not one, too many or too long).
    """
    if tool not in EDIT_TOOLS:
        return None
    if EDIT_TOOLS[tool]:
        path = tool_input.get(EDIT_TOOLS[tool]) if isinstance(tool_input, dict) else None
        found = [path] if isinstance(path, str) and path else []
    else:
        found = []
        try:
            texts = _strings(tool_input)
        except RecursionError:
            return None
        for text in texts:
            for line in text.split("\n"):
                line = line.strip()
                match = PATCH_FILE.fullmatch(line)
                if match:
                    found.append(match.group(1))
                elif PATCH_LIKE.search(line):
                    return None
    if not found or len(found) > MAX_TARGETS or any(len(path) > MAX_TARGET_CHARS for path in found):
        return None
    return found


def _keep(found: dict[str, Any], key: str, value: Any) -> None:
    """`found[key] = value`, the newest MAX_TRACKED_CALLS kept: forged ids cannot grow it without end."""
    found.pop(key, None)
    found[key] = value
    while len(found) > MAX_TRACKED_CALLS:
        found.pop(next(iter(found)))


def _did_not_run(result: dict[str, Any]) -> bool:
    """A tool result saying the call never ran: refused before running (bad input, unknown tool), interrupted or denied."""
    if not result.get("is_error"):
        return False
    try:
        text = json.dumps(result.get("content"), ensure_ascii=False)[:100000]
    except (TypeError, ValueError):
        return False
    return any(marker in text for marker in NOT_RUN_MARKERS)


def _restricted_hooks(settings: Any, depth: int = 0) -> str:
    """The setting (HOOKS_RESTRICTED) that lets only the organization's hooks run, here or a few levels down; ''."""
    if not isinstance(settings, dict) or depth > 3:
        return ""
    for key in HOOKS_RESTRICTED:
        if settings.get(key) is True:
            return key
    for value in list(settings.values())[:100]:
        found = _restricted_hooks(value, depth + 1)
        if found:
            return found
    return ""


def _awaits_its_line(event: dict[str, Any]) -> bool:
    """A tool call of an agent with a transcript, whose line the answer waits for (the editors' own AI have none)."""
    return (event.get("event") == "PreToolUse" and "transcript" in event and "editor" not in event
            and bool(event.get("tool_use_id")))


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + f"... [{len(text) - limit} more chars]"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")
