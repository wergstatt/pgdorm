"""CLI commands for forward-only `_pgdorm` migrations."""

from dataclasses import replace
from pathlib import Path
from typing import assert_never

from pgdorm.migrate._catalog import (
    HistoryDivergenceError,
    JsonData,
    JsonDict,
    MigrationError,
    PgExtension,
    SchemaSnapshot,
    canonicalize_snapshot_with_pg,
)
from pgdorm.migrate._cli._commands_inspect import (
    _app_policy,
    _cmd_drift,
    _cmd_plan,
    _cmd_status,
    _fmt_out,
    _resolve_migrations,
    render_migration_output,
    run_init_command,
    run_new_command,
    write_migration_file,
)
from pgdorm.migrate._cli._commands_offline import (
    apply_render_renames,
    build_squash_model_context,
    prepare_from_empty_inputs,
    run_rebase_command,
    run_render_offline,
    run_squash_command,
)
from pgdorm.migrate._cli._format import (
    format_adopt,
    format_history,
    format_upgrade_dry_run,
)
from pgdorm.migrate._cli._types import (
    AdoptCmd,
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
    AdoptOptions,
    adopt_schema,
    adopted_history,
    baseline_schema,
    migration_history,
    plan_migration,
    plan_upgrade,
    sync_schema,
    upgrade_schema,
)
from pgdorm.migrate._plan import (
    Migration,
    MigrationPlan,
    compile_plan,
    diff_snapshots,
    render_python_migration,
)
from pgdorm.query import select
from pgdorm.runtime import Pool

__all__ = [
    "build_squash_model_context",
    "canonicalize_for_pool",
    "run_app_command",
    "run_init_command",
    "run_new_command",
    "run_rebase_command",
    "run_render_offline",
    "run_squash_command",
]


async def _cmd_sync(ctx: AppContext, cmd: SyncCmd) -> CmdResult:
    rec = await sync_schema(
        ctx.pool,
        ctx.app._schema_source(),
        title=cmd.title,
        schema=ctx.schema,
        policy=_app_policy(
            ctx,
            allow_destructive=cmd.allow_destructive,
            allow_breaking=cmd.allow_breaking,
            allow_drift=cmd.allow_drift,
        ),
    )
    if rec is None:
        return CmdResult(output=_fmt_out(ctx.as_json, None, "Already up to date."))
    summary: JsonDict = {
        "version": rec.version,
        "title": rec.title,
        "slug": rec.slug,
        "status": rec.migration_status_type_id.name,
        "duration_ms": rec.duration_ms,
    }
    return CmdResult(
        output=_fmt_out(
            ctx.as_json, summary, f"Synced {rec.slug} ({rec.title}) in {rec.duration_ms}ms."
        )
    )


async def _cmd_upgrade(ctx: AppContext, cmd: UpgradeCmd) -> CmdResult:
    if cmd.as_sql and not cmd.dry_run:
        raise MigrationError("--sql requires --dry-run on 'migration upgrade'.")
    if cmd.check and not cmd.dry_run:
        raise MigrationError("--check requires --dry-run on 'migration upgrade'.")
    if cmd.as_sql and ctx.as_json:
        raise MigrationError("--json and --sql cannot be combined.")
    policy = _app_policy(
        ctx,
        allow_destructive=cmd.allow_destructive,
        allow_breaking=cmd.allow_breaking,
        allow_newer_migrations=cmd.allow_newer_migrations,
    )
    if cmd.dry_run:
        dry_run = await plan_upgrade(
            ctx.pool,
            _resolve_migrations(ctx),
            schema=ctx.schema,
            tables=ctx.app._schema_source(),
            to=cmd.to,
            policy=policy,
        )
        return CmdResult(
            output=format_upgrade_dry_run(dry_run, as_json=ctx.as_json, as_sql=cmd.as_sql),
            exit_code=2 if (cmd.check and not dry_run.is_empty) else 0,
        )
    applied = await upgrade_schema(
        ctx.pool,
        _resolve_migrations(ctx),
        schema=ctx.schema,
        tables=ctx.app._schema_source(),
        to=cmd.to,
        policy=policy,
    )
    rows_payload: list[JsonData] = [
        {
            "version": r.version,
            "title": r.title,
            "slug": r.slug,
            "status": r.migration_status_type_id.name,
        }
        for r in applied
    ]
    text = f"Applied {len(applied)} migration(s)."
    if not applied and not ctx.as_json and ctx.app.tables:
        unrendered = await plan_migration(
            ctx.pool,
            ctx.app._schema_source(),
            schema=ctx.schema,
            title="check",
            policy=policy,
        )
        if not unrendered.is_empty:
            text += (
                f"\nHint: {len(unrendered.ops)} unrendered model change(s) detected vs live DB — "
                "run 'pgdorm migration render --title ...' first."
            )
    return CmdResult(output=_fmt_out(ctx.as_json, rows_payload, text))


async def _cmd_baseline(ctx: AppContext, cmd: BaselineCmd) -> CmdResult:
    target_mig = None
    if cmd.as_of is not None:
        target_mig = next((m for m in _resolve_migrations(ctx) if m.version == cmd.as_of), None)
        if target_mig is None:
            raise HistoryDivergenceError(
                f"Baseline version {cmd.as_of!r} not found in resolved migrations."
            )
    rec = await baseline_schema(
        ctx.pool,
        ctx.app._schema_source(),
        schema=ctx.schema,
        schemas=ctx.schemas,
        title=cmd.title,
        as_of=target_mig,
        ignore_tables=ctx.ignore_tables,
    )
    summary: JsonDict = {"version": rec.version, "title": rec.title, "slug": rec.slug}
    return CmdResult(
        output=_fmt_out(ctx.as_json, summary, f"Baselined {ctx.schema!r} at {rec.slug}.")
    )


async def canonicalize_for_pool(pool: Pool, raw_desired: SchemaSnapshot) -> SchemaSnapshot:
    ext_rows = await pool.all(select(PgExtension).columns(PgExtension.extname))
    live_exts = tuple(sorted(str(row[0]) for row in ext_rows))
    canon = await canonicalize_snapshot_with_pg(
        pool, raw_desired, installed_extensions=frozenset(live_exts)
    )
    return replace(canon, extensions=tuple(sorted(set(live_exts) | set(canon.extensions))))


async def _render_from_empty_online(ctx: AppContext, cmd: RenderCmd) -> MigrationPlan:
    managed = ctx.schemas or (ctx.schema,)
    empty_snap, raw_desired, ext_schemas = prepare_from_empty_inputs(ctx.app, ctx.schema, managed)
    canon_desired = await canonicalize_for_pool(ctx.pool, raw_desired)
    ops = diff_snapshots(
        empty_snap,
        raw_desired,
        canonical_desired=canon_desired,
        extension_schemas=ext_schemas,
    )
    return compile_plan(
        ops,
        schema=ctx.schema,
        title=cmd.title,
        online=ctx.app.online,
        target_snapshot=canon_desired,
    )


async def _cmd_render(ctx: AppContext, cmd: RenderCmd) -> CmdResult:
    plan = (
        await _render_from_empty_online(ctx, cmd)
        if cmd.from_empty
        else await plan_migration(
            ctx.pool,
            ctx.app._schema_source(),
            schema=ctx.schema,
            title=cmd.title,
            policy=_app_policy(ctx),
        )
    )
    plan = apply_render_renames(plan, cmd, target_schema=ctx.schema, online=ctx.app.online)
    return render_migration_output(plan, cmd)


async def _cmd_adopt(ctx: AppContext, cmd: AdoptCmd) -> CmdResult:
    use_alembic = cmd.from_alembic is not None and cmd.from_alembic is not False
    if use_alembic == cmd.from_django:
        raise MigrationError("Specify exactly one of --from-alembic or --from-django.")
    source = "alembic" if use_alembic else "django"
    versions_dir = cmd.from_alembic if isinstance(cmd.from_alembic, Path) else None

    init_plan: MigrationPlan | None = None
    as_of_mig: Migration | None = None
    if cmd.render_initial:
        init_title = cmd.title or f"adopt_{source}"
        init_plan = await _render_from_empty_online(
            ctx,
            RenderCmd(title=init_title, out_dir=None, var_name=None, from_empty=True),
        )
        as_of_mig = Migration(
            version=init_plan.version,
            title=init_plan.title,
            ops=init_plan.ops,
            after_snapshot_hash=init_plan.after_snapshot_hash,
        )

    res = await adopt_schema(
        ctx.pool,
        ctx.app._schema_source(),
        source=source,
        versions_dir=versions_dir,
        schema=ctx.schema,
        options=AdoptOptions(
            version_table_schema=cmd.version_table_schema,
            schemas=ctx.schemas,
            title=cmd.title,
            as_of=as_of_mig,
            ignore_tables=ctx.ignore_tables,
        ),
    )
    rendered_path: Path | None = None
    if init_plan is not None:
        target_dir = cmd.out_dir or ctx.migrations_dir
        write_migration_file(target_dir, init_plan.slug, render_python_migration(init_plan))
        rendered_path = target_dir / f"{init_plan.slug}.py"
    return CmdResult(output=format_adopt(res, rendered_path=rendered_path, as_json=ctx.as_json))


async def run_app_command(ctx: AppContext, cmd: AppCmd) -> CmdResult:
    match cmd:
        case StatusCmd():
            res = await _cmd_status(ctx)
        case PlanCmd():
            res = await _cmd_plan(ctx, cmd)
        case SyncCmd():
            res = await _cmd_sync(ctx, cmd)
        case UpgradeCmd():
            res = await _cmd_upgrade(ctx, cmd)
        case DriftCmd():
            res = await _cmd_drift(ctx)
        case BaselineCmd():
            res = await _cmd_baseline(ctx, cmd)
        case AdoptCmd():
            res = await _cmd_adopt(ctx, cmd)
        case HistoryCmd():
            hist = await migration_history(ctx.pool, schema=ctx.schema)
            adopted = await adopted_history(ctx.pool, schema=ctx.schema)
            res = CmdResult(output=format_history(hist, as_json=ctx.as_json, adopted=adopted))
        case RenderCmd():
            res = await _cmd_render(ctx, cmd)
        case _:
            assert_never(cmd)
    return res
