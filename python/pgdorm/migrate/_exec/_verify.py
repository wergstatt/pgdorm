"""Schema introspection wrappers, drift checking, role extraction, and dry-run planning."""

import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace

from pgdorm._compat import frozendict
from pgdorm.migrate._catalog import (
    PGDORM_SCHEMA,
    CrossBoundaryFk,
    DriftItem,
    DriftReport,
    GrantSnapshot,
    HasExtensionsProto,
    HasGrantsProto,
    HasRoleGrantsProto,
    HasRolesProto,
    HasSchemaAttr,
    HasSearchPathProto,
    HasTablesProto,
    HasTargetTableAttr,
    MigrationError,
    MigrationPlan,
    Pass1Catalog,
    PlanOp,
    SchemaSnapshot,
    TableSnapshot,
    canonicalize_snapshot_with_pg,
    canonicalize_snapshot_with_pg_report,
    enqueue_pass1_catalog,
    expand_privileges,
    find_live_cross_boundary_fks,
    finish_introspect_pass2,
    introspect_schemas,
    snapshot_from_tables,
)
from pgdorm.migrate._exec._batch import _group_steps, _hoist_transactional_before_cic
from pgdorm.migrate._exec._ledger import (
    _BOOTSTRAPPED_POOLS,
    _OUTDATED_LEDGER_SQLSTATE,
    MigrationLease,
    _is_missing_ledger_error,
    _pool_token,
    _raise_if_active_running,
    latest_by_status_query,
    maybe_cancel_reclaimed,
    unpack_latest_by_status,
)
from pgdorm.migrate._exec._ledger_models import MigrationRecord, MigrationStatusType
from pgdorm.migrate._exec._ledger_queries import (
    latest_applied,
    maybe_upgrade_ledger_on_42703,
    migration_history,
    reclaim_and_fetch_latest,
    status_record_query,
)
from pgdorm.migrate._exec._policy import (
    MigrationPolicy,
    MigrationTablesArg,
    PlannedMigrationUpgrade,
    UpgradeDryRunPlan,
    UpgradeStepGroup,
    active_roles_from_migrations,
    check_replaces_state,
    infer_target_schema,
    read_only_ignore_tables,
    resolve_managed_schemas,
    resolve_target,
)
from pgdorm.migrate._plan import (
    AddForeignKey,
    CreateTable,
    Migration,
    compile_migration,
    compile_plan,
    diff_snapshots,
    diff_snapshots_with_renames,
    verify_migration_chain,
    verify_ops_reach_target,
)
from pgdorm.migrate.enums import GrantTargetKind, MigrationModeEnum, MigrationStatusEnum, Privilege
from pgdorm.model import (
    AnyTable,
    Extension,
    Grant,
    Role,
    SchemaLintError,
    Table,
    TableInfo,
    TypeTable,
)
from pgdorm.runtime import Pool, PostgresError, ReadPool, sqlstate_of


def _table_types(items: Iterable[object]) -> tuple[AnyTable, ...]:
    return tuple(t for t in items if isinstance(t, type) and issubclass(t, (Table, TypeTable)))


def _unpack_tables_arg(
    raw: object,
) -> tuple[
    tuple[AnyTable, ...],
    Mapping[Role, tuple[Grant, ...]],
    tuple[Grant, ...],
    tuple[Extension | str, ...],
]:
    if isinstance(raw, HasTablesProto) and not isinstance(raw, type):
        if isinstance(raw, HasRoleGrantsProto):
            role_grants: Mapping[Role, tuple[Grant, ...]] = frozendict(raw.role_grants)
        elif isinstance(raw, HasRolesProto):
            role_grants = frozendict(dict.fromkeys(raw.roles, ()))
        else:
            role_grants = frozendict()
        return (
            _table_types(raw.tables),
            role_grants,
            tuple(raw.grants) if isinstance(raw, HasGrantsProto) else (),
            tuple(raw.extensions) if isinstance(raw, HasExtensionsProto) else (),
        )
    if isinstance(raw, type) and issubclass(raw, (Table, TypeTable)):
        return ((raw,), frozendict(), (), ())
    if isinstance(raw, Iterable):
        return (_table_types(raw), frozendict(), (), ())
    return ((), frozendict(), (), ())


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


def _resolve_applied_prev_roles(
    applied: MigrationRecord, migrations: Sequence[Migration]
) -> frozenset[str]:
    if applied.managed_roles is not None:
        return frozenset(applied.managed_roles)
    return active_roles_from_migrations(migrations, through_version=applied.version)


def _plan_tracked_roles(
    latest: MigrationRecord | None,
    desired_roles: frozenset[str],
    migrations: Sequence[Migration],
) -> frozenset[str]:
    if latest is not None and (latest.managed_roles is not None or migrations):
        return _resolve_applied_prev_roles(latest, migrations)
    return desired_roles


def _has_role_privileges_or_members(live: SchemaSnapshot, roles: frozenset[str]) -> bool:
    return any(
        (r.name in roles and bool(r.members)) or any(m in roles for m in r.members)
        for r in live.roles
    ) or any(g.role in roles for g in live.grants)


def _strip_removed_roles(snap: SchemaSnapshot, removed: frozenset[str]) -> SchemaSnapshot:
    if not removed:
        return snap
    kept_roles = tuple(
        replace(r, members=tuple(m for m in r.members if m not in removed))
        for r in snap.roles
        if r.name not in removed
    )
    kept_grants = tuple(g for g in snap.grants if g.role not in removed)
    return replace(snap, roles=kept_roles, grants=kept_grants)


def _with_extra_new_role_grants(
    live_base: SchemaSnapshot,
    live_raw: SchemaSnapshot,
    desired: SchemaSnapshot,
    newly_declared: frozenset[str],
) -> SchemaSnapshot:
    if not newly_declared:
        return live_base
    des_privs: dict[
        tuple[str, GrantTargetKind, str, str | None, tuple[str, ...]], set[Privilege]
    ] = {}
    for g in desired.grants:
        if g.role in newly_declared:
            key = (g.role, g.target_kind, g.schema, g.table, g.columns)
            des_privs.setdefault(key, set()).update(expand_privileges(g.target_kind, g.privileges))
    extras: list[GrantSnapshot] = []
    for g in live_raw.grants:
        if g.role not in newly_declared:
            continue
        key = (g.role, g.target_kind, g.schema, g.table, g.columns)
        extra_privs = tuple(
            sorted(
                expand_privileges(g.target_kind, g.privileges) - des_privs.get(key, set()),
                key=lambda p: p.value,
            )
        )
        if extra_privs:
            extras.append(replace(g, privileges=extra_privs))
    return replace(live_base, grants=(*live_base.grants, *extras)) if extras else live_base


def _ambiguous_table_names(live: SchemaSnapshot, desired: SchemaSnapshot) -> set[str]:
    bare_schemas: dict[str, set[str]] = {}
    for snap in (live, desired):
        for k, t in snap.tables.items():
            sch = t.schema or (k.split(".", 1)[0] if "." in k else snap.schema)
            bare_schemas.setdefault(t.name, set()).add(sch)
    return {name for name, schs in bare_schemas.items() if len(schs) > 1}


def _op_drift_table_label(op: object, ambiguous_names: set[str]) -> str:
    raw_tbl = op.target_table if isinstance(op, HasTargetTableAttr) else None
    if not isinstance(raw_tbl, str) or not raw_tbl:
        return ""
    bare = raw_tbl.split(".", 1)[-1]
    return raw_tbl if bare in ambiguous_names else bare


def _summarize_drift_op(op: PlanOp, default_schema: str) -> str:
    """Format a concise human-readable drift summary instead of raw dataclass `repr(op)`."""
    plan = compile_plan((op,), schema=default_schema)
    if plan.steps:
        descs = [s.description for s in plan.steps if s.description]
        if descs:
            return "; ".join(descs)
    return repr(op)


def _plan_ops_to_drift_items(
    ops: Sequence[PlanOp],
    *,
    live: SchemaSnapshot,
    desired: SchemaSnapshot,
) -> tuple[DriftItem, ...]:
    if not ops:
        return ()
    ambiguous = _ambiguous_table_names(live, desired)
    items: list[DriftItem] = []
    for op in ops:
        op_sch = op.schema if isinstance(op, HasSchemaAttr) and isinstance(op.schema, str) else None
        items.append(
            DriftItem(
                kind=op.op_kind,
                table=_op_drift_table_label(op, ambiguous),
                detail=_summarize_drift_op(op, desired.schema),
                schema=op_sch,
            )
        )
    return tuple(items)


def _out_of_band_drift_items(
    applied: MigrationRecord | None,
    *,
    live_hash: str,
    prim: str,
) -> tuple[DriftItem, ...]:
    if applied is None:
        return ()
    if applied.snapshot_verified is False:
        return (
            DriftItem(
                kind="schema_hash_unverified",
                table="",
                detail=(
                    f"Migration '{applied.version}' was applied with an unverified schema hash "
                    f"(live={live_hash[:12]}). Run 'pgdorm migration upgrade --accept-schema "
                    f"{applied.version}' after reviewing differences."
                ),
                schema=prim,
            ),
        )
    if applied.after_snapshot_hash is None or applied.after_snapshot_hash == live_hash:
        return ()
    return (
        DriftItem(
            kind="schema_hash_mismatch",
            table="",
            detail=(
                f"Live schema '{prim}' changed since the last applied migration "
                f"'{applied.version}' (recorded {applied.after_snapshot_hash[:12]}, "
                f"live {live_hash[:12]})"
            ),
            schema=prim,
        ),
    )


async def _compute_pending_drift(
    pool: ReadPool,
    *,
    live_for_diff: SchemaSnapshot,
    live_extensions: tuple[str, ...],
    desired: SchemaSnapshot,
    prim: str,
) -> tuple[DriftItem, ...]:
    try:
        canon_desired = await canonicalize_snapshot_with_pg(
            pool,
            desired,
            installed_extensions=frozenset(live_extensions),
            existing_tables=frozenset(live_for_diff.tables),
        )
        ops = diff_snapshots(live_for_diff, desired, canonical_desired=canon_desired)
    except (MigrationError, SchemaLintError) as exc:
        return (DriftItem(kind="unmigratable", table="", detail=str(exc), schema=prim),)
    return _plan_ops_to_drift_items(ops, live=live_for_diff, desired=desired)


async def _check_drift_core(
    pool: ReadPool,
    *,
    tables: MigrationTablesArg = (),
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    ignore_tables: frozenset[str] = frozenset(),
    migrations: Sequence[Migration] = (),
) -> DriftReport:
    target = resolve_target(tables, schema=schema, schemas=schemas, ignore_tables=ignore_tables)
    tbls, roles, grants, exts = _unpack_tables_arg(target.tables)
    has_models = bool(tbls or roles or grants or exts)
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
    desired_roles = frozenset(r.name for r in desired.roles)
    prev_tracked = _plan_tracked_roles(applied, desired_roles, migrations)
    newly_declared = desired_roles - prev_tracked
    tracked = prev_tracked | desired_roles
    type_tbls = tuple(t for t in tbls if (m := TableInfo.try_of(t)) is not None and m.is_type_table)
    ro_ignore = read_only_ignore_tables(tbls, primary_schema=prim)
    live_raw = await introspect_schemas(
        pool,
        managed_schemas,
        primary_schema=prim,
        ignore_tables=target.ignore_tables | ro_ignore,
        type_tables=type_tbls,
        tracked_roles=tracked,
    )
    live = _strip_removed_roles(live_raw, newly_declared)
    live_hash = live.canonical_hash()
    out_of_band_items = _out_of_band_drift_items(applied, live_hash=live_hash, prim=prim)
    pending_items: tuple[DriftItem, ...] = ()
    if has_models:
        live_for_diff = _with_extra_new_role_grants(live, live_raw, desired, newly_declared)
        pending_items = await _compute_pending_drift(
            pool,
            live_for_diff=live_for_diff,
            live_extensions=live.extensions,
            desired=desired,
            prim=prim,
        )
    if out_of_band_items:
        report_items = (*out_of_band_items, *pending_items)
        report_pending: tuple[DriftItem, ...] = ()
    else:
        report_items = ()
        report_pending = pending_items
    return DriftReport(
        schema=prim,
        items=report_items,
        pending=report_pending,
        has_baseline=applied is not None,
        invalid_indexes=live.invalid_indexes,
        unvalidated_constraints=live.unvalidated_constraints,
        recorded_hash=applied.after_snapshot_hash if applied is not None else None,
        live_hash=live_hash,
    )


async def check_drift(
    pool: ReadPool,
    *,
    tables: MigrationTablesArg = (),
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    ignore_tables: frozenset[str] = frozenset(),
) -> DriftReport:
    """Compare live PostgreSQL schema against target ORM models (or latest baseline)."""
    return await _check_drift_core(
        pool, tables=tables, schema=schema, schemas=schemas, ignore_tables=ignore_tables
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
                violations, seen, ("OUTWARD", s_sch, tbl.name, fk.name, r_sch, fk.ref_table)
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
                    violations, seen, ("OUTWARD", s_sch, s_tbl, fk.name, r_sch, fk.ref_table)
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
            entry = (
                cfk.direction.upper(),
                cfk.source_schema,
                cfk.source_table,
                cfk.constraint_name,
                cfk.target_schema,
                cfk.target_table,
            )
            _record_fk_violation(violations, seen, entry)
    if violations:
        raise MigrationError(
            f"Closed-world FK boundary violation across managed schemas {tuple(managed_schemas)}: "
            + "; ".join(violations)
        )


async def _exec_pass1_warm_once(
    pool: Pool,
    schemas: tuple[str, ...],
    prim: str,
    *,
    for_sync: bool,
) -> tuple[Pass1Catalog, MigrationRecord | None, MigrationRecord | None]:
    if not for_sync:
        async with pool.pipeline() as pipe:
            h_p1 = enqueue_pass1_catalog(pipe, schemas)
            h_app = pipe.add(status_record_query(prim, MigrationStatusType.APPLIED))
        return h_p1.resolve(), h_app.one_or_none(), None
    async with pool.pipeline() as pipe:
        h_p1 = enqueue_pass1_catalog(pipe, schemas)
        h_reclaim = pipe.add(MigrationLease.reclaim_stmt(prim))
        h_latest = pipe.add(latest_by_status_query(prim))
    await maybe_cancel_reclaimed(pool, h_reclaim.all())
    active, applied, failed = unpack_latest_by_status(h_latest.all())
    _raise_if_active_running(active, prim)
    return h_p1.resolve(), applied, failed


async def _fetch_pass1_warm(
    pool: Pool,
    schemas: tuple[str, ...],
    prim: str,
    *,
    for_sync: bool,
) -> tuple[Pass1Catalog, MigrationRecord | None, MigrationRecord | None] | None:
    retried = False
    while True:
        try:
            return await _exec_pass1_warm_once(pool, schemas, prim, for_sync=for_sync)
        except PostgresError as exc:
            if for_sync and not retried and await maybe_upgrade_ledger_on_42703(pool, exc):
                retried = True
                continue
            if not for_sync and sqlstate_of(exc) == _OUTDATED_LEDGER_SQLSTATE:
                _BOOTSTRAPPED_POOLS.discard(_pool_token(pool))
                return None
            if not _is_missing_ledger_error(exc):
                raise
            _BOOTSTRAPPED_POOLS.discard(_pool_token(pool))
            return None


async def _fetch_pass1_and_ledger(
    pool: Pool,
    schemas: tuple[str, ...],
    prim: str,
    *,
    for_sync: bool,
) -> tuple[Pass1Catalog, MigrationRecord | None, MigrationRecord | None]:
    """Fuse Pass 1 catalog queries with `_pgdm` lookup (and sync lease check) in 1 RTT when warm."""
    if _pool_token(pool) in _BOOTSTRAPPED_POOLS:
        warm = await _fetch_pass1_warm(pool, schemas, prim, for_sync=for_sync)
        if warm is not None:
            return warm

    async with pool.pipeline() as pipe:
        h_p1 = enqueue_pass1_catalog(pipe, schemas, probe_ns=PGDORM_SCHEMA)
    pass1 = h_p1.resolve()
    if not pass1.has_probe_ns:
        return pass1, None, None
    if for_sync:
        applied, failed = await reclaim_and_fetch_latest(pool, schema=prim)
        return pass1, applied, failed
    return pass1, await latest_applied(pool, schema=prim), None


@dataclass(frozen=True, kw_only=True, slots=True)
class RenameOverrides:
    """Explicit column and table rename overrides for live migration planning."""

    columns: tuple[str, ...] = ()
    tables: tuple[str, ...] = ()


async def _plan_migration_core(
    pool: Pool,
    tables: object,
    *,
    schema: str | None,
    title: str,
    policy: MigrationPolicy,
    migrations: Sequence[Migration] = (),
    for_sync: bool = False,
    renames: RenameOverrides | None = None,
) -> tuple[MigrationPlan, SchemaSnapshot, MigrationRecord | None, MigrationRecord | None]:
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
    pass1, latest, failed_rec = await _fetch_pass1_and_ledger(
        pool, managed, prim, for_sync=for_sync
    )
    desired_roles = frozenset(r.name for r in desired.roles)
    prev_tracked = _plan_tracked_roles(latest, desired_roles, migrations)
    newly_declared = desired_roles - prev_tracked
    tracked = prev_tracked | desired_roles
    type_tbls = tuple(t for t in tbls if (m := TableInfo.try_of(t)) is not None and m.is_type_table)
    ro_ignore = read_only_ignore_tables(tbls, primary_schema=prim)
    live_raw, live_cfks = await finish_introspect_pass2(
        pool,
        pass1,
        primary_schema=prim,
        ignore_tables=policy.ignore_tables | ro_ignore,
        type_tables=type_tbls,
        tracked_roles=tracked,
        include_cross_fks=True,
    )
    live = _strip_removed_roles(live_raw, newly_declared)
    live_for_diff = _with_extra_new_role_grants(live, live_raw, desired, newly_declared)
    if live.tables:
        await enforce_closed_world_fks(
            pool,
            managed,
            desired=desired,
            primary_schema=prim,
            check_live=True,
            prefetched_live_fks=live_cfks,
        )
    canon_desired, unformatted_tables = await canonicalize_snapshot_with_pg_report(
        pool,
        desired,
        installed_extensions=frozenset(live.extensions),
        existing_tables=frozenset(live.tables),
    )
    if renames is not None:
        ops = diff_snapshots_with_renames(
            live_for_diff,
            desired,
            canonical_desired=canon_desired,
            renames=renames.columns,
            rename_tables=renames.tables,
        )
        verify_ops_reach_target(live_for_diff, desired, ops, canonical_desired=canon_desired)
    else:
        ops = diff_snapshots(live_for_diff, desired, canonical_desired=canon_desired)
    target_snap: SchemaSnapshot | None = canon_desired
    if unformatted_tables:
        logging.getLogger(__name__).warning(
            "Omitted after_snapshot_hash because PostgreSQL could not canonicalize table(s): %s",
            ", ".join(unformatted_tables),
        )
        target_snap = None
    plan = compile_plan(
        ops,
        schema=prim,
        title=title,
        online=policy.online,
        current_snapshot=live,
        target_snapshot=target_snap,
        schemas=managed,
    )
    return plan, live, latest, failed_rec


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
    plan, _, _, _ = await _plan_migration_core(
        pool, tables, schema=schema, title=title, policy=eff_pol
    )
    return plan


def _applied_versioned_cutoff(
    history: Sequence[MigrationRecord],
) -> tuple[set[str], str, str]:
    applied_vers: set[str] = set()
    cutoff_ver = ""
    baseline_ver = ""
    tracked_modes = (int(MigrationModeEnum.VERSIONED), int(MigrationModeEnum.BASELINE))
    for rec in history:
        if (
            rec.migration_status_type_id == int(MigrationStatusEnum.APPLIED)
            and rec.migration_mode_type_id in tracked_modes
        ):
            applied_vers.add(rec.version)
            cutoff_ver = max(cutoff_ver, rec.version)
            if rec.migration_mode_type_id == int(MigrationModeEnum.BASELINE):
                baseline_ver = rec.version
    return applied_vers, cutoff_ver, baseline_ver


def _build_planned_upgrade(mig: Migration, *, prim: str, online: bool) -> PlannedMigrationUpgrade:
    plan = compile_migration(mig, schema=prim, online=online)
    exec_steps = list(plan.steps) if plan.atomic else _hoist_transactional_before_cic(plan.steps)
    groups = tuple(
        UpgradeStepGroup(steps=tuple(s for _, s in grp), transactional=is_tx)
        for is_tx, grp in _group_steps(exec_steps, atomic=plan.atomic)
    )
    return PlannedMigrationUpgrade(migration=mig, plan=plan, groups=groups)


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
    applied_vers, cutoff_ver, baseline_ver = _applied_versioned_cutoff(history)
    pending: list[PlannedMigrationUpgrade] = []
    for mig in migrations:
        if to is not None and mig.version > to:
            break
        if check_replaces_state(mig, applied_vers=applied_vers, baseline_ver=baseline_ver) is True:
            continue
        if mig.version in applied_vers or (cutoff_ver and mig.version <= cutoff_ver):
            continue
        pending.append(_build_planned_upgrade(mig, prim=prim, online=pol.online))
    return UpgradeDryRunPlan(schema=prim, migrations=tuple(pending))
