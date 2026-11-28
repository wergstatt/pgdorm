import html
import posixpath
import re
from pathlib import Path

from docsgen.examples import find_example_by_slug
from docsgen.paths import ART_DIR, DOCS_DIR, REPO_ROOT
from docsgen.regions import REGION_RE
from docsgen.render import peanuts
from docsgen.story import ACTS, Page, neighbours

_SKIP_RE = re.compile(r"<!-- site:skip -->.*?<!-- /site:skip -->\n?", re.DOTALL)
_MINUTES_RE = re.compile(r"⏱ (\d+) min")
_WIRE_RE = re.compile(
    r'<details class="wire" markdown="1">\n'
    r"<summary>(?P<summary>.*?)</summary>\n\n(?P<body>.*?)\n\n</details>",
    re.DOTALL,
)
_RAW_IMG_RE = re.compile(r'(<img[^>]*\ssrc=")(?:\.\./)*assets/')
_MD_LINK_RE = re.compile(r"(?<!!)\[(?P<text>[^\]\n]+)\]\((?P<href>[^)\s]+)\)")
_DIAGRAM_IMG_RE = re.compile(
    r'<img\s[^>]*?src="[^"]*?assets/art/diagrams/(?P<file>[^"/]+\.svg)"[^>]*?/?>'
)
_ALT_RE = re.compile(r'alt="(?P<alt>[^"]*)"')
_SVG_ROOT_RE = re.compile(r"<svg\b")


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
        f'<span class="dorm-hero__clock">🕛 {html.escape(page.clock)}</span>'
        f'<span class="dorm-hero__time">⏱ {minutes} min read</span>'
        f'<span class="dorm-hero__level" '
        f'title="Difficulty {page.difficulty} of 5">{peanuts(page.difficulty)}</span>'
        "</div>"
        f'<p class="dorm-hero__pitch">{html.escape(page.pitch)}</p>'
        f'<div class="dorm-hero__chips">{chips}</div>'
        f"{run}</div>"
    )


def _pager_title(page: Page) -> str:
    if page.kind == "chapter":
        return f"Chapter {page.chapter} · {page.nav}"
    return page.nav


def pager_md(page: Page) -> str:
    prev, nxt = neighbours(page)
    parts = ['<nav class="dorm-pager" markdown="1">', ""]
    for target, direction, css in ((prev, "← Previous", "prev"), (nxt, "Next →", "next")):
        if target is None:
            continue
        href = posixpath.relpath(target.path, posixpath.dirname(page.path) or ".")
        parts.append(
            f'[<span class="dorm-pager__dir">{direction}</span>'
            f'<span class="dorm-pager__title">{html.escape(_pager_title(target))}</span>]'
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


def upgrade_regions(text: str, page: Page | None, repo_url: str | None) -> str:
    def _sub(m: re.Match[str]) -> str:
        kind, body = m.group("kind"), m.group("body")
        if page is not None and kind == "hero" and page.kind == "chapter":
            return hero_html(page, body, repo_url)
        if page is not None and kind == "nav":
            return pager_md(page)
        if kind == "wire":
            return wire_to_details(body)
        return body

    return REGION_RE.sub(_sub, text)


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
                f'<svg class="dorm-diagram" aria-label="{html.escape(alt)}"', svg, count=1
            )
        else:
            svg = _SVG_ROOT_RE.sub('<svg class="dorm-diagram"', svg, count=1)
        return svg

    return _DIAGRAM_IMG_RE.sub(_sub, page_html)


def docs_rel(src: Path) -> str:
    return src.relative_to(DOCS_DIR).as_posix()
