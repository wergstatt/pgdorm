import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from docsgen import callouts, comics, components  # noqa: E402
from docsgen.cast import CAST  # noqa: E402
from docsgen.render import stats  # noqa: E402
from docsgen.story import ACTS, PAGES, chapters, page_by_path  # noqa: E402


def on_page_markdown(markdown: str, *, page: Any, config: Any, files: Any) -> str:
    """Upgrade the GitLab-readable markdown into site components (comics, callouts, cards)."""
    _ = files
    src_path = str(page.file.src_path)
    story_page = page_by_path(src_path)
    repo_url = config.get("repo_url")
    if story_page is not None and story_page.kind == "home":
        page.meta.setdefault("template", "home.html")
        page.meta.setdefault("hide", ["navigation", "toc", "path"])
    if story_page is not None and story_page.kind in {"chapter", "act", "prologue", "epilogue"}:
        page.meta.setdefault("dorm_kind", story_page.kind)
    base = components.site_base(page.url)
    text = components.strip_site_skip(markdown)
    text = components.upgrade_regions(text, story_page, repo_url)
    text = comics.render_all(text, base)
    text = callouts.to_admonitions(text)
    text = components.rewrite_repo_links(text, src_path, repo_url)
    return components.fix_raw_img_paths(text, base)


def on_page_content(html: str, *, page: Any, config: Any, files: Any) -> str:
    _ = (page, config, files)
    return components.inline_diagrams(html)


def _site_url(doc_path: str) -> str:
    """Directory-URL of a docs page, relative to the site root (`story/01_x.md` -> `story/01_x/`)."""
    if doc_path == "index.md":
        return "./"
    if doc_path.endswith("/index.md"):
        return doc_path.removesuffix("index.md")
    return doc_path.removesuffix(".md") + "/"


def on_page_context(context: dict[str, Any], *, page: Any, config: Any, nav: Any) -> dict[str, Any]:
    _ = (config, nav)
    story_page = page_by_path(str(page.file.src_path))
    if story_page is None or story_page.kind != "home":
        return context
    n_examples, n_outputs, n_sql = stats()
    act_pages = {p.act: p for p in PAGES if p.kind == "act"}
    context["dorm"] = {
        "acts": [
            {
                "label": a.label,
                "title": a.title,
                "period": a.period,
                "tagline": a.tagline,
                "url": _site_url(act_pages[a.number].path),
            }
            for a in ACTS
        ],
        "chapters": [
            {
                "chapter": ch.chapter,
                "act": ch.act,
                "act_label": ACTS[(ch.act or 1) - 1].label,
                "title": ch.nav,
                "pitch": ch.pitch,
                "features": ch.features,
                "url": _site_url(ch.path),
            }
            for ch in chapters()
        ],
        "cast": CAST,
        "stats": {"examples": n_examples, "outputs": n_outputs, "statements": n_sql},
    }
    return context
