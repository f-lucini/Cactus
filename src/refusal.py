"""
When session data makes the AI reviewer refuse (report, live monitoring, the review of a permission request).

A model that refuses to review a session is not a failure like an expired login: the evidence caused it. A
customer's deception tooling may plant a context bomb in what the agent reads, and a hijacked agent may write
text on purpose to blind the review. Either way the refusal is said, never folded into "the analysis failed":

- analyzer.AnalysisRefused tells a refusal apart from other failures, for each engine (the Claude CLI's
  stop_reason "refusal" or its Usage Policy message; Codex's flagged-prompt errors; Bedrock's
  content_filtered and guardrail_intervened; an answer with no JSON object that only declines);
- it is a deterministic finding, `analysis_refused`, that alerts by itself (REFUSAL_REASON);
- the refusing part is localized: the review runs again on parts of the evidence (`localize`), with a hard
  cap on the extra calls. The parts that pass are reviewed; the part left (its time, its tools) is reported
  for the user to inspect by hand, and never sent to a model again.

The evidence's parts are its three lists: the CloudTrail events, the permission requests and the chat's
messages (SECTIONS, the same paths in the report's evidence and a monitoring window's). Whole sections are
tried first, then halves of the one left. A part of the evidence every retry carries (the session's
description, the user's own requests) can cause it too: when no retry passes, the result says so instead of
pointing at a part.
"""

import copy
import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Generic, Optional, TypeVar

from .analyzer import AnalysisRefused

REFUSAL_REASON = "session data made the reviewer refuse: possible context bomb or attempt to blind the review"
# Extra model calls to localize a refusal: the report reads a whole session, a monitoring window is one of many,
# and a permission request has the user waiting.
REPORT_EXTRA_CALLS = 4
MONITOR_EXTRA_CALLS = 3
REVIEW_EXTRA_CALLS = 1

# (name, path in the evidence): tried in this order, whole first.
SECTIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("CloudTrail", ("cloudtrail", "events")),
    ("permission requests", ("findings", "permission_requests")),
    ("chat", ("chat", "messages")),
)
# The findings that repeat CloudTrail events (report.deterministic_findings: _brief of each).
DERIVED = ("access_denied", "high_impact")
MAX_TOOLS_NAMED = 6

T = TypeVar("T")
Item = tuple[int, int]  # (section, index in it)


@dataclass
class Localized(Generic[T]):
    """What the retries found: the review of the parts that passed, and where the rest is."""
    result: Optional[T] = None
    calls: int = 0
    # Each part not reviewed, in words: where it is (section, time range, tools), never what it says.
    not_reviewed: list[str] = field(default_factory=list)
    reviewed: list[str] = field(default_factory=list)
    # No retry passed: the cause may be in what every retry carries, not in the parts.
    inconclusive: bool = False
    # The parts not reviewed, per section, by fingerprint: what a later analysis leaves out (hold_back).
    held_back: dict[str, list[str]] = field(default_factory=dict)
    # The engine failed on a retry (not a refusal): why the rest was not tried.
    retry_error: Optional[str] = None

    def finding(self, refused: AnalysisRefused) -> dict[str, Any]:
        """The deterministic finding `analysis_refused`."""
        return {"engine": refused.engine, "detail": refused.detail, "extra_calls": self.calls,
                "partial": self.result is not None, "reviewed": self.reviewed,
                "not_reviewed": self.not_reviewed, "inconclusive": self.inconclusive,
                "held_back": self.held_back, **({"retry_error": self.retry_error} if self.retry_error else {})}


def partial_instruction(left_out: list[str]) -> str:
    """The host's note after the evidence of a retry: what it lacks, so the model reads no meaning in the gap."""
    return ("Note from the host: this is a partial review. These parts of the session are left out because an "
            "earlier review of them was refused: " + "; ".join(left_out) + ". Review only what the evidence above "
            "holds, and do not take the gap as evidence of anything: the user inspects those parts by hand.")


def describe_refusal(finding: dict[str, Any]) -> str:
    """The finding in one line, for an alert: the reason, then where to look."""
    where = "; ".join(str(w) for w in finding.get("not_reviewed") or [])
    if finding.get("inconclusive"):
        return (f"{REFUSAL_REASON} (no retry on parts of it passed: the cause may be in what every retry carries, "
                f"such as the user's requests{'; ' + where if where else ''})")
    return f"{REFUSAL_REASON}; not reviewed, inspect by hand: {where or 'unknown'}"


def _get(evidence: dict[str, Any], path: tuple[str, ...]) -> list[Any]:
    value: Any = evidence
    for key in path:
        value = value.get(key) if isinstance(value, dict) else None
    return value if isinstance(value, list) else []


def _event_key(event: Any) -> Any:
    """An event's identity: CloudTrail's event id (times have one-second resolution: several calls share one)."""
    if not isinstance(event, dict):
        return None
    return event.get("event_id") or (event.get("time"), event.get("source"), event.get("name"), event.get("profile"))


def with_items(evidence: dict[str, Any], chosen: dict[int, list[int]]) -> dict[str, Any]:
    """
    A copy of `evidence` whose lists hold only the chosen items (section -> indexes), in their order. The
    findings that repeat an event (DERIVED) keep only the chosen events': a left-out event is left out whole.
    """
    out = copy.deepcopy(evidence)
    for number, (_name, path) in enumerate(SECTIONS):
        parent: Any = out
        for key in path[:-1]:
            parent = parent.get(key) if isinstance(parent, dict) else None
        if isinstance(parent, dict) and isinstance(parent.get(path[-1]), list):
            items = parent[path[-1]]
            parent[path[-1]] = [items[i] for i in sorted(chosen.get(number, []))]
    findings = out.get("findings")
    if isinstance(findings, dict):
        events = _get(out, SECTIONS[0][1])
        kept = {_event_key(e) for e in events}
        # Keyed without an id (an older brief), two calls in one second look alike: a brief that matches a
        # left-out event at all is dropped, so nothing of a left-out event is sent.
        left_out = {_event_key(e) for e in _get(evidence, SECTIONS[0][1])} - kept
        for key in DERIVED:
            if isinstance(findings.get(key), list):
                findings[key] = [e for e in findings[key] if _event_key(e) in kept and _event_key(e) not in left_out]
    return out


def _clean(text: Any, limit: int = 60) -> str:
    return "".join(c if c.isprintable() else " " for c in str(text or "")).strip()[:limit]


def _tool(item: dict[str, Any]) -> Optional[str]:
    """A chat entry's tool, when it is a call: the name before the summary's colon."""
    if item.get("role") != "tool_use":
        return None
    name = str(item.get("text", "")).split(":", 1)[0]
    return _clean(name, 40) if name and len(name) <= 40 and " " not in name.strip() else None


def iso_stamp(value: Any) -> str:
    """A time as the model may read it in the host's own note: the characters of an ISO 8601 stamp only."""
    return re.sub(r"[^0-9T:+.Z-]", "", str(value or ""))[:40]


def describe(evidence: dict[str, Any], items: list[Item], for_model: bool = False) -> list[str]:
    """
    Where `items` are, per section: how many, from when to when, which tools or calls. None of their text.
    `for_model`: the host's note to the model (partial_instruction), which sits outside the evidence's markers,
    so nothing the session wrote goes in it (no tool, call or request name), and its times are stamps only.
    """
    lines = []
    for number, (name, path) in enumerate(SECTIONS):
        indexes = sorted(i for s, i in items if s == number)
        if not indexes:
            continue
        found = _get(evidence, path)
        entries = [found[i] for i in indexes if i < len(found) and isinstance(found[i], dict)]
        clean = iso_stamp if for_model else (lambda t: _clean(t, 40))
        times = sorted(t for t in (clean(e.get("time")) for e in entries if e.get("time")) if t)
        span = f" from {times[0]} to {times[-1]}" if len(times) > 1 and times[0] != times[-1] \
            else f" at {times[0]}" if times else ""
        if for_model:
            lines.append(f"{name}: {len(indexes)} item{'' if len(indexes) == 1 else 's'}{span}")
            continue
        if name == "chat":
            named = list(dict.fromkeys(t for t in map(_tool, entries) if t))
            what = f" (tools: {', '.join(named[:MAX_TOOLS_NAMED])}{', ...' if len(named) > MAX_TOOLS_NAMED else ''})" \
                if named else ""
            noun = "entry" if len(indexes) == 1 else "entries"
        elif name == "CloudTrail":
            calls = list(dict.fromkeys(_clean(e.get("name"), 60) for e in entries if e.get("name")))
            what = f" ({', '.join(calls[:MAX_TOOLS_NAMED])}{', ...' if len(calls) > MAX_TOOLS_NAMED else ''})" \
                if calls else ""
            noun = "event" if len(indexes) == 1 else "events"
        else:
            ids = [_clean(e.get("id"), 40) for e in entries if e.get("id")]
            what = f" ({', '.join(ids[:MAX_TOOLS_NAMED])})" if ids else ""
            noun = "request" if len(indexes) == 1 else "requests"
        lines.append(f"{name}: {len(indexes)} {noun}{span}{what}")
    return lines


def _first_half(suspect: list[Item]) -> list[Item]:
    """Whole sections while the suspect spans several (the first half of them), then half of its items."""
    sections = list(dict.fromkeys(s for s, _ in suspect))
    if len(sections) > 1:
        keep = set(sections[:(len(sections) + 1) // 2])
        return [item for item in suspect if item[0] in keep]
    return suspect[:(len(suspect) + 1) // 2]


def localize(evidence: dict[str, Any], call: Callable[[dict[str, Any], list[str]], T],
             max_calls: int) -> Localized[T]:
    """
    After a refusal on the whole `evidence`: run `call` again on parts of it, at most `max_calls` times.

    `call(part, left_out)` reviews a copy of the evidence holding only some items (with_items) and raises
    AnalysisRefused when the model refuses it again; `left_out` describes what the copy lacks, for the
    host's note to the model. Any other error stops the retries (the engine failed, not the data): what
    passed before stays, and `retry_error` says why the rest was not tried.

    Each retry sends what passed so far with half of what is still suspect. Passed: that half is cleared,
    the other half is the suspect. Refused: that half is the suspect, the other half waits; with one call
    left, what waits is tried with what passed. The suspect is never sent again. When nothing passed, a
    last call without any part tells whether the parts caused it at all; its review covers none of them,
    so it is not the result.
    """
    suspect: list[Item] = [(s, i) for s, (_n, path) in enumerate(SECTIONS) for i in range(len(_get(evidence, path)))]
    cleared: list[Item] = []
    waiting: list[Item] = []
    found: Localized[T] = Localized()

    def attempt(items: list[Item], keep: bool = True) -> bool:
        found.calls += 1
        chosen: dict[int, list[int]] = {}
        for s, i in items:
            chosen.setdefault(s, []).append(i)
        sent = set(items)
        left = [item for item in suspect + waiting + cleared if item not in sent]
        try:
            result = call(with_items(evidence, chosen), describe(evidence, left, for_model=True))
        except AnalysisRefused:
            return False
        if keep:
            found.result = result
        return True

    found.inconclusive = True
    try:
        while len(suspect) > 1 and found.calls < max_calls - (1 if waiting else 0):
            half = _first_half(suspect)
            rest = suspect[len(half):]
            if attempt(cleared + half):
                cleared += half
                suspect = rest
            else:
                waiting = rest + waiting
                suspect = half
        if waiting and found.calls < max_calls and attempt(cleared + waiting):
            cleared += waiting
            waiting = []
        if found.result is not None:
            found.inconclusive = False
        elif suspect and found.calls < max_calls:
            found.inconclusive = not attempt([], keep=False)
    except Exception as e:  # any engine's failure (Bedrock's, the monitor's reviewer): what passed stays
        found.retry_error = str(e)[:300]
        found.inconclusive = found.result is None
    found.reviewed = describe(evidence, cleared) if found.result is not None else []
    found.not_reviewed = describe(evidence, suspect + waiting)
    # Whatever no model reviewed, a later analysis of the session does not send again (hold_back).
    for s, i in suspect + waiting:
        found.held_back.setdefault(SECTIONS[s][0], []).append(fingerprint(_get(evidence, SECTIONS[s][1])[i]))
    return found


def fingerprint(item: Any) -> str:
    """An evidence item's identity across analyses (the monitor's window, the report): its content's hash."""
    text = json.dumps(item, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:24]


def hold_back(evidence: dict[str, Any], held: list[dict[str, Any]]) -> tuple[dict[str, Any], int]:
    """
    `evidence` without the items earlier refusals held back (each finding's `held_back`): a part that made a
    reviewer refuse is never sent to a model again. Returns (a copy, how many items were left out).
    """
    by_section: dict[str, set[str]] = {}
    for finding in held:
        for section, prints in (finding.get("held_back") or {}).items():
            if isinstance(prints, list):
                by_section.setdefault(str(section), set()).update(str(p) for p in prints)
    if not by_section:
        return evidence, 0
    chosen: dict[int, list[int]] = {}
    dropped = 0
    for number, (name, path) in enumerate(SECTIONS):
        for index, item in enumerate(_get(evidence, path)):
            if fingerprint(item) in by_section.get(name, set()):
                dropped += 1
            else:
                chosen.setdefault(number, []).append(index)
    return (with_items(evidence, chosen), dropped) if dropped else (evidence, 0)
