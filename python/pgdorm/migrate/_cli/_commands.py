"""CLI commands for forward-only `_pgdorm` migrations."""

import json
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import assert_never

from pgdorm.migrate._catalog import (
    PGDORM_SCHEMA,
    HistoryDivergenceError,
    JsonData,
    JsonDict,
    MigrationError,
    SchemaSnapshot,
)
from pgdorm.migrate._cli._format import (
    format_drift,
    format_history,
    format_plan,
)
from pgdorm.migrate._cli._types import (
    AppCmd,
    AppContext,
    BaselineCmd,
    CmdResult,
    DriftCmd,
    HistoryCmd,
    InitCmd,
    NewCmd,
    PlanCmd,
    RenderCmd,
    StatusCmd,
    SyncCmd,
    UpgradeCmd,
)
from pgdorm.migrate._exec import (
    MigrationMode,
    MigrationPolicy,
    MigrationRecord,
    MigrationStatus,
    baseline_schema,
    check_drift,
    migration_history,
    plan_migration,
    sync_schema,
    upgrade_schema,
)
from pgdorm.migrate._plan import (
    AddColumn,
    CreateTable,
    DropColumn,
    DropTable,
    Migration,
    MigrationOp,
    MigrationPlan,
    RenameColumn,
    RenameTable,
    compile_plan,
    compute_checksum,
    discover_migrations,
    new_migration_version,
    render_python_migration,
)


def _fmt_out(as_json: bool, payload: JsonData, text: str) -> str:
    return json.dumps(payload, indent=2) if as_json else text


def _split_rename(spec: str, *, flag: str, expected: str) -> tuple[str, str]:
    lhs, sep, rhs = spec.partition("=")
    if not sep or not lhs or not rhs:
        raise ValueError(f"Invalid {flag} {spec!r}: expected {expected!r}")
    return lhs, rhs


def _parse_col_rename(spec: str) -> tuple[str, str, str]:
    lhs, new_col = _split_rename(spec, flag="--rename", expected="table.old_col=new_col")
    table, dot, old_col = lhs.partition(".")
    if not dot or not table or not old_col:
        raise ValueError(f"Invalid --rename {spec!r}: expected 'table.old_col=new_col'")
    return table, old_col, new_col


def _replace_pair(
    ops: list[MigrationOp],
    is_drop: Callable[[MigrationOp], bool],
    is_add: Callable[[MigrationOp], bool],
    replacement: MigrationOp,
) -> list[MigrationOp]:
    drop_idx = next((i for i, op in enumerate(ops) if is_drop(op)), None)
    add_idx = next((i for i, op in enumerate(ops) if is_add(op)), None)
    if drop_idx is None or add_idx is None:
        return ops
    return [op for i, op in enumerate(ops) if i not in {drop_idx, add_idx}] + [replacement]


def apply_rename_overrides(
    ops: Sequence[MigrationOp],
    *,
    renames: Sequence[str] = (),
    rename_tables: Sequence[str] = (),
) -> tuple[MigrationOp, ...]:
    """Replace matching Drop+Add pairs with explicit RenameColumn / RenameTable ops."""
    if not renames and not rename_tables:
        return tuple(ops)

    col_specs = [_parse_col_rename(r) for r in renames]
    tbl_specs = [
        _split_rename(r, flag="--rename-table", expected="old_table=new_table")
        for r in rename_tables
    ]
    result = list(ops)
    for table, old_col, new_col in col_specs:
        result = _replace_pair(
            result,
            lambda op, t=table, c=old_col: (
                isinstance(op, DropColumn) and op.table == t and op.column == c
            ),
            lambda op, t=table, c=new_col: (
                isinstance(op, AddColumn) and op.table == t and op.column.name == c
            ),
            RenameColumn(table=table, old_name=old_col, new_name=new_col),
        )
    for old_t, new_t in tbl_specs:
        result = _replace_pair(
            result,
            lambda op, t=old_t: isinstance(op, DropTable) and op.table == t,
            lambda op, t=new_t: isinstance(op, CreateTable) and op.table.name == t,
            RenameTable(old_name=old_t, new_name=new_t),
        )
    return tuple(result)


_TYPE_FAMILY_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"smallint", "integer", "bigint", "numeric", "real", "double precision"}),
    frozenset({"text", "character varying", "character"}),
    frozenset({"timestamp without time zone", "timestamp with time zone", "date"}),
)


def _type_compat_rank(old_type: str | None, new_type: str) -> int | None:
    if old_type is None:
        return 0
    old_base = old_type.strip().lower().split("(", 1)[0].strip()  # pragma: no cover
    new_base = new_type.strip().lower().split("(", 1)[0].strip()  # pragma: no cover
    if old_base == new_base:  # pragma: no cover
        return 0
    if any(old_base in fam and new_base in fam for fam in _TYPE_FAMILY_GROUPS):  # pragma: no cover
        return 1
    return None  # pragma: no cover


def _collect_table_rename_hints(
    table: str,
    old_cols: Sequence[str],
    new_cols: Sequence[tuple[str, str]],
    current: SchemaSnapshot | None,
) -> list[tuple[int, str, str, str]]:
    cur_tbl = current.tables.get(table) if current is not None else None
    cur_cols = cur_tbl.column_map() if cur_tbl is not None else {}
    out: list[tuple[int, str, str, str]] = []
    for old_col in old_cols:
        old_ty = cur_cols[old_col].pg_type if old_col in cur_cols else None
        for new_col, new_ty in new_cols:
            if (rank := _type_compat_rank(old_ty, new_ty)) is not None:  # pragma: no branch
                out.append((rank, table, old_col, new_col))
    return out


def format_rename_hints(
    ops: Sequence[MigrationOp], *, current: SchemaSnapshot | None = None
) -> str:
    dropped: dict[str, list[str]] = {}
    added: dict[str, list[tuple[str, str]]] = {}
    for op in ops:
        if isinstance(op, DropColumn):
            dropped.setdefault(op.table, []).append(op.column)
        elif isinstance(op, AddColumn):
            added.setdefault(op.table, []).append((op.column.name, op.column.pg_type))
    ranked: list[tuple[int, str, str, str]] = []
    for table, old_cols in sorted(dropped.items()):
        ranked.extend(_collect_table_rename_hints(table, old_cols, added.get(table, ()), current))
    if not ranked:
        return ""
    ranked.sort()
    lines = ["", "Potential renames detected (pass --rename to preserve data):"]
    lines.extend(f"  - {t}.{o} -> {t}.{n} (try: --rename {t}.{o}={n})" for _, t, o, n in ranked)
    return "\n".join(lines)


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
    rendered = render_python_migration(plan, var_name=cmd.var_name)
    return write_migration_file(
        cmd.out_dir, plan.slug, rendered, ext=".py", suffix=format_rename_hints(plan.ops)
    )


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
            "    region_id: Col[int] = pg.pk()\n"
            "    code: Col[str] = pg.col(unique=True)\n"
            "    name: Col[str]\n\n\n"
            'class Dormitory(pg.Table, schema="public"):\n'
            "    dormitory_id: Col[int] = pg.pk()\n"
            "    region_id: Col[int | None] = pg.fk(\n"
            "        Region, on_delete=pg.enums.OnDelete.SET_NULL, default=None\n"
            "    )\n"
            "    code: Col[str] = pg.col(unique=True)\n"
            "    name: Col[str]\n"
            "    opened_on: Col[date]\n\n\n"
            "SCHEMA = pg.Registry(Region, Dormitory)\n"
        ),
        f"{pkg}/db.py": (
            f"import pgdorm.migrate as pgm\nfrom {pkg}.models import SCHEMA\n\n"
            "APP = pgm.MigrationApp(\n    SCHEMA,\n"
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
    summary: JsonDict = {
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


def _has_migration_files(directory: Path) -> bool:
    return directory.is_dir() and any(not p.name.startswith("_") for p in directory.glob("*.py"))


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
    summary: JsonDict = {"version": rec.version, "title": rec.title, "slug": rec.slug}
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
        case RenderCmd():
            res = await _cmd_render(ctx, cmd)
        case _:
            assert_never(cmd)
    return res
