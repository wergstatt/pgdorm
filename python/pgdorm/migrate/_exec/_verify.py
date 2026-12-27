"""Schema introspection wrappers, drift checking, role extraction, and dry-run planning."""

from collections.abc import Iterable, Sequence
from dataclasses import replace

from pgdorm.migrate._catalog import (
    CrossBoundaryFk,
    DriftReport,
    HasExtensionsProto,
    HasGrantsProto,
    HasRolesProto,
    HasSearchPathProto,
    HasTablesProto,
    MigrationError,
    MigrationPlan,
    SchemaSnapshot,
    TableSnapshot,
    canonicalize_snapshot_with_pg,
    find_live_cross_boundary_fks,
    introspect_schemas,
    introspect_schemas_with_fks,
    snapshot_from_tables,
)
from pgdorm.migrate._exec._batch import _group_steps
from pgdorm.migrate._exec._ledger import (
    MigrationRecord,
    latest_applied,
    lookup_recorded_snapshot,
    migration_history,
)
from pgdorm.migrate._exec._policy import (
    MigrationPolicy,
    MigrationTablesArg,
    PlannedMigrationUpgrade,
    UpgradeDryRunPlan,
    UpgradeStepGroup,
    infer_target_schema,
    resolve_managed_schemas,
    resolve_target,
    roles_from_ops,
)
from pgdorm.migrate._plan import (
    AddForeignKey,
    CreateTable,
    Migration,
    compile_plan,
    detect_drift,
    diff_snapshots,
    verify_migration_chain,
)
from pgdorm.migrate.enums import MigrationModeEnum, MigrationStatusEnum
from pgdorm.model import AnyTable, Extension, Grant, Role, Table, TableInfo, TypeTable
from pgdorm.runtime import Pool, ReadPool

__all__ = [
    "check_drift",
    "enforce_closed_world_fks",
    "introspect_schema",
    "plan_migration",
    "plan_upgrade",
    "roles_from_ops",
]


def _unpack_tables_arg(
    raw: object,
) -> tuple[
    tuple[AnyTable, ...],
    tuple[Role, ...],
    tuple[Grant, ...],
    tuple[Extension | str, ...],
]:
    if isinstance(raw, HasTablesProto) and not isinstance(raw, type):
        return (
            tuple(
                t for t in raw.tables if isinstance(t, type) and issubclass(t, (Table, TypeTable))
            ),
            tuple(raw.roles) if isinstance(raw, HasRolesProto) else (),
            tuple(raw.grants) if isinstance(raw, HasGrantsProto) else (),
            tuple(raw.extensions) if isinstance(raw, HasExtensionsProto) else (),
        )
    if isinstance(raw, type) and issubclass(raw, (Table, TypeTable)):
        return ((raw,), (), (), ())
    if isinstance(raw, Iterable):
        return (
            tuple(t for t in raw if isinstance(t, type) and issubclass(t, (Table, TypeTable))),
            (),
            (),
            (),
        )
    return ((), (), (), ())


def _pool_search_path(pool: object) -> str | None:
    return pool.search_path if isinstance(pool, HasSearchPathProto) else None


def _first_schema(raw: str) -> str:
    return raw.split(",", 1)[0].strip()


async def introspect_schema(
    pool: ReadPool,
    schema: str | None = None,
    *,
    schemas: Sequence[str] | None = None,
    ignore_tables: frozenset[str] = frozenset(),
    type_tables: Sequence[type] = (),
    tracked_roles: frozenset[str] = frozenset(),
    roles: Sequence[Role | str] = (),
) -> SchemaSnapshot:
    """Introspect one or more PostgreSQL schemas into a `SchemaSnapshot`."""
    prim = _first_schema(str(schema or _pool_search_path(pool) or "public"))
    target_schemas = tuple(schemas) if schemas else (prim,)
    return await introspect_schemas(
        pool,
        target_schemas,
        primary_schema=str(prim),
        ignore_tables=ignore_tables,
        type_tables=type_tables,
        tracked_roles=tracked_roles,
        roles=roles,
    )


def _align_recorded_type_seeds(recorded: SchemaSnapshot, desired: SchemaSnapshot) -> SchemaSnapshot:
    updated: dict[str, TableSnapshot] = {
        key: replace(r_tbl, type_seeds=d_tbl.type_seeds)
        if (d_tbl := desired.tables.get(key)) is not None
        and not r_tbl.type_seeds
        and d_tbl.type_seeds
        else r_tbl
        for key, r_tbl in recorded.tables.items()
    }
    return replace(recorded, tables=updated)


async def check_drift(
    pool: ReadPool,
    *,
    tables: MigrationTablesArg = (),
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    ignore_tables: frozenset[str] = frozenset(),
) -> DriftReport:
    """Compare live PostgreSQL schema against target ORM models (or latest baseline)."""
    target = resolve_target(tables, schema=schema, schemas=schemas, ignore_tables=ignore_tables)
    tbls, roles, grants, exts = _unpack_tables_arg(target.tables)
    prim = _first_schema(
        infer_target_schema(target.schema or _pool_search_path(pool), tbls, default="public")
    )
    managed_schemas = resolve_managed_schemas(prim, tbls, schemas=target.schemas)
    desired = snapshot_from_tables(
        *tbls, schema=prim, schemas=managed_schemas, roles=roles, grants=grants, extensions=exts
    )
    applied = await latest_applied(pool, schema=prim)
    if not tbls and not target.schemas and applied is not None and applied.managed_schemas:
        managed_schemas = tuple(applied.managed_schemas)
        desired = snapshot_from_tables(
            *tbls, schema=prim, schemas=managed_schemas, roles=roles, grants=grants, extensions=exts
        )
    tracked = frozenset(r.name for r in desired.roles)
    type_tbls = tuple(t for t in tbls if (m := TableInfo.try_of(t)) is not None and m.is_type_table)
    live = await introspect_schemas(
        pool,
        managed_schemas,
        primary_schema=prim,
        ignore_tables=target.ignore_tables,
        type_tables=type_tbls,
        tracked_roles=tracked,
    )
    live_hash = live.canonical_hash()
    seed_mismatch = any(
        d_tbl.type_seeds
        and (
            (l_tbl := live.tables.get(k)) is None
            or tuple(sorted(l_tbl.type_seeds)) != tuple(sorted(d_tbl.type_seeds))
        )
        for k, d_tbl in desired.tables.items()
    )
    if (
        applied is not None
        and applied.after_snapshot_hash == live_hash
        and live_hash is not None
        and not live.invalid_indexes
        and not live.unvalidated_constraints
        and not seed_mismatch
    ):
        return DriftReport(
            schema=prim,
            items=(),
            has_baseline=True,
            recorded_hash=applied.after_snapshot_hash,
            live_hash=live_hash,
        )
    recorded_snap = (
        lookup_recorded_snapshot(applied.after_snapshot_hash) if applied is not None else None
    )
    if recorded_snap is not None and not seed_mismatch:
        report = detect_drift(_align_recorded_type_seeds(recorded_snap, desired), live)
    else:
        canon_desired = await canonicalize_snapshot_with_pg(pool, desired)
        report = detect_drift(desired, live, canonical_recorded=canon_desired)
    return DriftReport(
        schema=report.schema,
        items=report.items,
        has_baseline=applied is not None,
        invalid_indexes=report.invalid_indexes,
        unvalidated_constraints=report.unvalidated_constraints,
        recorded_hash=(
            applied.after_snapshot_hash
            if applied is not None and applied.after_snapshot_hash is not None
            else report.recorded_hash
        ),
        live_hash=live_hash,
    )


def _record_fk_violation(
    violations: list[str],
    seen: set[tuple[str, str, str, str, str]],
    entry: tuple[str, str, str, str, str, str],
) -> None:
    tag, src_schema, src_table, fk_name, ref_schema, ref_table = entry
    key = (tag, src_schema, src_table, ref_schema, ref_table)
    if key not in seen:
        seen.add(key)
        violations.append(
            f"{tag} FK '{fk_name}' on {src_schema}.{src_table} -> {ref_schema}.{ref_table}"
        )


def _collect_table_fk_violations(
    tbl: TableSnapshot,
    managed_set: set[str],
    primary_schema: str,
    violations: list[str],
    seen: set[tuple[str, str, str, str, str]],
) -> None:
    s_sch = tbl.schema or primary_schema
    for fk in tbl.foreign_keys:
        r_sch = fk.ref_schema or primary_schema
        if r_sch not in managed_set:
            _record_fk_violation(
                violations,
                seen,
                ("OUTWARD", s_sch, tbl.name, fk.name, r_sch, fk.ref_table),
            )


def _collect_op_fk_violations(
    ops: Sequence[object],
    managed_set: set[str],
    primary_schema: str,
    violations: list[str],
    seen: set[tuple[str, str, str, str, str]],
) -> None:
    for op in ops:
        if isinstance(op, CreateTable):
            _collect_table_fk_violations(op.table, managed_set, primary_schema, violations, seen)
        elif isinstance(op, AddForeignKey):
            fk = op.fk
            r_sch = fk.ref_schema or primary_schema
            if r_sch not in managed_set:
                s_sch, s_tbl = (
                    op.table.split(".", 1) if "." in op.table else (primary_schema, op.table)
                )
                _record_fk_violation(
                    violations,
                    seen,
                    ("OUTWARD", s_sch, s_tbl, fk.name, r_sch, fk.ref_table),
                )


async def enforce_closed_world_fks(
    pool: ReadPool,
    managed_schemas: Sequence[str],
    *,
    desired: SchemaSnapshot | None = None,
    ops: Sequence[object] = (),
    primary_schema: str = "public",
    check_live: bool = True,
    prefetched_live_fks: Sequence[CrossBoundaryFk] | None = None,
) -> None:
    """Reject OUTWARD and INWARD foreign keys crossing the managed schema boundary."""
    managed_set = set(managed_schemas)
    violations: list[str] = []
    seen: set[tuple[str, str, str, str, str]] = set()
    if desired is not None:
        for tbl in desired.tables.values():
            _collect_table_fk_violations(tbl, managed_set, primary_schema, violations, seen)
    _collect_op_fk_violations(ops, managed_set, primary_schema, violations, seen)
    if check_live:
        live_fks = (
            prefetched_live_fks
            if prefetched_live_fks is not None
            else await find_live_cross_boundary_fks(pool, managed_schemas)
        )
        for cfk in live_fks:
            _record_fk_violation(
                violations,
                seen,
                (
                    cfk.direction.upper(),
                    cfk.source_schema,
                    cfk.source_table,
                    cfk.constraint_name,
                    cfk.target_schema,
                    cfk.target_table,
                ),
            )
    if violations:
        raise MigrationError(
            f"Closed-world FK boundary violation across managed schemas {tuple(managed_schemas)}: "
            + "; ".join(violations)
        )


async def _plan_migration_core(
    pool: Pool,
    tables: object,
    *,
    schema: str | None,
    title: str,
    policy: MigrationPolicy,
) -> tuple[MigrationPlan, SchemaSnapshot]:
    tbls, roles, grants, exts = _unpack_tables_arg(tables)
    prim = _first_schema(
        infer_target_schema(schema or _pool_search_path(pool), tbls, schemas=policy.schemas)
    )
    managed = resolve_managed_schemas(prim, tbls, schemas=policy.schemas)
    desired = snapshot_from_tables(
        *tbls, schema=prim, schemas=managed, roles=roles, grants=grants, extensions=exts
    )
    await enforce_closed_world_fks(
        pool, managed, desired=desired, primary_schema=prim, check_live=False
    )
    tracked = frozenset(r.name for r in desired.roles)
    type_tbls = tuple(t for t in tbls if (m := TableInfo.try_of(t)) is not None and m.is_type_table)
    live, live_cfks = await introspect_schemas_with_fks(
        pool,
        managed,
        primary_schema=prim,
        ignore_tables=policy.ignore_tables,
        type_tables=type_tbls,
        tracked_roles=tracked,
    )
    if live.tables:
        await enforce_closed_world_fks(
            pool,
            managed,
            desired=desired,
            primary_schema=prim,
            check_live=True,
            prefetched_live_fks=live_cfks,
        )
    canon_desired = await canonicalize_snapshot_with_pg(
        pool, desired, installed_extensions=frozenset(live.extensions)
    )
    ops = diff_snapshots(live, desired, canonical_desired=canon_desired)
    aligned_target = replace(
        canon_desired,
        extensions=tuple(sorted(set(live.extensions) | set(canon_desired.extensions))),
    )
    plan = compile_plan(
        ops,
        schema=prim,
        title=title,
        online=policy.online,
        current_snapshot=live,
        target_snapshot=aligned_target,
        schemas=managed,
    )
    return plan, live


async def plan_migration(
    pool: Pool,
    tables: MigrationTablesArg = (),
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    title: str = "plan",
    online: bool | None = None,
    ignore_tables: frozenset[str] = frozenset(),
    policy: MigrationPolicy | None = None,
) -> MigrationPlan:
    """Compute a dry-run `MigrationPlan` from live PostgreSQL state to `tables`."""
    pol = policy or MigrationPolicy()
    eff_pol = replace(
        pol,
        online=pol.online if online is None else online,
        ignore_tables=pol.ignore_tables | frozenset(ignore_tables),
        schemas=tuple(schemas) if schemas is not None else pol.schemas,
    )
    plan, _ = await _plan_migration_core(pool, tables, schema=schema, title=title, policy=eff_pol)
    return plan


def _applied_versioned_cutoff(
    history: Sequence[MigrationRecord],
) -> tuple[set[str], str]:
    applied_vers: set[str] = set()
    cutoff_ver = ""
    tracked_modes = (int(MigrationModeEnum.VERSIONED), int(MigrationModeEnum.BASELINE))
    for rec in history:
        if (
            rec.migration_status_type_id == int(MigrationStatusEnum.APPLIED)
            and rec.migration_mode_type_id in tracked_modes
        ):
            applied_vers.add(rec.version)
            cutoff_ver = max(cutoff_ver, rec.version)
    return applied_vers, cutoff_ver


async def plan_upgrade(
    pool: ReadPool,
    migrations: Sequence[Migration],
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    tables: MigrationTablesArg = (),
    to: str | None = None,
    policy: MigrationPolicy | None = None,
) -> UpgradeDryRunPlan:
    """Preview pending versioned migrations read-only as an `UpgradeDryRunPlan`."""
    del schemas
    pol = policy or MigrationPolicy()
    verify_migration_chain(migrations)
    tbls, _, _, _ = _unpack_tables_arg(tables)
    prim = _first_schema(infer_target_schema(schema or _pool_search_path(pool), tbls))
    if to is not None and to not in {m.version for m in migrations}:
        raise MigrationError(f"Unknown target migration version {to!r}")
    history = await migration_history(pool, schema=prim)
    applied_vers, cutoff_ver = _applied_versioned_cutoff(history)
    pending: list[PlannedMigrationUpgrade] = []
    for mig in migrations:
        if to is not None and mig.version > to:
            break
        if mig.version in applied_vers or (cutoff_ver and mig.version <= cutoff_ver):
            continue
        plan = compile_plan(
            mig.ops, schema=prim, version=mig.version, title=mig.title, online=pol.online
        )
        groups = tuple(
            UpgradeStepGroup(steps=tuple(s for _, s in grp), transactional=is_tx)
            for is_tx, grp in _group_steps(plan.steps)
        )
        pending.append(PlannedMigrationUpgrade(migration=mig, plan=plan, groups=groups))
    return UpgradeDryRunPlan(schema=prim, migrations=tuple(pending))
