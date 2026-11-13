"""
The Web UI's help assistant: questions about Cactus, answered from its
documentation (`assistant:`, on by default).

It runs where the analyses run: Claude (`assistant_model`, Sonnet by
default) or Codex at medium effort in the analysis sandbox, on the shared
login of the agent the config names, or Amazon Nova Lite with
`analysis.engine: bedrock` (analyzer.py, bedrock.py). Tool-less in both: the
model gets no file access. Its read-only access to the documentation is what
the host puts in the prompt: the pages' index and the sections that best
match the question, picked here by a small keyword search (BM25 over the
pages' sections, words cut to their first letters so that a question in
another language still meets the English terms it shares roots with). A few
thousand tokens a question instead of the whole documentation.

With `assistant_code` (on by default) the same search also picks a few
excerpts of Cactus's own source: the files git tracks in this checkout, which
are the code published on GitHub at the version installed (never the user's
workspace, nothing fetched from the network). They answer what the pages
leave out (what a message means, what a setting does exactly); the pages stay
the reference for how to use it.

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
CODEX_EFFORT = "medium"
BEDROCK_MAX_TOKENS = 2500
TIMEOUT = 240
# Two questions at a time at most: each one is a container.
MAX_RUNNING = 2

MAX_QUESTION_CHARS = 2000
MAX_TURNS = 6
MAX_TURN_CHARS = 1500
MAX_SECTION_CHARS = 5000
MAX_CONTEXT_CHARS = 30_000
MAX_SECTIONS = 10
MAX_ANSWER_CHARS = 8000
MAX_SOURCES = 6
# The source's excerpts: a top-level definition each (a function, a class, a component), cut short when long.
MAX_CODE_CHARS = 14_000
MAX_CODE_EXCERPTS = 5
MAX_EXCERPT_CHARS = 3500
MAX_CODE_FILE_BYTES = 512 * 1024
_TOP_LEVEL = {".py": re.compile(r"^(?:def |class |async def |@)"),
              ".ts": re.compile(r"^(?:export |function |const |interface |type )"),
              ".tsx": re.compile(r"^(?:export |function |const |interface |type )")}
LINES_PER_EXCERPT = 80  # files without definitions to cut at (YAML, shell): this many lines each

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


class Index:
    """BM25 over sections, a heading's words counting thrice: built once, searched per question."""

    def __init__(self, sections: Sequence[Section]):
        self.sections = list(sections)
        self.docs = [Counter(terms(s.text)) + Counter({t: 3 * n for t, n in Counter(terms(s.heading)).items()})
                     for s in self.sections]
        self.lengths = [sum(d.values()) or 1 for d in self.docs]
        self.average = sum(self.lengths) / len(self.lengths) if self.lengths else 1
        self.df = Counter(t for d in self.docs for t in d)

    def search(self, query: str, limit: int, budget: int) -> list[Section]:
        """The sections that best match `query`, within `budget` characters."""
        wanted = Counter(terms(query))
        if not wanted or not self.sections:
            return []
        k1, b, n = 1.2, 0.75, len(self.docs)
        scored = []
        for i, doc in enumerate(self.docs):
            score = 0.0
            for term, weight in wanted.items():
                tf = doc.get(term, 0)
                if tf:
                    idf = math.log(1 + (n - self.df[term] + 0.5) / (self.df[term] + 0.5))
                    score += weight * idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * self.lengths[i] / self.average))
            if score > 0:
                scored.append((score, i))
        picked, used = [], 0
        for _score, i in sorted(scored, reverse=True):
            if len(picked) >= limit:
                break
            if used + len(self.sections[i].text) > budget and picked:
                continue
            picked.append(self.sections[i])
            used += len(self.sections[i].text)
        return picked


def retrieve(sections: Sequence[Section], query: str, limit: int = MAX_SECTIONS,
             budget: int = MAX_CONTEXT_CHARS) -> list[Section]:
    """The sections that best match `query` (BM25, a heading's words counting thrice), within `budget` characters."""
    return Index(sections).search(query, limit, budget)


def excerpts_of(relative: str, text: str) -> list[Section]:
    """
    A source file cut at its top-level definitions (Python, TypeScript), or
    every LINES_PER_EXCERPT lines (YAML, shell): one excerpt each, its first
    line as its heading and `L<line>` as its anchor. The text before the first
    definition (a module's docstring, its imports) is an excerpt of its own.
    """
    lines = text.splitlines()
    starts = [0]
    top = _TOP_LEVEL.get(Path(relative).suffix)
    for number, line in enumerate(lines):
        if top is None:
            if number and number % LINES_PER_EXCERPT == 0:
                starts.append(number)
        # A decorator starts its definition: the `def` under it does not start another.
        elif number and top.match(line) and not (lines[number - 1].startswith("@") and not line.startswith("@")):
            starts.append(number)
    found = []
    for start, end in zip(starts, starts[1:] + [len(lines)], strict=True):
        chunk = "\n".join(lines[start:end]).strip()
        if chunk:
            heading = next((x.strip() for x in lines[start:end] if x.strip() and not x.startswith("@")), relative)[:160]
            found.append(Section(relative, relative, heading, f"L{start + 1}", chunk[:MAX_EXCERPT_CHARS]))
    return found


_code_lock = threading.Lock()
_code_index: tuple[Any, Optional[Index]] = (None, None)


def code_index(root: Path, files: Sequence[str]) -> Optional[Index]:
    """
    The index of the source files `files` (paths relative to `root`), built
    again only when one of them changed. Symbolic links and large files are
    left out.
    """
    global _code_index
    stats = []
    for relative in sorted(files):
        path = root / relative
        try:
            info = path.lstat()
        except OSError:
            continue
        if path.is_symlink() or not path.is_file() or info.st_size > MAX_CODE_FILE_BYTES:
            continue
        stats.append((relative, info.st_mtime_ns, info.st_size))
    key = (str(root), tuple(stats))
    with _code_lock:
        if _code_index[0] == key:
            return _code_index[1]
        sections: list[Section] = []
        for relative, _mtime, _size in stats:
            try:
                sections += excerpts_of(relative, (root / relative).read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                continue
        index = Index(sections) if sections else None
        _code_index = (key, index)
        return index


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
                 index: list[dict[str, Any]], code: Sequence[Section] = ()) -> str:
    data: dict[str, Any] = {
        "question": question,
        "conversation": history,
        "documentation": {
            "index": index,
            "sections": [{"page": s.page, "anchor": s.anchor, "page_title": s.page_title, "heading": s.heading,
                          "text": s.text} for s in found],
        },
    }
    if code:
        data["source"] = [{"file": s.page, "line": int(s.anchor[1:]), "heading": s.heading, "text": s.text}
                          for s in code]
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


def engine_label(config: Config, code: bool = False) -> str:
    """Where the assistant runs, as the Web UI says it, and whether it reads the source."""
    if config.analysis.bedrock:
        label = "Amazon Nova Lite on Bedrock"
    elif config.analysis.codex:
        label = f"Codex ({CODEX_EFFORT} effort) in the analysis sandbox"
    else:
        model = config.assistant_model
        name = model.capitalize() if model in ("haiku", "sonnet", "opus") else model
        label = f"Claude {name} in the analysis sandbox"
    return label + (", with Cactus's source" if code else "")


def ask(config: Config, pages: Sequence[Page], question: str, history: Sequence[Any] = (),
        layout: Optional[Layout] = None, runner: Any = None, bedrock_client: Any = None,
        source: Optional[tuple[Path, Sequence[str]]] = None) -> dict[str, Any]:
    """
    One question: pick the sections (and, with `source`, the excerpts of the
    code), ask the model, check the answer.

    Args:
        source: the checkout's root and its tracked source files, relative to
            it; None (or `assistant_code: false`) sends no code.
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
    reads_code = bool(config.assistant_code and source and source[1])
    code: list[Section] = []
    if reads_code and source:
        index = code_index(source[0], source[1])
        # The best sections' headings join the question: English words for a question asked in another language.
        bridge = " ".join(s.heading for s in found[:3])
        code = index.search(f"{query} {bridge}", MAX_CODE_EXCERPTS, MAX_CODE_CHARS) if index else []
    prompt = build_prompt(question, turns, found, page_index(pages, sections), code)
    if not _running.acquire(blocking=False):
        raise AssistantBusy("the assistant is already answering; try again in a moment")
    try:
        answer = _run(config, layout or Layout(), prompt, runner, bedrock_client)
    finally:
        _running.release()
    return {"answer": only_doc_links(answer["answer"].strip())[:MAX_ANSWER_CHARS], "on_topic": answer["on_topic"],
            "sources": known_sources(answer["sources"], sections, pages), "model": engine_label(config, reads_code)}


def _run(config: Config, layout: Layout, prompt: str, runner: Any, bedrock_client: Any) -> dict[str, Any]:
    from .bedrock import BedrockError

    try:
        if config.analysis.bedrock:
            from .bedrock import REPORT_MODEL, analyse_with_schema, analysis_client, inference_profile

            client, region = (bedrock_client, config.analysis.region or config.region or "us-east-1") \
                if bedrock_client is not None else analysis_client(config)
            return analyse_with_schema(client, inference_profile(REPORT_MODEL, region), SYSTEM_PROMPT_FILE,
                                       SCHEMA_FILE, prompt, validate_answer, BEDROCK_MAX_TOKENS)
        from .egress import analysis_policy

        sandbox = analysis_sandbox(config, layout)
        extra = {"runner": runner} if runner is not None else {}
        if runner is None:
            ensure_image(sandbox.image, context=sandbox.context, ca=sandbox.ca)
        quick = {"effort": CODEX_EFFORT} if sandbox.codex else {"model": config.assistant_model}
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
