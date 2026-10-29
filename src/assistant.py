"""
The Web UI's help assistant: questions about Cactus, answered from its
documentation (`assistant:`, on by default).

It runs where the analyses run and on their cheapest model: Claude Haiku (or
Codex at low effort) in the analysis sandbox, on the shared login of the
agent the config names, or Amazon Nova Micro with `analysis.engine: bedrock`
(analyzer.py, bedrock.py). Tool-less in both: the model gets no file access.
Its read-only access to the documentation is what the host puts in the
prompt: the pages' index and the sections that best match the question,
picked here by a small keyword search (BM25 over the pages' sections, words
cut to their first letters so that a question in another language still meets
the English terms it shares roots with). A few thousand tokens a question
instead of the whole documentation.

The answer is a JSON object (sandbox/assistant-schema.json): the text, whether
the question was about Cactus, and the sections it drew on. The host keeps
only sources that exist, and only links into the documentation: anything else
the model wrote as a link is shown as text.

Its guardrails are in its system prompt (sandbox/assistant-prompt.md): Cactus
only, from the documentation only, never how to get around the tool's own
controls. The question, the conversation and the documentation go in as data,
delimited by a nonce like the analyses' evidence. No session data is sent:
not the chat, not CloudTrail, not the configuration.
"""

import json
import math
import re
import shutil
import threading
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Sequence

from .analyzer import ANALYZER_DIR, AnalysisError, analysis_sandbox, ensure_image, make_nonce, run_analysis, wrap_evidence
from .config import Config, Layout

SYSTEM_PROMPT_FILE = ANALYZER_DIR / "assistant-prompt.md"
SCHEMA_FILE = ANALYZER_DIR / "assistant-schema.json"
SANDBOX_MODEL = "haiku"
CODEX_EFFORT = "low"
BEDROCK_MAX_TOKENS = 1500
TIMEOUT = 180
# Two questions at a time at most: each one is a container.
MAX_RUNNING = 2

MAX_QUESTION_CHARS = 2000
MAX_TURNS = 6
MAX_TURN_CHARS = 1500
MAX_SECTION_CHARS = 5000
MAX_CONTEXT_CHARS = 24_000
MAX_SECTIONS = 8
MAX_ANSWER_CHARS = 6000
MAX_SOURCES = 6

# Words too common to say what a question is about (English, and the Italian
# a question may come in); the rest are cut to STEM letters.
STOPWORDS = frozenset("""
a an and are as at be by can do does for from how i if in is it its my of on or so that the this to what when
where which who why will with you your me we our not no yes there their them then than into about
il lo la le gli un una uno di da del della dei delle che come cosa per con non si sono e ed o in su tra fra
mi ti ci vi al alla ai agli nel nella nei quando dove quale quali perche posso puoi voglio
""".split())
STEM = 4
_WORD = re.compile(r"[a-z0-9][a-z0-9_]*")
_HEADING = re.compile(r"^(#{1,6}) (.*)$")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")

_running = threading.BoundedSemaphore(MAX_RUNNING)


class AssistantError(Exception):
    """The question could not be answered (engine, sign-in, model)."""


class AssistantBusy(AssistantError):
    """Already MAX_RUNNING questions in flight."""


@dataclass(frozen=True)
class Page:
    """A documentation page: its name in the Web UI (#/docs/<name>), title and file."""

    name: str
    title: str
    path: Path


@dataclass(frozen=True)
class Section:
    page: str
    page_title: str
    heading: str
    anchor: str  # as the Web UI's Markdown gives the heading (slugify)
    text: str


def slugify(text: str) -> str:
    """The id the Web UI's Markdown gives a heading (components/Markdown.tsx)."""
    text = re.sub(r"[^\w\s-]", "", text.lower().replace("`", ""), flags=re.ASCII).strip()
    return re.sub(r"\s+", "-", text)


def sections_of(page: Page, markdown: str) -> list[Section]:
    """The page cut at its headings; the text before the first one belongs to the page itself (anchor "")."""
    found: list[Section] = []
    heading, anchor, lines = page.title, "", []
    fenced = False

    def flush() -> None:
        text = "\n".join(lines).strip()
        if text:
            found.append(Section(page.name, page.title, heading, anchor, text[:MAX_SECTION_CHARS]))

    for line in markdown.splitlines():
        if line.startswith("```"):
            fenced = not fenced
        match = None if fenced else _HEADING.match(line)
        if match:
            flush()
            heading = match.group(2).rstrip("#").strip()
            anchor, lines = slugify(heading), []
        else:
            lines.append(line)
    flush()
    return found


def load_sections(pages: Sequence[Page]) -> list[Section]:
    sections: list[Section] = []
    for page in pages:
        try:
            sections += sections_of(page, page.path.read_text(encoding="utf-8"))
        except OSError:
            continue
    return sections


def terms(text: str) -> list[str]:
    return [w[:STEM] for w in _WORD.findall(text.lower()) if w not in STOPWORDS and len(w) > 1]


def retrieve(sections: Sequence[Section], query: str, limit: int = MAX_SECTIONS,
             budget: int = MAX_CONTEXT_CHARS) -> list[Section]:
    """The sections that best match `query` (BM25, a heading's words counting thrice), within `budget` characters."""
    wanted = Counter(terms(query))
    if not wanted or not sections:
        return []
    docs = [Counter(terms(s.text)) + Counter({t: 3 * n for t, n in Counter(terms(s.heading)).items()})
            for s in sections]
    lengths = [sum(d.values()) or 1 for d in docs]
    average = sum(lengths) / len(lengths)
    df = Counter(t for d in docs for t in d)
    k1, b = 1.2, 0.75
    scored = []
    for i, doc in enumerate(docs):
        score = 0.0
        for term, weight in wanted.items():
            tf = doc.get(term, 0)
            if tf:
                idf = math.log(1 + (len(docs) - df[term] + 0.5) / (df[term] + 0.5))
                score += weight * idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * lengths[i] / average))
        if score > 0:
            scored.append((score, i))
    picked, used = [], 0
    for _score, i in sorted(scored, reverse=True):
        if len(picked) >= limit:
            break
        if used + len(sections[i].text) > budget and picked:
            continue
        picked.append(sections[i])
        used += len(sections[i].text)
    return picked


def page_index(pages: Sequence[Page], sections: Sequence[Section]) -> list[dict[str, Any]]:
    """Every page with its main headings, so the model can point at a page it was not given."""
    return [{"page": p.name, "title": p.title,
             "sections": [s.heading for s in sections if s.page == p.name and s.anchor][:25]} for p in pages]


def clean_history(history: Sequence[Any]) -> list[dict[str, str]]:
    """The conversation so far (sent back by the page), last turns only, clipped."""
    turns = []
    for turn in list(history)[-MAX_TURNS:]:
        role = getattr(turn, "role", None) or (turn.get("role") if isinstance(turn, dict) else None)
        text = getattr(turn, "text", None) or (turn.get("text") if isinstance(turn, dict) else None)
        if role in ("user", "assistant") and isinstance(text, str) and text.strip():
            turns.append({"role": role, "text": text.strip()[:MAX_TURN_CHARS]})
    return turns


def build_prompt(question: str, history: list[dict[str, str]], found: Sequence[Section],
                 index: list[dict[str, Any]]) -> str:
    data = {
        "question": question,
        "conversation": history,
        "documentation": {
            "index": index,
            "sections": [{"page": s.page, "anchor": s.anchor, "page_title": s.page_title, "heading": s.heading,
                          "text": s.text} for s in found],
        },
    }
    prompt, _stripped = wrap_evidence(json.dumps(data, ensure_ascii=False), make_nonce(),
                                      intro="Answer the user's question about Cactus from the documentation below.")
    return prompt


def validate_answer(answer: Any) -> None:
    """Hand-rolled check of assistant-schema.json."""
    if not isinstance(answer, dict) or set(answer) != {"answer", "on_topic", "sources"}:
        raise AnalysisError("the answer's keys must be exactly answer, on_topic, sources")
    if not isinstance(answer["answer"], str) or not isinstance(answer["on_topic"], bool):
        raise AnalysisError("answer must be a string and on_topic true or false")
    if not isinstance(answer["sources"], list) or not all(
            isinstance(s, dict) and set(s) == {"page", "anchor"} and all(isinstance(v, str) for v in s.values())
            for s in answer["sources"]):
        raise AnalysisError("sources must be a list of {page, anchor} objects")


def only_doc_links(text: str) -> str:
    """Links into the documentation stay links; any other target is shown as text."""
    return _LINK.sub(lambda m: m.group(0) if m.group(2).startswith("#/docs/") else f"{m.group(1)} ({m.group(2)})",
                     text)


def known_sources(sources: list[dict[str, str]], sections: Sequence[Section],
                  pages: Sequence[Page]) -> list[dict[str, str]]:
    """The sources that exist, with their titles: a page, or a section of it."""
    titles = {p.name: p.title for p in pages}
    headings = {(s.page, s.anchor): s.heading for s in sections}
    kept, seen = [], set()
    for source in sources:
        page, anchor = source["page"].strip(), source["anchor"].strip().lstrip("#")
        if page not in titles:
            continue
        if (page, anchor) not in headings:
            anchor = ""
        if (page, anchor) in seen:
            continue
        seen.add((page, anchor))
        kept.append({"page": page, "anchor": anchor, "title": titles[page],
                     "heading": headings.get((page, anchor), "") if anchor else ""})
    return kept[:MAX_SOURCES]


def engine_label(config: Config) -> str:
    """Where the assistant runs, as the Web UI says it."""
    if config.analysis.bedrock:
        return "Amazon Nova Micro on Bedrock"
    if config.analysis.codex:
        return "Codex (low effort) in the analysis sandbox"
    return "Claude Haiku in the analysis sandbox"


def ask(config: Config, pages: Sequence[Page], question: str, history: Sequence[Any] = (),
        layout: Optional[Layout] = None, runner: Any = None, bedrock_client: Any = None) -> dict[str, Any]:
    """
    One question: pick the sections, ask the model, check the answer.

    Args:
        runner, bedrock_client: the tests' stand-ins for Docker and Bedrock.

    Returns:
        {answer, on_topic, sources: [{page, anchor, title, heading}], model}.

    Raises:
        AssistantBusy: too many questions in flight.
        AssistantError: the model could not run or answered badly.
    """
    question = question.strip()[:MAX_QUESTION_CHARS]
    if not question:
        raise AssistantError("ask a question")
    turns = clean_history(history)
    sections = load_sections(pages)
    query = " ".join([question] + [t["text"] for t in turns if t["role"] == "user"][-1:])
    found = retrieve(sections, query) or [s for s in sections if s.page == pages[0].name][:2]
    prompt = build_prompt(question, turns, found, page_index(pages, sections))
    if not _running.acquire(blocking=False):
        raise AssistantBusy("the assistant is already answering; try again in a moment")
    try:
        answer = _run(config, layout or Layout(), prompt, runner, bedrock_client)
    finally:
        _running.release()
    return {"answer": only_doc_links(answer["answer"].strip())[:MAX_ANSWER_CHARS], "on_topic": answer["on_topic"],
            "sources": known_sources(answer["sources"], sections, pages), "model": engine_label(config)}


def _run(config: Config, layout: Layout, prompt: str, runner: Any, bedrock_client: Any) -> dict[str, Any]:
    from .bedrock import BedrockError

    try:
        if config.analysis.bedrock:
            from .bedrock import REVIEW_MODEL, analyse_with_schema, analysis_client, inference_profile

            client, region = (bedrock_client, config.analysis.region or config.region or "us-east-1") \
                if bedrock_client is not None else analysis_client(config)
            return analyse_with_schema(client, inference_profile(REVIEW_MODEL, region), SYSTEM_PROMPT_FILE,
                                       SCHEMA_FILE, prompt, validate_answer, BEDROCK_MAX_TOKENS)
        from .egress import analysis_policy

        sandbox = analysis_sandbox(config, layout)
        extra = {"runner": runner} if runner is not None else {}
        if runner is None:
            ensure_image(sandbox.image, context=sandbox.context, ca=sandbox.ca)
        quick = {"effort": CODEX_EFFORT} if sandbox.codex else {"model": SANDBOX_MODEL}
        work = layout.base / "assistant" / make_nonce()
        work.mkdir(parents=True, exist_ok=True)
        try:
            return run_analysis(prompt, work / "prompt.txt", sandbox.image, sandbox.token_file, sandbox.login_file,
                                system_prompt_file=SYSTEM_PROMPT_FILE, schema_file=SCHEMA_FILE,
                                validate=validate_answer, timeout=TIMEOUT, egress=analysis_policy(config),
                                agent=sandbox.agent, bedrock=sandbox.bedrock, other_logins_from=sandbox.other_logins,
                                **quick, **extra)
        finally:
            shutil.rmtree(work, ignore_errors=True)
    except (AnalysisError, BedrockError) as e:
        raise AssistantError(str(e)) from e
