from collections.abc import Sequence
from pathlib import Path
from typing import Annotated

import typer

from archmap.history import hotspots
from archmap.loc_chart import LOC_CHART_SVG, write_loc_chart
from archmap.maps import DIAGRAMS, Diagram
from archmap.metrics import (
    budget_violations,
    load_budget,
    package_line_counts,
    render_budget,
)
from archmap.paths import BUDGET_TOML, BUILD_DIAGRAMS_DIR, SNAPSHOT_JSON, rel
from archmap.snapshot import build, drift, dump
from archmap.svg import digest, graphviz_available, render, stamp, stamp_text
from cli_runner import run_typer_app
from docsgen.sync import sync


def _diagram_target(d: Diagram, *, write_diagrams: bool = False) -> Path:
    return d.path if write_diagrams else BUILD_DIAGRAMS_DIR / d.path.name


def _is_stale(d: Diagram, *, write_diagrams: bool = False) -> bool:
    built = d.build()
    expected = stamp_text(built) if d.kind == "svg" else digest(built)
    return stamp(_diagram_target(d, write_diagrams=write_diagrams)) != expected


def stale_diagrams(*, write_diagrams: bool = False) -> list[str]:
    """Diagrams whose rendered SVG in the target dir differs from current source."""
    return [
        rel(_diagram_target(d, write_diagrams=write_diagrams))
        for d in DIAGRAMS
        if _is_stale(d, write_diagrams=write_diagrams)
    ]


def _write(path: Path, text: str) -> None:
    if not path.is_file() or path.read_text(encoding="utf-8") != text:
        path.write_text(text, encoding="utf-8")
        print(f"archmap: updated {rel(path)}")


_APP = typer.Typer(
    name="archmap",
    help="Architecture maps, size & complexity ratchet, hotspots.",
    pretty_exceptions_show_locals=False,
    add_completion=False,
    no_args_is_help=True,
    context_settings={"help_option_names": ["-h", "--help"]},
)


@_APP.command(name="update", help="Re-render stale diagrams and tighten the budget.")
def _update(
    *,
    accept_new_debt: Annotated[
        bool, typer.Option("--accept-new-debt", help="Grandfather new overruns.")
    ] = False,
    write_diagrams: Annotated[
        bool,
        typer.Option(
            "--write-diagrams",
            help="Write arch-*.svg into docs/assets/art/diagrams/ instead of the build cache.",
        ),
    ] = False,
) -> None:
    if not graphviz_available():
        print("archmap: update needs Graphviz (`brew install graphviz`)")
        raise typer.Exit(1)
    for d in DIAGRAMS:
        target = _diagram_target(d, write_diagrams=write_diagrams)
        built = d.build()
        expected = stamp_text(built) if d.kind == "svg" else digest(built)
        if stamp(target) == expected:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        rendered = built if d.kind == "svg" else render(built, title=d.title)
        target.write_text(rendered, encoding="utf-8")
        print(f"archmap: rendered {rel(target)}")
    _write(SNAPSHOT_JSON, dump(build()))
    prev_budget = load_budget()
    _write(BUDGET_TOML, render_budget(prev_budget, accept_new_debt=accept_new_debt))
    new_budget = load_budget()
    live_lines = package_line_counts()
    parts: list[str] = []
    for layer, count in live_lines.items():
        cap = new_budget.package_lines.get(layer, count)
        prev_cap = prev_budget.package_lines.get(layer)
        delta = "" if prev_cap is None or prev_cap == cap else f" ({cap - prev_cap:+d})"
        parts.append(f"{layer}={count:,}/{cap:,}{delta}")
    print(f"archmap: package lines: {', '.join(parts)}")
    write_loc_chart()
    print(f"archmap: rendered {rel(LOC_CHART_SVG)}")
    for synced in sync():  # re-render the `dorm:arch` tables from the new snapshot
        print(f"archmap: synced {synced}")
    problems = budget_violations(new_budget)
    for p in problems:
        print(f"archmap: over budget: {p}")
    if problems:
        raise typer.Exit(1)


def _check_diagram_builds() -> list[str]:
    problems: list[str] = []
    for d in DIAGRAMS:
        if not d.build().strip():
            problems.append(f"empty diagram build output: {d.stem}")
    return problems


@_APP.command(name="check", help="Fail on stale diagrams or budget overruns.")
def _check(
    *,
    check_diagrams: Annotated[
        bool,
        typer.Option(
            "--check-diagrams",
            help="Also fail if rendered diagrams in the build cache are missing or stale.",
        ),
    ] = False,
) -> None:
    problems = (
        [f"stale diagram: {p}" for p in stale_diagrams()]
        if check_diagrams
        else _check_diagram_builds()
    )
    problems += [f"stale snapshot section: {s}" for s in drift()]
    problems += [f"over budget: {p}" for p in budget_violations(load_budget())]
    for p in problems:
        print(f"archmap: {p}")
    if problems:
        print("archmap: run `uv run --no-sync python tools/archmap update`")
        raise typer.Exit(1)


@_APP.command(name="hotspots", help="Rank files by change frequency x complexity.")
def _hotspots(
    *,
    limit: Annotated[int, typer.Option("--limit", help="Maximum rows to display.")] = 12,
) -> None:
    rows = [h for h in hotspots(limit=10_000) if h.path.endswith(".py")][:limit]
    print("\nPython hotspots (commits x cognitive)")
    print(f"{'score':>7} {'commits':>7} {'lines':>6} {'cogn.':>6}  path")
    for h in rows:
        cc = "-" if h.complexity is None else str(h.complexity)
        print(f"{h.score:>7} {h.revisions:>7} {h.lines:>6} {cc:>6}  {h.path}")


@_APP.command(name="loc-chart", help="Render the codebase SLOC sunburst SVG.")
def _loc_chart() -> None:
    write_loc_chart()
    print(f"archmap: rendered {rel(LOC_CHART_SVG)}")


def main(argv: Sequence[str] | None = None) -> int:
    return run_typer_app(_APP, argv)
