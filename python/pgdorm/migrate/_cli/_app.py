import argparse
import asyncio
import json
import os
import sys
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from pgdorm.migrate._assimilate import (
    audit_schema,
    plan_adoption,
    render_phased_sql,
    scaffold_from_db,
)
from pgdorm.migrate._catalog import (
    PGDORM_SCHEMA,
    MigrationError,
)
from pgdorm.migrate._cli._format import (
    format_drift,
    format_history,
    format_plan,
)
from pgdorm.migrate._cli._parser import (
    build_parser,
    import_adoption_map,
    import_migration_app,
    load_pyproject_config,
)
from pgdorm.migrate._exec import (
    baseline_schema,
    check_drift,
    migration_history,
    plan_migration,
    sync_schema,
    upgrade_schema,
)
from pgdorm.migrate._plan import MigrationApp, render_python_migration
from pgdorm.model import JsonObject, JsonValue
from pgdorm.runtime import Pool, doctor


@dataclass(frozen=True, kw_only=True, slots=True)
class _CmdResult:
    output: str
    exit_code: int = 0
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
    return _CmdResult(output=output)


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
    return _CmdResult(output=format_plan(plan, as_json=args.as_json))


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
        output = json.dumps(None, indent=2) if args.as_json else "Already up to date."
        return _CmdResult(output=output)
    summary: JsonObject = {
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
    return _CmdResult(output=output)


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
    return _CmdResult(output=output)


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
    return _CmdResult(output=output)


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
    return _CmdResult(output=format_history(hist, rows_payload, as_json=args.as_json))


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
    return _CmdResult(output=out)


type _CmdHandler = Callable[[Pool, MigrationApp, str, argparse.Namespace], Awaitable[_CmdResult]]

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


async def _dispatch(args: argparse.Namespace) -> int:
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
                mode=getattr(args, "mode", "assimilate"),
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
        try:
            res = await _HANDLERS[cmd](pool, app, target_schema, args)
            if res.trailing_newline:
                if res.output:  # pragma: no branch - formatted text/JSON output
                    print(res.output)
            else:
                print(res.output, end="")
            return res.exit_code
        except MigrationError as exc:
            print(f"MigrationError: {exc}", file=sys.stderr)
            return 1


async def run_cli(argv: Sequence[str]) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv))
    return await _dispatch(args)


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - console entrypoint
    raw_argv = list(argv) if argv is not None else sys.argv[1:]
    return asyncio.run(run_cli(raw_argv))


if __name__ == "__main__":
    raise SystemExit(main())
