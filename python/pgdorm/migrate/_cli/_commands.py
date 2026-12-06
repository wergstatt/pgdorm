import json
from typing import assert_never

from pgdorm.migrate._assimilate import plan_adoption, render_phased_sql
from pgdorm.migrate._catalog import PGDORM_SCHEMA, HistoryDivergenceError
from pgdorm.migrate._cli._format import format_drift, format_history, format_plan
from pgdorm.migrate._cli._objects import cmd_objects_check, cmd_objects_sync
from pgdorm.migrate._cli._offline import apply_rename_overrides, format_rename_hints
from pgdorm.migrate._cli._parser import import_adoption_map
from pgdorm.migrate._cli._types import (
    AdoptPlanCmd,
    AppCmd,
    AppContext,
    BaselineCmd,
    CmdResult,
    DriftCmd,
    HistoryCmd,
    ObjectsCheckCmd,
    ObjectsSyncCmd,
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
from pgdorm.migrate._plan import compile_plan, render_python_migration
from pgdorm.migrate.enums import AdoptOutputFormat
from pgdorm.model import JsonObject, JsonValue


async def _cmd_status(ctx: AppContext) -> CmdResult:
    hist = await migration_history(ctx.pool, schema=ctx.schema)
    drift = await check_drift(
        ctx.pool,
        schema=ctx.schema,
        schemas=ctx.app.schemas,
        tables=ctx.app.tables,
        ignore_tables=ctx.ignore_tables,
    )
    plan = await plan_migration(
        ctx.pool,
        ctx.app.tables,
        schema=ctx.schema,
        schemas=ctx.app.schemas,
        online=ctx.app.online,
        ignore_tables=ctx.ignore_tables,
    )
    drift_status = (
        "unknown" if not drift.has_baseline else ("clean" if drift.in_sync else "DRIFTED")
    )
    latest_version = hist[-1].version if hist else None
    pending_ops = len(plan.ops)
    summary: JsonObject = {
        "schema": ctx.schema,
        "ledger_schema": PGDORM_SCHEMA,
        "applied_count": len(hist),
        "latest_version": latest_version,
        "has_baseline": drift.has_baseline,
        "in_sync": drift.in_sync,
        "pending_ops": pending_ops,
        "pending_steps": len(plan.steps),
    }
    output = (
        json.dumps(summary, indent=2)
        if ctx.as_json
        else (
            f"schema={ctx.schema} ledger={PGDORM_SCHEMA} "
            f"latest={latest_version or '<none>'} "
            f"drift={drift_status} "
            f"pending_ops={pending_ops}"
        )
    )
    return CmdResult(output=output)


async def _cmd_plan(ctx: AppContext, cmd: PlanCmd) -> CmdResult:
    plan = await plan_migration(
        ctx.pool,
        ctx.app.tables,
        schema=ctx.schema,
        schemas=ctx.app.schemas,
        title=cmd.title,
        online=ctx.app.online,
        ignore_tables=ctx.ignore_tables,
    )
    out = format_plan(plan, as_json=ctx.as_json)
    if not ctx.as_json:
        out += format_rename_hints(plan.ops)
    return CmdResult(output=out)


async def _cmd_sync(ctx: AppContext, cmd: SyncCmd) -> CmdResult:
    rec = await sync_schema(
        ctx.pool,
        ctx.app.tables,
        title=cmd.title,
        schema=ctx.schema,
        schemas=ctx.app.schemas,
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
        "title": rec.title,
        "slug": rec.slug,
        "status": rec.migration_status_type_id.name,
        "duration_ms": rec.duration_ms,
    }
    output = (
        json.dumps(summary, indent=2)
        if ctx.as_json
        else f"Synced {rec.slug} ({rec.title}) in {rec.duration_ms}ms."
    )
    return CmdResult(output=output)


async def _cmd_upgrade(ctx: AppContext, cmd: UpgradeCmd) -> CmdResult:
    applied = await upgrade_schema(
        ctx.pool,
        ctx.app.migrations,
        schema=ctx.schema,
        schemas=ctx.app.schemas,
        tables=ctx.app.tables,
        online=ctx.app.online,
        lock_timeout=ctx.app.lock_timeout,
        statement_timeout=ctx.app.statement_timeout,
        lock_retries=ctx.app.lock_retries,
        lock_retry_delay=ctx.app.lock_retry_delay,
        allow_destructive=cmd.allow_destructive,
        allow_breaking=cmd.allow_breaking,
        allow_newer_migrations=cmd.allow_newer_migrations,
        ignore_tables=ctx.ignore_tables,
    )
    rows_payload: list[JsonValue] = [
        {
            "version": r.version,
            "title": r.title,
            "slug": r.slug,
            "status": r.migration_status_type_id.name,
        }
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
        ctx.pool,
        schema=ctx.schema,
        schemas=ctx.app.schemas,
        tables=ctx.app.tables,
        ignore_tables=ctx.ignore_tables,
    )
    exit_code = 3 if not report.has_baseline else (0 if report.in_sync else 2)
    return CmdResult(
        output=format_drift(report, ctx.schema, as_json=ctx.as_json),
        exit_code=exit_code,
    )


async def _cmd_baseline(ctx: AppContext, cmd: BaselineCmd) -> CmdResult:
    target_mig = None
    if cmd.as_of is not None:
        target_mig = next((m for m in ctx.app.migrations if m.version == cmd.as_of), None)
        if target_mig is None:
            raise HistoryDivergenceError(
                f"Baseline version {cmd.as_of!r} not found in app.migrations."
            )
    rec = await baseline_schema(
        ctx.pool,
        ctx.app.tables,
        schema=ctx.schema,
        schemas=ctx.app.schemas,
        title=cmd.title,
        as_of=target_mig,
        ignore_tables=ctx.ignore_tables,
    )
    summary: JsonObject = {"version": rec.version, "title": rec.title, "slug": rec.slug}
    output = (
        json.dumps(summary, indent=2) if ctx.as_json else f"Baselined {ctx.schema!r} at {rec.slug}."
    )
    return CmdResult(output=output)


async def _cmd_history(ctx: AppContext) -> CmdResult:
    hist = await migration_history(ctx.pool, schema=ctx.schema)
    return CmdResult(output=format_history(hist, as_json=ctx.as_json))


async def _cmd_render(ctx: AppContext, cmd: RenderCmd) -> CmdResult:
    plan = await plan_migration(
        ctx.pool,
        ctx.app.tables,
        schema=ctx.schema,
        schemas=ctx.app.schemas,
        title=cmd.title,
        online=ctx.app.online,
        ignore_tables=ctx.ignore_tables,
    )
    if cmd.renames or cmd.rename_tables:
        ops = apply_rename_overrides(plan.ops, renames=cmd.renames, rename_tables=cmd.rename_tables)
        plan = compile_plan(ops, schema=ctx.schema, title=cmd.title, online=ctx.app.online)
    rendered = render_python_migration(plan, var_name=cmd.var_name)
    if cmd.out_dir is not None:
        cmd.out_dir.mkdir(parents=True, exist_ok=True)
        out_path = cmd.out_dir / f"{plan.slug}.py"
        out_path.write_text(rendered, encoding="utf-8")
        return CmdResult(output=f"Wrote {out_path}{format_rename_hints(plan.ops)}")
    return CmdResult(output=rendered, trailing_newline=False)


async def _cmd_adopt_plan(ctx: AppContext, cmd: AdoptPlanCmd) -> CmdResult:
    adoption = import_adoption_map(cmd.adoption)
    ap = await plan_adoption(
        ctx.pool,
        ctx.app.tables,
        adoption=adoption,
        schema=ctx.schema,
        title=cmd.title,
        online=ctx.app.online,
    )
    fmt = AdoptOutputFormat.JSON if ctx.as_json else cmd.output_format
    if fmt is AdoptOutputFormat.JSON:
        out = json.dumps(ap.to_dict(), indent=2)
    elif fmt is AdoptOutputFormat.SQL:
        out = render_phased_sql(ap)
    else:
        parts = [format_plan(ap.plan, as_json=False)]
        renamed_tables = [
            f"{src} -> {tm.target}"
            for src, tm in sorted(ap.adoption.tables.items())
            if tm.target != src
        ]
        if renamed_tables:
            parts.append(
                "\nLEGACY NAME IMPACTS (direct renames; zero compatibility views created):"
            )
            parts.extend(f"  - table {entry}" for entry in renamed_tables)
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
        case ObjectsSyncCmd():
            return await cmd_objects_sync(ctx, cmd)
        case ObjectsCheckCmd():
            return await cmd_objects_check(ctx)
        case _:
            assert_never(cmd)
