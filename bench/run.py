"""Orchestrator for the opinionated PostgreSQL 18 ORM benchmark suite.

Usage:
    uv run --no-sync python -m bench.run --scale quick
    uv run --no-sync python -m bench.run --scale full --output bench/results.json
"""

import importlib
import json
import os
import platform
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

import typer

from bench._cli import run_typer_app
from bench.adapters import ADAPTER_ORDER
from bench.base import RLS_ROLE
from bench.dataset import SCALES
from bench.metrics import ensure_release_pgdorm, has_hw_counters
from bench.server_counters import ServerInstructionReader
from bench.worker import ALL_SCENARIOS
from pgdorm.testing import PG19_IMAGE, postgres_container

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = REPO_ROOT / "bench" / "results.json"


def cpu_model() -> str:
    if sys.platform == "darwin":
        try:
            out = subprocess.check_output(
                ["sysctl", "-n", "machdep.cpu.brand_string"], text=True
            ).strip()
            if out:
                return out
        except OSError:
            pass
    return platform.processor() or platform.machine()


def ram_gb() -> int | None:
    if sys.platform == "darwin":
        try:
            out = subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True).strip()
            return round(int(out) / (1024**3))
        except OSError, ValueError:
            return None
    return None


def vcs_revision() -> str:
    try:
        out = subprocess.check_output(
            [
                "jj",
                "log",
                "-r",
                "@",
                "--no-graph",
                "-T",
                "change_id.short(12) ++ '/' ++ commit_id.short(12)",
            ],
            cwd=REPO_ROOT,
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        if out:
            return out
    except OSError, subprocess.CalledProcessError:
        pass
    return "unknown"


def _psycopg() -> Any:
    return importlib.import_module("psycopg")


def pg_server_version(dsn: str) -> str:
    psycopg = _psycopg()
    with psycopg.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("SHOW server_version")
        row = cur.fetchone()
        return str(row[0]) if row else "unknown"


def _snapshot_pg_stat_statements(dsn: str) -> dict[int, tuple[int, str]]:
    """Return {queryid: (calls, query)} from pg_stat_statements (never resets global stats)."""
    psycopg = _psycopg()
    try:
        with psycopg.connect(dsn) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT queryid, calls, query FROM pg_stat_statements WHERE queryid IS NOT NULL"
            )
            return {int(qid): (int(calls), str(sql)) for qid, calls, sql in cur.fetchall()}
    except psycopg.Error:
        return {}


def _ensure_rls_role(dsn: str) -> None:
    psycopg = _psycopg()
    with psycopg.connect(dsn, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute(
            "DO $$ BEGIN "
            f"IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{RLS_ROLE}') THEN "
            f"CREATE ROLE {RLS_ROLE} NOLOGIN NOBYPASSRLS; "
            "END IF; "
            f"GRANT pg_read_all_data, pg_write_all_data TO {RLS_ROLE}; "
            f"ALTER DEFAULT PRIVILEGES GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO {RLS_ROLE}; "
            "IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'postgres') THEN "
            "ALTER DEFAULT PRIVILEGES FOR ROLE postgres "
            f"GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO {RLS_ROLE}; "
            "END IF; "
            "END $$;"
        )


def _run_suite(
    dsn: str,
    adapters: list[str],
    scenarios: list[str],
    scale: str,
    repeats: int | None,
    warmup: int | None,
    *,
    allow_debug: bool = False,
) -> dict[str, Any]:
    cfg = SCALES[scale]
    _ensure_rls_role(dsn)
    pg_version = pg_server_version(dsn)
    server_hw = ServerInstructionReader(dsn).active
    print(
        f"Benchmarking {len(adapters)} ORMs x {len(scenarios)} scenarios on PostgreSQL {pg_version}"
    )
    print(
        f"  scale={scale}  hw_counters={has_hw_counters()}  "
        f"server_hw_counters={server_hw}  cpu={cpu_model()}"
    )

    adapter_results: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="pgdorm_bench_") as tmpdir:
        for name in adapters:
            out_path = Path(tmpdir) / f"{name}.json"
            print(f"\n── Running {name} (isolated subprocess) ──", flush=True)
            before_stats = _snapshot_pg_stat_statements(dsn)

            cmd = [
                sys.executable,
                "-m",
                "bench.worker",
                "--adapter",
                name,
                "--dsn",
                dsn,
                "--scale",
                scale,
                "--scenarios",
                ",".join(scenarios),
                "--out",
                str(out_path),
            ]
            if repeats is not None:
                cmd += ["--repeats", str(repeats)]
            if warmup is not None:
                cmd += ["--warmup", str(warmup)]
            if allow_debug:
                cmd += ["--allow-debug"]

            env = os.environ.copy()
            env["PYTHONPATH"] = f"{REPO_ROOT / 'python'}{os.pathsep}{REPO_ROOT}"
            subprocess.run(cmd, cwd=REPO_ROOT, env=env, check=True)
            data = json.loads(out_path.read_text(encoding="utf-8"))

            after_stats = _snapshot_pg_stat_statements(dsn)
            if "bulk_insert" in data["scenarios"] and after_stats:
                delta_queries = [
                    sql
                    for qid, (calls, sql) in after_stats.items()
                    if calls > before_stats.get(qid, (0, ""))[0]
                ]
                pgss_insert = sum(
                    1
                    for sql in delta_queries
                    if "INSERT" in sql.upper() and "BENCH_EVENT" in sql.upper()
                )
                pgss_select = sum(
                    1
                    for sql in delta_queries
                    if "SELECT" in sql.upper() and "BENCH_EVENT" in sql.upper()
                )
                data["scenarios"]["bulk_insert"]["plan_hygiene"]["pgss_insert_queryids"] = (
                    pgss_insert
                )
                data["scenarios"]["bulk_insert"]["plan_hygiene"]["pgss_select_queryids"] = (
                    pgss_select
                )

            adapter_results[name] = data
            _print_adapter_summary(data)

    return {
        "schema_version": 1,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "environment": {
            "os": f"{platform.system()} {platform.release()}",
            "arch": platform.machine(),
            "cpu": cpu_model(),
            "cpu_cores": os.cpu_count(),
            "ram_gb": ram_gb(),
            "python": platform.python_version(),
            "postgresql": pg_version,
            "hw_counters": has_hw_counters(),
            "server_hw_counters": server_hw,
            "vcs_revision": vcs_revision(),
        },
        "scale": {
            "name": cfg.name,
            "oltp_rows": cfg.oltp_rows,
            "json_rows": cfg.json_rows,
            "split_parents": cfg.split_parents,
            "split_children_per_parent": cfg.split_children_per_parent,
            "merge_initial": cfg.merge_initial,
            "merge_updates": cfg.merge_updates,
            "merge_inserts": cfg.merge_inserts,
            "rls_tenants": cfg.rls_tenants,
            "rls_rows_per_tenant": cfg.rls_rows_per_tenant,
            "stay_regions": cfg.stay_regions,
            "stay_dorms": cfg.stay_dorms,
            "stay_rooms": cfg.stay_rooms,
            "stay_guests": cfg.stay_guests,
            "stay_bookings": cfg.stay_bookings,
            "stay_charges_per_booking": cfg.stay_charges_per_booking,
            "stay_payments_per_booking": cfg.stay_payments_per_booking,
            "copy_rows": cfg.copy_rows,
            "get_or_create_batch": cfg.get_or_create_batch,
            "queue_tasks": cfg.queue_tasks,
            "queue_claim_batch": cfg.queue_claim_batch,
            "distinct_sites": cfg.distinct_sites,
            "distinct_quotes_per_site": cfg.distinct_quotes_per_site,
            "bulk_update_rows": cfg.bulk_update_rows,
            "keyset_pages": cfg.keyset_pages,
            "keyset_page_size": cfg.keyset_page_size,
            "rich_rows": cfg.rich_rows,
            "stream_rows": cfg.stream_rows,
            "stream_batch_sizes": list(cfg.stream_batch_sizes),
            "top_n_guests": cfg.top_n_guests,
            "top_n_bookings_per_guest": cfg.top_n_bookings_per_guest,
            "top_n_limit": cfg.top_n_limit,
            "top_n_charges_per_booking": cfg.top_n_charges_per_booking,
            "contended_clients": cfg.contended_clients,
            "contended_pool": cfg.contended_pool,
            "dashboard_clients": cfg.dashboard_clients,
            "dashboard_pool": cfg.dashboard_pool,
            "load_duration_s": cfg.load_duration_s,
            "load_warmup_s": cfg.load_warmup_s,
            "batch_sizes": list(cfg.batch_sizes),
            "in_list_sizes": list(cfg.in_list_sizes),
            "warmup": warmup if warmup is not None else cfg.warmup,
            "repeats": repeats if repeats is not None else cfg.repeats,
        },
        "adapter_order": adapters,
        "scenario_order": scenarios,
        "adapters": adapter_results,
    }


def _fmt_m(n: int | None) -> str:
    if n is None:
        return "n/a"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    return f"{n / 1_000:.1f}k"


def _print_adapter_summary(data: dict[str, Any]) -> None:
    print(f"  {data['label']} {data['version']} ({data['driver']})")
    for sc, info in data["scenarios"].items():
        if info.get("not_available"):
            print(f"    {sc:18s}: n/a ({info.get('reason', 'not available')})")
            continue
        if info.get("kind") == "load":
            load = info["load"]
            parts = [
                f"{k}={v['ops_per_sec']:.0f} ops/s (p50={v['p50_ms']:.2f}ms, "
                f"{v['rtts_per_op']:.2f} RTT/op)"
                for k, v in load.items()
            ]
            print(f"    {sc:18s}: " + " | ".join(parts))
            continue
        w = info["work"]
        wire = info["wire"]
        mem = info["memory"]
        extra = ""
        if sc == "bulk_insert":
            ph = info["plan_hygiene"]
            extra = f" | shapes: ins={ph['insert_sql_shapes']}, in={ph['in_sql_shapes']}"
        elif sc == "bulk_read_oltp" and mem["retained_bytes_per_row"] is not None:
            extra = f" | {mem['retained_bytes_per_row']:.0f} B/row"
        elif sc == "stream_export":
            extra = f" | batch={info['batch_size']}, 1st={info['first_batch_ms']:.2f}ms"
        elif sc == "nested_top_n" and info.get("explain_rows_read") is not None:
            extra = f" | plan_rows={info['explain_rows_read']}"
        print(
            f"    {sc:18s}: {wire['rtts']:2d} RTT | {_fmt_m(w['instructions_median']):>8s} instr | "
            f"{w['wall_ms_median']:7.2f} ms{extra}"
        )
        if "prepared_variant" in info:
            pw = info["prepared_variant"]["work"]
            pwire = info["prepared_variant"]["wire"]
            print(
                f"    {'  (prepared)':18s}: {pwire['rtts']:2d} RTT | "
                f"{_fmt_m(pw['instructions_median']):>8s} instr | {pw['wall_ms_median']:7.2f} ms"
            )
        if "everyday_variant" in info and "work" in info["everyday_variant"]:
            ew = info["everyday_variant"]["work"]
            ewire = info["everyday_variant"]["wire"]
            print(
                f"    {'  (everyday)':18s}: {ewire['rtts']:2d} RTT | "
                f"{_fmt_m(ew['instructions_median']):>8s} instr | {ew['wall_ms_median']:7.2f} ms"
            )


_APP = typer.Typer(
    name="python -m bench.run",
    help="Run opinionated PostgreSQL 18+ ORM benchmarks.",
    pretty_exceptions_show_locals=False,
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)


@_APP.command()
def _run_cli(
    *,
    scale: Annotated[
        Literal["quick", "full"], typer.Option("--scale", help="Benchmark dataset scale.")
    ] = "full",
    adapters: Annotated[
        str, typer.Option("--adapters", help="Comma-separated adapters to run.")
    ] = ",".join(ADAPTER_ORDER),
    scenarios: Annotated[
        str, typer.Option("--scenarios", help="Comma-separated scenario slugs.")
    ] = ",".join(ALL_SCENARIOS),
    repeats: Annotated[int | None, typer.Option("--repeats", help="Override repeat count.")] = None,
    warmup: Annotated[int | None, typer.Option("--warmup", help="Override warmup count.")] = None,
    dsn: Annotated[str | None, typer.Option("--dsn", help="Existing PostgreSQL 18+ DSN.")] = None,
    output: Annotated[
        Path, typer.Option("--output", help="Output JSON report path.")
    ] = DEFAULT_OUTPUT,
    allow_debug: Annotated[
        bool, typer.Option("--allow-debug", help="No-op compatibility flag for pure-Python pgdorm.")
    ] = False,
) -> None:
    adapter_list = [a.strip() for a in adapters.split(",") if a.strip()]
    scenario_list = [s.strip() for s in scenarios.split(",") if s.strip()]
    if "pgdorm" in adapter_list:
        ensure_release_pgdorm(allow_debug=allow_debug)

    if dsn:
        report = _run_suite(
            dsn, adapter_list, scenario_list, scale, repeats, warmup, allow_debug=allow_debug
        )
    else:
        with postgres_container(
            image=PG19_IMAGE,
            password="pgdorm_bench_password",
            command=(
                "postgres -c shared_preload_libraries=pg_stat_statements "
                "-c pg_stat_statements.track=all"
            ),
        ) as pg_ctr:
            container_dsn = (
                f"postgresql://postgres:pgdorm_bench_password@"
                f"{pg_ctr.get_container_host_ip()}:{pg_ctr.get_exposed_port(5432)}/pgdorm"
            )
            with _psycopg().connect(container_dsn, autocommit=True) as conn:
                conn.execute("CREATE EXTENSION IF NOT EXISTS pg_stat_statements")
            report = _run_suite(
                container_dsn,
                adapter_list,
                scenario_list,
                scale,
                repeats,
                warmup,
                allow_debug=allow_debug,
            )

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"\nWrote {output}")


def main(argv: Sequence[str] | None = None) -> int:
    return run_typer_app(_APP, argv)


if __name__ == "__main__":
    raise SystemExit(main())
