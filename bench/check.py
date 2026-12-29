"""Fast, deterministic pgdorm benchmark regression guard (no third-party ORMs required).

Verifies zero-flakiness architectural invariants across the benchmark scenarios against live
PostgreSQL 18+: exact wire RTT budgets, O(1) SQL plan shapes, __slots__ retained heap density,
and zero-hydration pool.json() peak heap.

Usage:
    uv run --no-sync python -m bench.check
    uv run --no-sync python -m bench.check --check-cpu   # enforce CPU instruction ratchet
"""

import asyncio
import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Any

import typer

from bench._cli import run_typer_app
from bench.base import RLS_ROLE
from bench.dataset import SCALES
from bench.metrics import ensure_release_pgdorm
from bench.worker import ALL_SCENARIOS, run_worker
from pgdorm.testing import PG19_IMAGE, postgres_container

REPO_ROOT = Path(__file__).resolve().parent.parent
BASELINE_PATH = REPO_ROOT / "bench" / "results.json"

EXPECTED_RTTS: dict[str, int] = {
    "pipeline_tx": 1,
    "bulk_insert": 1,
    "bulk_update": 1,
    "bulk_read_oltp": 1,
    "keyset_pagination": 5,
    "staging_merge": 1,
    "rls_tenant_query": 1,
    "nested_json_api": 1,
    "rich_types_codec": 3,
    "deep_join_graph": 2,
    "point_lookup": 1,
    "workflow_checkin": 2,
    "workflow_escalation": 6,
    "copy_ingest": 2,
    "get_or_create_batch": 1,
    "work_queue_claim": 1,
    "nested_m2m_api": 1,
    "distinct_on_latest": 1,
    "nested_top_n": 1,
    "contended_booking": 2,
    "dashboard_queries": 1,
}
MAX_RETAINED_BYTES_PER_ROW = 450.0
MAX_NESTED_JSON_PEAK_BYTES = 512 * 1024
MAX_CPU_REGRESSION_RATIO = 1.35
# Fixed per-query compile/wire dispatch overhead amortized over smaller quick-scale row counts.
FIXED_CALL_OVERHEAD_INSTR = 1_800_000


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

    json_peak = int(scenarios["nested_json_api"]["memory"]["peak_py_bytes"])
    if json_peak > MAX_NESTED_JSON_PEAK_BYTES:
        errors.append(
            f"nested_json_api: server-aggregated pool.json() peak heap ({json_peak:,} B) "
            f"exceeds budget ({MAX_NESTED_JSON_PEAK_BYTES:,} B)"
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
        *_check_variant_rtts(scenarios, "keyset_pagination", "prepared_variant", 5),
        *_check_variant_rtts(scenarios, "workflow_checkin", "prepared_variant", 2),
    ]
    if "deep_join_graph" in scenarios:
        stay_shapes = int(scenarios["deep_join_graph"]["plan_hygiene"]["select_sql_shapes"])
        if stay_shapes > 3:
            errors.append(
                f"deep_join_graph: expected <=3 constant SQL shapes (= ANY($1)), got {stay_shapes}"
            )
    if "stream_export" in scenarios:
        st = scenarios["stream_export"]
        st_wire = int(st["wire"]["rtts"])
        if st_wire != 1:
            errors.append(f"stream_export: expected 1 RTT chunked wire stream, got {st_wire}")
        b1000 = st.get("by_batch_size", {}).get("1000", {})
        peak_1000 = int(b1000.get("memory", {}).get("peak_py_bytes", 0))
        if peak_1000 > 4 * 1024 * 1024:
            errors.append(
                f"stream_export(1000): peak heap {peak_1000:,} B exceeds 4 MiB streaming budget"
            )
    if "contended_booking" in scenarios:
        cb_rtts = float(scenarios["contended_booking"]["load"]["delay_1ms"]["rtts_per_op"])
        if abs(cb_rtts - 2.0) > 0.25:
            errors.append(
                f"contended_booking: expected ~2.0 RTTs/op at 1ms delay, got {cb_rtts:.2f}"
            )
    if "dashboard_queries" in scenarios:
        dq_rtts = float(scenarios["dashboard_queries"]["load"]["loaded_1ms"]["rtts_per_op"])
        if abs(dq_rtts - 1.0) > 0.25:
            errors.append(f"dashboard_queries: expected ~1.0 RTTs/op under load, got {dq_rtts:.2f}")
    return errors


def _check_cpu_against_baseline(scenarios: dict[str, Any], baseline: dict[str, Any]) -> list[str]:
    """Compare per-row hardware CPU instructions against checked-in release baseline."""
    errors: list[str] = []
    base_scale = baseline["scale"]
    base_sc = baseline["adapters"]["pgdorm"]["scenarios"]

    quick = SCALES["quick"]
    checks = (
        (
            "bulk_read_oltp",
            scenarios["bulk_read_oltp"],
            base_sc["bulk_read_oltp"],
            quick.oltp_rows,
            base_scale["oltp_rows"],
        ),
        (
            "bulk_update",
            scenarios["bulk_update"],
            base_sc["bulk_update"],
            quick.bulk_update_rows,
            base_scale.get("bulk_update_rows", 2_000),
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
    print(f"bench.check: RTTs[{rtts}] | OLTP {bpr:.0f} B/row")
    if errors:
        for err in errors:
            print(f"FAIL: {err}")
        return 1
    print("OK: all pgdorm benchmark invariants passed")
    return 0


_APP = typer.Typer(
    name="python -m bench.check",
    help="Verify pgdorm benchmark architectural invariants.",
    pretty_exceptions_show_locals=False,
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)


@_APP.command()
def _run_cli(
    *,
    dsn: Annotated[
        str | None, typer.Option("--dsn", help="Optional existing PostgreSQL 18+ DSN.")
    ] = None,
    check_cpu: Annotated[
        bool,
        typer.Option(
            "--check-cpu",
            help=(
                "Also enforce hardware CPU instruction ratchet against "
                "bench/results.json (release)."
            ),
        ),
    ] = False,
) -> None:
    target_dsn = dsn or os.environ.get("PGDORM_TEST_DSN")
    if target_dsn:
        rc = _run_check(target_dsn, check_cpu=check_cpu)
    else:
        with postgres_container(
            image=PG19_IMAGE,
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
                    (
                        f"CREATE ROLE {RLS_ROLE} NOLOGIN NOBYPASSRLS; "
                        f"GRANT pg_read_all_data, pg_write_all_data TO {RLS_ROLE}; "
                        f"ALTER DEFAULT PRIVILEGES FOR ROLE postgres "
                        f"GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO {RLS_ROLE};"
                    ),
                ]
            )
            container_dsn = (
                f"postgresql://postgres:pgdorm_bench_password@"
                f"{pg_ctr.get_container_host_ip()}:{pg_ctr.get_exposed_port(5432)}/pgdorm"
            )
            rc = _run_check(container_dsn, check_cpu=check_cpu)
    if rc != 0:
        raise typer.Exit(rc)


def main(argv: Sequence[str] | None = None) -> int:
    return run_typer_app(_APP, argv)


if __name__ == "__main__":
    raise SystemExit(main())
