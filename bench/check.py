"""Fast, deterministic pgdorm benchmark regression guard (no third-party ORMs required).

Verifies zero-flakiness architectural invariants across all 7 benchmark scenarios against live
PostgreSQL 18: exact wire RTT budgets, O(1) SQL plan shapes, __slots__ retained heap density,
zero-hydration pool.json() peak heap, and zero-copy Arrow Python heap.

Usage:
    uv run --no-sync python -m bench.check
    uv run --no-sync python -m bench.check --check-cpu   # run after `maturin develop --release`
"""

import asyncio
import gc
import json
import os
import tracemalloc
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Annotated, Any

import pyarrow as pa
from cyclopts import App, Parameter

import pgdorm as pg
from bench.base import RLS_ROLE
from bench.metrics import ensure_release_pgdorm
from bench.worker import ALL_SCENARIOS, run_worker
from pgdorm.testing import postgres_container

REPO_ROOT = Path(__file__).resolve().parent.parent
BASELINE_PATH = REPO_ROOT / "bench" / "results.json"

EXPECTED_RTTS: dict[str, int] = {
    "pipeline_tx": 1,
    "bulk_insert": 1,
    "bulk_read_oltp": 1,
    "api_json": 1,
    "split_load": 2,
    "staging_merge": 1,
    "rls_tenant_query": 1,
    "nested_json_api": 1,
    "deep_join_graph": 2,
    "workflow_checkin": 2,
    "workflow_escalation": 6,
}
MAX_RETAINED_BYTES_PER_ROW = 450.0
MAX_ARROW_PEAK_PY_BYTES = 65_536
MAX_CPU_REGRESSION_RATIO = 1.35
# Fixed per-query compile/wire dispatch overhead amortized over smaller quick-scale row counts.
FIXED_CALL_OVERHEAD_INSTR = 800_000


def check_invariants(
    result: dict[str, Any],
    *,
    baseline: dict[str, Any] | None = None,
    check_cpu: bool = False,
) -> list[str]:
    """Return a list of invariant violations (empty list means all checks passed)."""
    errors: list[str] = []
    scenarios: dict[str, Any] = result["scenarios"]

    for name, expected_rtts in EXPECTED_RTTS.items():
        actual_rtts = int(scenarios[name]["wire"]["rtts"])
        if actual_rtts != expected_rtts:
            errors.append(f"{name}: expected {expected_rtts} wire RTT(s), got {actual_rtts}")

    hygiene = scenarios["bulk_insert"]["plan_hygiene"]
    if int(hygiene["insert_sql_shapes"]) != 1:
        errors.append(
            f"bulk_insert: expected 1 UNNEST SQL shape, got {hygiene['insert_sql_shapes']}"
        )
    if int(hygiene["in_sql_shapes"]) != 1:
        errors.append(
            f"bulk_insert: expected 1 = ANY($1) SQL shape, got {hygiene['in_sql_shapes']}"
        )

    bpr = scenarios["bulk_read_oltp"]["memory"]["retained_bytes_per_row"]
    if bpr is None or float(bpr) > MAX_RETAINED_BYTES_PER_ROW:
        errors.append(
            f"bulk_read_oltp: retained heap {bpr} B/row exceeds __slots__ budget "
            f"({MAX_RETAINED_BYTES_PER_ROW:.0f} B/row)"
        )

    json_peak = int(scenarios["api_json"]["memory"]["peak_py_bytes"])
    pyd_peak = int(scenarios["api_json"]["pydantic_variant"]["memory"]["peak_py_bytes"])
    if json_peak >= pyd_peak * 0.5:
        errors.append(
            f"api_json: zero-hydration pool.json() peak heap ({json_peak:,} B) is not <50% "
            f"of OLTP+Pydantic peak heap ({pyd_peak:,} B)"
        )

    for direction, expected_rtts in (("export", 1), ("ingest", 2)):
        actual_rtts = int(scenarios["arrow_polars"][direction]["wire"]["rtts"])
        if actual_rtts != expected_rtts:
            errors.append(
                f"arrow_polars.{direction}: expected {expected_rtts} wire RTT(s), got {actual_rtts}"
            )
        peak = int(scenarios["arrow_polars"][direction]["memory"]["peak_py_bytes"])
        if peak > MAX_ARROW_PEAK_PY_BYTES:
            errors.append(
                f"arrow_polars.{direction}: peak Python heap {peak:,} B exceeds zero-copy "
                f"budget ({MAX_ARROW_PEAK_PY_BYTES:,} B)"
            )

    errors.extend(_check_optional_scenarios(scenarios))

    if check_cpu and baseline is not None:
        errors.extend(_check_cpu_against_baseline(scenarios, baseline))

    return errors


def _check_variant_rtts(
    scenarios: dict[str, Any], name: str, variant: str, expected: int
) -> list[str]:
    sc = scenarios.get(name)
    if sc is None or variant not in sc:
        return []
    actual = int(sc[variant]["wire"]["rtts"])
    if actual != expected:
        return [f"{name}.{variant}: expected {expected} wire RTT(s), got {actual}"]
    return []


def _check_optional_scenarios(scenarios: dict[str, Any]) -> list[str]:
    errors = [
        *_check_variant_rtts(scenarios, "pipeline_tx", "prepared_variant", 1),
        *_check_variant_rtts(scenarios, "workflow_checkin", "prepared_variant", 2),
        *_check_variant_rtts(scenarios, "api_json", "server_json_variant", 1),
    ]
    if "reverse_etl_duckdb" in scenarios:
        retl_rtts = int(scenarios["reverse_etl_duckdb"]["wire"]["rtts"])
        if retl_rtts > 5:
            errors.append(f"reverse_etl_duckdb: expected <=5 wire RTTs, got {retl_rtts}")

    if "deep_join_graph" in scenarios:
        stay_shapes = int(scenarios["deep_join_graph"]["plan_hygiene"]["select_sql_shapes"])
        if stay_shapes > 3:
            errors.append(
                f"deep_join_graph: expected <=3 constant SQL shapes (= ANY($1)), got {stay_shapes}"
            )
    return errors


def _check_cpu_against_baseline(scenarios: dict[str, Any], baseline: dict[str, Any]) -> list[str]:
    """Compare per-row hardware CPU instructions against checked-in release baseline."""
    errors: list[str] = []
    base_scale = baseline["scale"]
    base_sc = baseline["adapters"]["pgdorm"]["scenarios"]

    checks = (
        (
            "bulk_read_oltp",
            scenarios["bulk_read_oltp"],
            base_sc["bulk_read_oltp"],
            500,
            base_scale["oltp_rows"],
        ),
        ("api_json", scenarios["api_json"], base_sc["api_json"], 200, base_scale["json_rows"]),
        (
            "arrow_polars.export",
            scenarios["arrow_polars"]["export"],
            base_sc["arrow_polars"]["export"],
            2_000,
            base_scale["arrow_rows"],
        ),
        (
            "arrow_polars.ingest",
            scenarios["arrow_polars"]["ingest"],
            base_sc["arrow_polars"]["ingest"],
            2_000,
            base_scale["arrow_rows"],
        ),
    )
    for label, cur, base, cur_rows, base_rows in checks:
        cur_instr = cur["work"].get("instructions_median")
        base_instr = base["work"].get("instructions_median")
        if not isinstance(cur_instr, int) or not isinstance(base_instr, int) or base_instr <= 0:
            continue
        cur_per_row = cur_instr / cur_rows
        base_per_row = base_instr / base_rows
        limit_per_row = base_per_row * MAX_CPU_REGRESSION_RATIO + (
            FIXED_CALL_OVERHEAD_INSTR / cur_rows
        )
        if cur_per_row > limit_per_row:
            errors.append(
                f"{label}: {cur_per_row:,.0f} instr/row regressed >{MAX_CPU_REGRESSION_RATIO}x "
                f"vs baseline {base_per_row:,.0f} instr/row (limit {limit_per_row:,.0f})"
            )
    return errors


class ArrowScaleStage(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DROP):
    id: pg.Col[int]
    label: pg.Col[str]


_ARROW_SCALE_BATCH_SIZE = 500
_ARROW_SCALE_SMALL_ROWS = 2_000
_ARROW_SCALE_LARGE_ROWS = 20_000


def _lazy_arrow_batches(
    template: pa.RecordBatch, total_rows: int, batch_size: int
) -> Iterator[pa.RecordBatch]:
    emitted = 0
    while emitted < total_rows:
        n = min(batch_size, total_rows - emitted)
        yield template if n == batch_size else template.slice(0, n)
        emitted += n


async def _measure_arrow_scale_once(
    pool: pg.Pool, total_rows: int, batch_size: int
) -> tuple[int, int, int, int, int]:
    schema = pa.schema([("id", pa.int64()), ("label", pa.string())])
    template = pa.RecordBatch.from_arrays(
        [
            pa.array(list(range(batch_size)), type=pa.int64()),
            pa.array([f"row-{i:04d}" for i in range(batch_size)], type=pa.string()),
        ],
        names=["id", "label"],
    )
    async with pool.transaction() as tx:
        gc.collect()
        tracemalloc.start()
        reader = pa.RecordBatchReader.from_batches(
            schema, _lazy_arrow_batches(template, total_rows, batch_size)
        )
        copied = await tx.stage_arrow(ArrowScaleStage, reader, analyze=False)
        _, in_peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        gc.collect()
        tracemalloc.start()
        streamed_rows = 0
        batches_seen = 0
        max_batch_rows = 0
        async for batch in tx.stream_copy_to_arrow(ArrowScaleStage, batch_size=batch_size):
            streamed_rows += batch.num_rows
            batches_seen += 1
            max_batch_rows = max(max_batch_rows, batch.num_rows)
            del batch
        _, out_peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    if copied != total_rows or streamed_rows != total_rows or max_batch_rows > batch_size:
        raise AssertionError(
            f"arrow scaling mismatch: copied={copied}, streamed={streamed_rows}, "
            f"max_batch={max_batch_rows}, expected={total_rows}/{batch_size}"
        )
    return batches_seen, in_peak, out_peak, copied, streamed_rows


async def check_arrow_streaming_scaling(dsn: str) -> tuple[list[str], tuple[int, int, int, int]]:
    """Verify O(batch_size) Python peak heap invariance across 10x row scaling for Arrow COPY."""
    pool = await pg.Pool.connect(dsn, max_size=2)
    try:
        # Warm up pool & lazy module imports before tracing Python allocations.
        await _measure_arrow_scale_once(pool, _ARROW_SCALE_BATCH_SIZE, _ARROW_SCALE_BATCH_SIZE)
        small_b, in_small, out_small, _, _ = await _measure_arrow_scale_once(
            pool, _ARROW_SCALE_SMALL_ROWS, _ARROW_SCALE_BATCH_SIZE
        )
        large_b, in_large, out_large, _, _ = await _measure_arrow_scale_once(
            pool, _ARROW_SCALE_LARGE_ROWS, _ARROW_SCALE_BATCH_SIZE
        )
    finally:
        await pool.close()

    errors: list[str] = []
    expected_small = _ARROW_SCALE_SMALL_ROWS // _ARROW_SCALE_BATCH_SIZE
    expected_large = _ARROW_SCALE_LARGE_ROWS // _ARROW_SCALE_BATCH_SIZE
    if small_b != expected_small or large_b != expected_large:
        errors.append(
            f"arrow_stream_scaling: expected {expected_small}/{expected_large} batches, "
            f"got {small_b}/{large_b}"
        )
    for label, peak in (
        ("stage_arrow.small", in_small),
        ("stage_arrow.large", in_large),
        ("stream_copy_to_arrow.small", out_small),
        ("stream_copy_to_arrow.large", out_large),
    ):
        if peak > MAX_ARROW_PEAK_PY_BYTES:
            errors.append(
                f"arrow_stream_scaling.{label}: peak Python heap {peak:,} B exceeds "
                f"O(batch_size) budget ({MAX_ARROW_PEAK_PY_BYTES:,} B)"
            )
    return errors, (in_small, in_large, out_small, out_large)


def _run_check(dsn: str, *, check_cpu: bool) -> int:
    if check_cpu:
        ensure_release_pgdorm()
    result = asyncio.run(
        run_worker(
            "pgdorm", dsn, "quick", list(ALL_SCENARIOS), repeats_override=3, warmup_override=1
        )
    )
    baseline = (
        json.loads(BASELINE_PATH.read_text(encoding="utf-8")) if BASELINE_PATH.is_file() else None
    )
    errors = check_invariants(result, baseline=baseline, check_cpu=check_cpu)
    scale_errors, (in_s, in_l, out_s, out_l) = asyncio.run(check_arrow_streaming_scaling(dsn))
    errors.extend(scale_errors)
    sc = result["scenarios"]
    rtts = ", ".join(f"{k}={sc[k]['wire']['rtts']}" for k in EXPECTED_RTTS)
    bpr = sc["bulk_read_oltp"]["memory"]["retained_bytes_per_row"]
    ex_pk = sc["arrow_polars"]["export"]["memory"]["peak_py_bytes"]
    in_pk = sc["arrow_polars"]["ingest"]["memory"]["peak_py_bytes"]
    print(
        f"bench.check: RTTs[{rtts}] | OLTP {bpr:.0f} B/row | "
        f"Arrow peak py {ex_pk}/{in_pk} B | "
        f"Arrow stream 1x/10x in={in_s}/{in_l} B out={out_s}/{out_l} B"
    )
    if errors:
        for err in errors:
            print(f"FAIL: {err}")
        return 1
    print("OK: all pgdorm benchmark invariants passed")
    return 0


_APP = App(
    name="python -m bench.check",
    help="Verify pgdorm benchmark architectural invariants.",
)


@_APP.default
def _run_cli(
    *,
    dsn: Annotated[str | None, Parameter(help="Optional existing PostgreSQL 18+ DSN.")] = None,
    check_cpu: Annotated[
        bool,
        Parameter(
            negative="",
            help=(
                "Also enforce hardware CPU instruction ratchet against "
                "bench/results.json (release)."
            ),
        ),
    ] = False,
) -> int:
    target_dsn = dsn or os.environ.get("PGDORM_TEST_DSN")
    if target_dsn:
        return _run_check(target_dsn, check_cpu=check_cpu)

    with postgres_container(
        password="pgdorm_bench_password",
        command="postgres -c fsync=off -c synchronous_commit=off -c full_page_writes=off",
    ) as pg_ctr:
        pg_ctr.exec(
            [
                "psql",
                "-U",
                "postgres",
                "-d",
                "pgdorm",
                "-c",
                f"CREATE ROLE {RLS_ROLE} NOLOGIN NOBYPASSRLS;",
            ]
        )
        container_dsn = (
            f"postgresql://postgres:pgdorm_bench_password@"
            f"{pg_ctr.get_container_host_ip()}:{pg_ctr.get_exposed_port(5432)}/pgdorm"
        )
        return _run_check(container_dsn, check_cpu=check_cpu)


def main(argv: Sequence[str] | None = None) -> int:
    res: object = _APP(list(argv) if argv is not None else None, result_action="return_value")
    return res if isinstance(res, int) else 0


if __name__ == "__main__":
    raise SystemExit(main())
