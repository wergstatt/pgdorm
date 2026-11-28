import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from pgdorm.migrate._adoption_runner import plan_adoption, scaffold_from_db
from pgdorm.migrate._audit_catalog import audit_schema
from pgdorm.migrate._cli_format import (
    format_audit,
    format_drift,
    format_history,
    format_plan,
)
from pgdorm.migrate._cli_parser import (
    CMD_ENUM,
    build_parser,
    extract_flags,
    import_adoption_map,
    import_migration_app,
    load_pyproject_config,
    sanitize_argv,
)
from pgdorm.migrate._external import render_phased_sql
from pgdorm.migrate._ledger import (
    cli_audit_log,
    finish_cli_invocation,
    link_cli_migration,
    migration_history,
    start_cli_invocation,
)
from pgdorm.migrate._models import (
    PGDORM_SCHEMA,
    CliOutcomeEnum,
    DriftError,
    MigrationError,
    UnsafeMigrationError,
)
from pgdorm.migrate._ops import MigrationApp
from pgdorm.migrate._render import render_python_migration
from pgdorm.migrate._runner import (
    baseline_schema,
    check_drift,
    plan_migration,
    sync_schema,
    upgrade_schema,
)
from pgdorm.model import JsonObject, JsonValue
from pgdorm.runtime import Pool, doctor


@dataclass(frozen=True, kw_only=True, slots=True)
class _CmdResult:
    output: str
    summary: JsonObject
    outcome: CliOutcomeEnum = CliOutcomeEnum.SUCCEEDED
    exit_code: int = 0
    linked_migration_ids: tuple[int, ...] = ()
    trailing_newline: bool = True


def _effective_ignore_tables(
    app: MigrationApp, args: argparse.Namespace, cfg: JsonObject
) -> frozenset[str]:
    cfg_raw = cfg.get("ignore_tables", ())
    cfg_items = (
        tuple(str(x) for x in cfg_raw)
        if isinstance(cfg_raw, Sequence) and not isinstance(cfg_raw, (str, bytes))
        else ()
    )
    cli_items = tuple(str(x) for x in getattr(args, "ignore_tables", ()))
    return app.ignore_tables | frozenset(cfg_items) | frozenset(cli_items)


async def _cmd_status(
    pool: Pool, app: MigrationApp, target_schema: str, args: argparse.Namespace
) -> _CmdResult:
    ignore = frozenset(getattr(args, "_effective_ignore", app.ignore_tables))
    hist = await migration_history(pool, schema=target_schema)
    drift = await check_drift(pool, schema=target_schema, tables=app.tables, ignore_tables=ignore)
    plan = await plan_migration(
        pool, app.tables, schema=target_schema, online=app.online, ignore_tables=ignore
    )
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
    ignore = frozenset(getattr(args, "_effective_ignore", app.ignore_tables))
    plan = await plan_migration(
        pool,
        app.tables,
        schema=target_schema,
        name=args.name,
        online=app.online,
        ignore_tables=ignore,
    )
    summary: JsonObject = {
        "version": plan.version,
        "name": plan.name,
        "checksum": plan.checksum,
        "step_count": len(plan.steps),
        "hazard_codes": [h.code for h in plan.hazards],
    }
    return _CmdResult(output=format_plan(plan, as_json=args.as_json), summary=summary)


async def _cmd_sync(
    pool: Pool, app: MigrationApp, target_schema: str, args: argparse.Namespace
) -> _CmdResult:
    ignore = frozenset(getattr(args, "_effective_ignore", app.ignore_tables))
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
        ignore_tables=ignore,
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
    ignore = frozenset(getattr(args, "_effective_ignore", app.ignore_tables))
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
        ignore_tables=ignore,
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
    ignore = frozenset(getattr(args, "_effective_ignore", app.ignore_tables))
    report = await check_drift(pool, schema=target_schema, tables=app.tables, ignore_tables=ignore)
    summary: JsonObject = {
        "in_sync": report.in_sync,
        "items": [{"kind": i.kind, "table": i.table, "detail": i.detail} for i in report.items],
        "invalid_indexes": [list(x) for x in report.invalid_indexes],
        "unvalidated_constraints": [list(x) for x in report.unvalidated_constraints],
    }
    return _CmdResult(
        output=format_drift(report, target_schema, summary, as_json=args.as_json),
        summary=summary,
        outcome=CliOutcomeEnum.SUCCEEDED if report.in_sync else CliOutcomeEnum.DRIFTED,
        exit_code=0 if report.in_sync else 2,
    )


async def _cmd_baseline(
    pool: Pool, app: MigrationApp, target_schema: str, args: argparse.Namespace
) -> _CmdResult:
    ignore = frozenset(getattr(args, "_effective_ignore", app.ignore_tables))
    rec = await baseline_schema(
        pool,
        app.tables,
        schema=target_schema,
        version=args.version,
        name=args.name,
        ignore_tables=ignore,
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
        output=format_history(hist, rows_payload, as_json=args.as_json),
        summary={"count": len(rows_payload)},
    )


async def _cmd_render(
    pool: Pool, app: MigrationApp, target_schema: str, args: argparse.Namespace
) -> _CmdResult:
    ignore = frozenset(getattr(args, "_effective_ignore", app.ignore_tables))
    plan = await plan_migration(
        pool,
        app.tables,
        schema=target_schema,
        version=args.version,
        name=args.name,
        online=app.online,
        ignore_tables=ignore,
    )
    return _CmdResult(
        output=render_python_migration(plan, var_name=args.var_name),
        summary={"version": plan.version, "name": plan.name, "ops": len(plan.ops)},
        trailing_newline=False,
    )


async def _cmd_adopt_plan(
    pool: Pool, app: MigrationApp, target_schema: str, args: argparse.Namespace
) -> _CmdResult:
    adoption = import_adoption_map(str(args.adoption))
    ap = await plan_adoption(
        pool,
        app.tables,
        adoption=adoption,
        schema=target_schema,
        version=args.version,
        name=args.name,
        online=app.online,
    )
    fmt = "json" if args.as_json else str(args.output_format)
    if fmt == "json":
        out = json.dumps(ap.to_dict(), indent=2)
    elif fmt == "sql":
        out = render_phased_sql(ap)
    else:
        parts = [format_plan(ap.plan, as_json=False)]
        if ap.impact_warnings:
            parts.append("\nIMPACT WARNINGS (unmanaged objects):")
            for w in ap.impact_warnings:
                parts.append(f"  - [{w.object_kind.upper()}] {w.object_name}: {w.detail}")
        out = "\n".join(parts)
    summary: JsonObject = {
        "version": ap.plan.version,
        "name": ap.plan.name,
        "step_count": len(ap.plan.steps),
        "impact_count": len(ap.impact_warnings),
    }
    return _CmdResult(output=out, summary=summary)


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
    "adopt-plan": _cmd_adopt_plan,
}


async def _dispatch(args: argparse.Namespace, raw_argv: Sequence[str]) -> int:
    cfg = load_pyproject_config(args.config)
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

    if cmd == "audit-schema":
        if not dsn:
            print("Error: no DSN configured. Pass --dsn or set DATABASE_URL.", file=sys.stderr)
            return 1
        target_schema = args.schema or "public"
        ignore_set = frozenset(str(x) for x in getattr(args, "ignore_tables", ()))
        include_defs = bool(getattr(args, "include_definitions", True))
        async with await Pool.connect(
            str(dsn),
            max_size=2,
            search_path=target_schema,
            pool_mode=args.pool_mode,
        ) as pool:
            audit_rep = await audit_schema(
                pool,
                schema=target_schema,
                ignore_tables=ignore_set,
                include_definitions=include_defs,
            )
        if args.as_json:
            print(json.dumps(audit_rep.to_dict(include_definitions=include_defs), indent=2))
        else:
            print(audit_rep.format_text())
        return 0 if audit_rep.migratable else 3

    if cmd == "scaffold":
        if not dsn:
            print("Error: no DSN configured. Pass --dsn or set DATABASE_URL.", file=sys.stderr)
            return 1
        target_schema = args.schema or "public"
        ignore_set = frozenset(str(x) for x in getattr(args, "ignore_tables", ()))
        tt_set = frozenset(str(x) for x in getattr(args, "type_tables", ()))
        async with await Pool.connect(
            str(dsn),
            max_size=2,
            search_path=target_schema,
            pool_mode=args.pool_mode,
        ) as pool:
            scaf = await scaffold_from_db(
                pool,
                schema=target_schema,
                type_tables=tt_set,
                ignore_tables=ignore_set,
                modernize=bool(getattr(args, "modernize", False)),
                surrogate_pk=getattr(args, "surrogate_pk", "bigint"),
            )
        out_path = getattr(args, "out", None)
        if out_path is not None:
            out_path.write_text(scaf.code, encoding="utf-8")
            print(f"Wrote {len(scaf.table_names)} table(s) to {out_path}")
        elif args.as_json:
            print(
                json.dumps(
                    {
                        "table_names": list(scaf.table_names),
                        "warnings": list(scaf.warnings),
                        "code": scaf.code,
                    },
                    indent=2,
                )
            )
        else:
            print(scaf.code, end="")
        for w in scaf.warnings:
            print(f"Warning: {w}", file=sys.stderr)
        return 0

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

    app = import_migration_app(str(app_target))
    target_schema = args.schema or app.schema
    args._effective_ignore = _effective_ignore_tables(app, args, cfg)

    async with await Pool.connect(
        str(dsn),
        max_size=2,
        search_path=target_schema,
        pool_mode=args.pool_mode,
    ) as pool:
        if cmd == "audit":
            entries = await cli_audit_log(pool, schema=target_schema)
            text = format_audit(entries, as_json=args.as_json)
            if text:  # pragma: no branch - non-empty audit log prints lines
                print(text)
            return 0

        t0 = time.monotonic()
        inv = await start_cli_invocation(
            pool,
            command=CMD_ENUM[cmd],
            target_schema=target_schema,
            app_target=str(app_target),
            argv=sanitize_argv(raw_argv),
            flags=extract_flags(args),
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
    parser = build_parser()
    args = parser.parse_args(raw_argv)
    return await _dispatch(args, raw_argv)


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - console entrypoint
    raw_argv = list(argv) if argv is not None else sys.argv[1:]
    return asyncio.run(run_cli(raw_argv))


if __name__ == "__main__":
    raise SystemExit(main())
