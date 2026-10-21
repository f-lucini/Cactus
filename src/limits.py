"""
An agent's usage limit: told, and resumed when it resets (`resume:`).

Claude Code and Codex, signed in to a plan (claude.ai, ChatGPT), stop when
the plan's usage limit is reached and say when it resets. The agent then sits
idle until someone writes to it again, in the editor or, remotely, in the
chat. So the host watches for that moment and acts for the user:

- It is always told: a notification (the Web UI, VS Code, the terminal, and
  the mobile device with `channel.notify`), or in a remote session's chat.
- It is asked whether to resume when the limit resets, or with
  `resume.local` (local sessions, off by default) and `resume.remote`
  (remote sessions, on by default) the resume is set for that time at once,
  and can still be moved or cancelled.
- At that time the agent gets `resume.message` in the same conversation: a
  remote session as its next turn (remotehost.py); a local one by running
  the agent's CLI in the session's container (`claude -p --resume`, `codex
  exec resume`), as a remote session does, with `resume.permissions`, since
  nobody may be at the editor to answer a prompt. The editor shows that turn
  when its conversation is opened again.

Where the limit is seen: the journal's copy of the agents' transcripts
(journal.py), which the container cannot rewrite, read incrementally like
the token count (budget.py), with no model call:

- Claude Code writes the refusal as a synthetic assistant line with
  `isApiErrorMessage`, `error: "rate_limit"` and `quotaLimits.resetsAt`
  (epoch seconds); its text says the same ("resets 4:50pm (Europe/Rome)").
- Codex writes an `error` event (`codex_error_info: usage_limit_exceeded`,
  "You've hit your usage limit... Try again at 3:05 PM.") after
  `token_count` events whose `rate_limits` windows carry `resets_at`.

A remote session also reads it off the turn that failed (the CLI's own
output), for an agent whose transcript says nothing.

The transcript is the container's writing: an agent could forge a limit to
make the host resume it later, which only gives it the turn it would have had
anyway, with the instruction the user configured, inside the same session and
its limits. A reset time is bounded (RESUME_HORIZON), and a forged one in the
past resumes nothing.

The editors' own AI as their CLIs, in a remote session (Kiro's, Cursor's: no
transcript the host reads): their turn's output says the limit, in their own
words (native_hit). Their limits are a plan's credits, mostly monthly, so with
no reset in sight nothing is tried again by itself: the user adds credits and
resumes it.

Not covered: the editor's own AI in a local session, inside the editor (its
hooks say a turn ended in an error, never why, and its chat is not in the
container); an agent on Bedrock or an API key (no plan limit; throttling is
retried by the agent itself).
"""

import json
import os
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from .agents import CODEX, Agent
from .credentials import atomic_write
from .journal import _pread, open_under, walk_files

# After the reset: the plan's own clock and ours can differ by a little.
RESUME_MARGIN = timedelta(minutes=2)
# A limit that says nothing of its reset: asked again after this.
UNKNOWN_RESET_WAIT = timedelta(minutes=30)
# A reset further away than this is not believed (a weekly limit is at most 7 days).
RESUME_HORIZON = timedelta(days=8)
DEFAULT_MESSAGE = ("Your usage limit has reset. Carry on with the task where you left off; if it is already done, "
                   "say so briefly.")
RESUME_FILE = "resume.json"
REQUEST_FILE = "resume-request.json"
MAX_MESSAGE_CHARS = 4000
# A new session's first instruction waits this long for its container (the editor may still be starting it).
CONTAINER_WAIT = 15 * 60
CHECK_SECONDS = 5
SCAN_SECONDS = 15
MAX_READ_PER_PASS = 8 * 1024 * 1024
MAX_LINE_BYTES = 4 * 1024 * 1024
MAX_FILES = 2000
MAX_TEXT_CHARS = 300

KINDS = {"five_hour": "session", "seven_day": "weekly", "seven_day_opus": "weekly", "seven_day_sonnet": "weekly"}
MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                      "dec"), 1)}
# Claude Code: "resets 4:50pm (Europe/Rome)", "resets Oct 19, 9pm (Europe/Rome)", "resets 3am".
_CLAUDE_RESET = re.compile(r"(?i)\bresets\s+(?:([a-z]{3})[a-z]*\.?\s+(\d{1,2}),?\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)"
                           r"(?:\s*\(([A-Za-z0-9_+/-]{1,64})\))?")
# Codex: "Try again at 3:05 PM." or "Try again at Oct 19th, 2026 3:05 PM."
_CODEX_RESET = re.compile(r"(?i)\btry again at\s+(?:([a-z]{3})[a-z]*\s+(\d{1,2})(?:st|nd|rd|th)?,\s+(\d{4})\s+)?"
                          r"(\d{1,2}):(\d{2})\s*(am|pm)")
_LIMIT_TEXT = re.compile(r"(?i)(hit your (?:session |weekly |usage |opus |)limit|usage limit reached|"
                         r"limit reached\b.*\bresets|claude ai usage limit)")
# Claude Code's older form: "Claude AI usage limit reached|1760000000".
_EPOCH_SUFFIX = re.compile(r"\|(\d{10})\b")
_CODEX_ROLLOUT = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl$")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _clean(text: Any) -> str:
    """The agent's words, one line, printable, short: they are shown to the user."""
    return " ".join("".join(c if c.isprintable() else " " for c in str(text or "")).split())[:MAX_TEXT_CHARS]


@dataclass
class LimitHit:
    """An agent stopped by its plan's limit: when it resets, as the agent said, and the conversation it was in."""

    agent: str
    resets_at: Optional[datetime]
    kind: str = "usage"  # "session" (Claude's 5-hour window), "weekly", or "usage" (Codex, or not said)
    text: str = ""
    thread_id: Optional[str] = None
    seen_at: datetime = field(default_factory=_now)
    # Whether trying again in a while can help when the reset is not known: not for a plan's monthly credits
    # (Kiro's, Cursor's), which come back only with the month or with credits the user adds.
    retry_later: bool = True

    @property
    def key(self) -> str:
        """The same limit seen twice (a retry in the editor, the turn and its transcript) is one."""
        reset = self.resets_at.isoformat(timespec="minutes") if self.resets_at else self.seen_at.isoformat()[:15]
        return f"{self.agent}:{self.kind}:{reset}"

    def resume_at(self, now: Optional[datetime] = None) -> datetime:
        """When to resume: the reset and a margin, or a while from now when it is not known."""
        now = now or _now()
        if self.resets_at is None:
            return now + UNKNOWN_RESET_WAIT
        return max(self.resets_at + RESUME_MARGIN, now)

    def to_dict(self) -> dict[str, Any]:
        return {"agent": self.agent, "resets_at": _iso(self.resets_at), "kind": self.kind, "text": self.text,
                "thread_id": self.thread_id, "seen_at": _iso(self.seen_at), "retry_later": self.retry_later}


def _iso(moment: Optional[datetime]) -> Optional[str]:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds") if moment else None


def _from_epoch(value: Any) -> Optional[datetime]:
    """Epoch seconds the container wrote, as a time; None for what is not one (huge, NaN, a boolean)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(value, timezone.utc)
    except (OverflowError, ValueError, OSError):
        return None


def _believable(moment: Optional[datetime], now: datetime) -> Optional[datetime]:
    """A reset time as a time, or None when it is not one the plan would give (far past, far future)."""
    if moment is None:
        return None
    if moment < now - timedelta(days=1) or moment > now + RESUME_HORIZON:
        return None
    return moment


def _zone(name: Optional[str]) -> Any:
    from zoneinfo import ZoneInfo

    if name:
        try:
            return ZoneInfo(name)
        except (KeyError, ValueError, OSError):
            pass
    return None


def _next(candidate: datetime, now: datetime, step: timedelta) -> datetime:
    """The first occurrence at or after a moment just before `now` (a reset is never long past)."""
    while candidate < now - timedelta(minutes=10):
        candidate += step
    return candidate


def reset_from_text(text: str, now: Optional[datetime] = None, zone: Any = None) -> Optional[datetime]:
    """
    When the limit resets, from the agent's words: Claude Code's "resets ...",
    with its time zone in brackets when it says one, Codex's "Try again at
    ...", in `zone` (the computer's, which the container shares) otherwise.
    None when the text says no time.
    """
    now = now or _now()
    text = text or ""
    epoch = _EPOCH_SUFFIX.search(text)
    if epoch:
        return _believable(_from_epoch(int(epoch.group(1))), now)
    found = _CLAUDE_RESET.search(text)
    if found:
        month, day, hour, minute, ampm, zone_name = found.groups()
        where = _zone(zone_name) or zone or timezone.utc
        hour = int(hour) % 12 + (12 if ampm.lower() == "pm" else 0)
        local_now = now.astimezone(where)
        try:
            if month and month.lower()[:3] in MONTHS:
                candidate = local_now.replace(month=MONTHS[month.lower()[:3]], day=int(day), hour=hour,
                                              minute=int(minute or 0), second=0, microsecond=0)
                if candidate < local_now - timedelta(days=1):
                    candidate = candidate.replace(year=candidate.year + 1)
            else:
                candidate = _next(local_now.replace(hour=hour, minute=int(minute or 0), second=0, microsecond=0),
                                  local_now, timedelta(days=1))
        except ValueError:
            return None
        return _believable(candidate.astimezone(timezone.utc), now)
    found = _CODEX_RESET.search(text)
    if found:
        month, day, year, hour, minute, ampm = found.groups()
        where = zone or timezone.utc
        hour = int(hour) % 12 + (12 if ampm.lower() == "pm" else 0)
        local_now = now.astimezone(where)
        try:
            if month and month.lower()[:3] in MONTHS:
                candidate = local_now.replace(year=int(year), month=MONTHS[month.lower()[:3]], day=int(day),
                                              hour=hour, minute=int(minute), second=0, microsecond=0)
            else:
                candidate = _next(local_now.replace(hour=hour, minute=int(minute), second=0, microsecond=0),
                                  local_now, timedelta(days=1))
        except ValueError:
            return None
        return _believable(candidate.astimezone(timezone.utc), now)
    return None


def looks_like_limit(text: str) -> bool:
    """Whether an agent's message is its plan's usage limit, not another error."""
    return bool(_LIMIT_TEXT.search(text or ""))


def _kind_of(text: str, rate_type: Any = None) -> str:
    if isinstance(rate_type, str) and rate_type in KINDS:
        return KINDS[rate_type]
    lowered = (text or "").lower()
    if "weekly" in lowered:
        return "weekly"
    if "session limit" in lowered or "5-hour" in lowered:
        return "session"
    return "usage"


def claude_hit(record: dict[str, Any], now: Optional[datetime] = None, zone: Any = None) -> Optional[LimitHit]:
    """A Claude Code transcript line that is its usage limit, or None."""
    if record.get("type") != "assistant" or not record.get("isApiErrorMessage"):
        return None
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    text = ""
    if isinstance(content, list) and content and isinstance(content[0], dict):
        text = str(content[0].get("text") or "")
    elif isinstance(content, str):
        text = content
    quota = record.get("quotaLimits") if isinstance(record.get("quotaLimits"), dict) else {}
    if record.get("error") != "rate_limit" and not looks_like_limit(text):
        return None
    if record.get("error") == "rate_limit" and not quota and not looks_like_limit(text):
        return None  # a 429 the agent retries by itself (the API's own throttling), not the plan's limit
    now = now or _now()
    resets = _believable(_from_epoch(quota.get("resetsAt")), now)
    resets = resets or reset_from_text(text, now, zone)
    session = record.get("sessionId")
    return LimitHit(agent="claude-code", resets_at=resets, kind=_kind_of(text, quota.get("rateLimitType")),
                    text=_clean(text), thread_id=session if isinstance(session, str) and _UUID.match(session) else None,
                    seen_at=_record_time(record, now))


def codex_window_reset(record: dict[str, Any], now: Optional[datetime] = None) -> Optional[datetime]:
    """
    A Codex `token_count` event's rate limits: the latest reset of a window
    used up (100%), or None.
    """
    payload = record.get("payload")
    if record.get("type") != "event_msg" or not isinstance(payload, dict) or payload.get("type") != "token_count":
        return None
    limits = payload.get("rate_limits")
    if not isinstance(limits, dict):
        return None
    now = now or _now()
    found = []
    for name in ("primary", "secondary"):
        window = limits.get(name)
        if not isinstance(window, dict):
            continue
        used = window.get("used_percent")
        if not isinstance(used, (int, float)) or isinstance(used, bool) or used < 100:
            continue
        moment = _believable(_from_epoch(window.get("resets_at")), now)
        seconds = window.get("resets_in_seconds")
        if moment is None and isinstance(seconds, (int, float)) and not isinstance(seconds, bool) \
                and 0 <= seconds <= RESUME_HORIZON.total_seconds():
            moment = _believable(_record_time(record, now) + timedelta(seconds=seconds), now)
        if moment:
            found.append(moment)
    return max(found) if found else None


def codex_hit(record: dict[str, Any], window_reset: Optional[datetime], thread_id: Optional[str],
              now: Optional[datetime] = None, zone: Any = None) -> Optional[LimitHit]:
    """A Codex `error` event that is its usage limit, with the reset its rate limits said, or None."""
    payload = record.get("payload")
    if record.get("type") != "event_msg" or not isinstance(payload, dict) or payload.get("type") != "error":
        return None
    text = str(payload.get("message") or "")
    info = payload.get("codex_error_info")
    if info != "usage_limit_exceeded" and not looks_like_limit(text):
        return None
    now = now or _now()
    return LimitHit(agent="codex", resets_at=reset_from_text(text, now, zone) or window_reset, kind="usage",
                    text=_clean(text), thread_id=thread_id, seen_at=_record_time(record, now))


# The editors' own CLIs, which a remote session runs with no editor (remotehost.py): their limits are a plan's
# credits, mostly monthly. Kiro's CLI says so in its own words; Cursor's passes on its service's error (its codes
# FREE_USER_USAGE_LIMIT, PRO_USER_USAGE_LIMIT, USAGE_PRICING_REQUIRED, and their text). Their API throttling
# ("too many requests", "request quota exceeded") is retried by the CLIs themselves: not a limit.
_KIRO_LIMIT = re.compile(r"(?i)(monthly usage limit has been reached|monthly request limit reached)")
_KIRO_RESET = re.compile(r"(?i)limits reset on\s+([a-z]{3})[a-z]*\.?\s+(\d{1,2}),?\s+(\d{4})")
_CURSOR_LIMIT = re.compile(r"(?i)((?:free|pro)_user_usage_limit|usage_pricing_required|hit your (?:usage |free |monthly )?"
                           r"limit|usage limit (?:reached|exceeded|has been reached)|reached your (?:usage|monthly) limit|"
                           r"usage[- ]based pricing (?:is )?required)")


def native_hit(agent: str, text: str, thread_id: Optional[str] = None, now: Optional[datetime] = None,
               zone: Any = None) -> Optional[LimitHit]:
    """An editor's own CLI (Kiro's, Cursor's) stopped by its plan's limit, from its turn's output; else None."""
    now = now or _now()
    text = text or ""
    if agent == "kiro" and _KIRO_LIMIT.search(text):
        resets = None
        found = _KIRO_RESET.search(text)
        if found and found.group(1).lower() in MONTHS:
            try:
                # A day, no time: the plan's month starts at its beginning (UTC).
                resets = _believable(datetime(int(found.group(3)), MONTHS[found.group(1).lower()],
                                              int(found.group(2)), tzinfo=timezone.utc), now)
            except ValueError:
                resets = None
        return LimitHit(agent=agent, resets_at=resets, kind="monthly", text=_clean(text[_KIRO_LIMIT.search(text).start():]),
                        thread_id=thread_id, seen_at=now, retry_later=False)
    if agent == "cursor" and _CURSOR_LIMIT.search(text):
        return LimitHit(agent=agent, resets_at=reset_from_text(text, now, zone), kind="usage",
                        text=_clean(text[_CURSOR_LIMIT.search(text).start():]), thread_id=thread_id, seen_at=now,
                        retry_later=False)
    return None


def text_hit(agent: str, text: str, thread_id: Optional[str] = None, now: Optional[datetime] = None,
             zone: Any = None) -> Optional[LimitHit]:
    """A failed turn's own words (a remote session's CLI output) that are the usage limit, or None."""
    if agent in ("kiro", "cursor"):
        return native_hit(agent, text, thread_id, now, zone)
    if not looks_like_limit(text):
        return None
    now = now or _now()
    return LimitHit(agent=agent, resets_at=reset_from_text(text, now, zone), kind=_kind_of(text), text=_clean(text),
                    thread_id=thread_id, seen_at=now)


def _record_time(record: dict[str, Any], now: datetime) -> datetime:
    try:
        moment = datetime.fromisoformat(str(record.get("timestamp")).replace("Z", "+00:00"))
    except ValueError:
        return now
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _is_activity(agent: Agent, record: dict[str, Any]) -> bool:
    """A line that shows the conversation went on: a prompt, or a reply that is not an error."""
    if agent is CODEX:
        payload = record.get("payload")
        return record.get("type") == "event_msg" and isinstance(payload, dict) and \
            payload.get("type") in ("user_message", "agent_message")
    if record.get("type") == "assistant":
        return not record.get("isApiErrorMessage")
    if record.get("type") == "user":
        message = record.get("message")
        return isinstance(message, dict) and isinstance(message.get("content"), str) and not record.get("isMeta")
    return False


@dataclass
class _File:
    offset: int = 0
    window_reset: Optional[datetime] = None  # Codex: the last used-up window's reset


class LimitScanner:
    """
    The limits in the journal's transcript copies, read incrementally: each
    pass reads only what was appended since the last (budget.TokenCounter's
    way), and says the new ones once.
    """

    def __init__(self, sources: Sequence[tuple[Path, Agent]], zone: Any = None):
        self.sources = list(sources)
        self.zone = zone
        self._files: dict[tuple[str, str], _File] = {}
        self._seen: set[str] = set()
        # When each limit was last met: a retry in the editor meets the same one again, and is no going on.
        self.last_met: dict[str, datetime] = {}
        # When each agent's conversation last went on (a prompt, a reply), to tell a resume no longer needed.
        self.activity: dict[str, datetime] = {}

    def update(self, now: Optional[datetime] = None) -> list[LimitHit]:
        now = now or _now()
        hits: list[LimitHit] = []
        for root, agent in self.sources:
            for pattern in agent.transcript_globs:
                for rel, st in walk_files(root, pattern.split("/")):
                    key = (agent.name, f"{root}/{rel}")
                    state = self._files.get(key)
                    if state is None:
                        if len(self._files) >= MAX_FILES:
                            continue
                        state = self._files[key] = _File()
                    if st.st_size > state.offset:
                        hits += self._read(root, rel, state, agent, now)
        fresh = []
        for hit in hits:
            if hit.seen_at > self.last_met.get(hit.key, hit.seen_at - timedelta(seconds=1)):
                self.last_met[hit.key] = hit.seen_at
            if hit.key not in self._seen:
                self._seen.add(hit.key)
                fresh.append(hit)
        return fresh

    def _read(self, root: Path, rel: str, state: _File, agent: Agent, now: datetime) -> list[LimitHit]:
        fd = open_under(root, rel)
        if fd is None:
            return []
        try:
            data = _pread(fd, MAX_READ_PER_PASS, state.offset)
        except OSError:
            return []
        finally:
            os.close(fd)
        end = data.rfind(b"\n")
        if end < 0:
            if len(data) >= MAX_LINE_BYTES:
                state.offset += len(data)
            return []
        state.offset += end + 1
        thread = _CODEX_ROLLOUT.search(rel)
        hits = []
        for line in data[:end].split(b"\n"):
            if len(line) > MAX_LINE_BYTES or not line.strip():
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if not isinstance(record, dict):
                continue
            if _is_activity(agent, record):
                moment = _record_time(record, now)
                if moment > self.activity.get(agent.name, datetime.min.replace(tzinfo=timezone.utc)):
                    self.activity[agent.name] = moment
                continue
            if agent is CODEX:
                reset = codex_window_reset(record, now)
                if reset:
                    state.window_reset = reset
                hit = codex_hit(record, state.window_reset, thread.group(1) if thread else None, now, self.zone)
            else:
                hit = claude_hit(record, now, self.zone)
            if hit:
                hits.append(hit)
        return hits

    def went_on_since(self, agent: str, moment: datetime) -> bool:
        """Whether the agent's conversation went on (a prompt, a reply) after `moment`."""
        last = self.activity.get(agent)
        return last is not None and last > moment


# --- when the user says when -----------------------------------------------------------


def parse_when(text: str, now: Optional[datetime] = None, zone: Any = None) -> datetime:
    """
    A time the user typed, in their zone: HH:MM (today, or tomorrow when it
    has passed), +30m / +2h, now, or an ISO date and time. ValueError
    otherwise, or for one beyond RESUME_HORIZON.
    """
    now = now or _now()
    zone = zone or local_tz()
    text = (text or "").strip().lower()
    if text == "now":
        return now
    relative = re.fullmatch(r"\+(\d{1,4})\s*(m|min|h|hours?)", text)
    if relative:
        amount = int(relative.group(1))
        moment = now + (timedelta(hours=amount) if relative.group(2).startswith("h") else timedelta(minutes=amount))
    elif re.fullmatch(r"\d{1,2}[:.]\d{2}", text):
        hour, minute = (int(p) for p in re.split(r"[:.]", text))
        if hour > 23 or minute > 59:
            raise ValueError(f"{text}: not a time of day")
        local = now.astimezone(zone)
        moment = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if moment <= local:
            moment += timedelta(days=1)
        moment = moment.astimezone(timezone.utc)
    else:
        try:
            moment = datetime.fromisoformat(text.upper().replace("Z", "+00:00"))
        except ValueError as e:
            raise ValueError(f"{text!r}: say HH:MM, +30m, +2h, now, or a date and time (2026-10-20T07:30)") from e
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=zone)
        moment = moment.astimezone(timezone.utc)
    if moment > now + RESUME_HORIZON:
        raise ValueError(f"{text}: more than {RESUME_HORIZON.days} days away")
    return max(moment, now)


def local_tz() -> Any:
    """This computer's zone by its name (so a time across a change of summer time is right), else its offset now."""
    from .remote import local_zone

    return _zone(local_zone()) or datetime.now().astimezone().tzinfo


def hhmm(moment: datetime, zone: Any = None) -> str:
    """A time as the user reads it: today's as 16:52, another day's with its date."""
    local = moment.astimezone(zone) if zone else moment.astimezone()
    today = datetime.now(local.tzinfo).date()
    return local.strftime("%H:%M" if local.date() == today else "%a %d %b %H:%M")


# --- a local session's resume ---------------------------------------------------------------


@dataclass
class ResumeState:
    """What the user sees of it (sessions/<id>/resume.json, host only): the last limit, and the resume set."""

    limit: Optional[dict[str, Any]] = None
    at: Optional[str] = None  # when it resumes, UTC ISO; None: not set
    by: str = ""  # who set it: "auto" (resume.local / resume.remote), "user", or where the user was ("phone")
    auto: bool = False
    message: str = ""  # the instruction the user scheduled; empty: resume.message
    fresh: bool = False  # a new conversation (a scheduled session's first instruction), not the latest one
    status: str = "idle"  # idle | waiting (a limit, nothing set) | scheduled | resuming | resumed | failed | cancelled
    detail: str = ""
    updated: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def load_state(session_dir: Path) -> Optional[dict[str, Any]]:
    path = session_dir / RESUME_FILE
    if not path.is_file() or path.is_symlink():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_request(session_dir: Path, action: str, at: Optional[datetime] = None, by: str = "user",
                  message: str = "", fresh: bool = False) -> None:
    """
    What the Web UI, the CLI or the phone asks of a running local session
    (`schedule` at a time, `now`, `cancel`): a file its own process reads,
    whichever process runs it (the terminal's or the Web UI server's).
    `message` is the instruction the agent gets instead of resume.message
    (one the user scheduled); `fresh` starts a new conversation with it (a
    scheduled session's first instruction) instead of the latest one.
    """
    if action not in ("schedule", "now", "cancel"):
        raise ValueError(f"unknown resume action {action!r}")
    if action == "schedule" and at is None:
        raise ValueError("a time is needed")
    if len(message) > MAX_MESSAGE_CHARS:
        raise ValueError(f"the instruction is longer than {MAX_MESSAGE_CHARS} characters")
    atomic_write(session_dir / REQUEST_FILE, json.dumps({"action": action, "at": _iso(at), "by": by[:20],
                                                         "message": message.strip(), "fresh": bool(fresh)}), 0o600)


@dataclass
class Request:
    """A request taken from the file: what, when, by whom, and the instruction it carries."""

    action: str
    at: Optional[datetime]
    by: str
    message: str = ""
    fresh: bool = False


def take_request(session_dir: Path, now: Optional[datetime] = None) -> Optional[Request]:
    """The request written there, once (the file goes); None, or one that does not read, is nothing."""
    path = session_dir / REQUEST_FILE
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8")[:4 * MAX_MESSAGE_CHARS + 1024]) \
            if not path.is_symlink() else None
    except (OSError, ValueError):
        data = None
    path.unlink(missing_ok=True)
    if not isinstance(data, dict) or data.get("action") not in ("schedule", "now", "cancel"):
        return None
    now = now or _now()
    at = None
    if data["action"] == "schedule":
        try:
            at = datetime.fromisoformat(str(data.get("at")))
        except ValueError:
            return None
        if at.tzinfo is None or at > now + RESUME_HORIZON:
            return None
        at = max(at, now)
    by = re.sub(r"[^a-z-]", "", str(data.get("by") or "user"))[:20] or "user"
    message = data.get("message") if isinstance(data.get("message"), str) else ""
    return Request(data["action"], at, by, message.strip()[:MAX_MESSAGE_CHARS], data.get("fresh") is True)


class LimitWatch:
    """
    A local session's watch (Session._start_limits): the limits its agents
    reach, the user's answers, and the resume, in a thread of the session's
    host process. What it says goes through `on_alert` (the session's alert
    queue: terminal, Web UI, VS Code, the mobile device).
    """

    def __init__(self, session: Any, on_alert: Callable[[Any], None], scanner: Optional[LimitScanner] = None,
                 run: Optional[Callable[..., Any]] = None):
        self.session = session
        self.on_alert = on_alert
        self.config = session.config.resume
        self.scanner = scanner or LimitScanner(session.chat_sources(), zone=datetime.now().astimezone().tzinfo)
        self.run = run
        self.state = ResumeState(auto=self.config.local)
        self.hit: Optional[LimitHit] = None
        self.resume_at: Optional[datetime] = None
        # The instruction the user scheduled (else resume.message), and whether it starts a new conversation.
        self.message = ""
        self.fresh = False
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_scan = 0.0

    @property
    def path(self) -> Path:
        return self.session.session_dir / RESUME_FILE

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="cactus-limits", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.wait(CHECK_SECONDS):
            try:
                self.tick()
            except Exception as e:  # never let it take the session down
                print(f"\nResume: this check could not run ({e!r}); the next one will.")

    def tick(self, now: Optional[datetime] = None, scan: Optional[bool] = None) -> None:
        now = now or _now()
        if scan or (scan is None and time.monotonic() - self._last_scan >= SCAN_SECONDS):
            self._last_scan = time.monotonic()
            for hit in self.scanner.update(now):
                self.on_hit(hit, now)
        request = take_request(self.session.session_dir, now)
        if request:
            if request.action == "cancel":
                self.cancel(request.by)
            else:
                self.schedule(request.at if request.action == "schedule" else now, request.by,
                              message=request.message, fresh=request.fresh)
        with self._lock:
            due = self.resume_at is not None and now >= self.resume_at
            hit = self.hit
        # Only the limit's resume is moot once the conversation went on: an instruction the user set is still wanted.
        if self.resume_at and hit and not self.message \
                and self.scanner.went_on_since(hit.agent, self.scanner.last_met.get(hit.key, hit.seen_at)):
            self.cancel("activity", detail="the conversation went on in the editor before the resume")
            return
        if due:
            self.resume()

    def on_hit(self, hit: LimitHit, now: Optional[datetime] = None) -> None:
        from .notify import Notification

        now = now or _now()
        agent = _title(hit.agent)
        reset = f"Resets at {hhmm(hit.resets_at)}" if hit.resets_at else "It did not say when it resets"
        with self._lock:
            self.hit = hit
            self.state.limit = hit.to_dict()
        reasons = [f"{reset} ({hit.kind} limit)." if hit.resets_at else f"{reset}.",
                   f"The agent said: {hit.text}" if hit.text else ""]
        if self.config.local:
            at = hit.resume_at(now)
            self.schedule(at, "auto", announce=False)
            reasons.append(f"It resumes by itself at {hhmm(at)} (resume.local): cancel or move it in the session's "
                           f"details.")
            actions = ["resume-cancel", "resume-at"]
        else:
            with self._lock:
                self.state.status, self.state.detail = "waiting", ""
            self._write(now)
            reasons.append(f"Resume it at {hhmm(hit.resume_at(now))}? Answer in the Web UI, in VS Code, here on the "
                           f"terminal, or with resume.local: true it resumes by itself.")
            actions = ["resume", "resume-at"]
        self._tell(Notification(session_id=self.session.session_id, severity="medium", kind="limit",
                                title=f"{agent} reached its usage limit", reasons=[r for r in reasons if r],
                                workspace=self.session.workspace_path, actions=actions,
                                details={"resume_at": _iso(hit.resume_at(now)), "resets_at": _iso(hit.resets_at),
                                         "agent": hit.agent}))

    def _tell(self, notification: Any) -> None:
        """Published for the Web UI, VS Code and the mobile device, and queued for the terminal."""
        from .notify import publish

        publish(notification, self.session.layout.notifications)
        self.on_alert(notification)

    def schedule(self, at: datetime, by: str, announce: bool = True, message: str = "", fresh: bool = False) -> None:
        with self._lock:
            self.resume_at, self.message, self.fresh = at, message, fresh
            self.state.at, self.state.by, self.state.status, self.state.detail = _iso(at), by, "scheduled", ""
            self.state.message, self.state.fresh = message, fresh
        self._write()
        if announce:
            what = "gets the scheduled instruction" if message else "resumes"
            print(f"\nResume: the agent {what} at {hhmm(at)} ({by}).")

    def cancel(self, by: str, detail: str = "") -> None:
        with self._lock:
            if self.resume_at is None and self.state.status != "waiting":
                return
            self.resume_at, self.message, self.fresh = None, "", False
            self.state.at, self.state.by, self.state.status = None, by, "cancelled"
            self.state.message, self.state.fresh = "", False
            self.state.detail = detail or f"cancelled ({by})"
        self._write()
        print(f"\nResume: {self.state.detail}.")

    def resume(self) -> None:
        """
        The agent's CLI in the session's container: in the conversation the
        limit stopped (or the folder's latest), with resume.message or the
        instruction the user scheduled; a scheduled session's first
        instruction in a new conversation, once its container is up.
        """
        from .devcontainer import find_container_by_workspace
        from .notify import Notification
        from .remotehost import agent_command, run_turn

        with self._lock:
            self.resume_at = None
            fresh, scheduled = self.fresh, self.message
            hit = None if fresh else self.hit
            self.message, self.fresh = "", False
            self.state.status, self.state.detail = "resuming", ""
        self._write()
        agent = hit.agent if hit else (self.session.agents[0].name if self.session.agents else
                                       own_cli(self.session))
        # Labelled by the workspace (with git.clone the folder it opens is the session's clone).
        container = find_container_by_workspace(self.session.workspace_path)
        deadline = time.monotonic() + CONTAINER_WAIT
        while fresh and not container and time.monotonic() < deadline and not self._stop.wait(10):
            container = find_container_by_workspace(self.session.workspace_path)
        if not container or agent not in _CLI_SEARCH:
            self._ended(False, "the session's container is not running" if not container else
                        f"{agent or 'this AI'} cannot be resumed by cactus")
            return
        binary = agent_binary(container, agent, self.run)
        if binary is None:
            self._ended(False, f"{_title(agent)} is not in the container: install it there and sign in, then set "
                               f"the resume again" if agent in ("kiro", "cursor") else
                        f"{_title(agent)}'s CLI is not in the container: set agent_cli: true, or open the "
                        f"session's editor once (its extension brings one)")
            return
        message = scheduled or self.config.message or DEFAULT_MESSAGE
        permissions = "all" if self.config.permissions == "all" else "edits"
        # Kiro's CLI resumes the folder's latest conversation by itself; Cursor's, with --continue below.
        thread = (hit.thread_id if hit else None) or ("last" if agent == "kiro" and not fresh else None)
        command = agent_command(agent, container, f"/workspaces/{Path(self.session.folder).name}", thread,
                                permissions, self.session.config.models.get(agent))
        command[command.index(container) + 1] = binary
        if fresh:
            pass  # a new conversation: the CLI's own default
        elif agent == "cursor" and not thread:
            command = command[:-1] + ["--continue", command[-1]]
        elif agent in ("claude-code", "codex") and not thread:
            # No conversation to name: the folder's latest one.
            command = command + ["--continue"] if agent == "claude-code" else command[:-1] + ["resume", "--last", "-"]
        print(f"\nResume: {_title(agent)} {'gets the scheduled instruction' if scheduled else 'resumes'} now, "
              f"in its container.")
        turn = run_turn(agent, command, message, 6 * 3600, **({"run": self.run} if self.run else {}))
        # Kiro's CLI can end a turn its limit stopped as a success, in its own words.
        again = text_hit(agent, "\n".join(p for p in (turn.reply, turn.detail) if p), thread) \
            if not turn.ok or agent == "kiro" else None
        if again:
            self._ended(False, "the limit has not reset yet")
            self.on_hit(again)
            return
        self._ended(turn.ok, "" if turn.ok else (turn.detail or "the turn ended with a problem")[:300])
        title = (f"{_title(agent)} ran the scheduled instruction" if scheduled
                 else f"{_title(agent)} resumed" + (" after its usage limit" if hit else ""))
        self._tell(Notification(session_id=self.session.session_id, severity="info", kind="resume",
                                title=title,
                                reasons=["It finished the turn: open its conversation in the editor to see it."
                                         if agent not in ("kiro", "cursor") else
                                         "It finished the turn: its CLI's conversation goes on with it (--resume)."
                                         if turn.ok else f"The resumed turn ended with a problem: "
                                                         f"{_clean(turn.detail)}"],
                                workspace=self.session.workspace_path))

    def _ended(self, ok: bool, detail: str) -> None:
        with self._lock:
            self.state.status, self.state.detail = ("resumed" if ok else "failed"), detail
        self._write()

    def _write(self, now: Optional[datetime] = None) -> None:
        with self._lock:
            self.state.updated = _iso(now or _now()) or ""
            data = json.dumps(self.state.to_dict(), indent=2)
        try:
            atomic_write(self.path, data, 0o600)
        except OSError:
            pass


# Where an agent's CLI is in a local session's container: on the PATH with agent_cli, else the one its editor
# extension brings (VS Code's, Cursor's or Kiro's server, attached by Dev Containers or SSH; the newest version). A fixed script: nothing of the session's in it.
_CLI_SEARCH = {
    "claude-code": ("command -v claude || ls -d $HOME/.vscode-server/extensions/anthropic.claude-code-*/resources/"
                    "native-binary/claude $HOME/.cursor-server/extensions/anthropic.claude-code-*/resources/"
                    "native-binary/claude $HOME/.kiro-server/extensions/anthropic.claude-code-*/resources/"
                    "native-binary/claude 2>/dev/null | sort -V | tail -n 1"),
    "codex": ("command -v codex || ls -d $HOME/.vscode-server/extensions/openai.chatgpt-*/bin/linux-*/codex "
              "$HOME/.cursor-server/extensions/openai.chatgpt-*/bin/linux-*/codex "
              "$HOME/.kiro-server/extensions/openai.chatgpt-*/bin/linux-*/codex 2>/dev/null | sort -V | tail -n 1"),
    # The editors' own CLIs, where their install scripts put them, used in the container's terminal.
    "kiro": "command -v kiro-cli || ls -d $HOME/.local/bin/kiro-cli 2>/dev/null",
    "cursor": "command -v cursor-agent || command -v agent || ls -d $HOME/.local/bin/cursor-agent 2>/dev/null",
}
_CLI_PATH = re.compile(r"^/[A-Za-z0-9._/@+-]{1,400}$")


def own_cli(session: Any) -> str:
    """With no agent of cactus's, the editor's own AI as its CLI (Kiro's, Cursor's), when the session has one."""
    if session.agents:
        return ""
    editor = getattr(getattr(session, "editor", None), "key", "")
    return editor if editor in ("kiro", "cursor") else ""


def agent_binary(container: str, agent: str, run: Optional[Callable[..., Any]] = None) -> Optional[str]:
    """The agent's CLI in the container (an absolute path the container named, checked to be one), or None."""
    import subprocess

    script = _CLI_SEARCH.get(agent)
    if script is None:
        return None
    try:
        result = (run or subprocess.run)(["docker", "exec", "-u", "vscode", "-e", "HOME=/home/vscode", container,
                                          "sh", "-c", script], capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    found = (result.stdout or b"").decode("utf-8", errors="replace").strip().splitlines()
    path = found[-1].strip() if found else ""
    return path if result.returncode == 0 and _CLI_PATH.match(path) and ".." not in path.split("/") else None


def _title(agent: str) -> str:
    return {"claude-code": "Claude Code", "codex": "Codex", "kiro": "Kiro's CLI", "cursor": "Cursor's CLI"}.get(agent, agent)
