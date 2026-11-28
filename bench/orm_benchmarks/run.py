"""Orchestrator for the clean-room A-K x 3-model ORM benchmark suite on PostgreSQL 18.

Usage:
    uv run --no-sync python -m bench.orm_benchmarks.run
    uv run --no-sync python -m bench.orm_benchmarks.run --quick
"""

import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from testcontainers.community.postgres import PostgresContainer

from bench.metrics import has_hw_counters
from bench.orm_benchmarks.spec import (
    BATCH_SIZE,
    BULK_SIZE,
    CONTENDER_ORDER,
    MODEL_ORDER,
    OP_ORDER,
    SEED_ROWS,
)
from bench.run import _cpu_model, _pg_server_version, _ram_gb, _vcs_revision

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_OUTPUT = REPO_ROOT / "bench" / "orm_benchmarks_results.json"


def _run_suite(dsn: str, contenders: list[str], *, quick: bool) -> dict[str, Any]:
    pg_version = _pg_server_version(dsn)
    print(
        f"Running clean-room A-K x 3-model ORM benchmark ({len(contenders)} contenders) "
        f"on PostgreSQL {pg_version}"
    )
    print(f"  quick={quick}  hw_counters={has_hw_counters()}  cpu={_cpu_model()}")

    results: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="pgdorm_ormb_") as tmpdir:
        for name in contenders:
            out_path = Path(tmpdir) / f"{name}.json"
            print(f"\n── Running {name} (isolated subprocess) ──", flush=True)
            cmd = [
                sys.executable,
                "-m",
                "bench.orm_benchmarks.worker",
                "--contender",
                name,
                "--dsn",
                dsn,
                "--out",
                str(out_path),
            ]
            if quick:
                cmd.append("--quick")
            env = os.environ.copy()
            env["PYTHONPATH"] = str(REPO_ROOT)
            subprocess.run(cmd, cwd=REPO_ROOT, env=env, check=True)
            data = json.loads(out_path.read_text(encoding="utf-8"))
            results[name] = data
            gm = data["overall_geomean_ops_per_sec"]
            simple_gm = data["models"]["simple"]["geomean_ops_per_sec"]
            rel_gm = data["models"]["relations"]["geomean_ops_per_sec"]
            wide_gm = data["models"]["wide"]["geomean_ops_per_sec"]
            print(
                f"  {data['label']:24s} {data['version']:8s} | overall={gm:8.1f} ops/s "
                f"(simple={simple_gm:.1f}, rel={rel_gm:.1f}, wide={wide_gm:.1f})",
                flush=True,
            )

    return {
        "schema_version": 1,
        "spec": "clean-room A-K x 3-model (inspired by tortoise/orm-benchmarks, zero copied code)",
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "environment": {
            "os": f"{platform.system()} {platform.release()}",
            "arch": platform.machine(),
            "cpu": _cpu_model(),
            "cpu_cores": os.cpu_count(),
            "ram_gb": _ram_gb(),
            "python": platform.python_version(),
            "postgresql": pg_version,
            "hw_counters": has_hw_counters(),
            "vcs_revision": _vcs_revision(),
        },
        "config": {
            "seed_rows": SEED_ROWS,
            "batch_size": BATCH_SIZE,
            "bulk_size": BULK_SIZE,
            "quick": quick,
        },
        "model_order": list(MODEL_ORDER),
        "op_order": list(OP_ORDER),
        "contender_order": contenders,
        "contenders": results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run clean-room A-K x 3-model ORM benchmarks.")
    parser.add_argument("--dsn", help="Existing PG 18 DSN; spins up postgres:18-alpine if omitted.")
    parser.add_argument("--contenders", help="Comma-separated contender subset.")
    parser.add_argument("--quick", action="store_true", help="Shorter iteration counts for smoke.")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    args = parser.parse_args()

    contenders = (
        [c.strip() for c in args.contenders.split(",") if c.strip()]
        if args.contenders
        else list(CONTENDER_ORDER)
    )

    if args.dsn:
        payload = _run_suite(args.dsn, contenders, quick=args.quick)
    else:
        with PostgresContainer("postgres:18-alpine") as container:
            host = container.get_container_host_ip()
            port = container.get_exposed_port(5432)
            dsn = f"postgresql://{container.username}:{container.password}@{host}:{port}/{container.dbname}"
            payload = _run_suite(dsn, contenders, quick=args.quick)

    out_path = Path(args.output)
    out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"\nWrote {out_path}")


if __name__ == "__main__":
    main()
