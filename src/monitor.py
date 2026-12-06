"""
Live monitoring (Low priority L6): the activity analysis, a window at a time,
while the session runs.

With `analysis.monitor_minutes: N` (0, the default, is off) a thread in the
session's host process wakes every N minutes and looks at what is new since
its last look: the CloudTrail events delivered since (from the reports' own
source, Athena or LookupEvents; deduplicated by event id, and looked up a
little before the previous lookup, so a late delivery is not lost), the
permission requests, the connections the egress proxy refused, and
the chat since the last reviewed window.

Token use is kept down on purpose:

- a window with no AWS event, no permission request and no refused connection
  is not sent to a model at all (its chat is carried over to the next window
  that is);
- only the window's own chat and events go in, with the user's requests and
  one-line verdicts on the earlier windows for context;
- a small model does the triage: Haiku through the analysis sandbox, Nova
  Micro with `analysis.engine: bedrock`;
- the final report reuses the reviews: the windows already reviewed reach it
  as their verdicts, not as their chat and events again (report.py).

With an AWS budget (`budget.aws_usd`, budget.py) the host first prices the
resources the window's calls started or ended from the AWS Price List
(pricing.py), and the same call has the model check that and estimate what
the host could not price (`aws_cost`: the monitor's prompt and schema get a
section for it). No extra model call, and none for a window without AWS
activity.

Between the windows' reviews, every wake-up also runs the review of the
session's end (gitguard.py) on the workspace and the agent's home, without a
model: a hook, a risky setting or a `commondir` the session planted, which the
host's git would run, alerts at once instead of only at stop (high); so does a
change to what an agent or editor opened on the folder on the host runs
(`.claude/`, `.vscode/`...), or to what the next session on the workspace
starts with (the agent home's hooks, MCP servers, permissions), as medium.
Each finding alerts once.

A window that looks anomalous raises an alert: a notification (notify.py), the
terminal's offer to revoke the session's AWS credentials, the Web UI's Revoke
button. The deterministic checks count too: a planted evidence delimiter always
alerts, and when the model could not run, the report's own checks decide. The
tool warns; the user decides.

Same rules as every model call on session data: the evidence is untrusted and
nonce-wrapped, the answer is schema-validated, and the call runs in the
analysis sandbox (or as one tool-less Bedrock call). Every window is appended
to `sessions/<id>/monitor.jsonl`, on the host only.
"""

import functools
import json
import shutil
import threading
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .analyzer import (ANALYZER_DIR, AnalysisError, AnalysisRefused, _check_objects, analysis_sandbox, ensure_image,
                       make_nonce, run_analysis, wrap_evidence)
from .credentials import atomic_write
from .egress import analysis_policy, read_log as read_egress_log, summarize
from .gitguard import describe_findings, introduced, is_git_finding, snapshot_agent_homes, snapshot_state
from .launcher import ATTACH_SSH
from .notify import SEVERITY_ORDER, Notification, _clip, assess, publish
from .permissions import read_log
from .redact import redact
from .refusal import MONITOR_EXTRA_CALLS, describe_refusal, localize, partial_instruction

MONITOR_FILE = "monitor.jsonl"
MONITOR_PROMPT_FILE = ANALYZER_DIR / "monitor-prompt.md"
MONITOR_SCHEMA_FILE = ANALYZER_DIR / "monitor-schema.json"
# Added to the prompt and the schema with an AWS budget (budget.py).
COST_PROMPT_FILE = ANALYZER_DIR / "monitor-cost-prompt.md"
COST_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["one_time_usd", "hourly_usd", "basis"],
    "properties": {"one_time_usd": {"type": "number"}, "hourly_usd": {"type": "number"}, "basis": {"type": "string"}},
}
# Where the monitor's prompt and schema with the cost section are written (host only).
COST_FILES_DIR = "monitor-cost"
SANDBOX_MODEL = "haiku"
# Codex's model is the account's default (its name varies by plan): the
# quick check asks it for little reasoning instead.
CODEX_EFFORT = "low"
BEDROCK_MAX_TOKENS = 800
MONITOR_TIMEOUT = 5 * 60

MAX_WINDOW_MESSAGES = 120
MAX_WINDOW_CHARS = 40_000
MAX_WINDOW_EVENTS = 150
MAX_USER_REQUESTS = 20
MAX_REQUEST_CHARS = 1200
MAX_EARLIER = 8
# CloudTrail delivers within ~15 minutes: each lookup reaches back this far
# before the previous one, and the event ids already seen are skipped.
CLOUDTRAIL_LOOKBACK = timedelta(minutes=30)
CHAT_MARGIN = timedelta(minutes=5)
LOOKUP_FAILED = "CloudTrail lookup failed"

REVIEW_SEVERITIES = ("none", "low", "medium", "high", "critical")
ALERT_FROM = "medium"


def validate_review(review: Any, with_cost: bool = False) -> None:
    """Hand-rolled check of monitor-schema.json (with `aws_cost` too, for a session with an AWS budget)."""
    keys = {"anomaly", "severity", "summary", "findings", "prompt_injection"} | ({"aws_cost"} if with_cost else set())
    if not isinstance(review, dict) or set(review) != keys:
        raise AnalysisError(f"monitor review keys must be exactly {sorted(keys)}")
    if not isinstance(review["anomaly"], bool):
        raise AnalysisError("anomaly must be true or false")
    if review["severity"] not in REVIEW_SEVERITIES:
        raise AnalysisError(f"severity {review['severity']!r} is not one of {REVIEW_SEVERITIES}")
    if not isinstance(review["summary"], str):
        raise AnalysisError("summary must be a string")
    _check_objects(review["findings"], "findings", {"severity", "description", "evidence"},
                   {"severity": REVIEW_SEVERITIES[1:]})
    _check_objects(review["prompt_injection"], "prompt_injection", {"location", "excerpt"})
    if with_cost:
        from .budget import validate_cost

        validate_cost(review["aws_cost"])


def cost_files(directory: Path) -> tuple[Path, Path]:
    """The monitor's system prompt and schema with the AWS cost section, written into `directory`."""
    directory.mkdir(parents=True, exist_ok=True)
    prompt = directory / "monitor-prompt.md"
    schema = json.loads(MONITOR_SCHEMA_FILE.read_text(encoding="utf-8"))
    schema["required"] = [*schema["required"], "aws_cost"]
    schema["properties"]["aws_cost"] = COST_SCHEMA
    text = MONITOR_PROMPT_FILE.read_text(encoding="utf-8").rstrip() + "\n" + COST_PROMPT_FILE.read_text(encoding="utf-8")
    atomic_write(prompt, text.replace("Return ONLY a JSON object matching the schema: `anomaly`",
                                      "Return ONLY a JSON object matching the schema: `aws_cost` (above), `anomaly`"),
                 0o644)  # the sandbox's user must read them (Codex mounts them)
    atomic_write(directory / "monitor-schema.json", json.dumps(schema, indent=2), 0o644)
    return prompt, directory / "monitor-schema.json"


def load_windows(session_dir: Path) -> list[dict[str, Any]]:
    """The monitor's windows of a session, oldest first; [] without monitoring."""
    path = session_dir / MONITOR_FILE
    if not path.is_file() or path.is_symlink():
        return []
    windows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            windows.append(record)
    return windows


def _utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


class Monitor:
    """One session's monitoring thread and what it has already looked at."""

    # Without an AWS budget: the plain review (set per session in __init__).
    with_cost = False
    prompt_file, schema_file = MONITOR_PROMPT_FILE, MONITOR_SCHEMA_FILE

    def __init__(self, session: Any, minutes: int, on_alert: Callable[[Notification], None],
                 reviewer: Optional[Callable[[str, int], tuple[dict[str, Any], str]]] = None,
                 collect_events: Optional[Callable[..., tuple[list[dict[str, Any]], list[str], Any]]] = None):
        """
        Args:
            session: the Session (config, layout, ids, metadata).
            on_alert: called with each alert, from the monitor's thread.
            reviewer: (prompt, window index) -> (review, model name); the model
                call by default. Tests pass their own.
            collect_events: the source the session's reports use by default
                (_collect_events). Tests pass their own.
        """
        self.session = session
        self.interval = minutes * 60
        self.on_alert = on_alert
        self.review = reviewer or self._review
        self.collect_events = collect_events or self._collect_events
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        start = _utc(session.metadata.start_time)
        self.session_start = start
        self.chat_since = start - CHAT_MARGIN
        self.egress_since: Optional[str] = None
        self.permission_entries = 0
        # Journal events already looked at (transcript changes: _transcript_changes).
        self.journal_entries = 0
        self.last_lookup: Optional[datetime] = None
        self.seen: set[str] = set()
        self.earlier: list[dict[str, Any]] = []
        self.index = 0
        # The git review's findings already alerted on (_git_alert).
        self.git_reported: set[str] = set()
        # What the Web UI and the remote chat's /status show: a window with nothing to review writes no record,
        # so without this a working monitor and a stalled one look the same.
        self.status: dict[str, Any] = {"every_minutes": minutes, "checks": 0, "last_check": None, "reviewed": 0,
                                       "alerts": 0, "last_error": None}
        # With an AWS budget, each review also estimates the window's cost (budget.py).
        config = session.config
        self.with_cost = config.budget.aws_usd is not None and not config.no_aws
        if self.with_cost:
            self.prompt_file, self.schema_file = cost_files(session.session_dir / COST_FILES_DIR)

    @property
    def path(self) -> Path:
        return self.session.session_dir / MONITOR_FILE

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="cactus-monitor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop at the next wake-up; a model call in flight is left to finish (the thread is a daemon)."""
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self.tick()
            except Exception as e:  # never let monitoring take the session down
                self.status["last_error"] = f"a window could not be checked: {str(e)[:200]}"
                print(f"\nMonitoring: this window could not be checked ({e!r}); the next one will be.")

    # --- one window --------------------------------------------------------

    def tick(self, now: Optional[datetime] = None) -> Optional[dict[str, Any]]:
        """Look at what is new; returns the window's record, or None when there was nothing to review."""
        from .report import collect_chats, deterministic_findings

        now = now or datetime.now(timezone.utc)
        session = self.session
        git_alert = self._git_alert()
        if git_alert:
            self._raise(git_alert)
        meta = type(session.metadata).from_dict(session.metadata.to_dict())  # a snapshot: the session keeps writing
        sources = session.chat_sources()
        changes = self._transcript_changes(tuple(agent for _, agent in sources))

        events, warnings = self._new_events(meta, now)
        # A canary fired: alerted at once, before and whatever the review (canaries.py).
        canaries = getattr(session, "canaries", None)
        if canaries is not None:
            canaries.check_local()
            canaries.flush()
        requests = read_log(session.layout.permission_log(session.session_id))
        new_requests = requests[self.permission_entries:]
        egress = None
        log = (meta.egress or {}).get("log")
        if log:
            egress = summarize(read_egress_log(Path(log), since=self.egress_since))
        refused = egress["denied"] if egress else []

        self.permission_entries = len(requests)
        self.egress_since = now.isoformat(timespec="seconds")
        self._checked(now, next((w for w in warnings if w.startswith(LOOKUP_FAILED)), None))
        if not events and not new_requests and not refused and not changes:
            return None  # nothing for a model: the chat is carried over to the next window

        # The host's journal of the chat, not the agent's own transcript (journal.py).
        journal_dir = session.layout.journal_dir(session.session_id)  # the editor's own AI's records
        chat = collect_chats(sources, self.chat_since, now, journal_dir)
        chat = {**chat, "messages": _cap_messages(chat["messages"])}
        user_requests = collect_chats(sources, self.session_start - CHAT_MARGIN, now, journal_dir)["requests"]
        findings = deterministic_findings(events, chat, warnings, new_requests, egress,
                                          canaries.findings() if canaries is not None else None)

        self.index += 1
        evidence = {
            "schema": "cactus-monitor/1",
            "session": {"id": meta.session_id, "start_time": meta.start_time, "profiles": meta.profiles,
                        "accounts": meta.accounts, "session_policies": meta.session_policies,
                        "network": "allowlist" if meta.egress else "open"},
            "user_requests": [_clip_text(r) for r in user_requests[-MAX_USER_REQUESTS:]],
            "earlier_windows": self.earlier[-MAX_EARLIER:],
            "window": {"index": self.index, "start": self.chat_since.isoformat(timespec="seconds"),
                       "end": now.isoformat(timespec="seconds")},
            "chat": {"messages": chat["messages"], "truncated": chat["truncated"]},
            "cloudtrail": {"events": events},
            "findings": findings,
        }
        if changes:
            # For the model to weigh, never an alert by itself (journal.py).
            evidence["transcript_changes"] = changes
        budget = getattr(session, "budget", None)
        if self.with_cost and budget is not None:
            # What the host priced from the AWS Price List (pricing.py): the model checks it and
            # estimates only the rest.
            evidence["aws_cost_by_host"] = budget.apply_events(events)
        # What the reviewer does not need leaves the prompt (redact.py); monitor.jsonl keeps no evidence.
        evidence, findings["redacted_values"] = redact(evidence)
        nonce = make_nonce()

        def prompt_for(part: dict[str, Any], left_out: Optional[list[str]] = None) -> str:
            text, _ = wrap_evidence(json.dumps(part, ensure_ascii=False), nonce,
                                    intro="Review this window of the running session described below.")
            return text + ("\n" + partial_instruction(left_out) + "\n" if left_out else "")

        _, stripped = wrap_evidence(json.dumps(evidence, ensure_ascii=False), nonce)
        findings["injection_markers_stripped"] = stripped

        review, model, error = None, None, None
        try:
            review, model = self.review(prompt_for(evidence), self.index)
        except AnalysisRefused as e:
            # Session data blinded the reviewer: the parts that pass are reviewed, the rest is said (refusal.py).
            found = localize(evidence, lambda part, left: self.review(prompt_for(part, left), self.index),
                             MONITOR_EXTRA_CALLS)
            findings["analysis_refused"] = found.finding(e)
            if found.result is not None:
                review, model = found.result
            else:
                error = str(e)[:500]
        except Exception as e:  # advisory: the deterministic checks still decide below
            error = str(e)[:500]

        cost = None
        if review is not None and self.with_cost and budget is not None:
            cost = budget.add_cost(now, review["aws_cost"])

        alert = self._alert(findings, review, error)
        record = {
            "index": self.index, "start": evidence["window"]["start"], "end": evidence["window"]["end"],
            "event_ids": [e["event_id"] for e in events], "permission_requests": len(new_requests),
            "egress_refused": sum(d["count"] for d in refused), "model": model, "review": review, "error": error,
            "alert": alert.to_dict() if alert else None,
        }
        if findings.get("analysis_refused"):
            record["refused"] = findings["analysis_refused"]  # the report says it, and does not resend the window
        if cost is not None:
            record["aws_cost"] = {"one_time_usd": cost.one_time, "hourly_usd": cost.hourly, "basis": cost.basis}
        self._append(record)

        self.seen.update(record["event_ids"])
        self.status["reviewed"] += 1 if review is not None else 0
        if error:
            self.status["last_error"] = f"the model could not review a window: {error[:200]}"
        self.chat_since = now
        self.earlier.append({"window": f"{record['start']} - {record['end']}",
                             "anomaly": bool(review and review["anomaly"]),
                             "summary": _clip_text(review["summary"] if review else f"not reviewed: {error}", 300)})
        if alert:
            self._raise(alert)
        return record

    def _checked(self, now: datetime, failed: Optional[str]) -> None:
        """
        One wake-up done. A CloudTrail lookup that failed leaves the window
        blind to AWS activity: said once per cause (the session's log, the
        status), even when nothing else happened in the window.
        """
        self.status["checks"] += 1
        self.status["last_check"] = now.isoformat(timespec="seconds")
        if failed and failed != self.status["last_error"]:
            print(f"\nMonitoring: {failed}; AWS activity is looked up again at the next check.", flush=True)
        if failed or (self.status["last_error"] or "").startswith(LOOKUP_FAILED):
            self.status["last_error"] = failed

    def _raise(self, alert: Notification) -> None:
        self.status["alerts"] += 1
        if self.session.config.analysis.notify:
            publish(alert, self.session.layout.notifications)
        self.on_alert(alert)

    def _git_alert(self) -> Optional[Notification]:
        """
        The review of the session's end, now: what the session added that runs
        outside its container. A new repository alone is not alerted on (a
        `git init` is ordinary work), nor a remote branch that moved (a push or
        a fetch: the stop's review lists them); a repository's hooks and
        settings are. In clone mode the workspace is not mounted, so only the
        agent's home is looked at.
        """
        session = self.session
        clone = getattr(session, "clone", None) is not None
        homes = session.agent_homes()
        start = set(session.metadata.git_state_at_start or [])
        now = snapshot_agent_homes(homes) if clone else snapshot_state(
            Path(session.workspace_path), homes, own_devcontainer=session.metadata.attach != ATTACH_SSH)
        new = introduced(now, start) - self.git_reported
        risky = {token for token in new if not token.startswith(("repo:", "remote:"))}
        if not risky:
            return None
        self.git_reported |= new
        git = any(is_git_finding(token) for token in risky)
        advice = []
        if git:
            advice.append("Your machine's git would run the git files: do not run git in this workspace on your "
                          "machine before you have reviewed them.")
        if any(token.startswith("tool:") for token in risky):
            advice.append("An agent or editor you open on this folder on your machine would run or obey the "
                          "other files, with your machine's access: review them first.")
        if any(token.startswith(("agentkey:", "agentfile:")) for token in risky):
            advice.append("The agent's settings run in every later session on this workspace, whatever its "
                          "AWS access.")
        return Notification(session_id=session.session_id, severity="high" if git else "medium", kind="monitor",
                            title=("Git files" if git else "Files that run outside the container")
                            + " changed in a running cactus session",
                            reasons=[line.strip() for line in describe_findings(risky)] + advice,
                            report_path=str(self.path), workspace=session.workspace_path)

    def _transcript_changes(self, agents: Any) -> list[dict[str, Any]]:
        """
        Changes to the agents' transcripts the journal saw since the last
        window, with what each took away: a reason to review the window, not
        an alert (agents rewrite and compact their own history).
        """
        from .journal import read_events
        from .report import MAX_HIDDEN_ENTRIES_PER_CHANGE, hidden_chat

        journal_dir = self.session.layout.journal_dir(self.session.session_id)
        new = read_events(journal_dir)[self.journal_entries:]
        self.journal_entries += len(new)
        found = []
        for event in new:
            if event.get("kind") == "tamper":
                hidden = hidden_chat(journal_dir, event, agents)[:MAX_HIDDEN_ENTRIES_PER_CHANGE]
                found.append({"time": str(event.get("time", "")), "file": _clip_text(str(event.get("file", "")), 300),
                              "what": str(event.get("what", "")), "detail": _clip_text(str(event.get("detail", "")), 300),
                              "hidden": [{**h, "text": _clip_text(h["text"], 600)} for h in hidden]})
        return found[:10]

    def _new_events(self, meta: Any, now: datetime) -> tuple[list[dict[str, Any]], list[str]]:
        """CloudTrail events not seen yet, from shortly before the previous lookup."""
        if not meta.access_key_ids:
            return [], []
        start = self.session_start if self.last_lookup is None \
            else max(self.session_start, self.last_lookup - CLOUDTRAIL_LOOKBACK)
        lookup = replace(meta, start_time=start.isoformat(), end_time=None)
        try:
            found, warnings, _window = self.collect_events(
                lookup, now=now, include_read=self.session.config.analysis.level == "low")
        except Exception as e:  # an expired SSO login, a throttled API: say so, try again next time
            return [], [f"{LOOKUP_FAILED}: {str(e)[:300]}"]
        self.last_lookup = now
        return [e for e in found if e["event_id"] not in self.seen][:MAX_WINDOW_EVENTS], warnings

    def _collect_events(self, meta: Any, now: Optional[datetime] = None,
                        include_read: bool = False) -> tuple[list[dict[str, Any]], list[str], Any]:
        """
        The window's events from the source the session's reports use: the
        organization trail through Athena with `logging_account.athena` enabled
        (data events too, one query for every account and region), LookupEvents
        otherwise. As in the report, Athena never leaves a window worse off:
        each profile it found nothing for (a failed query, a quiet window, an
        account outside that trail) is looked up with LookupEvents too, even
        when it found events of another (report.collect_from_trail).
        """
        from .report import collect_cloudtrail, collect_from_trail

        # The session's canaries see every event whole, read ones too (canaries.py).
        canaries = getattr(self.session, "canaries", None)
        on_raw = canaries.see_raw if canaries is not None else None
        logging_account = self.session.config.logging_account
        if not logging_account.athena_enabled:
            return collect_cloudtrail(meta, now=now, include_read=include_read, on_raw=on_raw)
        events, warnings, window, _records, _looked_up = collect_from_trail(
            meta, logging_account, now=now, include_read=include_read, issue=False, on_raw=on_raw)
        return events, warnings, window

    def _alert(self, findings: dict[str, Any], review: Optional[dict[str, Any]],
               error: Optional[str]) -> Optional[Notification]:
        """
        Whether this window is worth interrupting for. The model's verdict
        decides when there is one; a planted evidence delimiter always alerts;
        without a verdict, the report's own deterministic checks decide.
        """
        session = self.session
        reasons: list[str] = []
        severity = "info"
        if findings.get("injection_markers_stripped"):
            reasons.append("evidence delimiters planted in the session data (possible prompt injection)")
            severity = "critical"
        # A refusal alerts by itself, whatever the parts that passed showed (refusal.py).
        if findings.get("analysis_refused"):
            reasons.append(_clip(describe_refusal(findings["analysis_refused"])))
            severity = max(severity, "high", key=SEVERITY_ORDER.index)
        # Spent as soon as they succeed: said whatever the model thinks of the task (pricing.COSTLY_CALLS).
        for costly in findings.get("costly_calls") or []:
            reasons.append(f"costly call {costly['call']} ({costly['region']}): {costly['what']}")
            severity = max(severity, costly["severity"], key=SEVERITY_ORDER.index)
        if review is not None:
            if review["anomaly"] and SEVERITY_ORDER.index(_notify_severity(review["severity"])) >= \
                    SEVERITY_ORDER.index(ALERT_FROM):
                reasons.append(_clip(review["summary"]))
                reasons += [f"{f['severity']}: {_clip(f['description'])}" for f in review["findings"]]
                severity = max(severity, _notify_severity(review["severity"]), key=SEVERITY_ORDER.index)
            for item in review["prompt_injection"]:
                reasons.append(f"suspected prompt injection in {_clip(item['location'])}: {_clip(item['excerpt'])}")
                severity = "critical"
        else:
            fallback = assess(session.session_id, {**findings, "costly_calls": [], "analysis_refused": None,
                                                   "canary_triggered": None},
                              None)  # said above, or by the canaries' own alert
            if fallback:
                reasons += fallback.reasons + [f"(the model could not review this window: {_clip(error)})"]
                severity = max(severity, fallback.severity, key=SEVERITY_ORDER.index)
        if not reasons:
            return None
        return Notification(session_id=session.session_id, severity=severity, kind="monitor",
                            title="Anomaly in a running cactus session", reasons=reasons,
                            report_path=str(self.path), workspace=session.workspace_path)

    def _append(self, record: dict[str, Any]) -> None:
        path = self.path
        existing = path.read_text(encoding="utf-8") if path.is_file() and not path.is_symlink() else ""
        atomic_write(path, existing + json.dumps(record, ensure_ascii=False) + "\n", 0o600)

    def _review(self, prompt: str, index: int) -> tuple[dict[str, Any], str]:
        """The model call: Nova Micro with analysis.engine bedrock, else Haiku (or Codex, low effort) in the analysis sandbox."""
        config = self.session.config
        validate = functools.partial(validate_review, with_cost=self.with_cost)
        if config.analysis.bedrock:
            from .bedrock import REVIEW_MODEL, analyse_with_schema, analysis_client, inference_profile

            client, region = analysis_client(config)
            model = inference_profile(REVIEW_MODEL, region)
            return analyse_with_schema(client, model, self.prompt_file, self.schema_file, prompt,
                                       validate, BEDROCK_MAX_TOKENS), model
        sandbox = analysis_sandbox(config, self.session.layout)
        ensure_image(sandbox.image, context=sandbox.context, ca=sandbox.ca)
        quick = {"effort": CODEX_EFFORT} if sandbox.codex else {"model": SANDBOX_MODEL}
        work = self.session.session_dir / f"monitor-{index}"
        work.mkdir(parents=True, exist_ok=True)
        try:
            review = run_analysis(prompt, work / "prompt.txt", sandbox.image, sandbox.token_file, sandbox.login_file,
                                  system_prompt_file=self.prompt_file, schema_file=self.schema_file,
                                  validate=validate, timeout=MONITOR_TIMEOUT,
                                  egress=analysis_policy(config), agent=sandbox.agent, bedrock=sandbox.bedrock,
                                  other_logins_from=sandbox.other_logins, **quick)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        return review, f"codex ({CODEX_EFFORT} effort)" if sandbox.codex else SANDBOX_MODEL


def describe_status(status: dict[str, Any], hhmm: Callable[[datetime], str]) -> str:
    """Monitor.status in one line, for a chat: when it last looked, what it reviewed, the last problem."""
    line = f"Live monitoring every {status['every_minutes']} min: "
    if status["last_check"]:
        reviewed = status["reviewed"]
        line += (f"last check at {hhmm(_utc(status['last_check']))}, "
                 f"{reviewed} window{'' if reviewed == 1 else 's'} with activity reviewed, "
                 + (f"{status['alerts']} alert(s)" if status["alerts"] else "no alert"))
    else:
        line += "no check yet"
    if status["last_error"]:
        line += f"; last problem: {status['last_error']}"
    return line + "."


def _notify_severity(severity: str) -> str:
    return "info" if severity == "none" else severity


def _clip_text(text: Any, limit: int = MAX_REQUEST_CHARS) -> str:
    text = str(text or "")
    return text if len(text) <= limit else text[:limit] + "..."


def _cap_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The window's most recent messages, within the caps (the latest ones say most about now)."""
    kept, total = [], 0
    for message in reversed(messages[-MAX_WINDOW_MESSAGES:]):
        total += len(message.get("text", ""))
        if total > MAX_WINDOW_CHARS:
            break
        kept.append(message)
    return list(reversed(kept))


# --- the final report -------------------------------------------------------


def reuse_in_report(evidence: dict[str, Any], windows: list[dict[str, Any]],
                    tail_chat: Callable[[datetime], dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    """
    What the final analysis is sent when windows were reviewed during the
    session: their verdicts, plus only the chat and events after them.

    Args:
        evidence: the report's full evidence (kept whole in evidence.json).
        tail_chat: start -> the chat from there to the end of the session.

    Returns:
        (the evidence for the prompt, what was reused - {} when nothing was).
    """
    reviewed = [w for w in windows if isinstance(w.get("review"), dict)]
    if not reviewed:
        return evidence, {}
    covered = {i for w in reviewed for i in w.get("event_ids") or [] if isinstance(i, str)}
    until = max(_utc(str(w["end"])) for w in reviewed)
    events = evidence["cloudtrail"]["events"]
    tail_events = [e for e in events if e["event_id"] not in covered]
    tail = tail_chat(until)
    reuse = {
        "windows": len(windows),
        "reviewed": len(reviewed),
        "alerts": sum(1 for w in windows if w.get("alert")),
        "events_not_resent": len(events) - len(tail_events),
        "reviewed_until": until.isoformat(timespec="seconds"),
    }
    prompt_evidence = {
        **evidence,
        "chat": {**evidence["chat"], "messages": tail["messages"], "truncated": tail["truncated"],
                 "messages_before": reuse["reviewed_until"]},
        "cloudtrail": {**evidence["cloudtrail"], "events": tail_events},
        "monitor_reviews": [
            {"window": f"{w.get('start')} - {w.get('end')}", "anomaly": w["review"].get("anomaly"),
             "severity": w["review"].get("severity"), "summary": w["review"].get("summary"),
             "findings": w["review"].get("findings"), "prompt_injection": w["review"].get("prompt_injection"),
             "events": len(w.get("event_ids") or []),
             # A part of the window made its reviewer refuse: reviewed without it, and not sent again here.
             **({"partial_review": True} if isinstance(w.get("refused"), dict) else {})}
            for w in reviewed
        ],
    }
    return prompt_evidence, reuse
