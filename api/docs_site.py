"""
The documentation as a static site, for GitHub Pages: the Web UI's
Documentation page built on its own (`npm run build:docs` in ui/web, entry
src/docs-site) and, next to it, the pages as the API serves them, written
once as JSON by the same code (api/routes/docs.py). The local Web UI is
untouched: it keeps reading the API.

    python -m api.docs_site                  # build into ui/web/dist-docs
    python -m api.docs_site --serve 8000     # build, then show it on http://127.0.0.1:8000

Links to repository files open them on GitHub at the commit the site was
built from: the repository comes from --repository or, in GitHub Actions,
from its environment; without one those links do nothing.
"""

import argparse
import functools
import http.server
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

from cactus.assistant import STOPWORDS, Page, load_sections

from .routes.docs import IMAGE_DIR, IMAGE_TYPES, PAGES, REPO_ROOT, get_doc, list_docs

WEB_DIR = REPO_ROOT / "ui" / "web"
DEFAULT_OUT = WEB_DIR / "dist-docs"


def _write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def write_data(out: Path, repository: Optional[str] = None, ref: str = "main") -> None:
    """The site's data/ (index, pages, search sections, site) and the images the pages embed."""
    data = out / "data"
    if data.exists():
        shutil.rmtree(data)
    _write(data / "index.json", [d.model_dump() for d in list_docs()])
    for name, (_section, _title, path) in PAGES.items():
        if not path.is_file():
            continue
        page = get_doc(name)
        # The API gives the file's path on the host; a published page says only where it is in the repository.
        page.path = path.relative_to(REPO_ROOT).as_posix()
        _write(data / "pages" / f"{name}.json", page.model_dump())
    pages = [Page(name, title, path) for name, (_section, title, path) in PAGES.items() if path.is_file()]
    _write(data / "search.json", {
        "stopwords": sorted(STOPWORDS),
        "sections": [{"page": s.page, "title": s.page_title, "heading": s.heading, "anchor": s.anchor, "text": s.text}
                     for s in load_sections(pages)],
    })
    repository = repository.rstrip("/") if repository else None
    _write(data / "site.json", {"repository": repository, "source": f"{repository}/blob/{ref}" if repository else None})

    # Only what the API would serve as an image: docs/images/*.svg|png|gif, no links followed.
    images = out / IMAGE_DIR
    if images.exists():
        shutil.rmtree(images)
    images.mkdir(parents=True)
    for image in sorted((REPO_ROOT / IMAGE_DIR).iterdir()):
        if image.suffix.lower() in IMAGE_TYPES and image.is_file() and not image.is_symlink():
            shutil.copyfile(image, images / image.name)


def build_page(out: Path) -> None:
    """The Documentation page on its own (ui/web/vite.docs.config.ts); empties `out` first."""
    subprocess.run(["npm", "run", "build:docs", "--", "--outDir", str(out.resolve())], cwd=WEB_DIR, check=True)


def serve(out: Path, port: int) -> None:
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(out))
    with http.server.ThreadingHTTPServer(("127.0.0.1", port), handler) as server:
        print(f"Documentation site on http://127.0.0.1:{port}/ (Ctrl+C to stop)")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


def main(argv: Optional[list[str]] = None) -> int:
    # GitHub Actions says which repository and commit it builds.
    env_repo = (f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}"
                if os.environ.get("GITHUB_SERVER_URL") and os.environ.get("GITHUB_REPOSITORY") else None)
    parser = argparse.ArgumentParser(prog="python -m api.docs_site", description="Build the documentation as a static site.")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="where to write the site (default: ui/web/dist-docs)")
    parser.add_argument("--repository", default=env_repo,
                        help="the repository's web address (https://github.com/<owner>/<repo>), for links to its files")
    parser.add_argument("--ref", default=os.environ.get("GITHUB_SHA") or "main", help="the commit or branch those links open")
    parser.add_argument("--data-only", action="store_true", help="write only the pages' data, not the page (no npm)")
    parser.add_argument("--serve", type=int, metavar="PORT", help="then show the site on http://127.0.0.1:PORT")
    args = parser.parse_args(argv)

    if not args.data_only:
        build_page(args.out)
    write_data(args.out, args.repository, args.ref)
    print(f"Documentation site written to {args.out}")
    if not args.repository:
        print("No --repository: links to repository files will do nothing.", file=sys.stderr)
    if args.serve:
        serve(args.out, args.serve)
    return 0


if __name__ == "__main__":
    sys.exit(main())
