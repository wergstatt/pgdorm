import json

from pgdorm.migrate._assimilate import plan_adoption, render_phased_sql
from pgdorm.migrate._catalog import MigrationModeEnum
from pgdorm.migrate._cli._format import format_plan
from pgdorm.migrate._cli._parser import import_adoption_map
from pgdorm.migrate._cli._types import AdoptApplyCmd, AdoptPlanCmd, AppContext, CmdResult
from pgdorm.migrate._exec import execute_plan, latest_applied
from pgdorm.migrate.enums import AdoptOutputFormat
from pgdorm.model import JsonObject


async def cmd_adopt_plan(ctx: AppContext, cmd: AdoptPlanCmd) -> CmdResult:
    adoption = import_adoption_map(cmd.adoption)
    ap = await plan_adoption(
        ctx.pool,
        ctx.app.tables,
        adoption=adoption,
        schema=ctx.schema,
        schemas=ctx.schemas,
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


async def cmd_adopt_apply(ctx: AppContext, cmd: AdoptApplyCmd) -> CmdResult:
    adoption = import_adoption_map(cmd.adoption)
    ap = await plan_adoption(
        ctx.pool,
        ctx.app.tables,
        adoption=adoption,
        schema=ctx.schema,
        schemas=ctx.schemas,
        title=cmd.title,
        online=ctx.app.online,
        allow_unmapped_drops=cmd.allow_unmapped_drops,
    )
    if cmd.dry_run:
        out = (
            json.dumps(ap.to_dict(), indent=2)
            if ctx.as_json
            else format_plan(ap.plan, as_json=False)
        )
        return CmdResult(output=out)
    if ap.plan.is_empty:  # pragma: no cover - already adopted no-op
        return CmdResult(output=json.dumps(None, indent=2) if ctx.as_json else "Already adopted.")
    latest = await latest_applied(ctx.pool, target_schema=ctx.schema)
    rec, _ = await execute_plan(
        ctx.pool,
        ap.plan,
        target_schema=ctx.schema,
        tables=ctx.app.tables,
        mode=MigrationModeEnum.SYNC,
        parent_version=latest[0].version if latest is not None else None,
        allow_destructive=cmd.allow_destructive,
        allow_breaking=cmd.allow_breaking,
        lock_timeout=ctx.app.lock_timeout,
        statement_timeout=ctx.app.statement_timeout,
        lock_retries=ctx.app.lock_retries,
        lock_retry_delay=ctx.app.lock_retry_delay,
        lease_seconds=300,
        ignore_tables=ctx.ignore_tables | adoption.ignore_tables,
        schemas=ctx.schemas,
    )
    summary: JsonObject = {
        "version": rec.version,
        "title": rec.title,
        "slug": rec.slug,
        "status": rec.migration_status_type_id.name,
        "duration_ms": rec.duration_ms,
        "steps": len(ap.plan.steps),
    }
    output = (
        json.dumps(summary, indent=2)
        if ctx.as_json
        else f"Adopted {rec.slug} ({rec.title}) in {rec.duration_ms}ms."
    )
    return CmdResult(output=output)
