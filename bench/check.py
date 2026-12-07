"""Fast, deterministic pgdorm benchmark regression guard (no third-party ORMs required).

Verifies zero-flakiness architectural invariants across all 7 benchmark scenarios against live
PostgreSQL 18: exact wire RTT budgets, O(1) SQL plan shapes, __slots__ retained heap density,
zero-hydration pool.json() peak heap, and zero-copy Arrow Python heap.

Usage:
    uv run --no-sync python -m bench.check
    uv run --no-sync python -m bench.check --check-cpu   # run after `maturin develop --release`
"""

import asyncio
import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Any

from cyclopts import App, Parameter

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
    sc = result["scenarios"]
    rtts = ", ".join(f"{k}={sc[k]['wire']['rtts']}" for k in EXPECTED_RTTS)
    bpr = sc["bulk_read_oltp"]["memory"]["retained_bytes_per_row"]
    ex_pk = sc["arrow_polars"]["export"]["memory"]["peak_py_bytes"]
    in_pk = sc["arrow_polars"]["ingest"]["memory"]["peak_py_bytes"]
    print(f"bench.check: RTTs[{rtts}] | OLTP {bpr:.0f} B/row | Arrow peak py {ex_pk}/{in_pk} B")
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
