"""
A session's timeline: the chat, the AWS calls, the permission requests and
the refusals on one time axis (the Web UI's Timeline).

    journal (transcripts, hook records) ─┐
    permission-requests.jsonl ───────────┤
    egress/log/egress.jsonl ─────────────┼─▶ items, oldest first
    evidence.json (CloudTrail, by scan) ─┘

Built only from what the host already keeps for the session. It never calls
AWS: CloudTrail lookups are slow and Athena queries cost money, so the AWS
calls appear once the session has been scanned (`cactus scan`, or Reports in
the Web UI), from the events that scan stored in evidence.json.

Almost everything here was written, directly or not, by the agent: the
transcripts, the host names in the proxy's log, a request's reason and
statements, the CloudTrail parameters. It is read with the readers and caps
the report uses (no symlink followed, sizes bounded), clipped again, and only
ever returned as text to be shown.
"""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

from .agents import AGENTS
from .config import Layout
from .egress import LOG_FILE as EGRESS_LOG_FILE, read_log as read_egress_log
from .journal import read_events as read_journal_events
from .permissions import read_log as read_permission_log
from .report import (DENIED_CODES, EVIDENCE_SCHEMA, WINDOW_MARGIN, _clip, chat_source, collect_chats,
                     parse_timestamp, session_window)
from .launcher import EDITORS
from .session import SessionMetadata, session_agents

# The lanes, top to bottom.
LANES = ("chat", "aws", "requests", "refused")

MAX_TITLE = 160
MAX_DETAIL = 1500
MAX_REQUESTS = 500
MAX_REFUSED = 500
MAX_EVIDENCE_BYTES = 50 * 1024 * 1024
MAX_ACTIONS_SHOWN = 8
MAX_TOOL_NAME = 100

# What the chat's roles are called on the timeline (the agent's replies by
# the agent's name); tool results are left out: the call says what ran, and
# its output would bury the rest.
_CHAT_ROLES = {"user": "You", "assistant": "Agent", "tool_use": "Tool call"}


def build(layout: Layout, meta: SessionMetadata, pending: Sequence[dict[str, Any]] = (),
          now: Optional[datetime] = None) -> dict[str, Any]:
    """
    The session's timeline. `pending` holds the requests still waiting for an
    answer (only a live session has them: the log records a request when it
    is answered), each {id, type, profile, hosts, branch, reason, received_at}.
    """
    start, end = session_window(meta, now)
    notes: list[str] = []
    items: list[dict[str, Any]] = []

    chat, recorded = _chat(layout, meta, start, end)
    items += chat["items"]
    if chat["truncated"]:
        notes.append("The chat is cut short: only its first messages are shown.")
    if chat["items"] and not recorded:
        notes.append("This session has no journal: the chat comes from the agent's own transcript, "
                     "which the agent could have changed.")

    # The AWS calls come from the scan's evidence.json, never from AWS here:
    # `aws` with no `cloudtrail_scanned_at` is a session still to be scanned.
    cloudtrail = _cloudtrail(layout.session_dir(meta.session_id), meta.session_id)
    items += cloudtrail["items"]

    requests = [_request_item(entry) for entry in read_permission_log(layout.permission_log(meta.session_id))]
    requests += [_pending_item(request) for request in pending]
    items += [r for r in requests if r is not None][-MAX_REQUESTS:]

    refused = _refused_hosts(layout, meta.session_id) + _refused_tools(layout, meta.session_id)
    items += sorted(refused, key=lambda i: i["time"])[-MAX_REFUSED:]

    items.sort(key=lambda i: (i["time"], LANES.index(i["lane"])))
    return {
        "session_id": meta.session_id,
        "start": start.isoformat(timespec="seconds"),
        "end": end.isoformat(timespec="seconds"),
        "running": not meta.end_time,
        "aws": bool(meta.access_key_ids),
        "cloudtrail_scanned_at": cloudtrail["scanned_at"],
        "items": items,
        "notes": notes,
    }


def _item(when: Any, lane: str, kind: str, title: str, detail: str = "", status: str = "ok",
          tool: str = "") -> Optional[dict[str, Any]]:
    """
    One point on the timeline, or None when its time cannot be read. `tool`
    names the tool of a tool call (run or refused), for the timeline's tool filter.
    """
    moment = parse_timestamp(when)
    if moment is None:
        return None
    return {"time": moment.astimezone(timezone.utc).isoformat(timespec="seconds"), "lane": lane, "kind": kind,
            "status": status, "title": _clip(title, MAX_TITLE), "detail": _clip(detail, MAX_DETAIL),
            "tool": _clip(tool, MAX_TOOL_NAME)}


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


# --- chat -------------------------------------------------------------------


def _chat(layout: Layout, meta: SessionMetadata, start: datetime, end: datetime) -> tuple[dict[str, Any], bool]:
    """The chat's messages and tool calls, as the report reads them (report.collect_chats)."""
    sources, recorded = chat_source(layout, meta)
    journal_dir = layout.journal_dir(meta.session_id) if recorded or not sources else None
    if not sources and journal_dir is None:
        return {"items": [], "truncated": False}, recorded
    chat = collect_chats(sources, start - WINDOW_MARGIN, end + WINDOW_MARGIN, journal_dir)
    agents = session_agents(meta)
    items = []
    for message in chat["messages"]:
        role = message.get("role")
        if role not in _CHAT_ROLES:
            continue
        who = _CHAT_ROLES[role]
        if role == "assistant":
            # Several agents (or the editor's own AI) name each entry's agent.
            name = message.get("agent")
            who = (AGENTS[name].title if name in AGENTS else EDITORS[name].name if name in EDITORS
                   else agents[0].title if agents else who)
        text = _text(message.get("text"))
        # A tool call's text is "<tool>: <input>" (report._tool_summary, and the editors' hook records).
        tool = text.partition(": ")[0] if role == "tool_use" else ""
        item = _item(message.get("time"), "chat", role, who, text, tool=tool)
        if item:
            items.append(item)
    return {"items": items, "truncated": bool(chat.get("truncated"))}, recorded


# --- AWS calls ----------------------------------------------------------------


def _cloudtrail(session_dir: Path, session_id: str) -> dict[str, Any]:
    """The CloudTrail events the last scan stored (evidence.json), and when that scan ran."""
    path = session_dir / "evidence.json"
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_EVIDENCE_BYTES:
            return {"items": [], "scanned_at": None}
        evidence = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return {"items": [], "scanned_at": None}
    if not isinstance(evidence, dict) or evidence.get("schema") != EVIDENCE_SCHEMA \
            or (evidence.get("session") or {}).get("id") != session_id:
        return {"items": [], "scanned_at": None}
    events = (evidence.get("cloudtrail") or {}).get("events")
    items = [_aws_item(e) for e in events if isinstance(e, dict)] if isinstance(events, list) else []
    scanned_at = evidence.get("generated_at") if isinstance(evidence.get("generated_at"), str) else ""
    return {"items": [i for i in items if i is not None], "scanned_at": scanned_at}


def _aws_item(event: dict[str, Any]) -> Optional[dict[str, Any]]:
    service = _text(event.get("source")).split(".", 1)[0] or "?"
    error = _text(event.get("error_code"))
    status = "denied" if error and DENIED_CODES.search(error) else ("error" if error else "ok")
    resources = event.get("resources") if isinstance(event.get("resources"), list) else []
    lines = [f"{_text(event.get('profile')) or '?'} · {_text(event.get('region')) or '?'}"]
    if resources:
        lines.append("Resources: " + ", ".join(_text(r) or str(r) for r in resources[:5]))
    if error:
        lines.append(f"{error}: {_text(event.get('error_message'))}".rstrip(": "))
    params = event.get("request_parameters")
    if params:
        lines.append("Parameters: " + (params if isinstance(params, str) else json.dumps(params, ensure_ascii=False)))
    return _item(event.get("time"), "aws", "cloudtrail", f"{service}:{_text(event.get('name')) or '?'}",
                 "\n".join(lines), status)


# --- permission requests --------------------------------------------------------


def _request_title(request: dict[str, Any]) -> str:
    kind = request.get("type")
    if kind == "network":
        hosts = [_text(h) for h in request.get("hosts") or [] if isinstance(h, str)]
        return "Hosts: " + (", ".join(hosts[:5]) + (f" and {len(hosts) - 5} more" if len(hosts) > 5 else "") or "?")
    if kind == "git-push":
        # nosemgrep: directly-returned-format-string (a timeline title, not a web route: the UI shows it as text)
        return f"Push of {_text(request.get('branch')) or '?'}"
    # nosemgrep: directly-returned-format-string (a timeline title, shown as text)
    return f"AWS permission for {_text(request.get('profile')) or '?'}"


def _actions(request: dict[str, Any]) -> str:
    actions: list[str] = []
    for statement in request.get("statements") or []:
        if isinstance(statement, dict):
            value = statement.get("Action")
            actions += [value] if isinstance(value, str) else [a for a in value or [] if isinstance(a, str)]
    actions = list(dict.fromkeys(actions))
    if not actions:
        return ""
    more = f" and {len(actions) - MAX_ACTIONS_SHOWN} more" if len(actions) > MAX_ACTIONS_SHOWN else ""
    # nosemgrep: directly-returned-format-string (a timeline line, shown as text)
    return "Actions: " + ", ".join(actions[:MAX_ACTIONS_SHOWN]) + more


def _request_item(entry: dict[str, Any]) -> Optional[dict[str, Any]]:
    """A line of permission-requests.jsonl, at the time it was answered."""
    status = _text(entry.get("status")) or "?"
    request = entry.get("request") if isinstance(entry.get("request"), dict) else None
    message = _text(entry.get("message"))
    if status == "revoked":
        title = "All AWS credentials revoked" if entry.get("id") == "session" else "Granted permission taken back"
        return _item(entry.get("time"), "requests", "revoked", title, message, "revoked")
    if request is None:
        return _item(entry.get("time"), "requests", "request", "Request returned as sent", message, status)
    lines = [f"Reason: {_text(request.get('reason'))}"] if _text(request.get("reason")) else []
    lines += [line for line in (_actions(request),) if line]
    if entry.get("answer") == "always":
        lines.append("Saved for this workspace")
    lines.append(message)
    return _item(entry.get("time"), "requests", _text(request.get("type")) or "aws-policy", _request_title(request),
                 "\n".join(line for line in lines if line), status)


def _pending_item(request: dict[str, Any]) -> Optional[dict[str, Any]]:
    reason = _text(request.get("reason"))
    return _item(request.get("received_at"), "requests", _text(request.get("type")) or "aws-policy",
                 _request_title(request), f"Reason: {reason}\nWaiting for an answer" if reason else
                 "Waiting for an answer", "pending")


# --- refusals ---------------------------------------------------------------------


def _refused_hosts(layout: Layout, session_id: str) -> list[dict[str, Any]]:
    """Connections the egress proxy refused (an allowlist session only)."""
    entries = read_egress_log(layout.egress_dir(session_id) / "log" / EGRESS_LOG_FILE)
    items = [_item(e["time"], "refused", "network", f"{e['host'] or '(not a CONNECT request)'}"
                   + (f":{e['port']}" if e["port"] and e["port"] != 443 else ""), e["reason"], "denied")
             for e in entries if e["decision"] == "denied"]
    return [i for i in items if i is not None]


def _refused_tools(layout: Layout, session_id: str) -> list[dict[str, Any]]:
    """Tool calls the host refused before they ran (allowed_tools), from the journal's hook records."""
    items = []
    for event in read_journal_events(layout.journal_dir(session_id)):
        if event.get("kind") != "hook" or not event.get("refused"):
            continue
        tool = _text(event.get("tool_name")) or "(unnamed)"
        item = _item(event.get("time"), "refused", "tool", f"{tool}: not on the allowed tools",
                     _text(event.get("tool_input")), "denied", tool=tool)
        if item:
            items.append(item)
    return items
