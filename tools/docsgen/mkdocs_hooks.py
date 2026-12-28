import importlib
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from docsgen import bench_interactive, callouts, comics, components, llms, urls
from docsgen.build_diagrams import build_generated_diagrams, generated_diagram_paths
from docsgen.cast import CAST
from docsgen.llms import (
    render_llms_full_txt,
    render_llms_txt,
    render_robots_txt,
    strip_markdown_twin,
)
from docsgen.paths import BUILD_DIAGRAMS_DIR, BUILD_SITE_DIR, DOCS_DIR, EXAMPLES_DIR
from docsgen.regions import expand_build_time_regions
from docsgen.render import stats
from docsgen.story import ACTS, PAGES, chapters, page_by_path

__all__ = (
    "on_files",
    "on_page_content",
    "on_page_context",
    "on_page_markdown",
    "on_post_build",
    "on_post_page",
    "on_pre_build",
    "render_llms_full_txt",
    "render_llms_txt",
    "render_robots_txt",
    "strip_markdown_twin",
)


def on_pre_build(*, config: Any) -> None:
    """Render input-hash-cached build-time `arch-*.svg` and `bench-*.svg` diagrams."""
    _ = config
    build_generated_diagrams(BUILD_DIAGRAMS_DIR)


def on_files(files: Any, *, config: Any) -> Any:
    """Expose build-time diagrams to MkDocs link validation and static asset emission."""
    file_cls = importlib.import_module("mkdocs.structure.files").File

    existing = {f.src_uri for f in files}
    dest_dir = str(config["site_dir"])
    use_dir_urls = bool(config.get("use_directory_urls", True))
    for svg_path in generated_diagram_paths(BUILD_DIAGRAMS_DIR):
        rel_uri = f"assets/art/diagrams/{svg_path.name}"
        if rel_uri in existing or not svg_path.is_file():
            continue
        files.append(
            file_cls(
                path=rel_uri,
                src_dir=str(BUILD_SITE_DIR),
                dest_dir=dest_dir,
                use_directory_urls=use_dir_urls,
            )
        )
    return files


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
    text = expand_build_time_regions(DOCS_DIR / src_path, markdown)
    text = components.strip_site_skip(text)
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
    repo_url = config.get("repo_url") or llms.DEFAULT_REPO_URL
    favicon_png = site_dir / "assets" / "images" / "favicon.png"
    if favicon_png.is_file():
        favicon_png.unlink()
    llms.write_agent_outputs(site_dir, site_url=site_url, repo_url=str(repo_url))
    for src_name, dst_name in (("try_pgdorm.py", "try.py"), ("audit_postgres.py", "audit.py")):
        script_src = EXAMPLES_DIR / src_name
        if script_src.is_file():
            (site_dir / dst_name).write_text(
                script_src.read_text(encoding="utf-8"), encoding="utf-8"
            )
    urls.emit_redirects(site_dir)
    out_diagrams = site_dir / "assets" / "art" / "diagrams"
    out_diagrams.mkdir(parents=True, exist_ok=True)
    for svg_path in generated_diagram_paths(BUILD_DIAGRAMS_DIR):
        target = out_diagrams / svg_path.name
        if svg_path.is_file() and not target.is_file():
            target.write_text(svg_path.read_text(encoding="utf-8"), encoding="utf-8")


def _site_url(doc_path: str) -> str:
    """Directory-URL of a docs page relative to site root (`story/01_x.md` -> `story/01_x/`)."""
    if doc_path == "index.md":
        return "./"
    if doc_path.endswith("/index.md"):
        return doc_path.removesuffix("index.md")
    return doc_path.removesuffix(".md") + "/"


def on_page_context(context: dict[str, Any], *, page: Any, config: Any, nav: Any) -> dict[str, Any]:
    _ = (config, nav)
    src_path = str(page.file.src_path)
    base = components.site_base(page.url)
    context["dorm_md_src"] = src_path
    context["dorm_md_url"] = f"{base}{src_path}"

    story_page = page_by_path(src_path)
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
                "tech_title": a.tech_nav,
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
