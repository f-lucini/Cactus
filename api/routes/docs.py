"""
The project's documentation, served to the Web UI's Documentation page.

The pages are the repository's own Markdown files (README.md and docs/*.md),
read from the checkout the API runs from; nothing is copied or generated.
`/api/docs` is taken by the OpenAPI page, hence `/api/documentation`.
"""

import re
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel

from ..models import ErrorResponse


router = APIRouter(prefix="/documentation", tags=["documentation"])

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DOCS_DIR = REPO_ROOT / "docs"

# name -> (title, file). The order is the order of the page's index.
PAGES: dict[str, tuple[str, Path]] = {
    "readme": ("Overview (README)", REPO_ROOT / "README.md"),
    "setup": ("Setup guide", DOCS_DIR / "SETUP.md"),
    "ui": ("Web UI and VS Code extension", DOCS_DIR / "ui-installation.md"),
    "security": ("Security model", DOCS_DIR / "SECURITY.md"),
    "audit": ("Auditing a session", DOCS_DIR / "AUDIT.md"),
    "extending": ("Adding extensions and tools", DOCS_DIR / "EXTENDING.md"),
    "ui-architecture": ("UI architecture", DOCS_DIR / "ui-architecture.md"),
}

# `[text](docs/SETUP.md#anchor)` in the files -> `#/docs/setup#anchor` in the page,
# so the links between documents keep working inside the UI.
_LINK = re.compile(r"\]\((?:\.\./|\./)?(?:docs/)?([A-Za-z0-9_.-]+\.md)(#[^)]*)?\)")


class DocPage(BaseModel):
    name: str
    title: str
    path: str
    base: str  # the page's directory relative to the repository ("" or "docs"): relative links resolve against it
    markdown: str


# Repository files a documentation link may open (read-only, as text): the
# sources the docs point at, never the user's data, the virtualenv or node_modules.
FILE_ROOTS = ("cactus", "api", "docs", "examples", "iam", "tests", "ui/web/src", "ui/vscode-extension/src")
FILE_NAMES = ("README.md", "PROMPT.md", "pyproject.toml")
FILE_SUFFIXES = (".py", ".md", ".yaml", ".yml", ".json", ".toml", ".ts", ".tsx", ".html", ".sh", "")
MAX_FILE_BYTES = 512 * 1024


class DocSummary(BaseModel):
    name: str
    title: str
    available: bool


def _by_file() -> dict[str, str]:
    return {path.name: name for name, (_, path) in PAGES.items()}


def _rewrite_links(markdown: str) -> str:
    names = _by_file()

    def replace(match: re.Match) -> str:
        name = names.get(match.group(1))
        if name is None:
            return match.group(0)
        return f"](#/docs/{name}{match.group(2) or ''})"

    return _LINK.sub(replace, markdown)


@router.get("", response_model=list[DocSummary], summary="List the documentation pages")
def list_docs() -> list[DocSummary]:
    return [DocSummary(name=name, title=title, available=path.is_file()) for name, (title, path) in PAGES.items()]


@router.get(
    "/file",
    summary="A repository file a documentation link points at, as plain text",
    responses={404: {"model": ErrorResponse, "description": "Not a file the documentation may open"}},
)
def get_file(path: str = Query(..., max_length=512, description="Path relative to the repository root")) -> PlainTextResponse:
    relative = path.strip().lstrip("/")
    parts = relative.split("/")
    allowed = (
        (relative in FILE_NAMES or any(relative == r or relative.startswith(r + "/") for r in FILE_ROOTS))
        and ".." not in parts
        and not any(p.startswith(".") for p in parts)
        and Path(relative).suffix in FILE_SUFFIXES
    )
    target = (REPO_ROOT / relative) if allowed else None
    if target is None or not target.is_file() or target.is_symlink():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Not a file the documentation can show: {path}")
    try:
        if target.stat().st_size > MAX_FILE_BYTES:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{path} is too large to show")
        text = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Cannot read {path}: {e}")
    return PlainTextResponse(text)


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
    if (not relative.startswith(IMAGE_DIR) or ".." in parts or any(p.startswith(".") for p in parts)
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
    if entry is None or not entry[1].is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No documentation page {name!r}")
    title, path = entry
    try:
        markdown = path.read_text(encoding="utf-8")
    except OSError as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Cannot read {path}: {e}")
    base = path.parent.relative_to(REPO_ROOT).as_posix()
    return DocPage(name=name, title=title, path=str(path), base="" if base == "." else base, markdown=_rewrite_links(markdown))
