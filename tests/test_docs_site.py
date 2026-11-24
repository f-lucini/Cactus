"""The documentation as a static site (api/docs_site.py): the same pages as the API, nothing of the host."""

import json

import pytest

pytest.importorskip("fastapi")

from api import docs_site  # noqa: E402
from api.routes.docs import PAGES, REPO_ROOT, get_doc, list_docs  # noqa: E402


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def site(tmp_path):
    docs_site.write_data(tmp_path, "https://github.com/acme/cactus/", "0123abc")
    return tmp_path


def test_site_holds_the_api_pages(site):
    assert read(site / "data" / "index.json") == [d.model_dump() for d in list_docs()]
    for name, (_section, _title, path) in PAGES.items():
        page = read(site / "data" / "pages" / f"{name}.json")
        expected = get_doc(name).model_dump()
        # Only the path differs: where the file is in the repository, not on the machine that built the site.
        assert page["path"] == path.relative_to(REPO_ROOT).as_posix()
        assert {k: v for k, v in page.items() if k != "path"} == {k: v for k, v in expected.items() if k != "path"}


def test_site_names_no_host_path(site):
    for path in (site / "data").rglob("*.json"):
        assert str(REPO_ROOT) not in path.read_text(encoding="utf-8"), path


def test_search_sections_and_links(site):
    index = read(site / "data" / "search.json")
    assert "the" in index["stopwords"]
    assert {s["page"] for s in index["sections"]} == {n for n, (_s, _t, p) in PAGES.items() if p.is_file()}
    assert read(site / "data" / "site.json") == {"repository": "https://github.com/acme/cactus",
                                                "source": "https://github.com/acme/cactus/blob/0123abc"}


def test_site_copies_only_the_images(site):
    copied = sorted(p.name for p in (site / "docs" / "images").iterdir())
    assert copied and all(name.endswith((".png", ".svg", ".gif")) for name in copied)


def test_without_a_repository_file_links_are_off(tmp_path):
    docs_site.write_data(tmp_path)
    assert read(tmp_path / "data" / "site.json") == {"repository": None, "source": None}


def test_repository_from_github_actions(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")
    monkeypatch.setenv("GITHUB_REPOSITORY", "acme/cactus")
    monkeypatch.setenv("GITHUB_SHA", "feedbeef")
    assert docs_site.main(["--out", str(tmp_path), "--data-only"]) == 0
    assert read(tmp_path / "data" / "site.json")["source"] == "https://github.com/acme/cactus/blob/feedbeef"
