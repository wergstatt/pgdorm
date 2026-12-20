"""Offline migration render, rebase, and squash CLI command handlers."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from pgdorm.migrate._catalog import (
    MigrationError,
    SchemaSnapshot,
    check_desired_fk_closure,
    format_fk_closure_error,
    merge_extension_specs,
    snapshot_from_tables,
)
from pgdorm.migrate._cli._commands_inspect import render_migration_output
from pgdorm.migrate._cli._format import format_rebase, format_squash
from pgdorm.migrate._cli._types import CmdResult, RebaseCmd, RenderCmd, SquashCmd
from pgdorm.migrate._exec import MigrationApp
from pgdorm.migrate._plan import (
    Migration,
    MigrationPlan,
    SquashModelContext,
    apply_rename_overrides,
    compile_plan,
    diff_snapshots,
    discover_migrations,
    rebase_migration_files,
    replay_migrations_to_snapshot,
    squash_migration_files,
)
from pgdorm.model import EXTENSION_SCHEMA, required_extension_specs


def prepare_from_empty_inputs(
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
    _, raw_desired, ext_schemas = prepare_from_empty_inputs(app, target_schema, managed)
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


def apply_render_renames(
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
    empty_snap, raw_desired, ext_schemas = prepare_from_empty_inputs(app, target_schema, managed)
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
    plan = apply_render_renames(plan, cmd, target_schema=target_schema, online=app.online)
    return render_migration_output(plan, cmd)
