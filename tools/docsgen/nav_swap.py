"""Hover-overshadowing `.dorm-swap` navigation links and prev/next shift pagers."""

import html
import posixpath
import re

from docsgen.story import PAGES, Page, acts_for_section, neighbours

_NAV_LINK_RE = re.compile(
    r'(?P<open><a\b[^>]*\bclass="[^"]*\bmd-nav__link\b[^"]*"[^>]*>)'
    r'(?P<pre>\s*<span class="md-ellipsis">\s*)'
    r"(?P<label>[^<]+?)"
    r"(?P<post>\s*</span>\s*</a>)",
    re.DOTALL,
)
_SWAP_SECTIONS = frozenset({"The Story", "Renovations"})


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
        act_label = acts_for_section(page.section)[page.act - 1].label
        return f"{act_label} · {page.tech_nav}"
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


def _nav_swap_map() -> dict[str, tuple[str, str]]:
    mapping: dict[str, tuple[str, str]] = {}
    for p in PAGES:
        if not p.tech_nav or p.section not in _SWAP_SECTIONS:
            continue
        if p.kind == "chapter" and p.chapter is not None:
            story_label = f"{p.chapter} · {p.nav}"
            tech_label = f"{p.chapter} · {p.tech_nav}"
            mapping[story_label] = (tech_label, p.tech_nav)
        elif p.kind == "act" and p.act is not None:
            act_label = acts_for_section(p.section)[p.act - 1].label
            mapping[p.nav] = (f"{act_label} · {p.tech_nav}", p.tech_nav)
        else:
            mapping[p.nav] = (p.tech_nav, p.tech_nav)
    return mapping


def swap_nav_links(output_html: str) -> str:
    """Wrap Story & Renovations sidebar links in `.dorm-swap` with WCAG-safe `aria-label`."""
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
