"""The Documentation page: the repository's own pages (api/routes/docs.py), rendered."""

import re

import pytest

pytestmark = pytest.mark.ui


def first_heading(path) -> str:
    """A page's `# title`, without its Markdown."""
    title = next(line[2:] for line in path.read_text(encoding="utf-8").splitlines() if line.startswith("# "))
    return re.sub(r"[`*]", "", re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", title)).strip()


def test_documentation_lists_every_page(page, sign_in, expect):
    from api.routes.docs import PAGES

    sign_in(page, "docs")
    nav = page.get_by_role("navigation", name="Documentation pages")
    expect(nav.get_by_role("link")).to_have_count(len(PAGES))
    for name, (_section, title, path) in PAGES.items():
        assert path.is_file(), f"{name}: {path} is listed but missing"
        expect(nav.get_by_role("link", name=title, exact=True)).to_have_attribute("href", f"#/docs/{name}")
    for section in {section for section, _, _ in PAGES.values()}:
        # Shown in capitals by the style sheet: compared without case.
        expect(nav.get_by_text(re.compile(f"^{re.escape(section)}$", re.I))).to_be_visible()

    # The search narrows the index to the titles that match, then lists the sections whose text does.
    search = nav.get_by_role("searchbox", name="Search the documentation")
    search.fill("trouble")
    expect(nav.get_by_role("link", name="Troubleshooting", exact=True)).to_be_visible()
    expect(nav.get_by_role("link", name="Getting started", exact=True)).to_have_count(0)
    search.fill("allowlist")
    hit = nav.locator("a.docs-hit", has_text="Turning on the allowlist")
    expect(hit).to_have_attribute("href", "#/docs/egress#turning-on-the-allowlist")
    expect(hit.locator("mark").first).to_have_text(re.compile("allowlist", re.I))
    hit.click()
    expect(page).to_have_url(re.compile(r"#/docs/egress#turning-on-the-allowlist$"))
    search.fill("nothing has this zzqx")
    expect(nav.get_by_text("Nothing matches.")).to_be_visible()


def test_documentation_renders_a_page_and_moves_on(page, sign_in, expect):
    from api.routes.docs import PAGES

    section, title, path = PAGES["configuration"]
    sign_in(page, "docs")
    page.get_by_role("navigation", name="Documentation pages").get_by_role("link", name=title, exact=True).click()
    expect(page).to_have_url(re.compile(r"#/docs/configuration$"))
    article = page.locator("article")
    expect(article.get_by_role("heading", level=1).first).to_have_text(first_heading(path))
    expect(article.get_by_text(section, exact=True).first).to_be_visible()  # the section above the page
    rail = page.get_by_role("complementary", name="On this page")
    expect(rail).to_contain_text("docs/configuration.md")
    expect(rail.get_by_role("link").first).to_be_visible()  # its headings

    # The pager leads to the next page in reading order.
    names = list(PAGES)
    following = names[names.index("configuration") + 1]
    article.get_by_role("link", name=re.compile(re.escape(PAGES[following][1]))).last.click()
    expect(page).to_have_url(re.compile(f"#/docs/{following}$"))
    expect(article.get_by_role("heading", level=1).first).to_have_text(first_heading(PAGES[following][2]))

    # The first page opens with its hero and a button to the next one.
    page.goto(page.url.split("#")[0] + "#/docs/" + names[0])
    expect(article.get_by_role("link", name=f"{PAGES[names[1]][1]} →", exact=True)).to_be_visible()  # not the pager's "Next ..."
