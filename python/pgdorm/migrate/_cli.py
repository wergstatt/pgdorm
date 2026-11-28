import argparse
import asyncio
import importlib
import json
import os
import sys
import time
import tomllib
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from pgdorm.migrate._ledger import (
    cli_audit_log,
    finish_cli_invocation,
    link_cli_migration,
    migration_history,
    start_cli_invocation,
)
from pgdorm.migrate._models import (
    PGDORM_SCHEMA,
    CliCommandEnum,
    CliOutcomeEnum,
    DriftError,
    DriftReport,
    MigrationError,
    UnsafeMigrationError,
)
from pgdorm.migrate._ops import MigrationApp, MigrationPlan
from pgdorm.migrate._render import render_python_migration
from pgdorm.migrate._runner import (
    baseline_schema,
    check_drift,
    plan_migration,
    sync_schema,
    upgrade_schema,
)
from pgdorm.migrate._schema import CliInvocationRecord, MigrationRecord
from pgdorm.model import JsonObject, JsonValue
from pgdorm.runtime import Pool, doctor

_CMD_ENUM: dict[str, CliCommandEnum] = {
    "status": CliCommandEnum.STATUS,
    "plan": CliCommandEnum.PLAN,
    "sync": CliCommandEnum.SYNC,
    "upgrade": CliCommandEnum.UPGRADE,
    "drift": CliCommandEnum.DRIFT,
    "baseline": CliCommandEnum.BASELINE,
    "history": CliCommandEnum.HISTORY,
    "render": CliCommandEnum.RENDER,
    "audit": CliCommandEnum.AUDIT,
}


def _sanitize_argv(raw_argv: Sequence[str]) -> list[str]:
    """Redact `--dsn` values before persisting CLI invocations in `_pgdorm.cli_invocation`."""
    out: list[str] = []
    redact_next = False
    for tok in raw_argv:
        if redact_next:
            out.append("<redacted>")
            redact_next = False
        elif tok == "--dsn":
            out.append(tok)
            redact_next = True
        elif tok.startswith("--dsn="):
            out.append("--dsn=<redacted>")
        else:
            out.append(tok)
    return out


def _load_pyproject_config(config_path: Path | None = None) -> JsonObject:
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

    sub.add_parser("audit", help="Print full DB-stored CLI invocation audit log.")

    p_doc = sub.add_parser(
        "doctor", help="Probe live PostgreSQL 18+ compatibility (works without --app)."
    )
    p_doc.add_argument(
        "--write-probe",
        action="store_true",
        help="Also exercise pg_temp, UNNEST, and RETURNING OLD/NEW inside a rolled-back tx.",
    )
    p_doc.add_argument(
        "--no-prepared-statements",
        dest="prepared_statements",
        action="store_false",
        default=True,
        help="Run probes with unnamed statements (for max_prepared_statements=0 proxies).",
    )
    return parser


def _extract_flags(args: argparse.Namespace) -> JsonObject:
    return {
        "pool_mode": args.pool_mode,
        "as_json": bool(args.as_json),
        "allow_destructive": bool(getattr(args, "allow_destructive", False)),
        "allow_breaking": bool(getattr(args, "allow_breaking", False)),
        "allow_drift": bool(getattr(args, "allow_drift", False)),
    }


@dataclass(frozen=True, kw_only=True, slots=True)
class _CmdResult:
    output: str
    summary: JsonObject
    outcome: CliOutcomeEnum = CliOutcomeEnum.SUCCEEDED
    exit_code: int = 0
    linked_migration_ids: tuple[int, ...] = ()
    trailing_newline: bool = True


def _format_audit(entries: Sequence[CliInvocationRecord], *, as_json: bool) -> str:
    if as_json:
        return json.dumps(
            [
                {
                    "cli_invocation_id": e.cli_invocation_id,
                    "command": e.cli_command_id.name.lower(),
                    "outcome": e.cli_outcome_id.name.lower(),
                    "exit_code": e.exit_code,
                    "target_schema": e.target_schema,
                    "app_target": e.app_target,
                    "argv": e.argv_json,
                    "flags": e.flags_json,
                    "actor_host": e.actor_host,
                    "summary": e.summary_json,
                    "error_detail": e.error_detail,
                    "duration_ms": e.duration_ms,
                }
                for e in entries
            ],
            indent=2,
        )
    return "\n".join(
        f"#{e.cli_invocation_id:<4} {e.cli_command_id.name:<8} "
        f"{e.cli_outcome_id.name:<9} exit={e.exit_code} "
        f"({e.duration_ms}ms) {e.actor_host}"
        for e in entries
    )


def _format_plan(plan: MigrationPlan, *, as_json: bool) -> str:
    if as_json:
        return json.dumps(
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
                    {"level": h.level.label, "code": h.code, "message": h.message}
                    for h in plan.hazards
                ],
            },
            indent=2,
        )
    if plan.is_empty:
        return "Schema is up to date (0 steps)."
    lines: list[str] = []
    for i, s in enumerate(plan.steps, start=1):
        tx_tag = "tx" if s.transactional else "non-tx"
        lines.append(f"[{i}] ({tx_tag}, {s.lock_mode.label}) {s.description}")
        if s.sql:  # pragma: no branch - declarative plan_migration emits SQL steps
            lines.append(f"    {s.sql};")
    for h in plan.hazards:
        lines.append(f"HAZARD [{h.level.label.upper()}] {h.code}: {h.message}")
    return "\n".join(lines)


def _format_drift(
    report: DriftReport,
    target_schema: str,
    summary: JsonObject,
    *,
    as_json: bool,
) -> str:
    if as_json:
        return json.dumps(summary, indent=2)
    if report.in_sync:
        return f"Schema {target_schema!r} is in sync with recorded snapshot."
    lines = [f"Drift detected in schema {target_schema!r}:"]
    for item in report.items:
        lines.append(f"  - {item.kind} ({item.table}): {item.detail}")
    for tname, iname in report.invalid_indexes:  # pragma: no cover - interrupted CONCURRENTLY
        lines.append(f"  - invalid_index ({tname}): {iname}")
    for tname, cname in report.unvalidated_constraints:
        lines.append(f"  - unvalidated_constraint ({tname}): {cname}")
    return "\n".join(lines)


def _format_history(
    hist: Sequence[MigrationRecord],
    rows_payload: list[JsonObject],
    *,
    as_json: bool,
) -> str:
    if as_json:
        return json.dumps(rows_payload, indent=2)
    return "\n".join(
        f"{r.version}  {r.migration_mode_id.name:<9}  "
        f"{r.migration_status_id.name:<11}  {r.name} ({r.duration_ms}ms)"
        for r in hist
    )


async def _cmd_status(
    pool: Pool, app: MigrationApp, target_schema: str, args: argparse.Namespace
) -> _CmdResult:
    hist = await migration_history(pool, schema=target_schema)
    drift = await check_drift(pool, schema=target_schema, tables=app.tables)
    plan = await plan_migration(pool, app.tables, schema=target_schema, online=app.online)
    summary: JsonObject = {
        "schema": target_schema,
        "ledger_schema": PGDORM_SCHEMA,
        "applied_count": len(hist),
        "latest_version": hist[-1].version if hist else None,
        "in_sync": drift.in_sync,
        "pending_ops": len(plan.ops),
        "pending_steps": len(plan.steps),
    }
    output = (
        json.dumps(summary, indent=2)
        if args.as_json
        else (
            f"schema={summary['schema']} ledger={PGDORM_SCHEMA} "
            f"latest={summary['latest_version'] or '<none>'} "
            f"drift={'clean' if drift.in_sync else 'DRIFTED'} "
            f"pending_ops={summary['pending_ops']}"
        )
    )
    return _CmdResult(output=output, summary=summary)


async def _cmd_plan(
    pool: Pool, app: MigrationApp, target_schema: str, args: argparse.Namespace
) -> _CmdResult:
    plan = await plan_migration(
        pool, app.tables, schema=target_schema, name=args.name, online=app.online
    )
    summary: JsonObject = {
        "version": plan.version,
        "name": plan.name,
        "checksum": plan.checksum,
        "step_count": len(plan.steps),
        "hazard_codes": [h.code for h in plan.hazards],
    }
    return _CmdResult(output=_format_plan(plan, as_json=args.as_json), summary=summary)


async def _cmd_sync(
    pool: Pool, app: MigrationApp, target_schema: str, args: argparse.Namespace
) -> _CmdResult:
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
    if rec is None:
        summary: JsonObject = {"noop": True}
        output = json.dumps(None, indent=2) if args.as_json else "Already up to date."
        return _CmdResult(output=output, summary=summary)
    summary = {
        "version": rec.version,
        "name": rec.name,
        "status": rec.migration_status_id.name,
        "duration_ms": rec.duration_ms,
    }
    output = (
        json.dumps(summary, indent=2)
        if args.as_json
        else f"Synced {rec.version} ({rec.name}) in {rec.duration_ms}ms."
    )
    return _CmdResult(output=output, summary=summary, linked_migration_ids=(rec.migration_id,))


async def _cmd_upgrade(
    pool: Pool, app: MigrationApp, target_schema: str, args: argparse.Namespace
) -> _CmdResult:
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
    rows_payload: list[JsonValue] = [
        {"version": r.version, "name": r.name, "status": r.migration_status_id.name}
        for r in applied
    ]
    output = (
        json.dumps(rows_payload, indent=2)
        if args.as_json
        else f"Applied {len(applied)} migration(s)."
    )
    return _CmdResult(
        output=output,
        summary={"applied": rows_payload},
        linked_migration_ids=tuple(r.migration_id for r in applied),
    )


async def _cmd_drift(
    pool: Pool, app: MigrationApp, target_schema: str, args: argparse.Namespace
) -> _CmdResult:
    report = await check_drift(pool, schema=target_schema, tables=app.tables)
    summary: JsonObject = {
        "in_sync": report.in_sync,
        "items": [{"kind": i.kind, "table": i.table, "detail": i.detail} for i in report.items],
        "invalid_indexes": [list(x) for x in report.invalid_indexes],
        "unvalidated_constraints": [list(x) for x in report.unvalidated_constraints],
    }
    return _CmdResult(
        output=_format_drift(report, target_schema, summary, as_json=args.as_json),
        summary=summary,
        outcome=CliOutcomeEnum.SUCCEEDED if report.in_sync else CliOutcomeEnum.DRIFTED,
        exit_code=0 if report.in_sync else 2,
    )


async def _cmd_baseline(
    pool: Pool, app: MigrationApp, target_schema: str, args: argparse.Namespace
) -> _CmdResult:
    rec = await baseline_schema(
        pool,
        app.tables,
        schema=target_schema,
        version=args.version,
        name=args.name,
    )
    summary: JsonObject = {"version": rec.version, "name": rec.name}
    output = (
        json.dumps(summary, indent=2)
        if args.as_json
        else f"Baselined {target_schema!r} at {rec.version}."
    )
    return _CmdResult(output=output, summary=summary, linked_migration_ids=(rec.migration_id,))


async def _cmd_history(
    pool: Pool, _app: MigrationApp, target_schema: str, args: argparse.Namespace
) -> _CmdResult:
    hist = await migration_history(pool, schema=target_schema)
    rows_payload: list[JsonObject] = [
        {
            "version": r.version,
            "name": r.name,
            "mode": r.migration_mode_id.name,
            "status": r.migration_status_id.name,
            "duration_ms": r.duration_ms,
        }
        for r in hist
    ]
    return _CmdResult(
        output=_format_history(hist, rows_payload, as_json=args.as_json),
        summary={"count": len(rows_payload)},
    )


async def _cmd_render(
    pool: Pool, app: MigrationApp, target_schema: str, args: argparse.Namespace
) -> _CmdResult:
    plan = await plan_migration(
        pool,
        app.tables,
        schema=target_schema,
        version=args.version,
        name=args.name,
        online=app.online,
    )
    return _CmdResult(
        output=render_python_migration(plan, var_name=args.var_name),
        summary={"version": plan.version, "name": plan.name, "ops": len(plan.ops)},
        trailing_newline=False,
    )


_CmdHandler = Callable[[Pool, MigrationApp, str, argparse.Namespace], Awaitable[_CmdResult]]

_HANDLERS: dict[str, _CmdHandler] = {
    "status": _cmd_status,
    "plan": _cmd_plan,
    "sync": _cmd_sync,
    "upgrade": _cmd_upgrade,
    "drift": _cmd_drift,
    "baseline": _cmd_baseline,
    "history": _cmd_history,
    "render": _cmd_render,
}


async def _dispatch(args: argparse.Namespace, raw_argv: Sequence[str]) -> int:
    cfg = _load_pyproject_config(args.config)
    cmd = str(args.command)
    dsn = args.dsn or os.environ.get("DATABASE_URL") or cfg.get("dsn")
    if cmd == "doctor":
        if not dsn:
            print("Error: no DSN configured. Pass --dsn or set DATABASE_URL.", file=sys.stderr)
            return 1
        async with await Pool.connect(
            str(dsn),
            max_size=2,
            search_path=args.schema,
            pool_mode=args.pool_mode,
            prepared_statements=bool(args.prepared_statements),
        ) as pool:
            report = await doctor(pool, write_probe=bool(args.write_probe))
        print(json.dumps(report.to_dict(), indent=2) if args.as_json else report.format_text())
        return 0 if report.ok else 1

    app_target = args.app or cfg.get("app")
    if not app_target:
        print(
            "Error: no app configured. Pass --app module:attr or set "
            "[tool.pgdorm].app in pyproject.toml.",
            file=sys.stderr,
        )
        return 1
    if not dsn:
        print("Error: no DSN configured. Pass --dsn or set DATABASE_URL.", file=sys.stderr)
        return 1

    app = _import_migration_app(str(app_target))
    target_schema = args.schema or app.schema

    async with await Pool.connect(
        str(dsn),
        max_size=2,
        search_path=target_schema,
        pool_mode=args.pool_mode,
    ) as pool:
        if cmd == "audit":
            entries = await cli_audit_log(pool, schema=target_schema)
            text = _format_audit(entries, as_json=args.as_json)
            if text:  # pragma: no branch - non-empty audit log prints lines
                print(text)
            return 0

        t0 = time.monotonic()
        inv = await start_cli_invocation(
            pool,
            command=_CMD_ENUM[cmd],
            target_schema=target_schema,
            app_target=str(app_target),
            argv=_sanitize_argv(raw_argv),
            flags=_extract_flags(args),
        )
        exit_code = 0
        outcome = CliOutcomeEnum.SUCCEEDED
        summary: JsonObject = {}
        error_detail: str | None = None
        linked_migration_ids: tuple[int, ...] = ()

        try:
            res = await _HANDLERS[cmd](pool, app, target_schema, args)
            summary = res.summary
            outcome = res.outcome
            exit_code = res.exit_code
            linked_migration_ids = res.linked_migration_ids
            if res.trailing_newline:
                if res.output:  # pragma: no branch - formatted text/JSON output
                    print(res.output)
            else:
                print(res.output, end="")
        except (UnsafeMigrationError, DriftError) as exc:
            outcome = CliOutcomeEnum.BLOCKED
            exit_code = 1
            error_detail = str(exc)
            if isinstance(exc, UnsafeMigrationError):
                summary["hazard_codes"] = [h.code for h in exc.hazards]
            print(f"MigrationError: {exc}", file=sys.stderr)
        except MigrationError as exc:
            outcome = CliOutcomeEnum.FAILED
            exit_code = 1
            error_detail = str(exc)
            print(f"MigrationError: {exc}", file=sys.stderr)
        except BaseException as exc:  # pragma: no cover - defensive audit on unexpected cancel
            outcome = CliOutcomeEnum.FAILED
            exit_code = 1
            error_detail = str(exc)
            raise
        finally:
            for mid in linked_migration_ids:
                await link_cli_migration(
                    pool, cli_invocation_id=inv.cli_invocation_id, migration_id=mid
                )
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            await finish_cli_invocation(
                pool,
                cli_invocation_id=inv.cli_invocation_id,
                outcome=outcome,
                exit_code=exit_code,
                duration_ms=elapsed_ms,
                summary=summary,
                error_detail=error_detail,
            )

        return exit_code


async def run_cli(argv: Sequence[str]) -> int:
    raw_argv = list(argv)
    parser = _build_parser()
    args = parser.parse_args(raw_argv)
    return await _dispatch(args, raw_argv)


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - console entrypoint
    raw_argv = list(argv) if argv is not None else sys.argv[1:]
    return asyncio.run(run_cli(raw_argv))


if __name__ == "__main__":
    raise SystemExit(main())
