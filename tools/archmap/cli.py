import argparse
from pathlib import Path

from archmap.history import hotspots
from archmap.loc_chart import LOC_CHART_SVG, write_loc_chart
from archmap.maps import DIAGRAMS, Diagram
from archmap.metrics import budget_violations, load_budget, render_budget
from archmap.paths import BUDGET_TOML, SNAPSHOT_JSON, rel
from archmap.rustgraph import cargo_available, cargo_modules_available
from archmap.snapshot import build, drift, dump
from archmap.svg import digest, graphviz_available, render, stamp
from docsgen.sync import sync


def stale_diagrams(*, rust_modules: bool) -> list[str]:
    """Diagrams whose committed SVG was rendered from a different DOT source."""
    stale: list[str] = []
    for d in DIAGRAMS:
        if d.source == "cargo-modules" and not rust_modules:
            continue
        if d.source == "cargo" and not cargo_available():
            continue
        if stamp(d.path) != digest(d.build()):
            stale.append(rel(d.path))
    return stale


def _write(path: Path, text: str) -> None:
    if not path.is_file() or path.read_text(encoding="utf-8") != text:
        path.write_text(text, encoding="utf-8")
        print(f"archmap: updated {rel(path)}")


def _update(args: argparse.Namespace) -> int:
    if not graphviz_available() or not cargo_available():
        print("archmap: update needs Graphviz (`brew install graphviz`) and cargo")
        return 1
    with_rust = cargo_modules_available()
    if not with_rust:
        print("archmap: cargo-modules not found; keeping the Rust module maps as they are")
    targets: list[Diagram] = [d for d in DIAGRAMS if d.source != "cargo-modules" or with_rust]
    for d in targets:
        dot_text = d.build()
        if stamp(d.path) == digest(dot_text):
            continue
        d.path.write_text(render(dot_text, title=d.title), encoding="utf-8")
        print(f"archmap: rendered {rel(d.path)}")
    _write(SNAPSHOT_JSON, dump(build()))
    _write(BUDGET_TOML, render_budget(load_budget(), accept_new_debt=args.accept_new_debt))
    write_loc_chart()
    print(f"archmap: rendered {rel(LOC_CHART_SVG)}")
    for synced in sync():  # re-render the `dorm:arch` tables from the new snapshot
        print(f"archmap: synced {synced}")
    problems = budget_violations(load_budget())
    for p in problems:
        print(f"archmap: over budget: {p}")
    return 1 if problems else 0


def _check(args: argparse.Namespace) -> int:
    rust = bool(args.rust) and cargo_modules_available()
    problems = [f"stale diagram: {p}" for p in stale_diagrams(rust_modules=rust)]
    problems += [f"stale snapshot section: {s}" for s in drift()]
    problems += [f"over budget: {p}" for p in budget_violations(load_budget())]
    for p in problems:
        print(f"archmap: {p}")
    if problems:
        print("archmap: run `uv run --no-sync python tools/archmap update`")
    return 1 if problems else 0


def _hotspots(args: argparse.Namespace) -> int:
    spots = hotspots(limit=10_000)
    for lang, suffix, metric in (("Python", ".py", "cognitive"), ("Rust", ".rs", "lines")):
        rows = [h for h in spots if h.path.endswith(suffix)][: args.limit]
        print(f"\n{lang} hotspots (commits x {metric})")
        print(f"{'score':>7} {'commits':>7} {'lines':>6} {'cogn.':>6}  path")
        for h in rows:
            cc = "-" if h.complexity is None else str(h.complexity)
            print(f"{h.score:>7} {h.revisions:>7} {h.lines:>6} {cc:>6}  {h.path}")
    return 0


def _loc_chart(_args: argparse.Namespace) -> int:
    write_loc_chart()
    print(f"archmap: rendered {rel(LOC_CHART_SVG)}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="archmap", description="Architecture maps, size & complexity ratchet, hotspots."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    up = sub.add_parser("update", help="re-render stale diagrams and tighten the budget")
    up.add_argument("--accept-new-debt", action="store_true", help="grandfather new overruns")
    up.set_defaults(fn=_update)
    ck = sub.add_parser("check", help="fail on stale diagrams or budget overruns")
    ck.add_argument("--rust", action="store_true", help="also check cargo-modules maps (slow)")
    ck.set_defaults(fn=_check)
    hs = sub.add_parser("hotspots", help="rank files by change frequency x complexity")
    hs.add_argument("--limit", type=int, default=12)
    hs.set_defaults(fn=_hotspots)
    lc = sub.add_parser("loc-chart", help="render the codebase SLOC sunburst SVG")
    lc.set_defaults(fn=_loc_chart)
    args = parser.parse_args()
    result: int = args.fn(args)
    return result
