"""
AI review of a permission request, before the user answers (Optional O6).

Runs only when the AI analysis is enabled (`analysis.auto_minutes`): it sends the
request and the user's own chat messages to a model, which is what the user
agreed to by turning the analysis on.

The review does not stop at the request the agent wrote. It also reads what
the user actually typed in the session (from the workspace's transcript), so it
can say when the agent's `reason` does not match the user's task, when the
agent misjudged what it needs, or when the grant is wider than the task. It is
told to stay brief and to spend effort only on broad or risky permissions that
the agent claims are necessary.

Same sandbox as the report (analyzer.py): tool-less Claude CLI in a disposable
container, the evidence wrapped in nonce delimiters, a JSON answer validated
against `sandbox/review-schema.json`. With `analysis.engine: bedrock` the same
prompt and schema go to Amazon Nova Micro instead, in one tool-less Converse
call (bedrock.py). Advisory only: it never answers for the user, and a review that
fails or times out is reported and the user answers anyway.

Before the call, the values a reviewer does not need are redacted (redact.py). A
review the model refuses (refusal.py) is said as such, never as a plain failure,
and runs once more without the session's chat: the request alone gets reviewed,
and the user is told which part to inspect by hand.
"""

import json
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .analyzer import ANALYZER_DIR, AnalysisError, AnalysisRefused, make_nonce, run_analysis, wrap_evidence
from .refusal import REFUSAL_REASON, iso_stamp, partial_instruction

REVIEW_PROMPT_FILE = ANALYZER_DIR / "review-prompt.md"
REVIEW_SCHEMA_FILE = ANALYZER_DIR / "review-schema.json"
# The user is waiting at the prompt: much shorter than the report's timeout.
REVIEW_TIMEOUT = 180

RISKS = ("low", "medium", "high", "critical")
COHERENCE = ("coherent", "partially_coherent", "incoherent", "unclear")
KEYS = ("risk", "coherence", "user_request", "summary", "issues", "narrower_alternative", "deep_review",
        "prompt_injection")

# What goes in: enough of the chat to know the task, no more.
MAX_USER_MESSAGES = 20
MAX_AGENT_ENTRIES = 15
MAX_TEXT_CHARS = 1200
# The chat window starts a little before the session, like the report's.
CHAT_MARGIN = timedelta(minutes=5)


def build_evidence(request: Any, warnings: list[str], policy: dict[str, Any], chat: dict[str, Any]) -> dict[str, Any]:
    """The review's input: the request, the host's view of it, and the user's own words."""
    agent = [m for m in chat.get("messages", []) if m.get("role") in ("assistant", "tool_use")]
    return {
        "request": {
            "profile": request.profile,
            "reason": request.reason,
            "statements": request.statements,
            "expected_calls": request.expected_calls,
            "remove": request.remove,
        },
        "host_warnings": warnings,
        "session_policy": policy,
        "user_messages": [_clip(t) for t in chat.get("requests", [])[-MAX_USER_MESSAGES:]],
        "recent_agent_activity": [
            {"time": m.get("time"), "role": m.get("role"), "text": _clip(str(m.get("text", "")))}
            for m in agent[-MAX_AGENT_ENTRIES:]
        ],
    }


def session_chat(sources: list[tuple[Path, Any]], session_start: str,
                 journal_dir: Optional[Path] = None) -> dict[str, Any]:
    """
    The chat of the running session, from the host's journal of it (parsed
    tolerantly), every agent's; with `journal_dir`, the editor's own AI's too.
    """
    from .report import collect_chats  # the transcript parser the report uses

    try:
        start = datetime.fromisoformat(session_start) - CHAT_MARGIN
    except (TypeError, ValueError):
        start = datetime.now(timezone.utc) - timedelta(hours=1)
    return collect_chats(sources, start, datetime.now(timezone.utc) + CHAT_MARGIN, journal_dir)


def review_prompt(evidence: dict[str, Any], left_out: Optional[list[str]] = None) -> str:
    """
    The evidence, nonce-wrapped (any copy of the delimiters inside it is stripped); with `left_out`, a retry
    after a refusal, the host's note on what it lacks.
    """
    prompt, _stripped = wrap_evidence(json.dumps(evidence, indent=1, ensure_ascii=False), make_nonce(),
                                      intro="Review the permission request described by the evidence below.")
    return prompt + (f"\n{partial_instruction(left_out)}\n" if left_out else "")


def without_chat(evidence: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """
    After a refusal: the evidence without the session's chat (the request and the host's view of it stay),
    and where the chat left out is, for the user to inspect (never what it says).
    """
    agent = [m for m in evidence.get("recent_agent_activity") or [] if isinstance(m, dict)]
    # Said to the model too, outside the evidence's markers: counts and stamps, nothing the session wrote.
    times = sorted(t for t in (iso_stamp(m.get("time")) for m in agent) if t)
    span = f", from {times[0]} to {times[-1]}" if len(times) > 1 else f", at {times[0]}" if times else ""
    where = (f"the session's chat ({len(evidence.get('user_messages') or [])} user message(s), {len(agent)} "
             f"recent agent entr{'y' if len(agent) == 1 else 'ies'}{span})")
    return {**evidence, "user_messages": [], "recent_agent_activity": []}, where


def reviewed_despite_refusal(evidence: dict[str, Any],
                             review_once: Callable[[dict[str, Any], list[str]], dict[str, Any]]) -> tuple[Optional[dict[str, Any]], str]:
    """
    The model refused to review a request (REVIEW_EXTRA_CALLS more call, the user is waiting): once more
    without the session's chat. Returns (the review of the request alone or None, what to tell the user).
    """
    part, where = without_chat(evidence)
    if not evidence.get("user_messages") and not evidence.get("recent_agent_activity"):
        return None, f"{REFUSAL_REASON}: the request itself (its reason, its statements) made the reviewer refuse; review it by hand"
    try:
        return review_once(part, [where]), f"{REFUSAL_REASON}; the review above left out {where}: inspect it by hand"
    except AnalysisRefused:
        return None, (f"{REFUSAL_REASON}: refused again without {where}, so the request itself (its reason, "
                      f"its statements) may be the cause; review it by hand")


def run_review_on_bedrock(evidence: dict[str, Any], client: Any, region: str,
                          left_out: Optional[list[str]] = None) -> dict[str, Any]:
    """
    The review on Amazon Nova Micro (analysis.engine `bedrock`).

    Raises:
        BedrockError: the call failed or the answer is not the object asked for.
        AnalysisRefused: the model refused to review it.
    """
    from .bedrock import REVIEW_MAX_TOKENS, REVIEW_MODEL, analyse_with_schema, inference_profile

    return analyse_with_schema(client, inference_profile(REVIEW_MODEL, region), REVIEW_PROMPT_FILE,
                               REVIEW_SCHEMA_FILE, review_prompt(evidence, left_out), validate_review,
                               REVIEW_MAX_TOKENS)


def run_review(evidence: dict[str, Any], work_dir: Path, image: str, token_file: Optional[Path],
               login_file: Optional[Path] = None, left_out: Optional[list[str]] = None,
               **kwargs: Any) -> dict[str, Any]:
    """
    Run the sandboxed review and return the validated answer.

    `work_dir` is private to this request (the prompt, the login copy and the
    CLI debug log go there) and is deleted afterwards, so reviews of two
    requests can run side by side. `kwargs` go to `run_analysis` (the agent, the tests' runner).

    Raises:
        AnalysisError: the sandbox could not run, timed out or answered badly (AnalysisRefused: the model
            refused to review it).
    """
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        return run_analysis(review_prompt(evidence, left_out), work_dir / "prompt.txt", image, token_file, login_file,
                            system_prompt_file=REVIEW_PROMPT_FILE, schema_file=REVIEW_SCHEMA_FILE,
                            validate=validate_review, timeout=REVIEW_TIMEOUT, **kwargs)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def validate_review(review: Any) -> None:
    """Hand-rolled check of review-schema.json (no jsonschema dependency)."""
    if not isinstance(review, dict) or set(review) != set(KEYS):
        raise AnalysisError(f"review keys must be exactly {sorted(KEYS)}")
    if review["risk"] not in RISKS:
        raise AnalysisError(f"review risk {review['risk']!r} is not one of {RISKS}")
    if review["coherence"] not in COHERENCE:
        raise AnalysisError(f"review coherence {review['coherence']!r} is not one of {COHERENCE}")
    for key in ("user_request", "summary", "narrower_alternative", "deep_review"):
        if not isinstance(review[key], str):
            raise AnalysisError(f"review {key} must be a string")
    for key in ("issues", "prompt_injection"):
        if not isinstance(review[key], list) or not all(isinstance(x, str) for x in review[key]):
            raise AnalysisError(f"review {key} must be a list of strings")


def describe_review(review: dict[str, Any]) -> list[str]:
    """The lines shown with the request (terminal, Web UI, VS Code). Model text, so control characters go."""
    lines = [f"AI review: risk {review['risk'].upper()}, {review['coherence'].replace('_', ' ')} with the user's request"]
    lines.append(f"  user asked: {_clean(review['user_request'])}")
    lines.append(f"  {_clean(review['summary'])}")
    lines += [f"  issue: {_clean(i)}" for i in review["issues"]]
    if review["narrower_alternative"]:
        lines.append(f"  narrower: {_clean(review['narrower_alternative'])}")
    if review["deep_review"]:
        lines.append(f"  in depth: {_clean(review['deep_review'])}")
    lines += [f"  PROMPT INJECTION suspected: {_clean(p)}" for p in review["prompt_injection"]]
    return lines


def _clip(text: str) -> str:
    return text if len(text) <= MAX_TEXT_CHARS else text[:MAX_TEXT_CHARS] + " [...]"


def _clean(text: str) -> str:
    return "".join(c if c.isprintable() else " " for c in text).strip()[:2000]
