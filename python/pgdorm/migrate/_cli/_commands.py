import json
from typing import assert_never

from pgdorm.migrate._assimilate import plan_adoption, render_phased_sql
from pgdorm.migrate._catalog import PGDORM_SCHEMA
from pgdorm.migrate._cli._format import format_drift, format_history, format_plan
from pgdorm.migrate._cli._parser import import_adoption_map
from pgdorm.migrate._cli._types import (
    AdoptPlanCmd,
    AppCmd,
    AppContext,
    BaselineCmd,
    CmdResult,
    DriftCmd,
    HistoryCmd,
    PlanCmd,
    RenderCmd,
    StatusCmd,
    SyncCmd,
    UpgradeCmd,
)
from pgdorm.migrate._exec import (
    baseline_schema,
    check_drift,
    migration_history,
    plan_migration,
    sync_schema,
    upgrade_schema,
)
from pgdorm.migrate._plan import render_python_migration
from pgdorm.model import JsonObject, JsonValue


async def _cmd_status(ctx: AppContext) -> CmdResult:
    hist = await migration_history(ctx.pool, schema=ctx.schema)
    drift = await check_drift(
        ctx.pool, schema=ctx.schema, tables=ctx.app.tables, ignore_tables=ctx.ignore_tables
    )
    plan = await plan_migration(
        ctx.pool,
        ctx.app.tables,
        schema=ctx.schema,
        online=ctx.app.online,
        ignore_tables=ctx.ignore_tables,
    )
    summary: JsonObject = {
        "schema": ctx.schema,
        "ledger_schema": PGDORM_SCHEMA,
        "applied_count": len(hist),
        "latest_version": hist[-1].version if hist else None,
        "in_sync": drift.in_sync,
        "pending_ops": len(plan.ops),
        "pending_steps": len(plan.steps),
    }
    output = (
        json.dumps(summary, indent=2)
        if ctx.as_json
        else (
            f"schema={summary['schema']} ledger={PGDORM_SCHEMA} "
            f"latest={summary['latest_version'] or '<none>'} "
            f"drift={'clean' if drift.in_sync else 'DRIFTED'} "
            f"pending_ops={summary['pending_ops']}"
        )
    )
    return CmdResult(output=output)


async def _cmd_plan(ctx: AppContext, cmd: PlanCmd) -> CmdResult:
    plan = await plan_migration(
        ctx.pool,
        ctx.app.tables,
        schema=ctx.schema,
        name=cmd.name,
        online=ctx.app.online,
        ignore_tables=ctx.ignore_tables,
    )
    return CmdResult(output=format_plan(plan, as_json=ctx.as_json))


async def _cmd_sync(ctx: AppContext, cmd: SyncCmd) -> CmdResult:
    rec = await sync_schema(
        ctx.pool,
        ctx.app.tables,
        schema=ctx.schema,
        name=cmd.name,
        online=ctx.app.online,
        lock_timeout=ctx.app.lock_timeout,
        statement_timeout=ctx.app.statement_timeout,
        lock_retries=ctx.app.lock_retries,
        lock_retry_delay=ctx.app.lock_retry_delay,
        allow_destructive=cmd.allow_destructive,
        allow_breaking=cmd.allow_breaking,
        allow_drift=cmd.allow_drift,
        ignore_tables=ctx.ignore_tables,
    )
    if rec is None:
        return CmdResult(
            output=json.dumps(None, indent=2) if ctx.as_json else "Already up to date."
        )
    summary: JsonObject = {
        "version": rec.version,
        "name": rec.name,
        "status": rec.migration_status_id.name,
        "duration_ms": rec.duration_ms,
    }
    output = (
        json.dumps(summary, indent=2)
        if ctx.as_json
        else f"Synced {rec.version} ({rec.name}) in {rec.duration_ms}ms."
    )
    return CmdResult(output=output)


async def _cmd_upgrade(ctx: AppContext, cmd: UpgradeCmd) -> CmdResult:
    applied = await upgrade_schema(
        ctx.pool,
        ctx.app.migrations,
        schema=ctx.schema,
        tables=ctx.app.tables,
        online=ctx.app.online,
        lock_timeout=ctx.app.lock_timeout,
        statement_timeout=ctx.app.statement_timeout,
        lock_retries=ctx.app.lock_retries,
        lock_retry_delay=ctx.app.lock_retry_delay,
        allow_destructive=cmd.allow_destructive,
        allow_breaking=cmd.allow_breaking,
        ignore_tables=ctx.ignore_tables,
    )
    rows_payload: list[JsonValue] = [
        {"version": r.version, "name": r.name, "status": r.migration_status_id.name}
        for r in applied
    ]
    output = (
        json.dumps(rows_payload, indent=2)
        if ctx.as_json
        else f"Applied {len(applied)} migration(s)."
    )
    return CmdResult(output=output)


async def _cmd_drift(ctx: AppContext) -> CmdResult:
    report = await check_drift(
        ctx.pool, schema=ctx.schema, tables=ctx.app.tables, ignore_tables=ctx.ignore_tables
    )
    summary: JsonObject = {
        "in_sync": report.in_sync,
        "items": [{"kind": i.kind, "table": i.table, "detail": i.detail} for i in report.items],
        "invalid_indexes": [list(x) for x in report.invalid_indexes],
        "unvalidated_constraints": [list(x) for x in report.unvalidated_constraints],
    }
    return CmdResult(
        output=format_drift(report, ctx.schema, summary, as_json=ctx.as_json),
        exit_code=0 if report.in_sync else 2,
    )


async def _cmd_baseline(ctx: AppContext, cmd: BaselineCmd) -> CmdResult:
    rec = await baseline_schema(
        ctx.pool,
        ctx.app.tables,
        schema=ctx.schema,
        version=cmd.version,
        name=cmd.name,
        ignore_tables=ctx.ignore_tables,
    )
    summary: JsonObject = {"version": rec.version, "name": rec.name}
    output = (
        json.dumps(summary, indent=2)
        if ctx.as_json
        else f"Baselined {ctx.schema!r} at {rec.version}."
    )
    return CmdResult(output=output)


async def _cmd_history(ctx: AppContext) -> CmdResult:
    hist = await migration_history(ctx.pool, schema=ctx.schema)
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
    return CmdResult(output=format_history(hist, rows_payload, as_json=ctx.as_json))


async def _cmd_render(ctx: AppContext, cmd: RenderCmd) -> CmdResult:
    plan = await plan_migration(
        ctx.pool,
        ctx.app.tables,
        schema=ctx.schema,
        version=cmd.version,
        name=cmd.name,
        online=ctx.app.online,
        ignore_tables=ctx.ignore_tables,
    )
    return CmdResult(
        output=render_python_migration(plan, var_name=cmd.var_name),
        trailing_newline=False,
    )


async def _cmd_adopt_plan(ctx: AppContext, cmd: AdoptPlanCmd) -> CmdResult:
    adoption = import_adoption_map(cmd.adoption)
    ap = await plan_adoption(
        ctx.pool,
        ctx.app.tables,
        adoption=adoption,
        schema=ctx.schema,
        version=cmd.version,
        name=cmd.name,
        online=ctx.app.online,
    )
    fmt = "json" if ctx.as_json else cmd.output_format
    if fmt == "json":
        out = json.dumps(ap.to_dict(), indent=2)
    elif fmt == "sql":
        out = render_phased_sql(ap)
    else:
        parts = [format_plan(ap.plan, as_json=False)]
        if ap.impact_warnings:
            parts.append("\nIMPACT WARNINGS (unmanaged objects):")
            parts.extend(
                f"  - [{w.object_kind.upper()}] {w.object_name}: {w.detail}"
                for w in ap.impact_warnings
            )
        out = "\n".join(parts)
    return CmdResult(output=out)


async def run_app_command(ctx: AppContext, cmd: AppCmd) -> CmdResult:
    match cmd:
        case StatusCmd():
            return await _cmd_status(ctx)
        case PlanCmd():
            return await _cmd_plan(ctx, cmd)
        case SyncCmd():
            return await _cmd_sync(ctx, cmd)
        case UpgradeCmd():
            return await _cmd_upgrade(ctx, cmd)
        case DriftCmd():
            return await _cmd_drift(ctx)
        case BaselineCmd():
            return await _cmd_baseline(ctx, cmd)
        case HistoryCmd():
            return await _cmd_history(ctx)
        case RenderCmd():
            return await _cmd_render(ctx, cmd)
        case AdoptPlanCmd():
            return await _cmd_adopt_plan(ctx, cmd)
        case _:
            assert_never(cmd)
