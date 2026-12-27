"""Plan, render, sync, and upgrade online CLI handlers."""

import asyncio
import json
from dataclasses import replace
from pathlib import Path

from pgdorm.migrate._catalog import (
    MigrationError,
    MigrationPlan,
    MigrationStep,
    PythonAction,
    SchemaSnapshot,
    canonicalize_snapshot_with_pg,
    introspect_schemas,
    snapshot_from_tables,
)
from pgdorm.migrate._cli._format import emit, format_plan, format_record_dict
from pgdorm.migrate._cli._types import (
    CommonOptions,
    PlanCmd,
    RenderCmd,
    SyncCmd,
    UpgradeCmd,
)
from pgdorm.migrate._exec import (
    MigrationApp,
    MigrationPolicy,
    UpgradeDryRunPlan,
    UpgradeStepGroup,
    plan_upgrade,
)
from pgdorm.migrate._plan import (
    apply_rename_overrides,
    compile_plan,
    diff_snapshots,
    render_python_migration,
)
from pgdorm.runtime import Pool


def write_migration_file(out_dir: Path, slug: str, content: str) -> Path:
    """Create `out_dir` if needed and write `<slug>.py`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"{slug}.py"
    out_file.write_text(content, encoding="utf-8")
    return out_file


def _step_label(step: MigrationStep) -> str:
    if isinstance(step.action, PythonAction) and step.action.name:
        return step.action.name
    return step.description


def _format_group_lines(idx: int, grp: UpgradeStepGroup) -> list[str]:
    kind = "tx" if grp.transactional else "non-tx"
    out = [f"  Group {idx} ({kind}):"]
    for step in grp.steps:
        out.append(f"    {step.sql};" if step.sql else f"    -- RunPython: {_step_label(step)}")
    return out


def _format_dry_run_text(dry: UpgradeDryRunPlan) -> str:
    if dry.is_empty:
        return "No pending migrations (0 steps)."
    lines: list[str] = []
    for item in dry.migrations:
        lines.append(f"=== {item.migration.slug} ({len(item.plan.steps)} step(s)) ===")
        for h in item.plan.hazards:
            lines.append(f"  HAZARD [{h.level.name}] {h.code}: {h.message}")
        for idx, grp in enumerate(item.groups, start=1):
            lines.extend(_format_group_lines(idx, grp))
    return "\n".join(lines)


def _format_dry_run_sql(dry: UpgradeDryRunPlan) -> str:
    lines: list[str] = []
    for item in dry.migrations:
        lines.append(f"-- Migration: {item.migration.slug}")
        for step in item.plan.steps:
            lines.append(f"{step.sql};" if step.sql else f"-- RunPython: {_step_label(step)}")
    return "\n".join(lines)


def _format_dry_run_json(dry: UpgradeDryRunPlan) -> str:
    return json.dumps(
        {
            "dry_run": True,
            "schema": dry.schema,
            "pending": [m.migration.version for m in dry.migrations],
            "migrations": [
                {
                    "version": m.migration.version,
                    "slug": m.migration.slug,
                    "groups": [
                        {
                            "transactional": g.transactional,
                            "steps": [{"op_kind": s.op_kind, "sql": s.sql} for s in g.steps],
                        }
                        for g in m.groups
                    ],
                }
                for m in dry.migrations
            ],
        },
        indent=2,
    )


def _validate_upgrade_flags(cmd: UpgradeCmd, common: CommonOptions) -> None:
    if cmd.sql and not cmd.dry_run:
        raise MigrationError("--sql requires --dry-run on migration upgrade")
    if cmd.check and not cmd.dry_run:
        raise MigrationError("--check requires --dry-run on migration upgrade")
    if cmd.sql and common.json_output:
        raise MigrationError("Cannot combine --json and --sql")


async def _print_upgrade_dry_run(
    cmd: UpgradeCmd,
    app: MigrationApp,
    pool: Pool,
    common: CommonOptions,
    prim: str,
    base_pol: MigrationPolicy,
    mig_dir: str | None,
) -> int:
    migs = app.resolve_migrations(mig_dir)
    dry = await plan_upgrade(
        pool,
        migs,
        schema=prim,
        tables=app.tables,
        to=cmd.target_version,
        policy=base_pol,
    )
    if common.json_output:
        emit(_format_dry_run_json(dry))
    elif cmd.sql:
        sql_text = _format_dry_run_sql(dry)
        if sql_text:
            emit(sql_text)
    else:
        emit(_format_dry_run_text(dry))
    return 2 if (cmd.check and not dry.is_empty) else 0


async def handle_upgrade(
    cmd: UpgradeCmd,
    app: MigrationApp,
    pool: Pool,
    common: CommonOptions,
    prim: str,
    base_pol: MigrationPolicy,
) -> int:
    """Execute `pgdorm migration upgrade` (live or `--dry-run`)."""
    _validate_upgrade_flags(cmd, common)
    mig_dir = cmd.migrations_dir
    if (
        mig_dir is None
        and not app.migrations
        and app.migrations_dir is None
        and await asyncio.to_thread(Path("migrations").is_dir)
    ):
        mig_dir = "migrations"
    if cmd.dry_run:
        return await _print_upgrade_dry_run(cmd, app, pool, common, prim, base_pol, mig_dir)
    applied = await app.upgrade(
        pool,
        schema=prim,
        migrations_dir=mig_dir,
        target_version=cmd.target_version,
        policy=base_pol,
    )
    if common.json_output:
        emit(json.dumps([format_record_dict(r) for r in applied], indent=2))
        return 0
    emit(f"Applied {len(applied)} migration(s).")
    if app.tables:
        pending_plan = await app.plan(pool, schema=prim, policy=base_pol)
        if not pending_plan.is_empty:
            emit(
                f"Hint: {len(pending_plan.ops)} unrendered model change(s) detected; "
                "run 'pgdorm migration render' to generate a migration."
            )
    return 0


async def _plan_render_from_empty(
    cmd: RenderCmd,
    app: MigrationApp,
    pool: Pool,
    prim: str,
    base_pol: MigrationPolicy,
) -> MigrationPlan:
    empty = SchemaSnapshot(schema=prim, tables={})
    desired = snapshot_from_tables(
        *app.tables,
        schema=prim,
        schemas=app.schemas,
        roles=app.roles,
        grants=app.grants,
        extensions=app.extensions,
    )
    live_probe = await introspect_schemas(pool, app.schemas, primary_schema=prim)
    canon_des = await canonicalize_snapshot_with_pg(
        pool, desired, installed_extensions=frozenset(live_probe.extensions)
    )
    aligned_target = replace(
        canon_des,
        extensions=tuple(sorted(set(live_probe.extensions) | set(canon_des.extensions))),
    )
    ops = diff_snapshots(empty, desired)
    return compile_plan(
        ops,
        schema=prim,
        title=cmd.title,
        online=base_pol.online,
        current_snapshot=None,
        target_snapshot=aligned_target,
    )


async def _handle_render_online(
    cmd: RenderCmd,
    app: MigrationApp,
    pool: Pool,
    prim: str,
    base_pol: MigrationPolicy,
) -> int:
    if cmd.from_empty:
        plan = await _plan_render_from_empty(cmd, app, pool, prim, base_pol)
    else:
        plan = await app.plan(pool, schema=prim, title=cmd.title, policy=base_pol)
        if cmd.renames or cmd.rename_tables:
            new_ops = apply_rename_overrides(
                plan.ops,
                renames=cmd.renames,
                rename_tables=cmd.rename_tables,
                schema=prim,
            )
            plan = compile_plan(
                new_ops,
                schema=prim,
                version=plan.version,
                title=cmd.title,
                online=base_pol.online,
            )
    rendered = render_python_migration(plan, var_name=cmd.var_name)
    if cmd.out_dir:
        out_file = await asyncio.to_thread(
            write_migration_file, Path(cmd.out_dir), plan.slug, rendered
        )
        emit(f"Wrote {out_file}")
    else:
        emit(rendered, end="")
    return 0


async def _handle_plan_online(
    cmd: PlanCmd,
    app: MigrationApp,
    pool: Pool,
    common: CommonOptions,
    prim: str,
    base_pol: MigrationPolicy,
) -> int:
    if cmd.sql and common.json_output:
        raise MigrationError("Cannot combine --json and --sql")
    plan = await app.plan(pool, schema=prim, title=cmd.title, policy=base_pol)
    if cmd.sql:
        sql_lines = [f"{s.sql};" for s in plan.steps if s.sql]
        if sql_lines:
            emit("\n".join(sql_lines))
    else:
        emit(format_plan(plan, as_json=common.json_output))
    return 2 if (cmd.check and not plan.is_empty) else 0


async def handle_plan_render_sync(
    cmd: PlanCmd | RenderCmd | SyncCmd,
    app: MigrationApp,
    pool: Pool,
    common: CommonOptions,
    prim: str,
    base_pol: MigrationPolicy,
) -> int:
    """Dispatch `plan`, online `migration render`, or `sync`."""
    if isinstance(cmd, PlanCmd):
        return await _handle_plan_online(cmd, app, pool, common, prim, base_pol)
    if isinstance(cmd, RenderCmd):
        return await _handle_render_online(cmd, app, pool, prim, base_pol)
    rec = await app.sync(pool, schema=prim, title=cmd.title, policy=base_pol)
    if rec is None:
        emit(json.dumps({"status": "NOOP"}) if common.json_output else "Already up to date.")
        return 0
    out = (
        json.dumps(format_record_dict(rec), indent=2)
        if common.json_output
        else f"Synced {rec.slug}."
    )
    emit(out)
    return 0
