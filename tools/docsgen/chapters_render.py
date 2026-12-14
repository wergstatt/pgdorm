"""Chapter hero, pager, chapter-table, and feature-list renderers for Story & Renovations."""

import math
import re
from pathlib import Path
from typing import Protocol

from docsgen.examples import find_example_by_slug
from docsgen.paths import REPO_ROOT
from docsgen.regions import Region, strip_regions
from docsgen.story import PAGES, Page, Section, acts_for_section, chapters, neighbours

_FENCE_RE = re.compile(r"^```.*?^```", re.DOTALL | re.MULTILINE)
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9'\u2019-]*")


class RenderCtx(Protocol):
    @property
    def page(self) -> Page | None: ...
    @property
    def text(self) -> str: ...

    def link_page(self, page: Page) -> str: ...
    def link_repo(self, repo_path: str | Path) -> str: ...


def reading_minutes(text: str) -> int:
    prose = strip_regions(text, frozenset({"hero", "nav", "wire", "chapters", "cast"}))
    code_lines = sum(block.count("\n") for block in _FENCE_RE.findall(prose))
    prose = _COMMENT_RE.sub("", _FENCE_RE.sub("", prose))
    words = len(_WORD_RE.findall(prose))
    return int(max(1, math.ceil(words / 220 + code_lines / 30)))


def peanuts(level: int) -> str:
    return "🥜" * level + "◌" * (5 - level)


def render_hero(ctx: RenderCtx, region: Region) -> str:
    _ = region
    page = ctx.page
    assert page is not None and ((page.kind == "chapter" and page.act is not None) or page.group)
    if page.kind == "chapter" and page.act is not None:
        act_label = acts_for_section(page.section)[page.act - 1].label
        prefix = f"{act_label} · Chapter {page.chapter}"
    else:
        prefix = str(page.group)
    head = (
        f"**{prefix}** · 🕛 {page.clock} · "
        f"⏱ {reading_minutes(ctx.text)} min read · {peanuts(page.difficulty)}"
    )
    chips = " · ".join(f"`{f}`" for f in page.features)
    lines = [head, "", chips]
    if page.example:
        path = find_example_by_slug(page.example)
        href = ctx.link_repo(path.relative_to(REPO_ROOT).as_posix())
        lines += ["", f"▶ Run it yourself: [`examples/{path.name}`]({href})"]
    return "\n".join(lines)


def _pager_label(page: Page) -> str:
    if page.kind == "chapter":
        return f"Chapter {page.chapter} · {page.nav}"
    return page.nav


def render_nav(ctx: RenderCtx, region: Region) -> str:
    _ = region
    assert ctx.page is not None
    prev, nxt = neighbours(ctx.page)
    left = f"[← {_pager_label(prev)}]({ctx.link_page(prev)})" if prev else ""
    right = f"[{_pager_label(nxt)} →]({ctx.link_page(nxt)})" if nxt else ""
    return "\n".join(("---", "", "| Previous | Next |", "| :--- | ---: |", f"| {left} | {right} |"))


def _chapter_table(ctx: RenderCtx, act: int | None, *, section: Section) -> list[str]:
    col = "Renovation" if section == "Feature Guides" else "Shift"
    rows = [f"| Ch. | {col} | What you'll get | Superpowers |", "| :---: | :--- | :--- | :--- |"]
    for ch in chapters(act, section=section):
        chips = " ".join(f"`{f}`" for f in ch.features[:3])
        rows.append(f"| {ch.chapter} | [{ch.nav}]({ctx.link_page(ch)}) | {ch.pitch} | {chips} |")
    return rows


def render_chapters(ctx: RenderCtx, region: Region) -> str:
    args = region.positional
    section: Section = "The Story"
    target = args[0] if args else "all"
    if target in {"migrations", "renovations"}:
        return "\n".join(_chapter_table(ctx, None, section="Feature Guides"))
    if target != "all":
        return "\n".join(_chapter_table(ctx, int(target), section=section))
    out: list[str] = []
    for act in acts_for_section(section):
        act_page = next(
            (p for p in PAGES if p.kind == "act" and p.section == section and p.act == act.number),
            None,
        )
        heading = (
            f"## [{act.label} — {act.title}]({ctx.link_page(act_page)})"
            if act_page is not None
            else f"## {act.label} — {act.title}"
        )
        out += [
            heading,
            "",
            f"*{act.period}.* {act.tagline}",
            "",
        ]
        out += [*_chapter_table(ctx, act.number, section=section), ""]
    return "\n".join(out)


def render_features(ctx: RenderCtx, region: Region) -> str:
    section: Section = "Feature Guides" if region.positional[:1] == ["migrations"] else "The Story"
    return "\n".join(
        f"- **[{ch.nav}]({ctx.link_page(ch)})**: {ch.pitch}" for ch in chapters(section=section)
    )
