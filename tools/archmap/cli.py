from collections.abc import Sequence
from pathlib import Path
from typing import Annotated

from cyclopts import App, Parameter

from archmap.history import hotspots
from archmap.loc_chart import LOC_CHART_SVG, write_loc_chart
from archmap.maps import DIAGRAMS, Diagram
from archmap.metrics import budget_violations, load_budget, render_budget
from archmap.paths import BUDGET_TOML, SNAPSHOT_JSON, rel
from archmap.rustgraph import cargo_available, cargo_modules_available
from archmap.snapshot import build, drift, dump
from archmap.svg import digest, graphviz_available, render, stamp, stamp_text
from docsgen.sync import sync


def _is_stale(d: Diagram) -> bool:
    built = d.build()
    expected = stamp_text(built) if d.kind == "svg" else digest(built)
    return stamp(d.path) != expected


def stale_diagrams(*, rust_modules: bool) -> list[str]:
    """Diagrams whose committed SVG was rendered from a different source."""
    stale: list[str] = []
    for d in DIAGRAMS:
        if d.source == "cargo-modules" and not rust_modules:
            continue
        if d.source == "cargo" and not cargo_available():
            continue
        if _is_stale(d):
            stale.append(rel(d.path))
    return stale


def _write(path: Path, text: str) -> None:
    if not path.is_file() or path.read_text(encoding="utf-8") != text:
        path.write_text(text, encoding="utf-8")
        print(f"archmap: updated {rel(path)}")


_APP = App(
    name="archmap",
    help="Architecture maps, size & complexity ratchet, hotspots.",
)


@_APP.command(name="update", help="Re-render stale diagrams and tighten the budget.")
def _update(
    *,
    accept_new_debt: Annotated[
        bool, Parameter(negative="", help="Grandfather new overruns.")
    ] = False,
) -> int:
    if not graphviz_available() or not cargo_available():
        print("archmap: update needs Graphviz (`brew install graphviz`) and cargo")
        return 1
    with_rust = cargo_modules_available()
    if not with_rust:
        print("archmap: cargo-modules not found; keeping the Rust module maps as they are")
    targets: list[Diagram] = [d for d in DIAGRAMS if d.source != "cargo-modules" or with_rust]
    for d in targets:
        built = d.build()
        expected = stamp_text(built) if d.kind == "svg" else digest(built)
        if stamp(d.path) == expected:
            continue
        rendered = built if d.kind == "svg" else render(built, title=d.title)
        d.path.write_text(rendered, encoding="utf-8")
        print(f"archmap: rendered {rel(d.path)}")
    _write(SNAPSHOT_JSON, dump(build()))
    _write(BUDGET_TOML, render_budget(load_budget(), accept_new_debt=accept_new_debt))
    write_loc_chart()
    print(f"archmap: rendered {rel(LOC_CHART_SVG)}")
    for synced in sync():  # re-render the `dorm:arch` tables from the new snapshot
        print(f"archmap: synced {synced}")
    problems = budget_violations(load_budget())
    for p in problems:
        print(f"archmap: over budget: {p}")
    return 1 if problems else 0


@_APP.command(name="check", help="Fail on stale diagrams or budget overruns.")
def _check(
    *,
    rust: Annotated[
        bool, Parameter(negative="", help="Also check cargo-modules maps (slow).")
    ] = False,
) -> int:
    with_rust = rust and cargo_modules_available()
    problems = [f"stale diagram: {p}" for p in stale_diagrams(rust_modules=with_rust)]
    problems += [f"stale snapshot section: {s}" for s in drift()]
    problems += [f"over budget: {p}" for p in budget_violations(load_budget())]
    for p in problems:
        print(f"archmap: {p}")
    if problems:
        print("archmap: run `uv run --no-sync python tools/archmap update`")
    return 1 if problems else 0


@_APP.command(name="hotspots", help="Rank files by change frequency x complexity.")
def _hotspots(
    *,
    limit: Annotated[int, Parameter(help="Maximum rows per language.")] = 12,
) -> int:
    spots = hotspots(limit=10_000)
    for lang, suffix, metric in (("Python", ".py", "cognitive"), ("Rust", ".rs", "lines")):
        rows = [h for h in spots if h.path.endswith(suffix)][:limit]
        print(f"\n{lang} hotspots (commits x {metric})")
        print(f"{'score':>7} {'commits':>7} {'lines':>6} {'cogn.':>6}  path")
        for h in rows:
            cc = "-" if h.complexity is None else str(h.complexity)
            print(f"{h.score:>7} {h.revisions:>7} {h.lines:>6} {cc:>6}  {h.path}")
    return 0


@_APP.command(name="loc-chart", help="Render the codebase SLOC sunburst SVG.")
def _loc_chart() -> int:
    write_loc_chart()
    print(f"archmap: rendered {rel(LOC_CHART_SVG)}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    res: object = _APP(list(argv) if argv is not None else None, result_action="return_value")
    return res if isinstance(res, int) else 0
