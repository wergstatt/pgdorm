"""`dorm:rtt-ledger`: what every chapter and renovation costs on the wire (live transcripts).

Each row is computed from the pinned `examples/__wire__/<slug>.sql` transcript, whose round-trip
budget the example test suite may only ever lower (`-- round trips: N`).
"""

from collections.abc import Callable

from docsgen import wire
from docsgen.story_types import Page


def _row(page: Page, link: Callable[[Page], str]) -> str | None:
    if page.example is None:
        return None
    flushes = wire.load(page.example)
    if not flushes:
        return None
    statements = sum(len(f.statements) for f in flushes)
    rtts = sum(f.rtts for f in flushes)
    setup, _ = wire.split_setup(flushes)
    setup_rtts = sum(f.rtts for f in setup)
    return (
        f"| {page.section} | [{page.nav}]({link(page)}) | {statements} | {rtts} | {setup_rtts} | "
        f"{statements / rtts:.1f} |"
    )


def render_ledger(pages: tuple[Page, ...], link: Callable[[Page], str]) -> str:
    rows = [r for p in pages if p.kind == "chapter" and (r := _row(p, link))]
    return "\n".join(
        (
            "| Book | Chapter | Statements | Round trips | Schema setup RTTs | Statements/RTT |",
            "| :--- | :--- | ---: | ---: | ---: | ---: |",
            *rows,
        )
    )
