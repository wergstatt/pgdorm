import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from docsgen import bench_interactive, callouts, comics, components, urls
from docsgen.cast import CAST
from docsgen.paths import DOCS_DIR, EXAMPLES_DIR
from docsgen.render import stats
from docsgen.story import ACTS, PAGES, chapters, page_by_path

_COMIC_BLOCK_RE = re.compile(r"<!-- dorm:comic\b.*?<!-- /dorm:comic -->\n?", re.DOTALL)
_SKIP_BLOCK_RE = re.compile(r"<!-- site:skip -->.*?<!-- /site:skip -->\n?", re.DOTALL)
_NAV_BLOCK_RE = re.compile(r"<!-- dorm:nav\b.*?<!-- /dorm:nav -->\n?", re.DOTALL)
_DORM_MARKER_RE = re.compile(r"<!-- /?dorm:[^>]*-->\n?")
_SVG_BLOCK_RE = re.compile(r"<svg\b[^>]*>.*?</svg>", re.DOTALL)
_MULTI_BLANK_RE = re.compile(r"\n{3,}")


def strip_markdown_twin(text: str) -> str:
    """Remove comic strips, nav pagers, dorm markers, site-skip blocks, and inline SVGs."""
    out = _COMIC_BLOCK_RE.sub("", text)
    out = _SKIP_BLOCK_RE.sub("", out)
    out = _NAV_BLOCK_RE.sub("", out)
    out = _DORM_MARKER_RE.sub("", out)
    out = _SVG_BLOCK_RE.sub("", out)
    return _MULTI_BLANK_RE.sub("\n\n", out).strip()


_LLMS_FULL_PATHS: tuple[str, ...] = (
    "guide/first-shift.md",
    "guide/house-rules-and-errors.md",
    "guide/when-not-to-use.md",
)
_LLMS_INDEX_SECTIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Get Started",
        (
            "guide/first-shift.md",
            "guide/why-pgdorm.md",
            "guide/when-not-to-use.md",
            "guide/house-rules-and-errors.md",
            "guide/production-apps.md",
            "guide/rbac-and-rls.md",
            "guide/extensions-and-jsonb.md",
            "guide/cloud-postgres.md",
            "guide/prepared-queries.md",
            "guide/library-authors.md",
            "guide/stability-and-semver.md",
        ),
    ),
    (
        "Feature Guides",
        (
            "guide/sql-branch-coverage.md",
            "guide/codegraph.md",
            "story/20_testing_your_app.md",
            "guide/migrations-quickstart.md",
            "migrations/cookbook.md",
        ),
    ),
    (
        "Adopt Existing Databases",
        (
            "assimilation/index.md",
            "guide/porting-existing-apps.md",
            "guide/coming-from-other-orms.md",
        ),
    ),
    (
        "Benchmarks",
        (
            "benchmarks/index.md",
            "benchmarks/trade-offs.md",
            "benchmarks/package-footprint.md",
        ),
    ),
)


def _page_title(doc_path: str) -> str:
    page = page_by_path(doc_path)
    if page is not None:
        return page.title
    src = DOCS_DIR / doc_path
    if src.is_file():
        for line in src.read_text(encoding="utf-8").splitlines():
            if line.startswith("# "):
                return line.removeprefix("# ").strip()
    return doc_path


def _llms_link(base_url: str, doc_path: str) -> str:
    prefix = base_url.rstrip("/")
    return f"{prefix}/{doc_path}" if prefix else f"/{doc_path}"


def render_llms_txt(site_url: str = "") -> str:
    """Render an llmstxt.org-compatible map linking to raw Markdown twins."""
    lines = [
        "# pgdorm",
        "",
        "> 100%-PostgreSQL typed Python ORM with a Rust 1-RTT binary wire pipeline, "
        "constant SQL shapes, and structural SQL AST branch coverage proven directly "
        "inside live PostgreSQL.",
        "",
        f"Full concatenated reference: [{_llms_link(site_url, 'llms-full.txt')}]"
        f"({_llms_link(site_url, 'llms-full.txt')})",
        "",
    ]
    for heading, doc_paths in _LLMS_INDEX_SECTIONS:
        entries = [p for p in doc_paths if (DOCS_DIR / p).is_file()]
        if not entries:
            continue
        lines.append(f"## {heading}")
        lines.append("")
        for rel in entries:
            lines.append(f"- [{_page_title(rel)}]({_llms_link(site_url, rel)})")
        lines.append("")
    ref_pages = [
        p for p in PAGES if p.path.startswith("reference/") and (DOCS_DIR / p.path).is_file()
    ]
    if ref_pages:
        lines.append("## Reference")
        lines.append("")
        for p in ref_pages:
            lines.append(f"- [{p.title}]({_llms_link(site_url, p.path)})")
        lines.append("")
    return "\n".join(lines)


def render_llms_full_txt() -> str:
    """Concatenate Quickstart, House Rules, When NOT to Use, and Reference."""
    ref_paths = [p.path for p in PAGES if p.path.startswith("reference/")]
    ordered = [*_LLMS_FULL_PATHS, *ref_paths]
    chunks: list[str] = []
    for rel in ordered:
        src = DOCS_DIR / rel
        if not src.is_file():
            continue
        cleaned = strip_markdown_twin(src.read_text(encoding="utf-8"))
        chunks.append(f"<!-- source: {rel} -->\n\n{cleaned}")
    return "\n\n---\n\n".join(chunks) + "\n"


def on_page_markdown(markdown: str, *, page: Any, config: Any, files: Any) -> str:
    """Upgrade the GitLab-readable markdown into site components (comics, callouts, cards)."""
    _ = files
    src_path = str(page.file.src_path)
    story_page = page_by_path(src_path)
    repo_url = config.get("repo_url")
    if story_page is not None and story_page.kind == "home":
        page.meta.setdefault("template", "home.html")
        page.meta.setdefault("hide", ["navigation", "toc", "path"])
    if src_path in {"benchmarks/index.md", "assimilation/index.md"}:
        page.meta.setdefault("hide", ["toc"])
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
    _ = (config, files)
    base = components.site_base(page.url)
    out = components.inline_diagrams(html)
    out = components.inline_erds(out)
    out = bench_interactive.inject_bench_ui(out, page.url)
    out = components.upgrade_report_checklists(out)
    out = components.make_scrollwraps_focusable(out)
    return components.link_first_glossary_abbrs(out, page.url, base)


def on_post_page(output: str, *, page: Any, config: Any) -> str:
    _ = (page, config)
    return components.swap_nav_links(components.patch_material_a11y(output))


def on_post_build(*, config: Any) -> None:
    site_dir = Path(str(config["site_dir"]))
    site_url = str(config.get("site_url", "") or "")
    favicon_png = site_dir / "assets" / "images" / "favicon.png"
    if favicon_png.is_file():
        favicon_png.unlink()
    twin_paths = list(dict.fromkeys([*(p.path for p in PAGES), *_LLMS_FULL_PATHS]))
    for rel in twin_paths:
        src = DOCS_DIR / rel
        if not src.is_file():
            continue
        twin = site_dir / rel
        twin.parent.mkdir(parents=True, exist_ok=True)
        cleaned = strip_markdown_twin(src.read_text(encoding="utf-8")) + "\n"
        twin.write_text(cleaned, encoding="utf-8")
    (site_dir / "llms.txt").write_text(render_llms_txt(site_url), encoding="utf-8")
    (site_dir / "llms-full.txt").write_text(render_llms_full_txt(), encoding="utf-8")
    for src_name, dst_name in (("try_pgdorm.py", "try.py"), ("audit_postgres.py", "audit.py")):
        script_src = EXAMPLES_DIR / src_name
        if script_src.is_file():
            (site_dir / dst_name).write_text(
                script_src.read_text(encoding="utf-8"), encoding="utf-8"
            )
    urls.emit_redirects(site_dir)


def _site_url(doc_path: str) -> str:
    """Directory-URL of a docs page relative to site root (`story/01_x.md` -> `story/01_x/`)."""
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
    act_pages = {p.act: p for p in PAGES if p.kind == "act" and p.section == "The Story"}
    context["dorm"] = {
        "acts": [
            {
                "number": a.number,
                "label": a.label,
                "title": a.title,
                "period": a.period,
                "tagline": a.tagline,
                "url": _site_url(
                    act_pages[a.number].path
                    if a.number in act_pages
                    else next(ch.path for ch in chapters() if ch.act == a.number)
                ),
                "chapters": [
                    {
                        "chapter": ch.chapter,
                        "act": ch.act,
                        "act_label": a.label,
                        "title": ch.nav,
                        "tech_title": ch.tech_nav,
                        "pitch": ch.pitch,
                        "features": ch.features,
                        "url": _site_url(ch.path),
                    }
                    for ch in chapters()
                    if ch.act == a.number
                ],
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
