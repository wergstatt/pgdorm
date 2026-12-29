"""Query-shape & row-hydration replay profiler driven by live tests (`tools/drill.py`).

Records every distinct compiled query shape and hydrated row shape while live tests run, then
replays only `pgdorm`'s own compiler and hydrator in isolation (zero DB RTT noise), ranks shapes
by cost per column and per SQL character, flags outliers exceeding `threshold * median(kind)`,
and can compute function-level coverage gaps between live tests and benchmark workloads.

Usage:
    uv run --no-sync python tools/drill.py
    uv run --no-sync python tools/drill.py tests/integration/crud --workers 4
    uv run --no-sync python tools/drill.py --profile "STI Payment"
    uv run --no-sync python tools/drill.py gap
"""

import json
import os
import statistics
import subprocess
import sys
import tempfile
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import typer

from cli_runner import run_typer_app

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = Path(__file__).resolve().parent

DEFAULT_TEST_PATHS: tuple[str, ...] = (
    "tests/integration/crud",
    "tests/integration/query",
    "tests/integration/runtime",
    "tests/integration/codecs",
    "tests/integration/models",
    "tests/docs/test_examples.py",
)

GAP_SUBPACKAGES: tuple[str, ...] = (
    "query/_ast",
    "query/_clauses",
    "query/_compile",
    "runtime/_exec",
    "runtime/_pool",
    "runtime/_primitives",
)


@dataclass(frozen=True, kw_only=True, slots=True)
class DrillRowRecord:
    """Measured hydration cost for one distinct `(target, columns)` shape."""

    label: str
    cols: int
    ns_per_row: float
    test_name: str

    @property
    def kind(self) -> str:
        return self.label.split(" ", 1)[0]

    @property
    def ns_per_col(self) -> float:
        return self.ns_per_row / max(1, self.cols)


@dataclass(frozen=True, kw_only=True, slots=True)
class DrillCompileRecord:
    """Measured compilation cost for one distinct statement shape."""

    stmt_kind: str
    sql_len: int
    us_per_compile: float
    test_name: str

    @property
    def ns_per_char(self) -> float:
        return (self.us_per_compile * 1000.0) / max(1, self.sql_len)


@dataclass(frozen=True, kw_only=True, slots=True)
class DrillSkipRecord:
    """Shape that could not be replayed in isolation."""

    label: str
    error_type: str


@dataclass(frozen=True, kw_only=True, slots=True)
class OutlierItem:
    """A shape exceeding `threshold * median` for its kind."""

    category: str
    kind: str
    label: str
    size: int
    metric: float
    median: float
    ratio: float
    test_name: str


@dataclass(frozen=True, kw_only=True, slots=True)
class DrillSummary:
    """Aggregated replay rankings, kind medians, and relative outliers."""

    rows: tuple[DrillRowRecord, ...]
    compiles: tuple[DrillCompileRecord, ...]
    skips: tuple[DrillSkipRecord, ...]
    row_kind_medians: Mapping[str, float]
    compile_kind_medians: Mapping[str, float]
    row_overall_median: float
    compile_overall_median: float
    outliers: tuple[OutlierItem, ...]
    threshold: float


@dataclass(frozen=True, kw_only=True, slots=True)
class SubpackageGap:
    """Function coverage comparison between live tests and benchmarks for one subpackage."""

    subpackage: str
    live_count: int
    bench_count: int
    missing: tuple[str, ...]

    @property
    def pct(self) -> float:
        return (100.0 * self.bench_count / self.live_count) if self.live_count else 100.0


def load_drill_records(
    paths: Iterable[Path],
) -> tuple[list[DrillRowRecord], list[DrillCompileRecord], list[DrillSkipRecord]]:
    """Parse JSONL worker outputs written by `tools/drill_plugin.py`."""
    rows: list[DrillRowRecord] = []
    compiles: list[DrillCompileRecord] = []
    skips: list[DrillSkipRecord] = []
    for path in paths:
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            item = json.loads(line)
            tag = item[0]
            if tag == "row":
                rows.append(
                    DrillRowRecord(
                        label=str(item[1]),
                        cols=int(item[2]),
                        ns_per_row=float(item[3]),
                        test_name=str(item[4]),
                    )
                )
            elif tag == "compile":
                compiles.append(
                    DrillCompileRecord(
                        stmt_kind=str(item[1]),
                        sql_len=int(item[2]),
                        us_per_compile=float(item[3]),
                        test_name=str(item[4]),
                    )
                )
            elif tag == "skip":
                skips.append(DrillSkipRecord(label=str(item[1]), error_type=str(item[4])))
    return rows, compiles, skips


def _dedupe_rows(rows: Sequence[DrillRowRecord]) -> list[DrillRowRecord]:
    best: dict[tuple[str, int, str], DrillRowRecord] = {}
    for rec in rows:
        key = (rec.label, rec.cols, rec.test_name)
        prev = best.get(key)
        if prev is None or rec.ns_per_row < prev.ns_per_row:
            best[key] = rec
    return sorted(best.values(), key=lambda r: r.ns_per_col, reverse=True)


def _dedupe_compiles(compiles: Sequence[DrillCompileRecord]) -> list[DrillCompileRecord]:
    best: dict[tuple[str, int, str], DrillCompileRecord] = {}
    for rec in compiles:
        key = (rec.stmt_kind, rec.sql_len, rec.test_name)
        prev = best.get(key)
        if prev is None or rec.us_per_compile < prev.us_per_compile:
            best[key] = rec
    return sorted(best.values(), key=lambda c: c.us_per_compile, reverse=True)


def summarize_drill(
    rows: Sequence[DrillRowRecord],
    compiles: Sequence[DrillCompileRecord],
    skips: Sequence[DrillSkipRecord] = (),
    *,
    threshold: float = 5.0,
) -> DrillSummary:
    """Rank recorded shapes and flag any shape slower than `threshold * median(kind)`."""
    dedup_rows = _dedupe_rows(rows)
    dedup_compiles = _dedupe_compiles(compiles)

    row_by_kind: dict[str, list[float]] = defaultdict(list)
    for rec in dedup_rows:
        row_by_kind[rec.kind].append(rec.ns_per_col)
    row_kind_medians = {k: statistics.median(vals) for k, vals in sorted(row_by_kind.items())}
    row_overall = statistics.median(r.ns_per_col for r in dedup_rows) if dedup_rows else 0.0

    comp_by_kind: dict[str, list[float]] = defaultdict(list)
    for rec in dedup_compiles:
        comp_by_kind[rec.stmt_kind].append(rec.us_per_compile)
    compile_kind_medians = {k: statistics.median(vals) for k, vals in sorted(comp_by_kind.items())}
    compile_overall = (
        statistics.median(c.us_per_compile for c in dedup_compiles) if dedup_compiles else 0.0
    )

    outliers: list[OutlierItem] = []
    # Compare each hydration shape against plain-table median (when available) or its kind median
    # so an entire slow kind (such as STI before unification) stands out immediately.
    table_baseline = row_kind_medians.get("table", row_overall)
    for rec in dedup_rows:
        kind_med = row_kind_medians[rec.kind]
        ref = min(kind_med, table_baseline) if table_baseline > 0 else kind_med
        if ref > 0 and rec.ns_per_col >= threshold * ref:
            outliers.append(
                OutlierItem(
                    category="row",
                    kind=rec.kind,
                    label=rec.label,
                    size=rec.cols,
                    metric=rec.ns_per_col,
                    median=ref,
                    ratio=rec.ns_per_col / ref,
                    test_name=rec.test_name,
                )
            )
    for rec in dedup_compiles:
        ref = compile_kind_medians[rec.stmt_kind]
        if ref > 0 and rec.us_per_compile >= threshold * ref:
            outliers.append(
                OutlierItem(
                    category="compile",
                    kind=rec.stmt_kind,
                    label=rec.stmt_kind,
                    size=rec.sql_len,
                    metric=rec.us_per_compile,
                    median=ref,
                    ratio=rec.us_per_compile / ref,
                    test_name=rec.test_name,
                )
            )
    outliers.sort(key=lambda o: o.ratio, reverse=True)
    return DrillSummary(
        rows=tuple(dedup_rows),
        compiles=tuple(dedup_compiles),
        skips=tuple(skips),
        row_kind_medians=row_kind_medians,
        compile_kind_medians=compile_kind_medians,
        row_overall_median=row_overall,
        compile_overall_median=compile_overall,
        outliers=tuple(outliers),
        threshold=threshold,
    )


def format_drill_report(summary: DrillSummary, *, top: int = 20) -> str:
    """Format a concise human-readable ranking and outlier report."""
    lines: list[str] = [
        f"=== pgdorm query-shape drill ({len(summary.compiles)} statements, "
        f"{len(summary.rows)} result shapes, {len(summary.skips)} skipped) ===",
        "",
        "Hydration kind medians (ns/col):",
    ]
    for kind, med in summary.row_kind_medians.items():
        lines.append(f"  {kind:<16} {med:8.1f} ns/col")
    lines.append(f"  {'overall':<16} {summary.row_overall_median:8.1f} ns/col")
    lines.append("")
    lines.append(f"Top {min(top, len(summary.rows))} hydration shapes (by ns/col):")
    for rec in summary.rows[:top]:
        lines.append(
            f"  {rec.ns_per_col:8.1f} ns/col  ({rec.ns_per_row:8.0f} ns/row, "
            f"{rec.cols:2d} cols)  {rec.label:<30}  [{rec.test_name}]"
        )
    lines.append("")
    lines.append(f"Top {min(top, len(summary.compiles))} compile shapes (by us/stmt):")
    for rec in summary.compiles[:top]:
        lines.append(
            f"  {rec.us_per_compile:8.1f} us  ({rec.ns_per_char:6.1f} ns/char, "
            f"{rec.sql_len:5d} chars)  {rec.stmt_kind:<16}  [{rec.test_name}]"
        )
    lines.append("")
    lines.append(f"Outliers (>= {summary.threshold:.1f}x baseline): {len(summary.outliers)}")
    for out in summary.outliers[:top]:
        unit = "ns/col" if out.category == "row" else "us"
        lines.append(
            f"  [{out.category:<7}] {out.ratio:5.1f}x  {out.metric:8.1f} {unit} "
            f"(base {out.median:6.1f})  {out.label:<28}  [{out.test_name}]"
        )
    return "\n".join(lines)


def _subpackage_of(rel_path: str) -> str | None:
    for prefix in GAP_SUBPACKAGES:
        if rel_path.startswith(prefix + "/"):
            return prefix
    return None


def summarize_coverage_gap(
    live_funcs: Iterable[tuple[str, str]],
    bench_funcs: Iterable[tuple[str, str]],
) -> tuple[SubpackageGap, ...]:
    """Compare functions hit by live tests vs benchmarks across query/runtime subpackages."""
    live_by_pkg: dict[str, set[str]] = {pkg: set() for pkg in GAP_SUBPACKAGES}
    bench_by_pkg: dict[str, set[str]] = {pkg: set() for pkg in GAP_SUBPACKAGES}
    for rel, qn in live_funcs:
        if (pkg := _subpackage_of(rel)) is not None:
            live_by_pkg[pkg].add(f"{rel}:{qn}")
    for rel, qn in bench_funcs:
        if (pkg := _subpackage_of(rel)) is not None:
            bench_by_pkg[pkg].add(f"{rel}:{qn}")
    return tuple(
        SubpackageGap(
            subpackage=pkg,
            live_count=len(live_by_pkg[pkg]),
            bench_count=len(live_by_pkg[pkg] & bench_by_pkg[pkg]),
            missing=tuple(sorted(live_by_pkg[pkg] - bench_by_pkg[pkg])),
        )
        for pkg in GAP_SUBPACKAGES
    )


def format_coverage_gap(gaps: Sequence[SubpackageGap], *, show_missing: int = 10) -> str:
    """Format the live-test vs benchmark function coverage gap table."""
    tot_live = sum(g.live_count for g in gaps)
    tot_bench = sum(g.bench_count for g in gaps)
    tot_pct = (100.0 * tot_bench / tot_live) if tot_live else 100.0
    lines = [
        f"{'Package':<24} {'Used by live tests':>18} {'Reached by benchmarks':>23}",
        "-" * 67,
    ]
    for g in gaps:
        lines.append(f"{g.subpackage:<24} {g.live_count:>18d} {g.bench_count:>15d} ({g.pct:4.0f}%)")
    lines.append("-" * 67)
    lines.append(f"{'TOTAL':<24} {tot_live:>18d} {tot_bench:>15d} ({tot_pct:4.0f}%)")
    if show_missing > 0:
        lines.append("")
        lines.append(f"Sample unbenchmarked functions (up to {show_missing} per package):")
        for g in gaps:
            if g.missing:
                lines.append(f"  {g.subpackage} ({len(g.missing)} unbenchmarked):")
                for fn in g.missing[:show_missing]:
                    lines.append(f"    - {fn}")
    return "\n".join(lines)


def _pytest_env(extra: Mapping[str, str]) -> dict[str, str]:
    env = dict(os.environ)
    existing = env.get("PYTHONPATH", "")
    parts = [str(TOOLS_DIR), str(REPO_ROOT / "python"), str(REPO_ROOT)]
    if existing:
        parts.append(existing)
    env["PYTHONPATH"] = os.pathsep.join(parts)
    env.update(extra)
    return env


def _run_pytest_with_plugin(
    test_paths: Sequence[str], *, workers: int, env_extra: Mapping[str, str]
) -> int:
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "-p",
        "drill_plugin",
        "--no-cov",
        "-q",
        "--tb=no",
        "--snapshot-warn-unused",
    ]
    if workers > 1:
        cmd.extend(["-n", str(workers)])
    cmd.extend(test_paths)
    proc = subprocess.run(cmd, cwd=REPO_ROOT, env=_pytest_env(env_extra), check=False)
    return proc.returncode


def _load_trace_files(prefix_dir: Path, stem: str) -> set[tuple[str, str]]:
    seen: set[tuple[str, str]] = set()
    for path in sorted(prefix_dir.glob(f"{stem}.*")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rel, qn = json.loads(line)
                seen.add((str(rel), str(qn)))
    return seen


def _run_profile_mode(
    test_paths: Sequence[str], *, pattern: str, seconds: float, workers: int
) -> int:
    with tempfile.TemporaryDirectory(prefix="pgdorm-drill-prof-") as tmp:
        out_prefix = Path(tmp) / "profile"
        _run_pytest_with_plugin(
            test_paths,
            workers=workers,
            env_extra={
                "DRILL_PROFILE_SHAPE": pattern,
                "DRILL_PROFILE_OUT": str(out_prefix),
                "DRILL_PROFILE_SECONDS": str(seconds),
            },
        )
        hits = sorted(Path(tmp).glob("profile.*"))
        if not hits:
            print(f"No recorded shape matched {pattern!r}.", file=sys.stderr)
            return 1
        data = json.loads(hits[0].read_text(encoding="utf-8"))
        print(
            f"=== Profile: [{data['kind']}] {data['label']} "
            f"(size={data['size']}, iters={data['iters']:,}, test={data['test']}) ==="
        )
        print(data["stats"])
        return 0


_APP = typer.Typer(
    name="drill",
    help="Replay live-test query and hydration shapes in isolation to spot outliers.",
    add_completion=False,
)


@_APP.command("run")
def run_cmd(
    paths: Annotated[
        list[str] | None, typer.Argument(help="Test files or folders to replay.")
    ] = None,
    workers: Annotated[int, typer.Option("-n", "--workers", help="pytest-xdist worker count.")] = 4,
    threshold: Annotated[float, typer.Option(help="Outlier ratio vs baseline median.")] = 5.0,
    top: Annotated[int, typer.Option(help="Rows to print per table.")] = 20,
    profile: Annotated[
        str | None, typer.Option("--profile", help="Profile first matching shape for N seconds.")
    ] = None,
    profile_seconds: Annotated[
        float, typer.Option("--profile-seconds", help="Duration for --profile loop.")
    ] = 3.0,
    json_out: Annotated[
        Path | None, typer.Option("--json-out", help="Write raw JSON output.")
    ] = None,
) -> None:
    """Run live tests under the drill plugin and rank compiler/hydrator shapes."""
    targets = tuple(paths) if paths else DEFAULT_TEST_PATHS
    if profile is not None:
        raise typer.Exit(
            code=_run_profile_mode(
                targets, pattern=profile, seconds=profile_seconds, workers=workers
            )
        )
    with tempfile.TemporaryDirectory(prefix="pgdorm-drill-") as tmp:
        out_prefix = Path(tmp) / "drill"
        _run_pytest_with_plugin(
            targets,
            workers=workers,
            env_extra={"DRILL_OUT": str(out_prefix)},
        )
        files = sorted(Path(tmp).glob("drill.*"))
        if not files:
            print("No drill records were captured.", file=sys.stderr)
            raise typer.Exit(code=1)
        rows, compiles, skips = load_drill_records(files)
    summary = summarize_drill(rows, compiles, skips, threshold=threshold)
    print(format_drill_report(summary, top=top))
    if json_out is not None:
        payload = {
            "row_kind_medians": dict(summary.row_kind_medians),
            "compile_kind_medians": dict(summary.compile_kind_medians),
            "outliers": [
                {
                    "category": o.category,
                    "kind": o.kind,
                    "label": o.label,
                    "size": o.size,
                    "metric": o.metric,
                    "median": o.median,
                    "ratio": o.ratio,
                    "test": o.test_name,
                }
                for o in summary.outliers
            ],
        }
        json_out.write_text(json.dumps(payload, indent=2), encoding="utf-8")


@_APP.command("gap")
def gap_cmd(
    paths: Annotated[list[str] | None, typer.Argument(help="Live test paths to trace.")] = None,
    workers: Annotated[int, typer.Option("-n", "--workers", help="pytest-xdist worker count.")] = 4,
    show_missing: Annotated[
        int, typer.Option(help="Sample unbenchmarked functions per package.")
    ] = 10,
) -> None:
    """Report query/runtime functions exercised by live tests but not by benchmarks."""
    targets = tuple(paths) if paths else DEFAULT_TEST_PATHS
    with tempfile.TemporaryDirectory(prefix="pgdorm-drill-gap-") as tmp:
        tmp_dir = Path(tmp)
        live_prefix = tmp_dir / "live"
        bench_prefix = tmp_dir / "bench"
        _run_pytest_with_plugin(
            targets, workers=workers, env_extra={"DRILL_TRACE_OUT": str(live_prefix)}
        )
        bench_script = (
            "import drill_plugin as dp, runpy, sys;"
            "dp._start_function_tracer();"
            "sys.argv=['bench.check'];"
            "try:\n"
            "    runpy.run_module('bench.check', run_name='__main__')\n"
            "finally:\n"
            "    dp._stop_function_tracer()\n"
        )
        subprocess.run(
            [sys.executable, "-c", bench_script],
            cwd=REPO_ROOT,
            env=_pytest_env({"DRILL_TRACE_OUT": str(bench_prefix)}),
            check=False,
        )
        live_funcs = _load_trace_files(tmp_dir, "live")
        bench_funcs = _load_trace_files(tmp_dir, "bench")
    gaps = summarize_coverage_gap(live_funcs, bench_funcs)
    print(format_coverage_gap(gaps, show_missing=show_missing))


def main(argv: Sequence[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if not raw or raw[0] not in ("run", "gap", "-h", "--help"):
        raw = ["run", *raw]
    return run_typer_app(_APP, raw)


if __name__ == "__main__":
    raise SystemExit(main())
