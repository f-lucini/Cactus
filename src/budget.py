"""
A budget per session: the agents' tokens and the AWS spend (`budget:`).

Both limits are indicative. Neither is a quota the agent cannot pass: the host
counts, tells the user when a session goes over, and (with `budget.enforce`,
off by default) acts for them: a session over its token budget is stopped,
one over its AWS budget loses its AWS credentials (Session.revoke_credentials:
the container keeps running). The tool warns; the user decides, unless they
chose beforehand to let it act.

Tokens are counted on the host, with no model call, from the journal's copy
of the agents' transcripts (journal.py), which the container cannot rewrite:

- Claude Code writes each response's `usage` on its assistant lines (one
  line per content block, the same message id): the last line of each
  message counts. Input, cache writes and output are counted; cache reads
  (the conversation read again from the prompt cache at every turn, billed at
  a tenth of the input price) are shown but not counted, or a long session
  would be over any budget on them alone.
- Codex writes `token_count` events with the thread's running total: the
  session's use is the last total minus what the thread had used before its
  first event of this session (a resumed conversation carries its past).
  Cached input is shown apart the same way.

The editor's own AI (Cursor's, Kiro's) records no usage: it is not counted.

The AWS spend has no such record: CloudTrail says what was called, not what
it cost. So it is estimated by the live monitor's model (monitor.py), in the
same call that reviews each window, with no extra call: for each window, what
its calls cost once (requests, data) and how much they change the hourly cost
of what runs (instances started, a cluster created: positive; stopped or
deleted: negative). The host adds it up: the one-off costs, plus the hourly
rate integrated over the time since each window. Hence the AWS budget needs
`analysis.monitor_minutes`, and a window without AWS activity costs no model
call, like the monitor's own.

The check runs every CHECK_SECONDS in a thread of the session's host process;
what it found is kept in `sessions/<id>/budget.json` (host only) for the UI,
and, with `ask_access`, in `cactus-budget.txt` in the agent's managed
directory (read-only in the container), so the agent can see what is left.
"""

import json
import os
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from .agents import CODEX, Agent
from .credentials import atomic_write
from .journal import _pread, open_under, walk_files
from .notify import Notification, publish
from .pricing import Ledger, PriceBook

BUDGET_FILE = "budget.json"
# In the managed directory the context is mounted as (read-only in the container).
AGENT_FILE = "cactus-budget.txt"
CHECK_SECONDS = 60
MAX_READ_PER_PASS = 8 * 1024 * 1024
MAX_LINE_BYTES = 4 * 1024 * 1024
MAX_FILES = 2000

# What the monitor's model may say about a window: sanity bounds, not prices.
MAX_WINDOW_ONE_TIME_USD = 100_000.0
MAX_WINDOW_HOURLY_USD = 10_000.0
MAX_BASIS_CHARS = 300

TOKENS = "agent_tokens"
AWS = "aws_usd"


# --- tokens -----------------------------------------------------------------


@dataclass
class _File:
    """How far one transcript copy has been read, and what it has said so far."""

    offset: int = 0
    # Claude Code: message id -> (counted, cache reads), the last line of each message winning.
    messages: dict[str, tuple[int, int]] = field(default_factory=dict)
    # Codex: the thread's total before this session, and its latest total.
    base: Optional[tuple[int, int]] = None
    last: tuple[int, int] = (0, 0)

    def usage(self) -> tuple[int, int]:
        if self.base is not None:
            return max(0, self.last[0] - self.base[0]), max(0, self.last[1] - self.base[1])
        return sum(c for c, _ in self.messages.values()), sum(r for _, r in self.messages.values())


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def claude_usage(record: dict[str, Any]) -> Optional[tuple[str, int, int]]:
    """(message id, tokens counted, cache reads) of a Claude Code assistant line, or None."""
    if record.get("type") != "assistant":
        return None
    message = record.get("message")
    usage = message.get("usage") if isinstance(message, dict) else None
    if not isinstance(usage, dict):
        return None
    key = message.get("id") or record.get("requestId") or record.get("uuid")
    if not isinstance(key, str) or not key:
        return None
    counted = (_int(usage.get("input_tokens")) + _int(usage.get("cache_creation_input_tokens"))
               + _int(usage.get("output_tokens")))
    return key, counted, _int(usage.get("cache_read_input_tokens"))


def codex_usage(record: dict[str, Any]) -> Optional[tuple[tuple[int, int], tuple[int, int]]]:
    """
    (thread total, this call's usage) of a Codex `token_count` event, each as
    (tokens counted, cached input), or None. Codex's input includes the
    cached part and its output the reasoning, so input - cached + output.
    """
    payload = record.get("payload")
    if record.get("type") != "event_msg" or not isinstance(payload, dict) or payload.get("type") != "token_count":
        return None
    info = payload.get("info")
    if not isinstance(info, dict) or not isinstance(info.get("total_token_usage"), dict):
        return None

    def counted(usage: Any) -> tuple[int, int]:
        if not isinstance(usage, dict):
            return 0, 0
        cached = _int(usage.get("cached_input_tokens"))
        return max(0, _int(usage.get("input_tokens")) - cached) + _int(usage.get("output_tokens")), cached

    return counted(info["total_token_usage"]), counted(info.get("last_token_usage"))


class TokenCounter:
    """
    The session's tokens so far, from the journal's transcript copies, read
    incrementally: each pass reads only what was appended since the last.
    """

    def __init__(self, sources: Sequence[tuple[Path, Agent]]):
        self.sources = list(sources)
        self._files: dict[tuple[str, str], _File] = {}

    def update(self) -> dict[str, Any]:
        """Read what is new; {used, cache_read, by_agent} with every agent's tokens so far."""
        by_agent: dict[str, int] = {}
        cache_read = 0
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
                        self._read(root, rel, state, agent)
            for (name, _), state in self._files.items():
                if name == agent.name:
                    used, cached = state.usage()
                    by_agent[name] = by_agent.get(name, 0) + used
                    cache_read += cached
        return {"used": sum(by_agent.values()), "cache_read": cache_read, "by_agent": by_agent}

    def _read(self, root: Path, rel: str, state: _File, agent: Agent) -> None:
        fd = open_under(root, rel)
        if fd is None:
            return
        try:
            data = _pread(fd, MAX_READ_PER_PASS, state.offset)
        except OSError:
            return
        finally:
            os.close(fd)
        end = data.rfind(b"\n")
        if end < 0:
            if len(data) >= MAX_LINE_BYTES:  # one line too long to be a usage record: skip it
                state.offset += len(data)
            return
        state.offset += end + 1
        marker = b"token_count" if agent is CODEX else b'"usage"'
        for line in data[:end].split(b"\n"):
            if marker not in line or len(line) > MAX_LINE_BYTES:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if not isinstance(record, dict):
                continue
            if agent is CODEX:
                found = codex_usage(record)
                if found:
                    total, call = found
                    if state.base is None:
                        state.base = (max(0, total[0] - call[0]), max(0, total[1] - call[1]))
                    state.last = total
            else:
                usage = claude_usage(record)
                if usage:
                    state.messages[usage[0]] = (usage[1], usage[2])


# --- AWS spend --------------------------------------------------------------


def validate_cost(cost: Any) -> None:
    """The `aws_cost` object of a monitor review (the monitor's schema with a budget)."""
    from .analyzer import AnalysisError

    if not isinstance(cost, dict) or set(cost) != {"one_time_usd", "hourly_usd", "basis"}:
        raise AnalysisError("aws_cost must be an object with one_time_usd, hourly_usd and basis")
    for key in ("one_time_usd", "hourly_usd"):
        if isinstance(cost[key], bool) or not isinstance(cost[key], (int, float)):
            raise AnalysisError(f"aws_cost.{key} must be a number")
    if not isinstance(cost["basis"], str):
        raise AnalysisError("aws_cost.basis must be a string")


@dataclass
class WindowCost:
    """What one monitored window's AWS calls cost, as the model estimated it."""

    end: datetime
    one_time: float
    hourly: float
    basis: str = ""

    @classmethod
    def from_review(cls, end: datetime, cost: dict[str, Any]) -> "WindowCost":
        clip = lambda value, bound: max(-bound, min(bound, float(value)))  # noqa: E731
        return cls(end=end, one_time=max(0.0, clip(cost["one_time_usd"], MAX_WINDOW_ONE_TIME_USD)),
                   hourly=clip(cost["hourly_usd"], MAX_WINDOW_HOURLY_USD),
                   basis="".join(c if c.isprintable() else " " for c in cost["basis"])[:MAX_BASIS_CHARS])


def aws_estimate(windows: Sequence[WindowCost], now: datetime) -> tuple[float, float]:
    """
    (dollars so far, dollars per hour now): the one-off costs, plus the hourly
    rate each window left running from its end on (never below zero).
    """
    total, rate, since = 0.0, 0.0, None
    for window in sorted(windows, key=lambda w: w.end):
        if since is not None:
            total += rate * max(0.0, (window.end - since).total_seconds()) / 3600
        total += window.one_time
        rate = max(0.0, rate + window.hourly)
        since = window.end
    if since is not None:
        total += rate * max(0.0, (now - since).total_seconds()) / 3600
    return total, rate


# --- the watch --------------------------------------------------------------


def _event_time(event: dict[str, Any]) -> datetime:
    try:
        when = datetime.fromisoformat(str(event.get("time")))
    except ValueError:
        return datetime.now(timezone.utc)
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def load_usage(session_dir: Path) -> Optional[dict[str, Any]]:
    """A session's budget.json (written by the host), or None."""
    path = session_dir / BUDGET_FILE
    if not path.is_file() or path.is_symlink():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def format_tokens(value: float) -> str:
    """1234567 -> 1.23M: the unit the budget is given in, readable."""
    for unit, size in (("B", 1e9), ("M", 1e6), ("k", 1e3)):
        if value >= size:
            return f"{value / size:.3g}{unit}"
    return str(int(value))


def context_lines(budget: Any, agents: Sequence[Agent], monitor_minutes: int, aws: bool) -> list[str]:
    """What the agent's managed instructions say about the budget; [] without one."""
    tokens = budget.agent_tokens
    usd = budget.aws_usd if aws and monitor_minutes else None
    if tokens is None and usd is None:
        return []
    lines = ["## Budget", ""]
    if tokens is not None:
        what = "the session is stopped" if budget.enforce else "the user is alerted and may stop the session"
        lines.append(f"- Agent tokens: **{format_tokens(tokens)}** for this session (input, cache writes and "
                     f"output of every model call; cache reads are not counted). The host counts them every "
                     f"{CHECK_SECONDS // 60} minute from the recorded transcript; over the budget, {what}.")
    if usd is not None:
        what = ("the session's AWS credentials are revoked" if budget.enforce
                else "the user is alerted and may revoke the session's AWS credentials")
        lines.append(f"- AWS spend: **${usd:,.2f}** for this session, estimated every {monitor_minutes} minutes "
                     f"from the AWS calls in CloudTrail (what they cost once, and what the resources they start "
                     f"cost per hour while they run); over the budget, {what}. The estimate is approximate and "
                     f"misses costs CloudTrail does not show (data transfer, storage, per-request use): keep the "
                     f"real spend well within it.")
    # Without AWS access there are no AWS resources to start: not a word on them.
    resources = (", and do not start or leave running AWS resources the task does not need (stop or delete "
                 "what you created for a test once it is done)") if aws else ""
    lines += [
        "- Stay within it: prefer small, cheap steps, avoid re-reading large files or outputs you already "
        f"have{resources}. If the task cannot be done within the budget, say so to the user before going over.",
    ]
    places = sorted({f"`{agent.managed_dir}/{AGENT_FILE}`" for agent in agents})
    if places:
        lines.append(f"- What has been used so far is in {' or '.join(places)}, updated at each check.")
    return lines + [""]


class BudgetWatch:
    """One session's budget: its thread, the monitor's cost estimates, what was said and done."""

    def __init__(self, session: Any, on_alert: Callable[[Notification], None],
                 counter: Optional[TokenCounter] = None, book: Optional[PriceBook] = None):
        """
        Args:
            session: the Session (config, layout, ids, chat_sources,
                revoke_credentials, request_stop).
            on_alert: called with each alert, from the watch's thread.
            counter: the token counter; the session's journal by default.
            book: where resource prices come from (pricing.py); the Price
                List API on `budget.pricing_profile`, then the session's own
                profiles, by default.
        """
        self.session = session
        self.budget = session.config.budget
        self.on_alert = on_alert
        self.counter = counter or TokenCounter(session.chat_sources())
        analysis = session.config.analysis
        # The AWS spend is only known from the monitor's windows.
        self.aws_checked = self.budget.aws_usd is not None and analysis.monitor and not session.config.no_aws
        self.windows: list[WindowCost] = []
        # What the host priced itself, by resource (pricing.py); the model's windows cover the rest.
        profiles = [self.budget.pricing_profile] + [s.name for s in getattr(session, "_states", [])]
        self.book = book or PriceBook([p for p in profiles if p], session.layout.base)
        self.ledger = Ledger()
        self.exceeded: dict[str, Optional[str]] = {TOKENS: None, AWS: None}
        self.actions: list[str] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    @property
    def path(self) -> Path:
        return self.session.session_dir / BUDGET_FILE

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="cactus-budget", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop at the next wake-up; nothing is checked or done after this but `final`."""
        self._stop.set()

    def final(self) -> None:
        """The session's last count, once the journal has copied everything (no alert, nothing done)."""
        try:
            self.check(act=False)
        except Exception:  # the count is a convenience at this point  # nosec B110
            pass

    def _run(self) -> None:
        while not self._stop.wait(CHECK_SECONDS):
            try:
                self.check()
            except Exception as e:  # never let the budget take the session down
                print(f"\nBudget: this check could not run ({e!r}); the next one will.")

    def add_cost(self, end: datetime, cost: dict[str, Any]) -> WindowCost:
        """A monitored window's estimate (monitor.py); checked at once."""
        window = WindowCost.from_review(end, cost)
        with self._lock:
            self.windows.append(window)
        self.check(end)
        return window

    def apply_events(self, events: Sequence[dict[str, Any]]) -> dict[str, Any]:
        """
        A window's CloudTrail events, priced by the host where it can
        (monitor.py, before the model call): what it priced, for the model to
        check, and the events it could not, for the model to estimate.
        """
        priced: list[dict[str, Any]] = []
        not_priced: list[str] = []
        for event in sorted(events, key=lambda e: str(e.get("time", ""))):
            if not event.get("billing"):
                continue
            when = _event_time(event)
            with self._lock:
                found, missing = self.ledger.apply(event, self.book, when)
            priced += found
            if missing:
                not_priced.append(str(event.get("event_id")))
        return {"priced": priced, "not_priced_event_ids": not_priced}

    def check(self, now: Optional[datetime] = None, act: bool = True) -> dict[str, Any]:
        """Count, write budget.json, and alert (and with `enforce` act) once per limit passed."""
        now = now or datetime.now(timezone.utc)
        act = act and not self._stop.is_set()  # a monitor window finishing after the stop acts on nothing
        with self._lock:
            tokens = self.counter.update()
            estimate, hourly = aws_estimate(self.windows, now)
            host_usd, host_hourly = self.ledger.cost(now)
            estimate, hourly = estimate + host_usd, hourly + host_hourly
            over = []
            if act and self.budget.agent_tokens is not None and self.exceeded[TOKENS] is None \
                    and tokens["used"] > self.budget.agent_tokens:
                self.exceeded[TOKENS] = now.isoformat(timespec="seconds")
                over.append(TOKENS)
            if act and self.aws_checked and self.exceeded[AWS] is None and estimate > self.budget.aws_usd:
                self.exceeded[AWS] = now.isoformat(timespec="seconds")
                over.append(AWS)
            usage = self._usage(now, tokens, estimate, hourly)
            usage[AWS]["priced_by_host"] = {"usd": round(host_usd, 4), "hourly": round(host_hourly, 4),
                                            "resources": self.ledger.summary(), "notes": self.book.notes[-3:]}
        for kind in over:
            self._over(kind, usage)
        if over:
            usage = {**usage, "actions": list(self.actions)}
        self._write(usage)
        return usage

    def _usage(self, now: datetime, tokens: dict[str, Any], estimate: float, hourly: float) -> dict[str, Any]:
        return {
            "updated": now.isoformat(timespec="seconds"),
            "enforce": self.budget.enforce,
            TOKENS: {"budget": self.budget.agent_tokens, **tokens},
            AWS: {"budget": self.budget.aws_usd, "checked": self.aws_checked, "estimate": round(estimate, 4),
                  "hourly": round(hourly, 4), "windows": len(self.windows),
                  "basis": [w.basis for w in self.windows if w.basis][-5:]},
            "exceeded": dict(self.exceeded),
            "actions": list(self.actions),
        }

    def _over(self, kind: str, usage: dict[str, Any]) -> None:
        """Tell the user, and with `enforce` act: tokens stop the session, AWS revokes its credentials."""
        session = self.session
        if kind == TOKENS:
            reasons = [f"The agents used {format_tokens(usage[TOKENS]['used'])} tokens, over the budget of "
                       f"{format_tokens(self.budget.agent_tokens)} (budget.agent_tokens)."]
            offered = ["stop"]
        else:
            reasons = [f"The estimated AWS spend is ${usage[AWS]['estimate']:,.2f}, over the budget of "
                       f"${self.budget.aws_usd:,.2f} (budget.aws_usd); resources now running are estimated at "
                       f"${usage[AWS]['hourly']:,.2f} per hour. An estimate from the AWS calls: check the "
                       f"billing console for the real figure."]
            offered = ["revoke", "stop"]
        done = None
        if self.budget.enforce:
            if kind == TOKENS:
                session.request_stop()
                done = "The session is being stopped (budget.enforce)."
            else:
                warnings = session.revoke_credentials()
                done = "The session's AWS credentials were revoked (budget.enforce); the container keeps running."
                reasons += [f"Warning: {w}" for w in warnings]
            self.actions.append(done)
            reasons.append(done)
            offered = ["stop"] if kind == AWS else []
        alert = Notification(session_id=session.session_id, severity="high", kind="budget",
                             title="A cactus session went over its budget", reasons=reasons,
                             report_path=str(self.path), workspace=session.workspace_path, actions=offered)
        # The user set the budget: told whatever analysis.notify says.
        publish(alert, session.layout.notifications)
        self.on_alert(alert)

    def _write(self, usage: dict[str, Any]) -> None:
        atomic_write(self.path, json.dumps(usage, indent=2), 0o600)
        if not self.session.config.ask_access:
            return
        lines = [f"cactus budget, session {self.session.session_id}, at {usage['updated']}"]
        tokens = usage[TOKENS]
        if tokens["budget"] is not None:
            lines.append(f"agent tokens: {tokens['used']:,} used of {tokens['budget']:,} "
                         f"({max(0, tokens['budget'] - tokens['used']):,} left)")
        aws = usage[AWS]
        if aws["budget"] is not None and aws["checked"]:
            lines.append(f"AWS spend (estimated): ${aws['estimate']:,.2f} of ${aws['budget']:,.2f}; "
                         f"running now: ${aws['hourly']:,.2f}/hour")
        lines += [f"over budget: {kind} since {when}" for kind, when in usage["exceeded"].items() if when]
        context_dir = self.session.layout.context_dir(self.session.session_id)
        if context_dir.is_dir():
            try:
                atomic_write(context_dir / AGENT_FILE, "\n".join(lines) + "\n", 0o600)
            except OSError:
                pass
