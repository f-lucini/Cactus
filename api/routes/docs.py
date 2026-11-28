"""
The project's documentation, served to the Web UI's Documentation page.

The pages are the repository's own Markdown files (README.md, docs/*.md and
docs/design/*.md), read from the checkout the API runs from; nothing is
copied or generated.
"""

import functools
import math
import posixpath
import re
import subprocess  # nosec B404: git ls-files on the checkout, no user input
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel

from cactus.assistant import STOPWORDS, Page, load_sections

from ..models import ErrorResponse


router = APIRouter(prefix="/documentation", tags=["documentation"])

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DOCS_DIR = REPO_ROOT / "docs"
DESIGN_DIR = DOCS_DIR / "design"

# name -> (section, title, file), in reading order: the overview, then setting
# up, then the features by pillar (permissions and oversight, governance,
# sessions), then the reference, then how it works inside, then how to work on
# it. The UI groups the index by section and links each page to the next.
PAGES: dict[str, tuple[str, str, Path]] = {
    "readme": ("Overview", "What is Cactus?", REPO_ROOT / "README.md"),
    "getting-started": ("Get started", "Getting started", DOCS_DIR / "getting-started.md"),
    "aws-setup": ("Get started", "Setting up AWS", DOCS_DIR / "aws-setup.md"),
    "cli": ("Get started", "Using the terminal", DOCS_DIR / "cli.md"),
    "ui": ("Get started", "Web UI and VS Code", DOCS_DIR / "ui.md"),
    "session-policies": ("Permissions and oversight", "Session policies", DOCS_DIR / "session-policies.md"),
    "permission-requests": ("Permissions and oversight", "Permission requests", DOCS_DIR / "permission-requests.md"),
    "reports": ("Permissions and oversight", "Reports and monitoring", DOCS_DIR / "reports.md"),
    "budget": ("Governance", "Session budget", DOCS_DIR / "budget.md"),
    "egress": ("Governance", "Network access", DOCS_DIR / "egress.md"),
    "git": ("Governance", "Git security", DOCS_DIR / "git.md"),
    "container": ("Governance", "Agent tools", DOCS_DIR / "container.md"),
    "remote": ("Sessions", "Remote sessions", DOCS_DIR / "remote.md"),
    "usage-limits": ("Sessions", "Limits and scheduling", DOCS_DIR / "usage-limits.md"),
    "telegram": ("Sessions", "Telegram", DOCS_DIR / "telegram.md"),
    "configuration": ("Reference", "Configuration", DOCS_DIR / "configuration.md"),
    "agents-and-editors": ("Reference", "Agents and editors", DOCS_DIR / "agents-and-editors.md"),
    "sign-in": ("Reference", "Agent sign-in", DOCS_DIR / "sign-in.md"),
    "platforms": ("Reference", "Platforms and engines", DOCS_DIR / "platforms.md"),
    "troubleshooting": ("Reference", "Troubleshooting", DOCS_DIR / "troubleshooting.md"),
    "updating": ("Reference", "Updating", DOCS_DIR / "updating.md"),
    "design-overview": ("Architecture and design", "How Cactus works", DESIGN_DIR / "overview.md"),
    "design-container": ("Architecture and design", "Container design", DESIGN_DIR / "container.md"),
    "design-remote": ("Architecture and design", "Remote design", DESIGN_DIR / "remote.md"),
    "development": ("Contribute", "Development", DOCS_DIR / "development.md"),
    "contributing": ("Contribute", "Contributing", DOCS_DIR / "contributing.md"),
}

# `[text](docs/cli.md#anchor)` in the files -> `#/docs/cli#anchor` in the page,
# so the links between documents keep working inside the UI. A link is
# resolved against the page's own directory, as a Markdown viewer does.
_LINK = re.compile(r"\]\(((?:\.\./|\./)*(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+\.md)(#[^)]*)?\)")


class DocPage(BaseModel):
    name: str
    section: str
    title: str
    path: str
    base: str  # the page's directory relative to the repository ("" or "docs"): relative links resolve against it
    markdown: str
    previous: Optional[str] = None  # the page before and after it in reading order
    next: Optional[str] = None


# Repository files a documentation link may open (read-only, as text): the
# sources the docs point at, never the user's data, the virtualenv or node_modules.
FILE_ROOTS = ("src", "api", "docs", "examples", "templates", "tests", "ui/web/src", "ui/vscode-extension/src")
FILE_NAMES = ("README.md", "SECURITY.md", "LICENSE", "NOTICE", "AGENTS.md", "pyproject.toml")
FILE_SUFFIXES = (".py", ".md", ".yaml", ".yml", ".json", ".toml", ".ts", ".tsx", ".html", ".sh", "")
MAX_FILE_BYTES = 512 * 1024


@functools.lru_cache(maxsize=1)
def tracked_files() -> Optional[frozenset[str]]:
    """
    The files git tracks in the checkout, read once: what the roots above hold
    besides them is the user's own (a platform run's logs and keys under
    tests/, a local configuration), never a file the documentation links,
    and these endpoints answer without the token. None when git cannot say
    (no git, not a clone): the roots and suffixes alone decide then.
    """
    try:
        listed = subprocess.run(["git", "-C", str(REPO_ROOT), "ls-files", "-z"], capture_output=True,  # nosec B603 B607
                                timeout=30, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return frozenset(name for name in listed.stdout.decode("utf-8", "replace").split("\0") if name)


# Cactus's own source the help assistant may read (`assistant_code`): the code, its templates and example
# settings, never the tests (their fixtures look like real settings) nor anything git does not track.
SOURCE_ROOTS = ("src", "api", "templates", "examples", "companion", "ui/web/src", "ui/vscode-extension/src")
SOURCE_SUFFIXES = (".py", ".ts", ".tsx", ".yaml", ".yml", ".sh", "")


def source_files() -> list[str]:
    """The tracked source files under SOURCE_ROOTS; none when git cannot say which files are tracked."""
    tracked = tracked_files()
    if tracked is None:
        return []
    return sorted(name for name in tracked
                  if any(name.startswith(root + "/") for root in SOURCE_ROOTS)
                  and Path(name).suffix in SOURCE_SUFFIXES
                  and not any(part.startswith(".") for part in name.split("/")))


class DocSummary(BaseModel):
    name: str
    section: str
    title: str
    available: bool


class DocHit(BaseModel):
    page: str
    title: str  # the page's
    heading: str
    anchor: str  # "" for the text above the page's first heading
    snippet: str


def _by_file() -> dict[str, str]:
    """Each page's file, relative to the repository (`docs/cli.md`), -> its name."""
    return {path.relative_to(REPO_ROOT).as_posix(): name for name, (_, _, path) in PAGES.items()}


def _rewrite_links(markdown: str, base: str = "docs") -> str:
    """`base`: the page's directory relative to the repository ("" for README.md)."""
    names = _by_file()

    def replace(match: re.Match) -> str:
        name = names.get(posixpath.normpath(posixpath.join(base, match.group(1))))
        if name is None:
            return match.group(0)
        return f"](#/docs/{name}{match.group(2) or ''})"

    return _LINK.sub(replace, markdown)


@router.get("", response_model=list[DocSummary], summary="List the documentation pages")
def list_docs() -> list[DocSummary]:
    return [DocSummary(name=name, section=section, title=title, available=path.is_file())
            for name, (section, title, path) in PAGES.items()]


@router.get(
    "/file",
    summary="A repository file a documentation link points at, as plain text",
    responses={404: {"model": ErrorResponse, "description": "Not a file the documentation may open"}},
)
def get_file(path: str = Query(..., max_length=512, description="Path relative to the repository root")) -> PlainTextResponse:
    relative = path.strip().lstrip("/")
    parts = relative.split("/")
    allowed = (
        _plain_relative(relative)
        and (relative in FILE_NAMES or any(relative == r or relative.startswith(r + "/") for r in FILE_ROOTS))
        and ".." not in parts
        and not any(p.startswith(".") for p in parts)
        and Path(relative).suffix in FILE_SUFFIXES
        and (tracked_files() is None or relative in tracked_files())
    )
    target = (REPO_ROOT / relative) if allowed else None
    if target is None or not _inside_repo(target) or not target.is_file() or target.is_symlink():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Not a file the documentation can show: {path}")
    try:
        if target.stat().st_size > MAX_FILE_BYTES:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{path} is too large to show")
        text = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Cannot read {path}: {e}") from e
    # Shown as text by a link from the page: never as anything that runs.
    return PlainTextResponse(text, headers={"Content-Security-Policy": "default-src 'none'; sandbox"})


def _plain_relative(relative: str) -> bool:
    """
    Forward slashes only: on Windows a backslash is a separator too, and a drive
    or stream colon changes what the path names, so neither may get past the
    checks on the "/"-split parts. These endpoints answer without the token.
    """
    return ("\\" not in relative and ":" not in relative and "\0" not in relative
            # Windows drops a trailing dot or space: "x.tfstate." opens x.tfstate
            # while its suffix, "", passes the check on suffixes.
            and not any(p.endswith((".", " ")) for p in relative.split("/")))


def _inside_repo(target: Path) -> bool:
    try:
        return REPO_ROOT.resolve() in target.resolve().parents
    except (OSError, ValueError):
        return False


# Images the pages embed (the architecture diagram, the Web UI's screens and short animations): only these,
# only from here.
IMAGE_DIR = "docs/images/"
IMAGE_TYPES = {".svg": "image/svg+xml", ".png": "image/png", ".gif": "image/gif"}


@router.get(
    "/image",
    summary="An image a documentation page embeds",
    responses={404: {"model": ErrorResponse, "description": "Not an image the documentation embeds"}},
)
def get_image(path: str = Query(..., max_length=256, description="Path relative to the repository root")) -> FileResponse:
    relative = path.strip().lstrip("/")
    parts = relative.split("/")
    suffix = Path(relative).suffix.lower()
    target = REPO_ROOT / relative
    if (not _plain_relative(relative) or not _inside_repo(target)
            or not relative.startswith(IMAGE_DIR) or ".." in parts or any(p.startswith(".") for p in parts)
            or suffix not in IMAGE_TYPES or not target.is_file() or target.is_symlink()):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Not an image the documentation embeds: {path}")
    # An SVG opened on its own is a document: no scripts, nothing fetched.
    return FileResponse(target, media_type=IMAGE_TYPES[suffix], headers={
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'", "X-Content-Type-Options": "nosniff"})


# The filter's content matches: few, so the index stays an index.
MAX_HITS = 8
SNIPPET_CHARS = 140
_MARKUP = re.compile(r"!?\[([^\]]*)\]\([^)]*\)|[`*_>|#]")


def _words(query: str) -> list[str]:
    return [w for w in re.findall(r"\w+", query.lower()) if len(w) > 1 and w not in STOPWORDS]


def _comment(line: str) -> bool:
    """
    A line that is an HTML comment and nothing else (`<!-- cards -->`), the
    only kind the pages have and the only kind the Web UI hides: a snippet
    leaves it out, as the page does. Text, not markup: the snippet is shown
    as text, so nothing here is sanitising.
    """
    line = line.strip()
    return line.startswith("<!--") and line.endswith("-->")


def _prose(text: str) -> list[str]:
    """The section's lines without their Markdown, code blocks last: a sentence explains more than a command."""
    prose, code, fenced = [], [], False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
            continue
        if _comment(line):
            continue
        plain = " ".join(_MARKUP.sub(lambda m: m.group(1) or "", line).split())
        if plain:
            (code if fenced else prose).append(plain)
    return prose + code


def _snippet(text: str, words: list[str]) -> str:
    """The first line that holds a word of the query, cut around it."""
    lines = _prose(text)
    line = next((x for x in lines if any(re.search(r"\b" + re.escape(w), x.lower()) for w in words)),
                lines[0] if lines else "")
    found = [m.start() for w in words for m in [re.search(r"\b" + re.escape(w), line.lower())] if m]
    start = max(0, min(found or [0]) - SNIPPET_CHARS // 3)
    return ("…" if start else "") + line[start:start + SNIPPET_CHARS] + ("…" if start + SNIPPET_CHARS < len(line) else "")


def search(query: str, limit: int = MAX_HITS) -> list["DocHit"]:
    """
    The sections that hold every word of the query, each as the start of a
    word (`work` finds "worktree", `tree` does not), the best first: a word in
    the heading counts most, a rare word more than a common one. Not the help
    assistant's search, which cuts words short to find related sections for a
    model: a reader filtering the index wants the word they typed.
    """
    words = _words(query)
    if not words:
        return []
    pages = [Page(name, title, path) for name, (_section, title, path) in PAGES.items() if path.is_file()]
    sections = load_sections(pages)
    patterns = {w: re.compile(r"\b" + re.escape(w), re.IGNORECASE) for w in words}
    counts = [{w: (len(p.findall(s.heading)), len(p.findall(s.text))) for w, p in patterns.items()} for s in sections]
    df = {w: sum(1 for c in counts if sum(c[w])) for w in words}
    scored = []
    for s, c in zip(sections, counts, strict=True):
        if not all(sum(c[w]) for w in words):
            continue
        score = sum(math.log(1 + len(sections) / df[w]) * (4 * c[w][0] + math.log(1 + c[w][1])) for w in words)
        scored.append((score, s))
    scored.sort(key=lambda x: -x[0])
    return [DocHit(page=s.page, title=s.page_title, heading=s.heading if s.anchor else s.page_title,
                   anchor=s.anchor, snippet=_snippet(s.text, words)) for _score, s in scored[:limit]]


@router.get("/search", response_model=list[DocHit], summary="The documentation sections that best match a query")
def search_docs(q: str = Query(..., max_length=200)) -> list[DocHit]:
    return search(q)


@router.get(
    "/{name}",
    response_model=DocPage,
    summary="One documentation page as Markdown",
    responses={404: {"model": ErrorResponse, "description": "No such page"}},
)
def get_doc(name: str) -> DocPage:
    entry = PAGES.get(name)
    if entry is None or not entry[2].is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No documentation page {name!r}")
    section, title, path = entry
    try:
        markdown = path.read_text(encoding="utf-8")
    except OSError as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Cannot read {path}: {e}") from e
    base = path.parent.relative_to(REPO_ROOT).as_posix()
    names = list(PAGES)
    index = names.index(name)
    return DocPage(name=name, section=section, title=title, path=str(path), base="" if base == "." else base,
                   markdown=_rewrite_links(markdown, "" if base == "." else base),
                   previous=names[index - 1] if index > 0 else None,
                   next=names[index + 1] if index + 1 < len(names) else None)
