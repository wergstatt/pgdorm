import html
import posixpath
import re
from pathlib import Path

from docsgen.examples import find_example_by_slug
from docsgen.paths import ART_DIR, DOCS_DIR, REPO_ROOT
from docsgen.regions import REGION_RE
from docsgen.render import peanuts
from docsgen.story import ACTS, PAGES, Page, neighbours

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
    act = ACTS[page.act - 1]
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


def _pager_title(page: Page) -> str:
    if page.kind == "chapter":
        return f"Chapter {page.chapter} · {page.nav}"
    return page.nav


def _pager_tech_title(page: Page) -> str:
    if not page.tech_nav:
        return ""
    if page.kind == "chapter":
        return f"Chapter {page.chapter} · {page.tech_nav}"
    if page.kind == "act" and page.act is not None:
        return f"{ACTS[page.act - 1].label} · {page.tech_nav}"
    return page.tech_nav


def pager_md(page: Page) -> str:
    prev, nxt = neighbours(page)
    parts = ['<nav class="dorm-pager" markdown="1">', ""]
    for target, direction, css in ((prev, "← Previous", "prev"), (nxt, "Next →", "next")):
        if target is None:
            continue
        href = posixpath.relpath(target.path, posixpath.dirname(page.path) or ".")
        story_title = _pager_title(target)
        tech_title = _pager_tech_title(target)
        if tech_title:
            title_inner = (
                '<span class="dorm-swap">'
                f'<span class="dorm-swap__story">{html.escape(story_title)}</span>'
                f'<span class="dorm-swap__tech">{html.escape(tech_title)}</span>'
                "</span>"
            )
        else:
            title_inner = html.escape(story_title)
        parts.append(
            f'[<span class="dorm-pager__dir">{direction}</span>'
            f'<span class="dorm-pager__title">{title_inner}</span>]'
            f"({href}){{ .dorm-pager__link .dorm-pager__link--{css} }}"
        )
        parts.append("")
    parts.append("</nav>")
    return "\n".join(parts)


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
        path = ART_DIR / "diagrams" / m.group("file")
        if not path.is_file():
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


_NAV_LINK_RE = re.compile(
    r'(?P<open><a\b[^>]*\bclass="[^"]*\bmd-nav__link\b[^"]*"[^>]*>)'
    r'(?P<pre>\s*<span class="md-ellipsis">\s*)'
    r"(?P<label>[^<]+?)"
    r"(?P<post>\s*</span>\s*</a>)",
    re.DOTALL,
)


def _nav_swap_map() -> dict[str, tuple[str, str]]:
    mapping: dict[str, tuple[str, str]] = {}
    for p in PAGES:
        if not p.tech_nav:
            continue
        if p.kind == "chapter" and p.chapter is not None:
            story_label = f"{p.chapter} · {p.nav}"
            tech_label = f"{p.chapter} · {p.tech_nav}"
            mapping[story_label] = (tech_label, p.tech_nav)
        elif p.kind == "act" and p.act is not None:
            act_label = ACTS[p.act - 1].label
            mapping[p.nav] = (f"{act_label} · {p.tech_nav}", p.tech_nav)
        elif p.section == "The Story":
            mapping[p.nav] = (p.tech_nav, p.tech_nav)
    return mapping


def swap_nav_links(output_html: str) -> str:
    """Wrap Story act/chapter sidebar links in `.dorm-swap` with WCAG-safe `aria-label`."""
    swap_map = _nav_swap_map()

    def _sub(m: re.Match[str]) -> str:
        raw_label = html.unescape(m.group("label").strip())
        hit = swap_map.get(raw_label)
        if hit is None:
            return m.group(0)
        tech_label, tech_desc = hit
        open_tag = m.group("open")
        aria = html.escape(f"{raw_label} — {tech_desc}", quote=True)
        if "aria-label=" not in open_tag:
            open_tag = f'{open_tag[:-1]} aria-label="{aria}">'
        swapped = (
            '<span class="dorm-swap">'
            f'<span class="dorm-swap__story">{html.escape(raw_label)}</span>'
            f'<span class="dorm-swap__tech">{html.escape(tech_label)}</span>'
            "</span>"
        )
        return f"{open_tag}{m.group('pre')}{swapped}{m.group('post')}"

    return _NAV_LINK_RE.sub(_sub, output_html)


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
