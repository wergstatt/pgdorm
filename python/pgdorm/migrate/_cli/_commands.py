"""CLI commands for migrations, adoption, and canonical SQL object mirrors."""

import json
from dataclasses import replace
from pathlib import Path
from typing import assert_never

from pgdorm._pgdorm import PostgresError
from pgdorm.migrate._catalog import (
    PGDORM_SCHEMA,
    FunctionSnapshot,
    HistoryDivergenceError,
    MigrationError,
    MigrationModeEnum,
    SchemaSnapshot,
    TriggerSnapshot,
    ViewSnapshot,
)
from pgdorm.migrate._cli._config import import_adoption_map
from pgdorm.migrate._cli._format import (
    format_drift,
    format_history,
    format_plan,
    format_rollback_plan,
)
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
    RollbackCmd,
    StatusCmd,
    SyncCmd,
    UpgradeCmd,
)
from pgdorm.migrate._exec import (
    HazardPolicy,
    ManagedScope,
    MigrationMode,
    MigrationPolicy,
    MigrationRecord,
    MigrationStatus,
    RollbackOptions,
    baseline_schema,
    check_drift,
    execute_plan,
    latest_applied,
    migration_history,
    plan_migration,
    plan_rollback,
    rollback_schema,
    sync_schema,
    upgrade_schema,
)
from pgdorm.migrate._plan import (
    Migration,
    MigrationPlan,
    check_object_mirror,
    compile_plan,
    compute_checksum,
    discover_migrations,
    new_migration_version,
    render_migration_json,
    render_python_migration,
    sync_object_mirror,
)
from pgdorm.migrate.enums import AdoptOutputFormat, MigrationFormat
from pgdorm.model import JsonObject, JsonValue
lazy from pgdorm.migrate._assimilate import (
    format_pg_error,
    introspect_catalog_extras,
    plan_adoption,
    render_phased_sql,
)


def _fmt_out(as_json: bool, payload: JsonValue, text: str) -> str:
    return json.dumps(payload, indent=2) if as_json else text


def resolve_render_format(
    output_format: MigrationFormat | None, var_name: str | None
) -> MigrationFormat:
    if output_format is MigrationFormat.JSON and var_name is not None:
        raise ValueError("--var-name is only valid with --format python.")
    if output_format is not None:
        return output_format
    return MigrationFormat.PYTHON if var_name is not None else MigrationFormat.JSON


def write_migration_file(
    out_dir: Path | None, slug: str, content: str, *, ext: str = ".py", suffix: str = ""
) -> CmdResult:
    if out_dir is None:
        return CmdResult(output=content, trailing_newline=False)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{slug}{ext}"
    out_path.write_text(content, encoding="utf-8")
    return CmdResult(output=f"Wrote {out_path}{suffix}")


def render_migration_output(plan: MigrationPlan, cmd: RenderCmd) -> CmdResult:
    try:
        fmt = resolve_render_format(cmd.output_format, cmd.var_name)
    except ValueError as exc:
        return CmdResult(output="", stderr=f"Error: {exc}", exit_code=1)
    if fmt is MigrationFormat.JSON:
        rendered, ext = render_migration_json(plan), ".json"
    else:
        rendered, ext = render_python_migration(plan, var_name=cmd.var_name), ".py"
    return write_migration_file(
        cmd.out_dir, plan.slug, rendered, ext=ext, suffix=format_rename_hints(plan.ops)
    )


def _resolve_adoption_target(adoption: str | None, app_target: str) -> str:
    """Resolve `--adoption`, defaulting to `<app_module>:ADOPTION_MAP` when omitted."""
    return adoption if adoption is not None else f"{app_target.split(':', 1)[0]}:ADOPTION_MAP"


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
        if renamed := [
            f"{src} -> {tm.target}"
            for src, tm in sorted(ap.adoption.tables.items())
            if tm.target != src
        ]:
            parts.append(
                "\nLEGACY NAME IMPACTS (direct renames; zero compatibility views created):"
            )
            parts.extend(f"  - table {entry}" for entry in renamed)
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
        return CmdResult(
            output=_fmt_out(ctx.as_json, ap.to_dict(), format_plan(ap.plan, as_json=False))
        )
    if ap.plan.is_empty:  # pragma: no cover - already adopted no-op
        return CmdResult(output=_fmt_out(ctx.as_json, None, "Already adopted."))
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
                allow_destructive=cmd.allow_destructive, allow_breaking=cmd.allow_breaking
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
    return CmdResult(
        output=_fmt_out(
            ctx.as_json, summary, f"Adopted {rec.slug} ({rec.title}) in {rec.duration_ms}ms."
        )
    )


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
                schema=sch, name=v.name, materialized=v.materialized, definition=v.definition or ""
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
    res = sync_object_mirror(await _live_object_snapshot(ctx), ctx.migrations_dir, prune=cmd.prune)
    payload: JsonObject = {
        "written": [str(p) for p in res.written],
        "removed": [str(p) for p in res.removed],
        "unchanged": [str(p) for p in res.unchanged],
    }
    text = (
        f"Synced object mirror in {ctx.migrations_dir}: "
        f"{len(res.written)} written, {len(res.removed)} removed, {len(res.unchanged)} unchanged."
    )
    return CmdResult(output=_fmt_out(ctx.as_json, payload, text))


async def cmd_objects_check(ctx: AppContext) -> CmdResult:
    res = check_object_mirror(await _live_object_snapshot(ctx), ctx.migrations_dir)
    payload: JsonObject = {
        "in_sync": res.in_sync,
        "drifts": [{"kind": d.kind, "path": str(d.path)} for d in res.drifts],
    }
    text = (
        "Object mirror is in sync."
        if res.in_sync
        else "\n".join(f"[{d.kind.upper()}] {d.path}" for d in res.drifts)
    )
    return CmdResult(output=_fmt_out(ctx.as_json, payload, text), exit_code=0 if res.in_sync else 2)


def run_new_command(cmd: NewCmd) -> CmdResult:
    version = new_migration_version()
    slug = Migration(version=version, title=cmd.title, ops=()).slug
    content = (
        '"""Data or custom migration generated by `pgdorm migration new`."""\n\n'
        "import pgdorm as pg\n"
        "import pgdorm.migrate as pgm\n\n"
        "# async def backfill(tx: pg.Transaction) -> None:\n"
        "#     ...\n\n"
        "MIGRATION = pgm.Migration(\n"
        f"    version={version!r},\n"
        f"    title={cmd.title!r},\n"
        "    ops=(\n"
        '        # pgm.RunPython(name="backfill", fn=backfill),\n'
        "    ),\n"
        ")\n"
    )
    return write_migration_file(cmd.out_dir, slug, content)


def _starter_files(pkg: str) -> dict[str, str]:
    return {
        "pyproject.toml": (
            f'[project]\nname = "{pkg}"\nversion = "0.1.0"\nrequires-python = ">=3.15"\n'
            'dependencies = ["pgdorm"]\n\n[dependency-groups]\ndev = ["pgdorm[cli]"]\n\n'
            f'[tool.pgdorm]\napp = "{pkg}.db:APP"\n'
        ),
        f"{pkg}/__init__.py": "",
        f"{pkg}/models.py": (
            "from datetime import date\nimport pgdorm as pg\nfrom pgdorm import Col\n\n\n"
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
            f"import pgdorm.migrate as pgm\nfrom {pkg}.models import TABLES\n\n"
            'APP = pgm.MigrationApp(\n    schemas=("public",),\n    tables=TABLES,\n'
            f'    migrations=pgm.discover_migrations("{pkg}.migrations"),\n)\n'
        ),
        f"{pkg}/migrations/__init__.py": (
            f'"""Versioned migrations for `{pkg}` (auto-discovered)."""\n'
        ),
        "tests/test_migrations.py": (
            f"import pgdorm as pg\nimport pgdorm.migrate as pgm\nfrom {pkg}.db import APP\n\n\n"
            "async def test_migrations_upgrade_cleanly(pg_db: pg.Pool) -> None:\n"
            "    await pgm.upgrade_schema(pg_db, APP.migrations, tables=APP.tables)\n"
            "    report = await pgm.check_drift(pg_db, tables=APP.tables)\n"
            "    assert report.in_sync\n"
        ),
    }


def run_init_command(cmd: InitCmd) -> CmdResult:
    root, created = cmd.directory, []
    for rel, content in _starter_files(cmd.package).items():
        path = root / Path(rel)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            created.append(rel)
    if not created:
        return CmdResult(output=f"Nothing to create in {root} (all starter files exist).")
    return CmdResult(output=f"Initialized {cmd.package!r} in {root} ({len(created)} files).")


def _app_policy(
    ctx: AppContext,
    *,
    allow_newer_migrations: bool = False,
) -> MigrationPolicy:
    return MigrationPolicy(
        schemas=ctx.schemas,
        online=ctx.app.online,
        lock_policy=ctx.app.lock_policy,
        allow_newer_migrations=allow_newer_migrations,
        ignore_tables=ctx.ignore_tables,
        manage_objects=True if ctx.app.registry is not None else None,
        views=ctx.app.views,
        routines=ctx.app.routines,
    )


def _status_migration_checks(
    hist: list[MigrationRecord], local_migrations: tuple[Migration, ...]
) -> tuple[list[str], list[str]]:
    if not local_migrations:
        return [], []
    applied = [r for r in hist if r.migration_status_type_id is MigrationStatus.APPLIED]
    applied_versions = {r.version for r in applied}
    local_by_ver = {m.version: m for m in local_migrations}
    baseline = next(
        (r for r in reversed(applied) if r.migration_mode_type_id is MigrationMode.BASELINE),
        None,
    )
    pinned_base = (
        baseline.version if baseline is not None and baseline.version in local_by_ver else None
    )
    pending = [
        m.version
        for m in local_migrations
        if m.version not in applied_versions and (pinned_base is None or m.version > pinned_base)
    ]
    mismatches = [
        r.version
        for r in applied
        if r.migration_mode_type_id is MigrationMode.VERSIONED
        and (loc := local_by_ver.get(r.version)) is not None
        and compute_checksum(loc.version, loc.ops) != r.checksum
    ]
    return pending, mismatches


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
        policy=_app_policy(ctx),
    )
    pending_migs, checksum_mismatches = _status_migration_checks(hist, _resolve_migrations(ctx))
    drift_status = (
        "unknown" if not drift.has_baseline else ("clean" if drift.in_sync else "DRIFTED")
    )
    latest_version, pending_ops = (hist[-1].version if hist else None), len(plan.ops)
    summary: JsonObject = {
        "schema": ctx.schema,
        "ledger_schema": PGDORM_SCHEMA,
        "applied_count": len(hist),
        "latest_version": latest_version,
        "has_baseline": drift.has_baseline,
        "in_sync": drift.in_sync,
        "pending_ops": pending_ops,
        "pending_steps": len(plan.steps),
        "pending_migrations": list(pending_migs),
        "checksum_mismatches": list(checksum_mismatches),
    }
    text = (
        f"schema={ctx.schema} ledger={PGDORM_SCHEMA} "
        f"latest={latest_version or '<none>'} drift={drift_status} pending_ops={pending_ops}"
    )
    if pending_migs:
        text += f" pending_migrations={len(pending_migs)}"
    if checksum_mismatches:
        text += f" checksum_mismatches={len(checksum_mismatches)}"
    return CmdResult(
        output=_fmt_out(ctx.as_json, summary, text),
        exit_code=2 if checksum_mismatches else 0,
    )


async def _cmd_plan(ctx: AppContext, cmd: PlanCmd) -> CmdResult:
    plan = await plan_migration(
        ctx.pool,
        ctx.app.tables,
        schema=ctx.schema,
        title=cmd.title,
        policy=_app_policy(ctx),
    )
    out = format_plan(plan, as_json=ctx.as_json)
    return CmdResult(
        output=out if ctx.as_json else out + format_rename_hints(plan.ops),
        exit_code=2 if (cmd.check and not plan.is_empty) else 0,
    )


async def _cmd_sync(ctx: AppContext, cmd: SyncCmd) -> CmdResult:
    rec = await sync_schema(
        ctx.pool,
        ctx.app.tables,
        title=cmd.title,
        schema=ctx.schema,
        allow_destructive=cmd.allow_destructive,
        allow_breaking=cmd.allow_breaking,
        allow_drift=cmd.allow_drift,
        policy=_app_policy(ctx),
    )
    if rec is None:
        return CmdResult(output=_fmt_out(ctx.as_json, None, "Already up to date."))
    summary: JsonObject = {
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


def _has_migration_files(directory: Path) -> bool:
    return directory.is_dir() and any(
        not p.name.startswith("_") for pat in ("*.json", "*.py") for p in directory.glob(pat)
    )


def _resolve_migrations(ctx: AppContext) -> tuple[Migration, ...]:
    if ctx.explicit_migrations_dir:
        if not ctx.migrations_dir.is_dir():
            raise MigrationError(f"Migrations directory does not exist: {ctx.migrations_dir}")
        return discover_migrations(ctx.migrations_dir)
    if ctx.app.migrations:
        return ctx.app.migrations
    if _has_migration_files(ctx.migrations_dir):
        return discover_migrations(ctx.migrations_dir)
    return ()


async def _cmd_upgrade(ctx: AppContext, cmd: UpgradeCmd) -> CmdResult:
    applied = await upgrade_schema(
        ctx.pool,
        _resolve_migrations(ctx),
        schema=ctx.schema,
        tables=ctx.app.tables,
        to=cmd.to,
        allow_destructive=cmd.allow_destructive,
        allow_breaking=cmd.allow_breaking,
        policy=_app_policy(ctx, allow_newer_migrations=cmd.allow_newer_migrations),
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
    return CmdResult(
        output=_fmt_out(ctx.as_json, rows_payload, f"Applied {len(applied)} migration(s).")
    )


async def _cmd_drift(ctx: AppContext) -> CmdResult:
    report = await check_drift(
        ctx.pool,
        schema=ctx.schema,
        schemas=ctx.schemas,
        tables=ctx.app.tables,
        ignore_tables=ctx.ignore_tables,
    )
    return CmdResult(
        output=format_drift(report, ctx.schema, as_json=ctx.as_json),
        exit_code=3 if not report.has_baseline else (0 if report.in_sync else 2),
    )


async def _cmd_baseline(ctx: AppContext, cmd: BaselineCmd) -> CmdResult:
    target_mig = None
    if cmd.as_of is not None:
        target_mig = next((m for m in _resolve_migrations(ctx) if m.version == cmd.as_of), None)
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
    return CmdResult(
        output=_fmt_out(ctx.as_json, summary, f"Baselined {ctx.schema!r} at {rec.slug}.")
    )


async def _cmd_render(ctx: AppContext, cmd: RenderCmd) -> CmdResult:
    plan = await plan_migration(
        ctx.pool,
        ctx.app.tables,
        schema=ctx.schema,
        title=cmd.title,
        policy=_app_policy(ctx),
    )
    if cmd.renames or cmd.rename_tables:
        ops = apply_rename_overrides(plan.ops, renames=cmd.renames, rename_tables=cmd.rename_tables)
        plan = replace(
            compile_plan(ops, schema=ctx.schema, title=cmd.title, online=ctx.app.online),
            before_snapshot_hash=plan.before_snapshot_hash,
            after_snapshot_hash=plan.after_snapshot_hash,
        )
    return render_migration_output(plan, cmd)


async def _cmd_rollback(ctx: AppContext, cmd: RollbackCmd) -> CmdResult:
    migrations = _resolve_migrations(ctx)
    try:
        if cmd.dry_run:
            items = await plan_rollback(
                ctx.pool,
                steps=cmd.steps,
                to=cmd.to,
                schema=ctx.schema,
                migrations=migrations,
                online=ctx.app.online,
            )
            return CmdResult(output=format_rollback_plan(items, as_json=ctx.as_json))
        rolled = await rollback_schema(
            ctx.pool,
            steps=cmd.steps,
            to=cmd.to,
            schema=ctx.schema,
            migrations=migrations,
            allow_destructive=cmd.allow_destructive,
            allow_breaking=cmd.allow_breaking,
            options=RollbackOptions(
                schemas=ctx.schemas,
                tables=ctx.app.tables,
                online=ctx.app.online,
                lock_policy=ctx.app.lock_policy,
                verify_snapshot=cmd.verify_snapshot,
                ignore_tables=ctx.ignore_tables,
            ),
        )
    except ValueError as exc:
        return CmdResult(output="", stderr=f"Error: {exc}", exit_code=1)
    payload: list[JsonValue] = [
        {
            "version": r.version,
            "title": r.title,
            "slug": r.slug,
            "status": r.migration_status_type_id.name,
            "duration_ms": r.duration_ms,
        }
        for r in rolled
    ]
    text = (
        "Nothing to roll back."
        if not rolled
        else f"Rolled back {len(rolled)} migration(s): {', '.join(r.slug for r in rolled)}"
    )
    return CmdResult(output=_fmt_out(ctx.as_json, payload, text))


async def _run_aux_app_command(
    ctx: AppContext,
    cmd: RollbackCmd | RenderCmd | AdoptPlanCmd | AdoptApplyCmd | ObjectsSyncCmd | ObjectsCheckCmd,
) -> CmdResult:
    match cmd:
        case RollbackCmd():
            res = await _cmd_rollback(ctx, cmd)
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
            res = CmdResult(
                output=format_history(
                    await migration_history(ctx.pool, schema=ctx.schema), as_json=ctx.as_json
                )
            )
        case (
            RollbackCmd()
            | RenderCmd()
            | AdoptPlanCmd()
            | AdoptApplyCmd()
            | ObjectsSyncCmd()
            | ObjectsCheckCmd()
        ):
            res = await _run_aux_app_command(ctx, cmd)
        case _:
            assert_never(cmd)
    return res
