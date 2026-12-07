"""CLI commands for syncing and checking the canonical SQL object mirror."""

import json
from pathlib import Path
from typing import assert_never

from pgdorm._pgdorm import PostgresError
from pgdorm.migrate._assimilate import (
    format_pg_error,
    introspect_catalog_extras,
    plan_adoption,
    render_phased_sql,
)
from pgdorm.migrate._catalog import (
    PGDORM_SCHEMA,
    FunctionSnapshot,
    HistoryDivergenceError,
    MigrationModeEnum,
    SchemaSnapshot,
    TriggerSnapshot,
    ViewSnapshot,
)
from pgdorm.migrate._cli._config import import_adoption_map
from pgdorm.migrate._cli._format import format_drift, format_history, format_plan
from pgdorm.migrate._cli._offline import apply_rename_overrides, format_rename_hints
from pgdorm.migrate._cli._types import (
    AdoptApplyCmd,
    AdoptPlanCmd,
    AppCmd,
    AppContext,
    BaselineCmd,
    CmdResult,
    DriftCmd,
    HistoryCmd,
    InitCmd,
    NewCmd,
    ObjectsCheckCmd,
    ObjectsSyncCmd,
    PlanCmd,
    RenderCmd,
    StatusCmd,
    SyncCmd,
    UpgradeCmd,
)
from pgdorm.migrate._exec import (
    HazardPolicy,
    ManagedScope,
    baseline_schema,
    check_drift,
    execute_plan,
    latest_applied,
    migration_history,
    plan_migration,
    sync_schema,
    upgrade_schema,
)
from pgdorm.migrate._plan import (
    Migration,
    check_object_mirror,
    compile_plan,
    new_migration_version,
    render_python_migration,
    sync_object_mirror,
)
from pgdorm.migrate.enums import AdoptOutputFormat
from pgdorm.model import JsonObject, JsonValue


def _resolve_adoption_target(adoption: str | None, app_target: str) -> str:
    """Resolve `--adoption`, defaulting to `<app_module>:ADOPTION_MAP` when omitted."""
    if adoption is not None:
        return adoption
    mod_name = app_target.split(":", 1)[0]
    return f"{mod_name}:ADOPTION_MAP"


async def cmd_adopt_plan(ctx: AppContext, cmd: AdoptPlanCmd) -> CmdResult:
    adoption = import_adoption_map(_resolve_adoption_target(cmd.adoption, ctx.app_target))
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
    adoption = import_adoption_map(_resolve_adoption_target(cmd.adoption, ctx.app_target))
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
    try:
        rec, _ = await execute_plan(
            ctx.pool,
            ap.plan,
            scope=ManagedScope(
                target_schema=ctx.schema,
                tables=ctx.app.tables,
                schemas=ctx.schemas,
                ignore_tables=ctx.ignore_tables | adoption.ignore_tables,
            ),
            mode=MigrationModeEnum.SYNC,
            parent_version=latest[0].version if latest is not None else None,
            hazards=HazardPolicy(
                allow_destructive=cmd.allow_destructive,
                allow_breaking=cmd.allow_breaking,
            ),
            lock_policy=ctx.app.lock_policy,
        )
    except PostgresError as exc:
        return CmdResult(
            output="",
            stderr=format_pg_error(exc, plan=ap.plan, impact_warnings=ap.impact_warnings),
            exit_code=1,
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


async def _live_object_snapshot(ctx: AppContext) -> SchemaSnapshot:
    funcs: list[FunctionSnapshot] = []
    views: list[ViewSnapshot] = []
    trgs: list[TriggerSnapshot] = []
    for sch in ctx.app.schemas:
        ext = await introspect_catalog_extras(ctx.pool, sch, include_definitions=True)
        funcs.extend(
            FunctionSnapshot(
                schema=sch,
                name=r.name,
                identity_args=r.identity_args,
                definition=r.definition or "",
            )
            for r in ext.routines
            if r.definition
        )
        views.extend(
            ViewSnapshot(
                schema=sch,
                name=v.name,
                materialized=v.materialized,
                definition=v.definition or "",
            )
            for v in ext.views
            if v.definition
        )
        trgs.extend(
            TriggerSnapshot(schema=sch, table=t.table, name=t.name, definition=t.definition or "")
            for t in ext.triggers
            if t.definition
        )
    return SchemaSnapshot(
        schema=ctx.schema,
        schemas=tuple(ctx.app.schemas),
        tables={},
        functions=tuple(funcs),
        views=tuple(views),
        triggers=tuple(trgs),
    )


async def cmd_objects_sync(ctx: AppContext, cmd: ObjectsSyncCmd) -> CmdResult:
    snap = await _live_object_snapshot(ctx)
    res = sync_object_mirror(snap, ctx.migrations_dir, prune=cmd.prune)
    payload: JsonObject = {
        "written": [str(p) for p in res.written],
        "removed": [str(p) for p in res.removed],
        "unchanged": [str(p) for p in res.unchanged],
    }
    out = (
        json.dumps(payload, indent=2)
        if ctx.as_json
        else f"Synced object mirror in {ctx.migrations_dir}: "
        f"{len(res.written)} written, {len(res.removed)} removed, {len(res.unchanged)} unchanged."
    )
    return CmdResult(output=out)


async def cmd_objects_check(ctx: AppContext) -> CmdResult:
    snap = await _live_object_snapshot(ctx)
    res = check_object_mirror(snap, ctx.migrations_dir)
    payload: JsonObject = {
        "in_sync": res.in_sync,
        "drifts": [{"kind": d.kind, "path": str(d.path)} for d in res.drifts],
    }
    out = (
        json.dumps(payload, indent=2)
        if ctx.as_json
        else (
            "Object mirror is in sync."
            if res.in_sync
            else "\n".join(f"[{d.kind.upper()}] {d.path}" for d in res.drifts)
        )
    )
    return CmdResult(output=out, exit_code=0 if res.in_sync else 2)


def _render_empty_migration(version: str, title: str) -> str:
    return (
        '"""Data or custom migration generated by `pgdorm migration new`."""\n\n'
        "import pgdorm as pg\n"
        "import pgdorm.migrate as pgm\n\n"
        "# async def backfill(tx: pg.Transaction) -> None:\n"
        "#     ...\n\n"
        "MIGRATION = pgm.Migration(\n"
        f"    version={version!r},\n"
        f"    title={title!r},\n"
        "    ops=(\n"
        '        # pgm.RunPython(name="backfill", fn=backfill),\n'
        "    ),\n"
        ")\n"
    )


def run_new_command(cmd: NewCmd) -> CmdResult:
    version = new_migration_version()
    slug = Migration(version=version, title=cmd.title, ops=()).slug
    content = _render_empty_migration(version, cmd.title)
    if cmd.out_dir is not None:
        cmd.out_dir.mkdir(parents=True, exist_ok=True)
        out_path = cmd.out_dir / f"{slug}.py"
        out_path.write_text(content, encoding="utf-8")
        return CmdResult(output=f"Wrote {out_path}")
    return CmdResult(output=content, trailing_newline=False)


def _starter_files(pkg: str) -> dict[str, str]:
    return {
        "pyproject.toml": (
            "[project]\n"
            f'name = "{pkg}"\n'
            'version = "0.1.0"\n'
            'requires-python = ">=3.15"\n'
            'dependencies = ["pgdorm"]\n\n'
            "[dependency-groups]\n"
            'dev = ["pgdorm[cli]"]\n\n'
            "[tool.pgdorm]\n"
            f'app = "{pkg}.db:APP"\n'
        ),
        f"{pkg}/__init__.py": "",
        f"{pkg}/models.py": (
            "from datetime import date\n"
            "import pgdorm as pg\n"
            "from pgdorm import Col\n\n\n"
            'class Region(pg.Table, schema="public"):\n'
            "    region_id: Col[int] = pg.pk(default=pg.identity())\n"
            "    code: Col[str] = pg.col(unique=True)\n"
            "    name: Col[str]\n\n\n"
            'class Dormitory(pg.Table, schema="public"):\n'
            "    dormitory_id: Col[int] = pg.pk(default=pg.identity())\n"
            "    region_id: Col[int | None] = pg.fk(\n"
            "        Region, on_delete=pg.enums.OnDelete.SET_NULL, default=None\n"
            "    )\n"
            "    code: Col[str] = pg.col(unique=True)\n"
            "    name: Col[str]\n"
            "    opened_on: Col[date]\n\n\n"
            "TABLES: tuple[type[pg.Table], ...] = (Region, Dormitory)\n"
        ),
        f"{pkg}/db.py": (
            "import pgdorm.migrate as pgm\n"
            f"from {pkg}.models import TABLES\n\n"
            "APP = pgm.MigrationApp(\n"
            '    schemas=("public",),\n'
            "    tables=TABLES,\n"
            f'    migrations=pgm.discover_migrations("{pkg}.migrations"),\n'
            ")\n"
        ),
        f"{pkg}/migrations/__init__.py": (
            f'"""Versioned migrations for `{pkg}` (auto-discovered)."""\n'
        ),
        "tests/test_migrations.py": (
            "import pgdorm as pg\n"
            "import pgdorm.migrate as pgm\n"
            f"from {pkg}.db import APP\n\n\n"
            "async def test_migrations_upgrade_cleanly(pg_db: pg.Pool) -> None:\n"
            "    await pgm.upgrade_schema(pg_db, APP.migrations, tables=APP.tables)\n"
            "    report = await pgm.check_drift(pg_db, tables=APP.tables)\n"
            "    assert report.in_sync\n"
        ),
    }


def run_init_command(cmd: InitCmd) -> CmdResult:
    root = cmd.directory
    created: list[str] = []
    for rel, content in _starter_files(cmd.package).items():
        path = root / Path(rel)
        if path.exists():
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        created.append(rel)
    if not created:
        return CmdResult(output=f"Nothing to create in {root} (all starter files exist).")
    return CmdResult(output=f"Initialized {cmd.package!r} in {root} ({len(created)} files).")


async def _cmd_status(ctx: AppContext) -> CmdResult:
    hist = await migration_history(ctx.pool, schema=ctx.schema)
    drift = await check_drift(
        ctx.pool,
        schema=ctx.schema,
        schemas=ctx.schemas,
        tables=ctx.app.tables,
        ignore_tables=ctx.ignore_tables,
    )
    plan = await plan_migration(
        ctx.pool,
        ctx.app.tables,
        schema=ctx.schema,
        schemas=ctx.schemas,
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
        schemas=ctx.schemas,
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
        schemas=ctx.schemas,
        online=ctx.app.online,
        lock_policy=ctx.app.lock_policy,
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
        schemas=ctx.schemas,
        tables=ctx.app.tables,
        online=ctx.app.online,
        lock_policy=ctx.app.lock_policy,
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
        schemas=ctx.schemas,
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
        schemas=ctx.schemas,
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
        schemas=ctx.schemas,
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


async def _run_aux_app_command(
    ctx: AppContext,
    cmd: RenderCmd | AdoptPlanCmd | AdoptApplyCmd | ObjectsSyncCmd | ObjectsCheckCmd,
) -> CmdResult:
    match cmd:
        case RenderCmd():
            res = await _cmd_render(ctx, cmd)
        case AdoptPlanCmd():
            res = await cmd_adopt_plan(ctx, cmd)
        case AdoptApplyCmd():
            res = await cmd_adopt_apply(ctx, cmd)
        case ObjectsSyncCmd():
            res = await cmd_objects_sync(ctx, cmd)
        case ObjectsCheckCmd():
            res = await cmd_objects_check(ctx)
        case _:
            assert_never(cmd)
    return res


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
        case HistoryCmd():
            res = await _cmd_history(ctx)
        case RenderCmd() | AdoptPlanCmd() | AdoptApplyCmd() | ObjectsSyncCmd() | ObjectsCheckCmd():
            res = await _run_aux_app_command(ctx, cmd)
        case _:
            assert_never(cmd)
    return res
