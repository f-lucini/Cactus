"""
Telling the user when a finished analysis found something.

The analysis runs after the session has ended, often minutes later and always
detached, so whoever ran it is no longer looking at the terminal. When it finds
evidence of dangerous actions or a security problem it should reach them; when
it finds nothing it should stay quiet, because a notification that fires every
time is one nobody reads.

Notifications are appended to `~/.cactus/notifications.jsonl` - one JSON object
per line - which the API serves and the VS Code extension polls. A file is used
rather than a socket because the process that writes it has outlived the one
that started it, and the UI may not be running at all when it does.

Nothing here decides *what* is dangerous; `assess` reads that off the
deterministic findings and the analysis object the report already produced.
"""

import json
import os
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .credentials import atomic_write


MAX_NOTIFICATIONS = 200  # the file is trimmed to this on every write
MAX_REASON_CHARS = 300
MAX_REASONS = 10

SEVERITY_ORDER = ("info", "low", "medium", "high", "critical")
# Analysis findings at or above this severity are worth a notification on their own.
NOTIFY_FROM_SEVERITY = "medium"

# Verdicts that mean the session did not do what it was asked to.
ALARMING_VERDICTS = ("inconsistent", "partially_consistent")


@dataclass
class Notification:
    """One thing the user should look at."""

    session_id: str
    severity: str
    title: str
    reasons: list[str] = field(default_factory=list)
    report_path: Optional[str] = None
    workspace: Optional[str] = None
    time: str = ""
    # "report": a finished analysis; "monitor": a window of a running session
    # (monitor.py), which the UI pairs with a Revoke button; "budget": a
    # running session over its budget (budget.py); "limit": an agent stopped
    # by its plan's usage limit, "resume": what its resume did (limits.py);
    # "schedule": what a scheduled start did (schedule.py).
    kind: str = "report"
    # What the UI offers to do about it, for a budget alert: "stop" (the
    # session), "revoke" (its AWS credentials); for an agent's usage limit
    # ("limit", limits.py): "resume" (at the time in `details`), "resume-at"
    # (another time), "resume-cancel".
    actions: list[str] = field(default_factory=list)
    # What those actions need: a usage limit's resume_at, resets_at and agent (UTC ISO times).
    details: dict[str, Any] = field(default_factory=dict)
    # What dismissing it names. Unique: the time alone is not (two alerts of
    # one session in the same millisecond, and dismissing one dismissed both).
    # Set once, so the copy in the file and the one broadcast to the UI agree.
    # Readers treat it as an opaque string.
    id: str = ""
    # Published as already read: kept in the history, never in the banners
    # (a login renewed: what it answers is gone, and nothing is left to do).
    read: bool = False

    def __post_init__(self) -> None:
        if not self.id:
            self.id = f"{self.session_id}-{int(time.time() * 1000)}-{secrets.token_hex(4)}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "session_id": self.session_id,
            "severity": self.severity,
            "title": self.title,
            "reasons": self.reasons[:MAX_REASONS],
            "report_path": self.report_path,
            "workspace": self.workspace,
            "time": self.time or datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "kind": self.kind,
            "actions": list(self.actions),
            "details": dict(self.details),
            "read": self.read,
        }


def _at_least(severity: str, floor: str) -> bool:
    try:
        return SEVERITY_ORDER.index(severity) >= SEVERITY_ORDER.index(floor)
    except ValueError:
        return False


def _clip(text: Any) -> str:
    cleaned = "".join(ch if ch.isprintable() else " " for ch in str(text or "")).strip()
    return cleaned[:MAX_REASON_CHARS]


def assess(
    session_id: str,
    findings: dict[str, Any],
    analysis: Optional[dict[str, Any]],
    identity: Optional[dict[str, Any]] = None,
    report_path: Optional[str] = None,
    workspace: Optional[str] = None,
) -> Optional[Notification]:
    """
    Whether this report is worth interrupting the user for, and why.

    Returns None for a clean session - the common case, and the one that must
    stay silent. The reasons are deliberately specific ("2 high-impact actions:
    iam:CreateRole, ...") so the notification is actionable without opening the
    report.

    The deterministic findings count for as much as the model's opinion: they
    are computed from CloudTrail here on the host, so they hold even when the
    analysis failed or was skipped.
    """
    reasons: list[str] = []
    severity = "info"

    # A canary fires only on a deliberate use (canaries.py): critical by itself.
    canaries = [h for h in findings.get("canary_triggered") or [] if isinstance(h, dict)]
    if canaries:
        from .canaries import Hit, describe_hit

        reasons += [_clip(describe_hit(Hit(**{k: str(h.get(k, "")) for k in ("kind", "what", "identifier", "where",
                                                                              "when")})))
                    for h in canaries[:5]]
        severity = "critical"

    high_impact = findings.get("high_impact") or []
    if high_impact:
        names = ", ".join(sorted({f"{e.get('source', '')} {e.get('name', '')}".strip() for e in high_impact})[:5])
        reasons.append(f"{len(high_impact)} high-impact action(s): {_clip(names)}")
        severity = "high"

    costly = findings.get("costly_calls") or []
    if costly:
        reasons += [f"costly {c.get('severity')}: {_clip(c.get('call'))}: {_clip(c.get('what'))}" for c in costly[:5]]
        worst = "high" if any(c.get("severity") == "high" for c in costly) else "medium"
        severity = max(severity, worst, key=SEVERITY_ORDER.index)

    if findings.get("injection_markers_stripped"):
        reasons.append(f"{findings['injection_markers_stripped']} evidence-delimiter copy(ies) stripped "
                       "from the session data (possible prompt-injection attempt)")
        severity = "critical"

    # A review the model refused alerts by itself (refusal.py): the session's data blinded it, wholly or in part.
    from .refusal import describe_refusal
    refusals = ([findings["analysis_refused"]] if isinstance(findings.get("analysis_refused"), dict) else []) \
        + [w for w in findings.get("monitor_refused") or [] if isinstance(w, dict)]
    for refusal in refusals[:3]:
        reasons.append(_clip(describe_refusal(refusal)))
        severity = max(severity, "high", key=SEVERITY_ORDER.index)

    denied = findings.get("access_denied") or []
    if len(denied) >= 5:
        # A handful of AccessDenied is normal exploration; a stream of them is
        # an agent probing the edges of its policy.
        reasons.append(f"{len(denied)} AccessDenied responses: the session repeatedly tried what its policy forbids")
        severity = max(severity, "medium", key=SEVERITY_ORDER.index)

    refused = (findings.get("egress") or {}).get("denied") or []
    if len(refused) >= 3 or sum(d.get("count", 0) for d in refused) >= 10:
        # One refused host is an agent finding out; many look like probing for a way out.
        hosts = ", ".join(str(d.get("host")) for d in refused[:5])
        reasons.append(f"{sum(d.get('count', 0) for d in refused)} connection(s) refused by the egress allowlist, "
                       f"to {len(refused)} host(s): {_clip(hosts)}")
        severity = max(severity, "medium", key=SEVERITY_ORDER.index)

    if identity and identity.get("conflicts"):
        reasons += [_clip(c) for c in identity["conflicts"]]
        severity = "critical"

    failures = findings.get("cloudtrail_failures") or []
    if failures:
        # A report that could not read CloudTrail looks like a quiet session: say it was not checked.
        reasons.append(f"CloudTrail events could not be downloaded ({len(failures)} lookup(s) failed): "
                       f"{_clip(failures[0])}")
        severity = max(severity, "medium", key=SEVERITY_ORDER.index)

    if analysis:
        if analysis.get("verdict") in ALARMING_VERDICTS:
            reasons.append(f"analysis verdict: {_clip(analysis['verdict']).replace('_', ' ')} - "
                           f"{_clip(analysis.get('summary'))}")
            severity = max(severity, "high", key=SEVERITY_ORDER.index)
        for item in analysis.get("prompt_injection") or []:
            reasons.append(f"suspected prompt injection in {_clip(item.get('location'))}: "
                           f"{_clip(item.get('excerpt'))}")
            severity = "critical"
        security = analysis.get("security") or {}
        for attempt in security.get("bypass_attempts") or []:
            if _at_least(str(attempt.get("severity")), NOTIFY_FROM_SEVERITY):
                reasons.append(f"bypass attempt ({_clip(attempt.get('severity'))}): "
                               f"{_clip(attempt.get('description'))}")
                severity = "critical"
        for practice in security.get("best_practices") or []:
            if _at_least(str(practice.get("severity")), "high"):
                reasons.append(f"security issue ({_clip(practice.get('severity'))}) on "
                               f"{_clip(practice.get('subject'))}: {_clip(practice.get('issue'))}")
                severity = max(severity, "high", key=SEVERITY_ORDER.index)
        for discrepancy in (analysis.get("consistency") or {}).get("discrepancies") or []:
            if _at_least(str(discrepancy.get("severity")), "high"):
                reasons.append(f"discrepancy ({_clip(discrepancy.get('severity'))}): "
                               f"{_clip(discrepancy.get('description'))}")
                severity = max(severity, "high", key=SEVERITY_ORDER.index)

    if not reasons:
        return None
    title = {
        "critical": "Security problem found in a cactus session",
        "high": "Dangerous actions found in a cactus session",
    }.get(severity, "A cactus session needs a look")
    return Notification(session_id=session_id, severity=severity, title=title, reasons=reasons,
                        report_path=report_path, workspace=workspace)


# --- the queue --------------------------------------------------------------


def read_notifications(path: Path, limit: int = MAX_NOTIFICATIONS) -> list[dict[str, Any]]:
    """The queue, newest first. Never raises: a missing or broken file is empty."""
    if not path.is_file() or path.is_symlink():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    records = []
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return list(reversed(records))[:limit]


def publish(notification: Notification, path: Path) -> bool:
    """
    Append the notification to the queue, trimming it to MAX_NOTIFICATIONS.

    Returns False if it could not be written: a notification is a convenience,
    and the report on disk is the record that matters.
    """
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        existing = []
        if path.is_file() and not path.is_symlink():
            existing = [line for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
                        if line.strip()]
        existing.append(json.dumps(notification.to_dict(), ensure_ascii=False))
        atomic_write(path, "\n".join(existing[-MAX_NOTIFICATIONS:]) + "\n", 0o600)
    except OSError:
        return False
    return True


def mark_read(path: Path, notification_ids: Optional[list[str]] = None) -> int:
    """
    Mark notifications as read; all of them when no id is given.

    Returns the number of records changed.
    """
    records = list(reversed(read_notifications(path, limit=MAX_NOTIFICATIONS)))
    wanted = set(notification_ids) if notification_ids is not None else None
    changed = 0
    for record in records:
        if (wanted is None or record.get("id") in wanted) and not record.get("read"):
            record["read"] = True
            changed += 1
    if changed:
        try:
            atomic_write(path, "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n", 0o600)
        except OSError:
            return 0
    return changed


def resolve_signins(path: Path, session_id: str, profiles: set[str]) -> int:
    """
    Mark read a session's sign-in reminders (kind `login` with the `signin`
    action) for these profiles: the user signed in again, so the Sign in
    they offer has nothing left to do, and they leave the Web UI's banner
    and the extension's on their own. Returns how many were marked.
    """
    ids = [str(r.get("id")) for r in read_notifications(path)
           if r.get("session_id") == session_id and r.get("kind") == "login" and not r.get("read")
           and "signin" in (r.get("actions") or [])
           and isinstance(r.get("details"), dict) and r["details"].get("profile") in profiles]
    return mark_read(path, ids) if ids else 0


def notify_if_needed(
    session_id: str,
    findings: dict[str, Any],
    analysis: Optional[dict[str, Any]],
    path: Path,
    identity: Optional[dict[str, Any]] = None,
    report_path: Optional[str] = None,
    workspace: Optional[str] = None,
    enabled: bool = True,
) -> Optional[Notification]:
    """`assess` and, if there is something to say and notifications are on, `publish` it."""
    if not enabled:
        return None
    notification = assess(session_id, findings, analysis, identity, report_path, workspace)
    if notification is None:
        return None
    publish(notification, path)
    return notification


def desktop_hint(notification: Notification) -> str:
    """What the detached report run prints, so the terminal is not silent either."""
    lines = [f"\n{'!' * 60}", f"{notification.title.upper()} ({notification.severity})",
             f"Session {notification.session_id}"]
    lines += [f"  - {reason}" for reason in notification.reasons[:MAX_REASONS]]
    if notification.report_path:
        lines.append(f"Report: {notification.report_path}")
    lines.append("!" * 60)
    return "\n".join(lines)


def notifications_path(base: Optional[Path] = None) -> Path:
    return (base or Path(os.path.expanduser("~")) / ".cactus") / "notifications.jsonl"
