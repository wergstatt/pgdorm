import html
import posixpath
import re
from pathlib import Path

from docsgen.build_diagrams import resolve_diagram_path
from docsgen.examples import find_example_by_slug
from docsgen.nav_swap import pager_md, swap_nav_links
from docsgen.paths import DOCS_DIR, ERD_DIR, REPO_ROOT
from docsgen.regions import REGION_RE
from docsgen.render import peanuts
from docsgen.story import Page, acts_for_section

__all__ = (
    "docs_rel",
    "fix_raw_img_paths",
    "hero_html",
    "inline_diagrams",
    "inline_erds",
    "link_first_glossary_abbrs",
    "make_scrollwraps_focusable",
    "pager_md",
    "patch_material_a11y",
    "repo_href",
    "rewrite_repo_links",
    "site_base",
    "strip_site_skip",
    "swap_nav_links",
    "upgrade_regions",
    "upgrade_report_checklists",
)

_SKIP_RE = re.compile(r"<!-- site:skip -->.*?<!-- /site:skip -->\n?", re.DOTALL)
_MINUTES_RE = re.compile(r"⏱ (\d+) min")
_WIRE_RE = re.compile(
    r'<details class="wire" markdown="1">\n'
    r"<summary>(?P<summary>.*?)</summary>\n\n(?P<body>.*?)\n\n</details>",
    re.DOTALL,
)
_CONTENDER_RE = re.compile(
    r'<details class="contender" data-label="(?P<label>[^"]+)" markdown="1">\n'
    r"<summary>.*?</summary>\n\n(?P<body>.*?)\n\n</details>",
    re.DOTALL,
)
_RAW_IMG_RE = re.compile(r'(<img[^>]*\ssrc=")(?:\.\./)*assets/')
_MD_LINK_RE = re.compile(r"(?<!!)\[(?P<text>[^\]\n]+)\]\((?P<href>[^)\s]+)\)")
_DIAGRAM_IMG_RE = re.compile(
    r'<img\s[^>]*?src="[^"]*?assets/art/diagrams/(?P<file>[^"/]+\.svg)"[^>]*?/?>'
)
_ERD_LINK_IMG_RE = re.compile(
    r'(?:<p>\s*)?<a\s[^>]*?href="(?P<href>[^"]*?assets/erd/(?P<file>[^"/]+\.svg))"[^>]*>'
    r'\s*(?P<img><img\s[^>]*?src="[^"]*?assets/erd/(?P=file)"[^>]*?/?>)\s*</a>(?:\s*</p>)?'
)
_SVG_FIXED_DIM_RE = re.compile(r'\s(?:width|height)="\d+"')
_ERD_ID_PREFIX_RE = re.compile(r"\berd-([0-9a-f]{8})-")
_ALT_RE = re.compile(r'alt="(?P<alt>[^"]*)"')
_SVG_ROOT_RE = re.compile(r"<svg\b")
_REPORT_BOX_RE = re.compile(r'<div class="admonition report">.*?</div>', re.DOTALL)
_TASK_ITEM_RE = re.compile(
    r'<li class="task-list-item">\s*<label class="task-list-control">.*?</label>\s*',
    re.DOTALL,
)
_TABLE_BLOCK_RE = re.compile(r"<table(?:\s[^>]*)?>.*?</table>", re.DOTALL)
_HEADING_RE = re.compile(r"<h[1-6][^>]*>(?P<text>.*?)</h[1-6]>", re.DOTALL)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_ABBR_TOKEN_RE = re.compile(
    r"(?P<skip><(?:a|h[1-6]|summary|code|pre)\b[^>]*>.*?</(?:a|h[1-6]|summary|code|pre)>)"
    r"|(?P<abbr><abbr\b[^>]*>(?P<term>[^<]+)</abbr>)",
    re.DOTALL,
)

# Abbreviations in docs/includes/abbreviations.md that map to anchors in docs/guide/glossary.md.
GLOSSARY_ABBR_ANCHORS: dict[str, str] = {
    "RTT": "rtt",
    "RTTs": "rtt",
    "CTE": "cte",
    "CTEs": "cte",
    "RLS": "rls",
    "STI": "sti",
    "CTI": "cti",
    "UUIDv7": "uuidv7",
    "GiST": "gist",
}


def strip_site_skip(text: str) -> str:
    return _SKIP_RE.sub("", text)


def site_base(page_url: str) -> str:
    """Relative prefix from a built page (directory URLs) to the site root."""
    depth = page_url.strip("/").count("/") + 1 if page_url.strip("/") else 0
    return "../" * depth


def fix_raw_img_paths(text: str, base: str) -> str:
    return _RAW_IMG_RE.sub(lambda m: f"{m.group(1)}{base}assets/", text)


def repo_href(repo_url: str | None, repo_path: str) -> str | None:
    if not repo_url:
        return None
    return f"{repo_url.rstrip('/')}/-/blob/main/{repo_path}"


def rewrite_repo_links(text: str, src_path: str, repo_url: str | None) -> str:
    """Links that leave docs/ (examples, tests) point at the repository web UI on the site."""
    page_dir = posixpath.dirname(src_path)

    def _sub(m: re.Match[str]) -> str:
        href = m.group("href")
        if "://" in href or href.startswith(("#", "mailto:")):
            return m.group(0)
        target = posixpath.normpath(posixpath.join("docs", page_dir, href.split("#")[0]))
        if target.startswith("docs/"):
            return m.group(0)
        url = repo_href(repo_url, target)
        return f"[{m.group('text')}]({url})" if url else m.group("text")

    return _MD_LINK_RE.sub(_sub, text)


def hero_html(page: Page, region_body: str, repo_url: str | None) -> str:
    assert page.act is not None
    act = acts_for_section(page.section)[page.act - 1]
    minutes = m.group(1) if (m := _MINUTES_RE.search(region_body)) else "?"
    chips = "".join(f"<code>{html.escape(f)}</code>" for f in page.features)
    run = ""
    if page.example:
        rel = find_example_by_slug(page.example).relative_to(REPO_ROOT).as_posix()
        url = repo_href(repo_url, rel)
        label = f"▶ Run it yourself · <code>{html.escape(rel)}</code>"
        run = (
            f'<a class="dorm-hero__run" href="{url}">{label}</a>'
            if url
            else f'<span class="dorm-hero__run">{label}</span>'
        )
    return (
        '<div class="dorm-hero">'
        '<div class="dorm-hero__meta">'
        f'<span class="dorm-chip dorm-chip--act">{act.label} · Chapter {page.chapter}</span>'
        f'<span class="dorm-hero__clock">'
        f'<span aria-hidden="true">🕛</span> {html.escape(page.clock)}</span>'
        f'<span class="dorm-hero__time">'
        f'<span aria-hidden="true">⏱</span> {minutes} min read</span>'
        f'<span class="dorm-hero__level">'
        f'<span aria-hidden="true">{peanuts(page.difficulty)}</span>'
        f'<span class="sr-only">Difficulty {page.difficulty} of 5</span></span>'
        "</div>"
        f'<p class="dorm-hero__pitch">{html.escape(page.pitch)}</p>'
        f'<div class="dorm-hero__chips">{chips}</div>'
        f"{run}</div>"
    )


def wire_to_details(text: str) -> str:
    def _sub(m: re.Match[str]) -> str:
        body = "\n".join(("    " + ln) if ln.strip() else "" for ln in m.group("body").splitlines())
        return f'??? wire "{m.group("summary")}"\n\n{body}\n'

    return _WIRE_RE.sub(_sub, text)


def contenders_to_tabs(text: str) -> str:
    """Upgrade GitLab-friendly `<details class="contender">` blocks into Material tabs."""

    def _sub(m: re.Match[str]) -> str:
        body = "\n".join(("    " + ln) if ln.strip() else "" for ln in m.group("body").splitlines())
        return f'=== "{m.group("label")}"\n\n{body}'

    return _CONTENDER_RE.sub(_sub, text)


def upgrade_regions(text: str, page: Page | None, repo_url: str | None) -> str:
    def _sub(m: re.Match[str]) -> str:
        kind, body = m.group("kind"), m.group("body")
        if page is not None and kind == "hero" and page.kind == "chapter":
            return hero_html(page, body, repo_url)
        if page is not None and kind == "nav":
            return pager_md(page)
        return body

    return wire_to_details(contenders_to_tabs(REGION_RE.sub(_sub, text)))


def inline_diagrams(page_html: str) -> str:
    """Inline theme-aware diagrams so dark mode can re-skin them through CSS variables."""

    def _sub(m: re.Match[str]) -> str:
        path = resolve_diagram_path(m.group("file"))
        if path is None:
            return m.group(0)
        svg = path.read_text(encoding="utf-8")
        svg = svg[svg.index("<svg") :]
        alt = a.group("alt") if (a := _ALT_RE.search(m.group(0))) else ""
        if alt:
            svg = re.sub(r'\saria-label="[^"]*"', "", svg, count=1)
            svg = _SVG_ROOT_RE.sub(
                f'<svg class="dorm-diagram" aria-label="{html.escape(html.unescape(alt))}"',
                svg,
                count=1,
            )
        else:
            svg = _SVG_ROOT_RE.sub('<svg class="dorm-diagram"', svg, count=1)
        return svg

    return _DIAGRAM_IMG_RE.sub(_sub, page_html)


def _prepare_inlined_erd_svg(raw_svg: str, alt: str, seq: int) -> str:
    svg = raw_svg[raw_svg.index("<svg") :].strip()
    head_end = svg.index(">")
    root_tag = _SVG_FIXED_DIM_RE.sub("", svg[:head_end])
    if alt:
        root_tag = re.sub(r'\saria-label="[^"]*"', "", root_tag, count=1)
        root_tag += f' aria-label="{alt}"'
    root_tag = root_tag.replace('class="pgdorm-erd"', 'class="pgdorm-erd dorm-erd__svg"', 1)
    svg = root_tag + svg[head_end:]
    return _ERD_ID_PREFIX_RE.sub(rf"erd-\1-p{seq}-", svg)


def inline_erds(page_html: str) -> str:
    """Inline generated ERDs inside a theme-synced figure with tooltips and full-SVG link."""
    seq = 0

    def _sub(m: re.Match[str]) -> str:
        nonlocal seq
        path = ERD_DIR / m.group("file")
        if not path.is_file():
            return m.group(0)
        seq += 1
        raw_alt = a.group("alt") if (a := _ALT_RE.search(m.group("img"))) else "Schema ERD"
        clean_alt = html.escape(html.unescape(raw_alt))
        svg = _prepare_inlined_erd_svg(path.read_text(encoding="utf-8"), clean_alt, seq)
        href = m.group("href")
        return (
            f'<figure class="dorm-erd">'
            f'<div class="dorm-erd__canvas">{svg}</div>'
            f'<figcaption class="dorm-erd__bar">'
            f'<span class="dorm-erd__caption">{clean_alt}</span>'
            f'<a class="dorm-erd__open" href="{href}" target="_blank" rel="noopener">'
            f"Open full SVG ↗</a></figcaption></figure>"
        )

    return _ERD_LINK_IMG_RE.sub(_sub, page_html)


def upgrade_report_checklists(page_html: str) -> str:
    """Replace unlabelled disabled task-list checkboxes inside Shift Reports with a done-list."""

    def _rewrite_box(m: re.Match[str]) -> str:
        box = m.group(0).replace('<ul class="task-list">', '<ul class="dorm-done-list">')
        return _TASK_ITEM_RE.sub("<li>", box)

    return _REPORT_BOX_RE.sub(_rewrite_box, page_html)


def make_scrollwraps_focusable(page_html: str) -> str:
    """Wrap tables in focusable scroll regions and ensure code blocks carry tabindex."""
    out: list[str] = []
    last = 0
    for m in _TABLE_BLOCK_RE.finditer(page_html):
        prefix = page_html[: m.start()]
        if "md-typeset__table" in prefix[-80:]:
            continue
        headings = _HEADING_RE.findall(prefix)
        label = "Data table"
        if headings:
            raw = _HTML_TAG_RE.sub("", headings[-1]).rstrip("#").strip()
            if raw:
                label = f"{raw} table"
        out.append(page_html[last : m.start()])
        out.append(
            f'<div class="md-typeset__scrollwrap" tabindex="0" role="region" '
            f'aria-label="{html.escape(html.unescape(label))}">'
            f'<div class="md-typeset__table">{m.group(0)}</div></div>'
        )
        last = m.end()
    out.append(page_html[last:])
    text = "".join(out)
    return text.replace("<pre><span></span><code>", '<pre><span></span><code tabindex="0">')


def link_first_glossary_abbrs(page_html: str, page_url: str, base: str) -> str:
    """Link the first use of each glossary abbreviation per page for keyboard & touch users."""
    if "guide/glossary" in page_url:
        return page_html
    seen: set[str] = set()

    def _sub(m: re.Match[str]) -> str:
        if m.group("skip") is not None:
            return m.group(0)
        term = m.group("term")
        anchor = GLOSSARY_ABBR_ANCHORS.get(term)
        if anchor is None or anchor in seen:
            return m.group(0)
        seen.add(anchor)
        return f'<a href="{base}guide/glossary/#{anchor}">{m.group("abbr")}</a>'

    return _ABBR_TOKEN_RE.sub(_sub, page_html)


def patch_material_a11y(output_html: str) -> str:
    """Add accessible names to Material upstream progress bar and search dialog."""
    text = output_html.replace(
        'data-md-component="progress" role="progressbar">',
        'data-md-component="progress" role="progressbar" aria-label="Page loading">',
    )
    return text.replace(
        'data-md-component="search" role="dialog">',
        'data-md-component="search" role="dialog" aria-label="Search">',
    )


def docs_rel(src: Path) -> str:
    return src.relative_to(DOCS_DIR).as_posix()
