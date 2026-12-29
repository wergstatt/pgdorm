"""Online PostgreSQL CLI handlers (`doctor`, `status`, `drift`, `baseline`, `adopt`, `history`)."""

import asyncio
import json
import re
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from pgdorm.enums import PoolMode
from pgdorm.migrate._catalog import (
    PGDORM_SCHEMA,
    MigrationError,
    MigrationPlan,
    MigrationStep,
    PythonAction,
    SchemaSnapshot,
    canonicalize_snapshot_with_pg,
    introspect_schemas,
    snapshot_from_tables,
)
from pgdorm.migrate._cli._format import (
    DoctorCheckItem,
    emit,
    format_doctor_report,
    format_drift,
    format_history,
    format_plan,
    format_record_dict,
)
from pgdorm.migrate._cli._types import (
    AdoptCmd,
    BaselineCmd,
    CliCommand,
    CommonOptions,
    DoctorCmd,
    DriftCmd,
    HistoryCmd,
    PlanCmd,
    RenderCmd,
    StatusCmd,
    SyncCmd,
    UpgradeCmd,
    VerifyCmd,
)
from pgdorm.migrate._exec import (
    AdoptOptions,
    LegacyMigrationRecord,
    MigrationApp,
    MigrationPolicy,
    UpgradeDryRunPlan,
    UpgradeStepGroup,
    adopted_history,
    migration_history,
    verify_queries_against_pool,
)
from pgdorm.migrate._plan import (
    SquashModelContext,
    apply_rename_overrides,
    compile_plan,
    diff_snapshots,
    render_python_migration,
)
from pgdorm.migrate.enums import MigrationModeEnum, MigrationStatusEnum
from pgdorm.runtime import Pool, PostgresError, doctor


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
    dry = await app.plan_upgrade(
        pool,
        schema=prim,
        migrations_dir=mig_dir,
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
            plan = replace(
                compile_plan(
                    new_ops,
                    schema=prim,
                    version=plan.version,
                    title=cmd.title,
                    online=base_pol.online,
                ),
                before_snapshot_hash=plan.before_snapshot_hash,
                after_snapshot_hash=plan.after_snapshot_hash,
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


_PG_VER_RE = re.compile(r"PostgreSQL\s+(\d+)\.(\d+)")


async def load_squash_online_state(
    dsn: str,
    common: CommonOptions,
    app: MigrationApp | None,
    sch: str,
) -> tuple[frozenset[str], SquashModelContext | None]:
    """Fetch applied versioned revisions and PG-canonicalized desired snapshot for `squash`."""
    pool = await connect_pool(dsn, common)
    try:
        history = await migration_history(pool, schema=sch)
        applied_ver = frozenset(
            r.version
            for r in history
            if r.migration_status_type_id == int(MigrationStatusEnum.APPLIED)
            and r.migration_mode_type_id == int(MigrationModeEnum.VERSIONED)
        )
        if app is None or not app.tables:
            return applied_ver, None
        desired = snapshot_from_tables(
            *app.tables,
            schema=sch,
            schemas=app.schemas,
            roles=app.roles,
            grants=app.grants,
            extensions=app.extensions,
        )
        live = await introspect_schemas(pool, app.schemas, primary_schema=sch)
        canon = await canonicalize_snapshot_with_pg(
            pool, desired, installed_extensions=frozenset(live.extensions)
        )
        aligned = replace(
            canon,
            extensions=tuple(sorted(set(live.extensions) | set(canon.extensions))),
        )
        return applied_ver, SquashModelContext(desired_snapshot=aligned, schema=sch)
    finally:
        await pool.close()


async def fetch_applied_versions(dsn: str, common: CommonOptions, sch: str) -> list[str]:
    """Fetch applied migration versions from the live `_pgdm` ledger for `rebase`."""
    pool = await connect_pool(dsn, common)
    try:
        history = await migration_history(pool, schema=sch)
    finally:
        await pool.close()
    return [
        r.version for r in history if r.migration_status_type_id == int(MigrationStatusEnum.APPLIED)
    ]


async def connect_pool(dsn: str, common: CommonOptions, *, schema: str | None = None) -> Pool:
    """Connect a short-lived migration `Pool` matching CLI options."""
    pool_mode = PoolMode(common.pool_mode.strip().lower()) if common.pool_mode else PoolMode.DIRECT
    eff_search_path: str | tuple[str, ...] | None = (
        (schema, "public") if (schema and schema != "public") else schema
    )
    return await Pool.connect(
        dsn,
        max_size=2,
        search_path=eff_search_path,
        pool_mode=pool_mode,
        prepared_statements=common.prepared_statements,
    )


async def run_doctor_cmd(cmd: DoctorCmd, common: CommonOptions, dsn: str) -> int:
    """Execute `pgdorm doctor` with clean failure formatting for PG <18 or bad DSNs."""
    try:
        pool = await connect_pool(dsn, common)
    except (PostgresError, OSError, RuntimeError, ValueError) as exc:
        return _report_doctor_connect_error(exc, dsn, common.json_output)
    try:
        rep = await doctor(pool, write_probe=cmd.write_probe)
        if not common.json_output:
            emit(rep.format_text())
            return 0 if rep.ok else 1
        checks = [
            DoctorCheckItem(name=c.name, status=c.status.value, detail=c.detail) for c in rep.checks
        ]
        emit(
            format_doctor_report(
                ok=rep.ok,
                server_version=rep.server_version,
                server_version_num=rep.server_version_num,
                checks=checks,
                as_json=True,
            )
        )
        return 0 if rep.ok else 1
    finally:
        await pool.close()


def _report_doctor_connect_error(exc: Exception, dsn: str, as_json: bool) -> int:
    msg = str(exc)
    m = _PG_VER_RE.search(msg)
    if m is not None:
        major, minor = int(m.group(1)), int(m.group(2))
        emit(
            format_doctor_report(
                ok=False,
                server_version=f"{major}.{minor}",
                server_version_num=major * 10000 + minor,
                checks=[DoctorCheckItem(name="server_version", status="fail", detail=msg)],
                as_json=as_json,
            )
        )
        return 1
    detail = msg
    if "pgbouncer" in dsn.lower() and "PoolMode.TRANSACTION" not in detail:
        detail = f"{detail} (hint: pass pool_mode=PoolMode.TRANSACTION for PgBouncer)"
    emit(
        format_doctor_report(
            ok=False,
            server_version="unknown",
            server_version_num=0,
            checks=[DoctorCheckItem(name="connection", status="fail", detail=detail)],
            as_json=as_json,
        )
    )
    return 1


def _legacy_heads(source: str, legacy_records: Sequence[LegacyMigrationRecord]) -> list[str]:
    if source == "django":
        per_app: dict[str, str] = {}
        for rec in legacy_records:
            app_name = rec.legacy_id.split(".", 1)[0] if "." in rec.legacy_id else ""
            per_app[app_name] = rec.legacy_id
        return list(per_app.values())
    referenced = {
        p.strip()
        for r in legacy_records
        if r.parent_ids
        for p in r.parent_ids.split(",")
        if p.strip()
    }
    return [r.legacy_id for r in legacy_records if r.legacy_id not in referenced]


async def _handle_adopt(
    cmd: AdoptCmd, app: MigrationApp, pool: Pool, common: CommonOptions, prim: str
) -> int:
    has_al, has_dj = bool(cmd.from_alembic), bool(cmd.from_django)
    if has_al == has_dj:
        raise MigrationError("Specify exactly one of --from-alembic or --from-django")
    source = "alembic" if has_al else "django"
    ver_dir = cmd.from_alembic if isinstance(cmd.from_alembic, str) else None
    opts = AdoptOptions(
        versions_dir=ver_dir,
        version_table=cmd.version_table,
        version_table_schema=cmd.version_table_schema,
        ignore_tables=common.ignore_tables,
        title=cmd.title,
        render_initial=cmd.render_initial,
        out_dir=cmd.out_dir,
    )
    res = await app.adopt(pool, source=source, schema=prim, options=opts)
    vt_name = cmd.version_table or (
        "alembic_version" if source == "alembic" else "django_migrations"
    )
    vt_sch = cmd.version_table_schema or prim
    heads_out = _legacy_heads(source, res.legacy_records)
    if common.json_output:
        emit(
            json.dumps(
                {
                    "source": res.source,
                    "source_tool": res.source,
                    "version_table": vt_name,
                    "version_table_schema": vt_sch,
                    "baseline": format_record_dict(res.baseline_record),
                    "legacy_count": len(res.legacy_records),
                    "imported_count": len(res.legacy_records),
                    "heads": heads_out,
                    "rendered_path": res.rendered_path,
                    "rendered_initial": res.rendered_path,
                    "reminder": (
                        f"Add '{res.recommended_ignore_table}' to ignore_tables until dropped."
                    ),
                },
                indent=2,
            )
        )
        return 0
    lines = [
        f"Adopted {res.source} schema '{prim}' "
        f"({len(res.legacy_records)} legacy revision(s) imported).",
        f"Heads: {', '.join(heads_out)}",
        f"Tip: add '{res.recommended_ignore_table}' to ignore_tables until dropped.",
    ]
    if res.rendered_path:
        lines.append(f"Wrote initial migration: {res.rendered_path}")
    emit("\n".join(lines))
    return 0


async def _handle_status_or_drift(
    cmd: StatusCmd | DriftCmd,
    app: MigrationApp,
    pool: Pool,
    common: CommonOptions,
    prim: str,
) -> int:
    report = await app.check_drift(pool, schema=prim, ignore_tables=common.ignore_tables)
    if isinstance(cmd, DriftCmd):
        emit(format_drift(report, as_json=common.json_output))
        return 0 if report.in_sync else 2
    history = await app.history(pool, schema=prim)
    applied_recs = [
        r for r in history if r.migration_status_type_id == int(MigrationStatusEnum.APPLIED)
    ]
    latest = applied_recs[-1] if applied_recs else None
    applied_by_ver = {
        r.version: r
        for r in applied_recs
        if r.migration_mode_type_id == int(MigrationModeEnum.VERSIONED)
    }
    local_migs = app.resolve_migrations()
    checksum_mismatches = [
        m.version
        for m in local_migs
        if m.version in applied_by_ver and applied_by_ver[m.version].checksum != m.checksum
    ]
    pending_vers: list[str] = []
    try:
        dry = await app.plan_upgrade(pool, schema=prim)
        pending_vers = [m.migration.version for m in dry.migrations]
    except MigrationError:
        pending_vers = []
    if common.json_output:
        emit(
            json.dumps(
                {
                    "schema": prim,
                    "ledger_schema": PGDORM_SCHEMA,
                    "in_sync": report.in_sync,
                    "pending_ops": len(report.items),
                    "pending_migrations": pending_vers,
                    "checksum_mismatches": checksum_mismatches,
                    "latest_version": latest.version if latest else None,
                },
                indent=2,
            )
        )
    else:
        state = "clean" if report.in_sync else "drifted"
        ver = latest.version if latest else "none"
        emit(f"schema={prim} latest={ver} drift={state} pending_ops={len(report.items)}")
    return 2 if checksum_mismatches else 0


async def _handle_history(app: MigrationApp, pool: Pool, common: CommonOptions, prim: str) -> int:
    recs = await app.history(pool, schema=prim)
    adopted_rows = await adopted_history(pool, schema=prim)
    by_rec: dict[int, list[LegacyMigrationRecord]] = {}
    for row in adopted_rows:
        by_rec.setdefault(row.migration_record_id, []).append(row)
    emit(format_history(recs, adopted_by_rec=by_rec, as_json=common.json_output))
    return 0


def _build_policy(
    cmd: CliCommand, app: MigrationApp, common: CommonOptions, schemas: tuple[str, ...]
) -> MigrationPolicy:
    online_flag = (
        cmd.online if isinstance(cmd, (PlanCmd, RenderCmd, SyncCmd, UpgradeCmd)) else app.online
    )
    allow_dest = cmd.allow_destructive if isinstance(cmd, (SyncCmd, UpgradeCmd)) else False
    allow_brk = cmd.allow_breaking if isinstance(cmd, (SyncCmd, UpgradeCmd)) else False
    allow_drf = cmd.allow_drift if isinstance(cmd, SyncCmd) else False
    return MigrationPolicy(
        online=online_flag,
        allow_destructive=allow_dest,
        allow_breaking=allow_brk,
        allow_drift=allow_drf,
        schemas=schemas,
        ignore_tables=common.ignore_tables,
    )


async def dispatch_online_cmd(
    cmd: CliCommand,
    app: MigrationApp,
    pool: Pool,
    common: CommonOptions,
    prim: str,
    schemas: tuple[str, ...],
) -> int:
    """Dispatch an authenticated online CLI subcommand against a connected `pool`."""
    base_pol = _build_policy(cmd, app, common, schemas)
    if isinstance(cmd, (PlanCmd, RenderCmd, SyncCmd)):
        return await handle_plan_render_sync(cmd, app, pool, common, prim, base_pol)
    if isinstance(cmd, (StatusCmd, DriftCmd)):
        return await _handle_status_or_drift(cmd, app, pool, common, prim)
    if isinstance(cmd, BaselineCmd):
        rec = await app.baseline(
            pool, schema=prim, as_of=cmd.as_of, title=cmd.title, policy=base_pol
        )
        out = (
            json.dumps(format_record_dict(rec), indent=2)
            if common.json_output
            else f"Baselined {rec.slug}."
        )
        emit(out)
        return 0
    if isinstance(cmd, AdoptCmd):
        return await _handle_adopt(cmd, app, pool, common, prim)
    if isinstance(cmd, UpgradeCmd):
        return await handle_upgrade(cmd, app, pool, common, prim, base_pol)
    if isinstance(cmd, HistoryCmd):
        return await _handle_history(app, pool, common, prim)
    # coverage-boundary: closed online CLI command union
    raise MigrationError(f"Unsupported command: {type(cmd).__name__}")  # pragma: no cover


async def run_verify_cmd(
    cmd: VerifyCmd,
    common: CommonOptions,
    dsn: str,
    *,
    schema: str | None = None,
) -> int:
    """Execute `pgdorm migration verify --against <manifest>` via zero-execution Describe."""
    pool = await connect_pool(dsn, common, schema=schema)
    try:
        report = await verify_queries_against_pool(pool, cmd.against)
    finally:
        await pool.close()
    if common.json_output:
        emit(json.dumps(report.to_dict(), indent=2))
    else:
        emit(report.format_text())
    return 0 if report.ok else 2


__all__ = [
    "connect_pool",
    "dispatch_online_cmd",
    "fetch_applied_versions",
    "load_squash_online_state",
    "run_doctor_cmd",
    "run_verify_cmd",
    "write_migration_file",
]
