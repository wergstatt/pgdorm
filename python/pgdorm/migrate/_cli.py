import argparse
import asyncio
import importlib
import json
import os
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pgdorm.migrate._ledger import migration_history
from pgdorm.migrate._models import PGDORM_SCHEMA, MigrationError
from pgdorm.migrate._ops import MigrationApp
from pgdorm.migrate._planner import render_python_migration
from pgdorm.migrate._runner import (
    baseline_schema,
    check_drift,
    plan_migration,
    sync_schema,
    upgrade_schema,
)
from pgdorm.runtime import Pool


def _load_pyproject_config(config_path: Path | None = None) -> dict[str, Any]:
    path = config_path or Path.cwd() / "pyproject.toml"
    if not path.is_file():
        return {}
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    tool = data.get("tool", {})
    pgdorm_cfg = tool.get("pgdorm", {}) if isinstance(tool, dict) else {}
    return pgdorm_cfg if isinstance(pgdorm_cfg, dict) else {}


def _import_migration_app(target: str) -> MigrationApp:
    if ":" not in target:
        raise ValueError(f"Invalid app target {target!r}: expected 'module.path:attr'")
    mod_name, attr_name = target.split(":", 1)
    mod = importlib.import_module(mod_name)
    obj = getattr(mod, attr_name)
    if not isinstance(obj, MigrationApp):
        raise TypeError(f"{target!r} resolved to {type(obj).__name__}, expected pg.MigrationApp")
    return obj


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pgdorm",
        description="PostgreSQL 18+ self-hosted (_pgdorm) migration CLI for pgdorm.",
    )
    parser.add_argument(
        "--app",
        help="Dotted Python target 'module:attr' pointing to a `pg.MigrationApp` "
        "(default: [tool.pgdorm].app in pyproject.toml).",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help="Path to pyproject.toml containing [tool.pgdorm].",
    )
    parser.add_argument(
        "--dsn",
        help="PostgreSQL DSN (default: $DATABASE_URL or [tool.pgdorm].dsn).",
    )
    parser.add_argument("--schema", help="Override target PostgreSQL schema.")
    parser.add_argument(
        "--pool-mode",
        choices=("direct", "transaction"),
        default="direct",
        help="Connection pool mode (use 'transaction' for PgBouncer).",
    )
    parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )

    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="Show latest applied migration, drift, and pending op count.")

    p_plan = sub.add_parser("plan", help="Dry-run schema diff and print PG 18 compiled steps.")
    p_plan.add_argument("--name", default="sync")

    p_sync = sub.add_parser("sync", help="Zero-file declarative sync encoded directly in _pgdorm.")
    p_sync.add_argument("--name", default="sync")
    p_sync.add_argument("--allow-destructive", action="store_true")
    p_sync.add_argument("--allow-breaking", action="store_true")
    p_sync.add_argument("--allow-drift", action="store_true")

    p_up = sub.add_parser("upgrade", help="Apply code-defined `pg.Migration` values.")
    p_up.add_argument("--allow-destructive", action="store_true")
    p_up.add_argument("--allow-breaking", action="store_true")

    sub.add_parser(
        "drift", help="Check live pg_catalog against last recorded snapshot (exit 2 on drift)."
    )

    p_base = sub.add_parser("baseline", help="Adopt an existing schema into _pgdorm.")
    p_base.add_argument("--version", default="0000_baseline")
    p_base.add_argument("--name", default="baseline")

    sub.add_parser("history", help="Print DB-stored migration history.")

    p_ren = sub.add_parser("render", help="Render a `pg.Migration` Python value from current diff.")
    p_ren.add_argument("--version", default="0001")
    p_ren.add_argument("--name", default="auto")
    p_ren.add_argument("--var-name", default=None)
    return parser


async def _dispatch(args: argparse.Namespace) -> int:
    cfg = _load_pyproject_config(args.config)
    app_target = args.app or cfg.get("app")
    if not app_target:
        print(
            "Error: no app configured. Pass --app module:attr or set "
            "[tool.pgdorm].app in pyproject.toml.",
            file=sys.stderr,
        )
        return 1
    dsn = args.dsn or os.environ.get("DATABASE_URL") or cfg.get("dsn")
    if not dsn:
        print(
            "Error: no DSN configured. Pass --dsn or set DATABASE_URL.",
            file=sys.stderr,
        )
        return 1

    app = _import_migration_app(str(app_target))
    target_schema = args.schema or app.schema

    async with await Pool.connect(
        str(dsn),
        max_size=2,
        search_path=target_schema,
        pool_mode=args.pool_mode,
    ) as pool:
        cmd = str(args.command)

        if cmd == "status":
            hist = await migration_history(pool, schema=target_schema)
            drift = await check_drift(pool, schema=target_schema, tables=app.tables)
            plan = await plan_migration(pool, app.tables, schema=target_schema, online=app.online)
            payload = {
                "schema": target_schema,
                "ledger_schema": PGDORM_SCHEMA,
                "applied_count": len(hist),
                "latest_version": hist[-1].version if hist else None,
                "in_sync": drift.in_sync,
                "pending_ops": len(plan.ops),
                "pending_steps": len(plan.steps),
            }
            if args.as_json:
                print(json.dumps(payload, indent=2))
            else:
                print(
                    f"schema={payload['schema']} ledger={PGDORM_SCHEMA} "
                    f"latest={payload['latest_version'] or '<none>'} "
                    f"drift={'clean' if drift.in_sync else 'DRIFTED'} "
                    f"pending_ops={payload['pending_ops']}"
                )
            return 0

        if cmd == "plan":
            plan = await plan_migration(
                pool, app.tables, schema=target_schema, name=args.name, online=app.online
            )
            if args.as_json:
                print(
                    json.dumps(
                        {
                            "version": plan.version,
                            "name": plan.name,
                            "checksum": plan.checksum,
                            "steps": [
                                {
                                    "description": s.description,
                                    "sql": s.sql,
                                    "lock_mode": s.lock_mode.label,
                                    "transactional": s.transactional,
                                    "separate_tx": s.separate_tx,
                                }
                                for s in plan.steps
                            ],
                            "hazards": [
                                {
                                    "level": h.level.label,
                                    "code": h.code,
                                    "message": h.message,
                                }
                                for h in plan.hazards
                            ],
                        },
                        indent=2,
                    )
                )
            elif plan.is_empty:
                print("Schema is up to date (0 steps).")
            else:
                for i, s in enumerate(plan.steps, start=1):
                    tx_tag = "tx" if s.transactional else "non-tx"
                    print(f"[{i}] ({tx_tag}, {s.lock_mode.label}) {s.description}")
                    if s.sql:
                        print(f"    {s.sql};")
                for h in plan.hazards:
                    print(f"HAZARD [{h.level.label.upper()}] {h.code}: {h.message}")
            return 0

        if cmd == "sync":
            rec = await sync_schema(
                pool,
                app.tables,
                schema=target_schema,
                name=args.name,
                online=app.online,
                lock_timeout=app.lock_timeout,
                statement_timeout=app.statement_timeout,
                lock_retries=app.lock_retries,
                lock_retry_delay=app.lock_retry_delay,
                allow_destructive=args.allow_destructive,
                allow_breaking=args.allow_breaking,
                allow_drift=args.allow_drift,
            )
            if args.as_json:
                print(
                    json.dumps(
                        None
                        if rec is None
                        else {
                            "version": rec.version,
                            "name": rec.name,
                            "status": rec.migration_status_id.name,
                            "duration_ms": rec.duration_ms,
                        },
                        indent=2,
                    )
                )
            elif rec is None:
                print("Already up to date.")
            else:
                print(f"Synced {rec.version} ({rec.name}) in {rec.duration_ms}ms.")
            return 0

        if cmd == "upgrade":
            applied = await upgrade_schema(
                pool,
                app.migrations,
                schema=target_schema,
                tables=app.tables,
                online=app.online,
                lock_timeout=app.lock_timeout,
                statement_timeout=app.statement_timeout,
                lock_retries=app.lock_retries,
                lock_retry_delay=app.lock_retry_delay,
                allow_destructive=args.allow_destructive,
                allow_breaking=args.allow_breaking,
            )
            if args.as_json:
                print(
                    json.dumps(
                        [
                            {
                                "version": r.version,
                                "name": r.name,
                                "status": r.migration_status_id.name,
                            }
                            for r in applied
                        ],
                        indent=2,
                    )
                )
            else:
                print(f"Applied {len(applied)} migration(s).")
            return 0

        if cmd == "drift":
            report = await check_drift(pool, schema=target_schema, tables=app.tables)
            if args.as_json:
                print(
                    json.dumps(
                        {
                            "in_sync": report.in_sync,
                            "items": [
                                {"kind": i.kind, "table": i.table, "detail": i.detail}
                                for i in report.items
                            ],
                            "invalid_indexes": [list(x) for x in report.invalid_indexes],
                            "unvalidated_constraints": [
                                list(x) for x in report.unvalidated_constraints
                            ],
                        },
                        indent=2,
                    )
                )
            elif report.in_sync:
                print(f"Schema {target_schema!r} is in sync with recorded snapshot.")
            else:
                print(f"Drift detected in schema {target_schema!r}:")
                for item in report.items:
                    print(f"  - {item.kind} ({item.table}): {item.detail}")
                for tname, iname in report.invalid_indexes:
                    print(f"  - invalid_index ({tname}): {iname}")
                for tname, cname in report.unvalidated_constraints:
                    print(f"  - unvalidated_constraint ({tname}): {cname}")
            return 0 if report.in_sync else 2

        if cmd == "baseline":
            rec = await baseline_schema(
                pool,
                app.tables,
                schema=target_schema,
                version=args.version,
                name=args.name,
            )
            if args.as_json:
                print(json.dumps({"version": rec.version, "name": rec.name}, indent=2))
            else:
                print(f"Baselined {target_schema!r} at {rec.version}.")
            return 0

        if cmd == "history":
            hist = await migration_history(pool, schema=target_schema)
            if args.as_json:
                print(
                    json.dumps(
                        [
                            {
                                "version": r.version,
                                "name": r.name,
                                "mode": r.migration_mode_id.name,
                                "status": r.migration_status_id.name,
                                "duration_ms": r.duration_ms,
                            }
                            for r in hist
                        ],
                        indent=2,
                    )
                )
            else:
                for r in hist:
                    print(
                        f"{r.version}  {r.migration_mode_id.name:<9}  "
                        f"{r.migration_status_id.name:<11}  {r.name} ({r.duration_ms}ms)"
                    )
            return 0

        if cmd == "render":
            plan = await plan_migration(
                pool,
                app.tables,
                schema=target_schema,
                version=args.version,
                name=args.name,
                online=app.online,
            )
            print(render_python_migration(plan, var_name=args.var_name), end="")
            return 0

        return 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        return asyncio.run(_dispatch(args))
    except MigrationError as exc:
        print(f"MigrationError: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
