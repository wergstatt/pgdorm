"""CLI commands for forward-only `_pgdorm` migrations."""

from collections.abc import Callable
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
    check_desired_fk_closure,
    format_fk_closure_error,
    merge_extension_specs,
    snapshot_from_tables,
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
from pgdorm.migrate._cli._format import (
    format_adopt,
    format_history,
    format_rebase,
    format_squash,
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
    RebaseCmd,
    RenderCmd,
    SquashCmd,
    StatusCmd,
    SyncCmd,
    UpgradeCmd,
)
from pgdorm.migrate._exec import (
    AdoptOptions,
    MigrationApp,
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
    SquashModelContext,
    apply_rename_overrides,
    compile_plan,
    diff_snapshots,
    discover_migrations,
    rebase_migration_files,
    render_python_migration,
    replay_migrations_to_snapshot,
    squash_migration_files,
)
from pgdorm.model import EXTENSION_SCHEMA, required_extension_specs
from pgdorm.query import select
from pgdorm.runtime import Pool

__all__ = [
    "build_squash_model_context",
    "canonicalize_for_pool",
    "run_app_command",
    "run_init_command",
    "run_new_command",
    "run_rebase_command",
    "run_render_from_empty_offline",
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
    return CmdResult(
        output=_fmt_out(ctx.as_json, rows_payload, f"Applied {len(applied)} migration(s).")
    )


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


def _prepare_from_empty_inputs(
    app: MigrationApp, target_schema: str, managed: tuple[str, ...]
) -> tuple[SchemaSnapshot, SchemaSnapshot, dict[str, str]]:
    raw_desired = snapshot_from_tables(
        *app.tables,
        schema=target_schema,
        roles=app.roles,
        extensions=app._extension_specs,
    )
    if outward := check_desired_fk_closure(raw_desired, frozenset(managed)):
        raise MigrationError(format_fk_closure_error(outward, managed))
    all_exts = merge_extension_specs(required_extension_specs(app.tables), app._extension_specs)
    ext_schemas = {e.name: e.schema for e in all_exts if e.schema != EXTENSION_SCHEMA}
    return SchemaSnapshot(schema=target_schema, tables={}), raw_desired, ext_schemas


def _wrap_value_error[T](fn: Callable[[], T]) -> T:
    try:
        return fn()
    except ValueError as exc:
        raise MigrationError(str(exc)) from exc


def run_rebase_command(
    migrations_dir: Path,
    cmd: RebaseCmd,
    *,
    after_version: str,
    applied_versions: frozenset[str] = frozenset(),
    as_json: bool = False,
) -> CmdResult:
    res = _wrap_value_error(
        lambda: rebase_migration_files(
            migrations_dir,
            after_version=after_version,
            applied_versions=applied_versions,
            targets=cmd.versions or None,
        )
    )
    return CmdResult(output=format_rebase(res, as_json=as_json))


def build_squash_model_context(
    app: MigrationApp,
    *,
    target_schema: str,
    managed: tuple[str, ...],
    canonical_desired: SchemaSnapshot | None = None,
) -> SquashModelContext:
    _, raw_desired, ext_schemas = _prepare_from_empty_inputs(app, target_schema, managed)
    return SquashModelContext(
        schema=target_schema,
        desired_snapshot=raw_desired,
        canonical_desired=canonical_desired,
        extension_schemas=ext_schemas,
        online=app.online,
    )


def run_squash_command(
    migrations_dir: Path,
    cmd: SquashCmd,
    *,
    model_ctx: SquashModelContext | None = None,
    applied_versioned: frozenset[str] = frozenset(),
    as_json: bool = False,
) -> CmdResult:
    res = _wrap_value_error(
        lambda: squash_migration_files(
            migrations_dir,
            through=cmd.through,
            title=cmd.title,
            model_ctx=model_ctx,
            applied_versioned=applied_versioned,
            force=cmd.force,
        )
    )
    return CmdResult(output=format_squash(res, as_json=as_json))


def _apply_render_renames(
    plan: MigrationPlan, cmd: RenderCmd, *, target_schema: str, online: bool
) -> MigrationPlan:
    if not (cmd.renames or cmd.rename_tables):
        return plan
    ops = apply_rename_overrides(
        plan.ops,
        schema=target_schema,
        current=plan.current_snapshot,
        renames=cmd.renames,
        rename_tables=cmd.rename_tables,
    )
    return replace(
        compile_plan(
            ops,
            schema=target_schema,
            title=cmd.title,
            online=online,
            current_snapshot=plan.current_snapshot,
            target_snapshot=plan.target_snapshot,
        ),
        before_snapshot_hash=plan.before_snapshot_hash,
        after_snapshot_hash=plan.after_snapshot_hash,
    )


def _discover_offline_migrations(
    app: MigrationApp, migrations_dir: Path | None
) -> tuple[Migration, ...]:
    if migrations_dir is not None:
        if migrations_dir.is_dir() and any(
            not p.name.startswith("_") for p in migrations_dir.glob("*.py")
        ):
            return discover_migrations(migrations_dir)
        return app.migrations
    return app.resolve_migrations()


def run_render_offline(
    app: MigrationApp,
    *,
    target_schema: str,
    managed: tuple[str, ...],
    cmd: RenderCmd,
    migrations_dir: Path | None = None,
) -> CmdResult:
    """Render an initial or incremental migration offline by replaying committed migrations."""
    empty_snap, raw_desired, ext_schemas = _prepare_from_empty_inputs(app, target_schema, managed)
    if cmd.from_empty:
        current = empty_snap
    else:
        committed = _discover_offline_migrations(app, migrations_dir)
        current = replay_migrations_to_snapshot(committed, schema=target_schema, schemas=managed)
    ops = diff_snapshots(current, raw_desired, extension_schemas=ext_schemas)
    plan = replace(
        compile_plan(
            ops,
            schema=target_schema,
            title=cmd.title,
            online=app.online,
            current_snapshot=current,
            target_snapshot=raw_desired,
        ),
        before_snapshot_hash=None,
        after_snapshot_hash=None,
    )
    plan = _apply_render_renames(plan, cmd, target_schema=target_schema, online=app.online)
    return render_migration_output(plan, cmd)


def run_render_from_empty_offline(
    app: MigrationApp,
    *,
    target_schema: str,
    managed: tuple[str, ...],
    cmd: RenderCmd,
) -> CmdResult:
    """Render an initial migration purely from Python models without a live DB connection."""
    return run_render_offline(
        app,
        target_schema=target_schema,
        managed=managed,
        cmd=replace(cmd, from_empty=True),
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
    empty_snap, raw_desired, ext_schemas = _prepare_from_empty_inputs(ctx.app, ctx.schema, managed)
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
    plan = _apply_render_renames(plan, cmd, target_schema=ctx.schema, online=ctx.app.online)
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
