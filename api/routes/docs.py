"""
The project's documentation, served to the Web UI's Documentation page.

The pages are the repository's own Markdown files (README.md, docs/*.md and
docs/design/*.md), read from the checkout the API runs from; nothing is
copied or generated.
"""

import posixpath
import re
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel

from ..models import ErrorResponse


router = APIRouter(prefix="/documentation", tags=["documentation"])

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DOCS_DIR = REPO_ROOT / "docs"
DESIGN_DIR = DOCS_DIR / "design"

# name -> (section, title, file), in reading order: the overview, then setting
# up and everyday use, then one page per feature, then the reference, then how
# it works inside. The UI groups the index by section and links each page to the next.
PAGES: dict[str, tuple[str, str, Path]] = {
    "readme": ("Overview", "What is Cactus?", REPO_ROOT / "README.md"),
    "getting-started": ("Get started", "Getting started", DOCS_DIR / "getting-started.md"),
    "aws-setup": ("Get started", "Setting up AWS", DOCS_DIR / "aws-setup.md"),
    "cli": ("Use", "Using the terminal", DOCS_DIR / "cli.md"),
    "ui": ("Use", "Web UI and VS Code", DOCS_DIR / "ui.md"),
    "session-policies": ("Features", "Session policies", DOCS_DIR / "session-policies.md"),
    "permission-requests": ("Features", "Permission requests", DOCS_DIR / "permission-requests.md"),
    "reports": ("Features", "Reports and monitoring", DOCS_DIR / "reports.md"),
    "agents-and-editors": ("Features", "Agents and editors", DOCS_DIR / "agents-and-editors.md"),
    "sign-in": ("Features", "Agent sign-in", DOCS_DIR / "sign-in.md"),
    "chat-journal": ("Features", "Chat journal", DOCS_DIR / "chat-journal.md"),
    "container": ("Features", "Container tools", DOCS_DIR / "container.md"),
    "egress": ("Features", "Network access", DOCS_DIR / "egress.md"),
    "git": ("Features", "Git security", DOCS_DIR / "git.md"),
    "configuration": ("Reference", "Configuration", DOCS_DIR / "configuration.md"),
    "platforms": ("Reference", "Platforms", DOCS_DIR / "platforms.md"),
    "container-engines": ("Reference", "Container engines", DOCS_DIR / "container-engines.md"),
    "troubleshooting": ("Reference", "Troubleshooting", DOCS_DIR / "troubleshooting.md"),
    "design-overview": ("Architecture and design", "How Cactus works", DESIGN_DIR / "overview.md"),
    "design-aws": ("Architecture and design", "AWS access", DESIGN_DIR / "aws-access.md"),
    "design-container": ("Architecture and design", "The container", DESIGN_DIR / "container.md"),
    "design-agents": ("Architecture and design", "Agents and editors", DESIGN_DIR / "agents-and-editors.md"),
    "design-journal": ("Architecture and design", "The journal and the analyses", DESIGN_DIR / "journal-and-analysis.md"),
    "design-platforms": ("Architecture and design", "Platforms and engines", DESIGN_DIR / "platforms.md"),
    "design-ui": ("Architecture and design", "Web UI and API", DESIGN_DIR / "web-ui.md"),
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
FILE_ROOTS = ("src", "api", "docs", "examples", "iam", "tests", "ui/web/src", "ui/vscode-extension/src")
FILE_NAMES = ("README.md", "PROMPT.md", "AGENTS.md", "pyproject.toml")
FILE_SUFFIXES = (".py", ".md", ".yaml", ".yml", ".json", ".toml", ".ts", ".tsx", ".html", ".sh", "")
MAX_FILE_BYTES = 512 * 1024


class DocSummary(BaseModel):
    name: str
    section: str
    title: str
    available: bool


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
    )
    target = (REPO_ROOT / relative) if allowed else None
    if target is None or not _inside_repo(target) or not target.is_file() or target.is_symlink():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Not a file the documentation can show: {path}")
    try:
        if target.stat().st_size > MAX_FILE_BYTES:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{path} is too large to show")
        text = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Cannot read {path}: {e}")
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


# Images the pages embed (the architecture diagram): only these, only from here.
IMAGE_DIR = "docs/images/"
IMAGE_TYPES = {".svg": "image/svg+xml", ".png": "image/png"}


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
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Cannot read {path}: {e}")
    base = path.parent.relative_to(REPO_ROOT).as_posix()
    names = list(PAGES)
    index = names.index(name)
    return DocPage(name=name, section=section, title=title, path=str(path), base="" if base == "." else base,
                   markdown=_rewrite_links(markdown, "" if base == "." else base),
                   previous=names[index - 1] if index > 0 else None,
                   next=names[index + 1] if index + 1 < len(names) else None)
