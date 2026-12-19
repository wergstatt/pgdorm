"""Top-level migration entrypoints: apply_ddl, check_drift, plan, sync, upgrade, baseline."""

from collections.abc import Sequence
from dataclasses import replace
from typing import overload

from pgdorm.migrate._catalog import (
    CrossBoundaryFk,
    DriftError,
    DriftReport,
    HistoryDivergenceError,
    MigrationError,
    MigrationEventTypeEnum,
    MigrationModeEnum,
    SchemaSnapshot,
    canonicalize_snapshot_with_pg,
    check_desired_fk_closure,
    format_fk_closure_error,
    raise_if_fk_violations,
    snapshot_from_tables,
)
from pgdorm.migrate._exec._batch import (
    ManagedScope,
    MigrationPolicy,
    introspect_for_tables,
    plan_with_snapshot,
    preserve_live_rls,
    snapshot_invalid_index_keys,
    type_tables,
    unpack_schema_source,
)
from pgdorm.migrate._exec._ledger import acquire_running, complete_migration, latest_applied
from pgdorm.migrate._exec._runner_steps import (
    _DEFAULT_POLICY,
    _UNSET,
    _effective_schemas,
    _fetch_records_and_fks,
    _load_failed_steps_if_needed,
    _Unset,
    _with_before_hash,
    prepare_pending_plans,
)
from pgdorm.migrate._exec._schema import MigrationRecord
from pgdorm.migrate._exec._step_exec import SKIPPED_NN_CONSTRAINTS, execute_plan, execute_step
from pgdorm.migrate._exec._verify import (
    build_drift_report,
    forbid_reserved_schema,
    require_write_pool,
    resolve_managed_schemas,
    resolve_schema,
    verify_live_snapshot_hash,
)
from pgdorm.migrate._plan import (
    Migration,
    MigrationOp,
    MigrationPlan,
    compile_plan,
    new_migration_version,
    normalize_migration_ops,
    validate_migration_title,
)
from pgdorm.model import AnyTable, FrozenRegistry, Registry
from pgdorm.runtime import Pool, Transaction

__all__ = [
    "apply_ddl",
    "baseline_schema",
    "check_drift",
    "execute_step",
    "plan_migration",
    "sync_schema",
    "type_tables",
    "upgrade_schema",
]


@overload
async def apply_ddl(
    conn: Pool | Transaction,
    ops: Sequence[MigrationOp],
    /,
    *,
    schema: str | None = None,
    online: bool = True,
) -> MigrationPlan: ...


@overload
async def apply_ddl(
    conn: Pool | Transaction,
    *ops: MigrationOp,
    schema: str | None = None,
    online: bool = True,
) -> MigrationPlan: ...


async def apply_ddl(
    conn: Pool | Transaction,
    *ops: MigrationOp | Sequence[MigrationOp],
    schema: str | None = None,
    online: bool = True,
) -> MigrationPlan:
    """Compile and execute typed `MigrationOp`s directly without writing to the ledger."""
    norm_ops = normalize_migration_ops(ops, caller="apply_ddl")
    target_schema = schema or conn.search_path or "public"
    forbid_reserved_schema(target_schema)
    plan = compile_plan(norm_ops, schema=target_schema, online=online)
    token = SKIPPED_NN_CONSTRAINTS.set(set())
    try:
        for step in plan.steps:
            await execute_step(conn, step)
    finally:
        SKIPPED_NN_CONSTRAINTS.reset(token)
    return plan


async def check_drift(
    pool: Pool,
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    tables: Sequence[AnyTable] | Registry | FrozenRegistry = (),
    ignore_tables: frozenset[str] = frozenset(),
    live: SchemaSnapshot | None = None,
    latest: MigrationRecord | _Unset | None = _UNSET,
) -> DriftReport:
    """Compare last `_pgdorm.migration_record` canonical snapshot hash against live `pg_catalog`."""
    require_write_pool(pool)
    phys_tables, phys_roles, phys_exts = unpack_schema_source(tables)
    role_names = tuple(r.name for r in phys_roles)
    target_schema = resolve_schema(pool, schema, tables=phys_tables, schemas=schemas)
    eff_latest = (
        await latest_applied(pool, target_schema=target_schema)
        if isinstance(latest, _Unset)
        else latest
    )
    eff_schemas: Sequence[str] | None = schemas
    if (
        eff_schemas is None
        and not phys_tables
        and eff_latest is not None
        and eff_latest.managed_schemas
    ):
        eff_schemas = tuple(eff_latest.managed_schemas)
    tts = type_tables(phys_tables)
    eff_live = (
        await introspect_for_tables(
            pool,
            target_schema,
            phys_tables,
            ignore_tables,
            tts,
            schemas=eff_schemas,
            roles=role_names,
        )
        if live is None
        else live
    )
    expected: SchemaSnapshot | None = None
    if (
        phys_tables
        and eff_latest is not None
        and eff_latest.after_snapshot_hash is not None
        and eff_live.canonical_hash() != eff_latest.after_snapshot_hash
    ):
        expected = preserve_live_rls(
            await canonicalize_snapshot_with_pg(
                pool,
                snapshot_from_tables(
                    *phys_tables,
                    schema=eff_live.schema,
                    roles=phys_roles,
                    extensions=phys_exts,
                ),
                installed_extensions=frozenset(eff_live.extensions),
            ),
            eff_live,
        )
    return build_drift_report(target_schema, eff_live, eff_latest, expected=expected, tts=tts)


async def plan_migration(
    pool: Pool,
    tables: Sequence[AnyTable] | Registry | FrozenRegistry,
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    title: str = "plan",
    online: bool | None = None,
    ignore_tables: frozenset[str] = frozenset(),
    policy: MigrationPolicy = _DEFAULT_POLICY,
) -> MigrationPlan:
    """Dry-run diff of `tables` (or `Registry`) against live `pg_catalog`."""
    require_write_pool(pool)
    phys_tables, phys_roles, phys_exts = unpack_schema_source(tables)
    eff_schemas = _effective_schemas(schemas, policy)
    target_schema = resolve_schema(pool, schema, tables=phys_tables, schemas=eff_schemas)
    managed = resolve_managed_schemas(target_schema, phys_tables, eff_schemas)
    scope = ManagedScope(
        target_schema=target_schema,
        tables=phys_tables,
        schemas=managed,
        ignore_tables=ignore_tables | policy.ignore_tables,
        roles=phys_roles,
        extensions=phys_exts,
    )
    eff_online = policy.online if online is None else online
    return await plan_with_snapshot(pool, scope, title=title, online=eff_online)


async def sync_schema(
    pool: Pool,
    tables: Sequence[AnyTable] | Registry | FrozenRegistry,
    *,
    title: str,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    policy: MigrationPolicy = _DEFAULT_POLICY,
) -> MigrationRecord | None:
    """Mode A: zero-file declarative sync returning the persisted `_pgdorm.migration_record` row."""
    require_write_pool(pool)
    clean_title = validate_migration_title(title)
    phys_tables, phys_roles, phys_exts = unpack_schema_source(tables)
    role_names = tuple(r.name for r in phys_roles)
    eff_schemas = _effective_schemas(schemas, policy)
    target_schema = resolve_schema(pool, schema, tables=phys_tables, schemas=eff_schemas)
    managed = resolve_managed_schemas(target_schema, phys_tables, eff_schemas)
    eff_ignore = policy.ignore_tables
    if phys_tables:
        raw_check = snapshot_from_tables(
            *phys_tables,
            schema=target_schema,
            roles=phys_roles,
            extensions=phys_exts,
        )
        if outward := check_desired_fk_closure(raw_check, frozenset(managed)):
            raise MigrationError(format_fk_closure_error(outward, managed))
    tts = type_tables(phys_tables)
    live = await introspect_for_tables(
        pool,
        target_schema,
        phys_tables,
        eff_ignore,
        tts,
        schemas=managed,
        roles=role_names,
    )
    latest: MigrationRecord | None = None
    latest_loaded = False
    live_violations: tuple[CrossBoundaryFk, ...] | None = None
    skip_fk = not live.tables and not eff_ignore
    if not policy.allow_drift:
        latest_rows, live_violations = await _fetch_records_and_fks(
            pool,
            target_schema,
            managed,
            skip_fk=skip_fk,
            latest_only=True,
        )
        latest = latest_rows[0] if latest_rows else None
        latest_loaded = True
        report = build_drift_report(target_schema, live, latest, tts=tts)
        if not report.in_sync:
            total = (
                len(report.items)
                + len(report.invalid_indexes)
                + len(report.unvalidated_constraints)
            )
            raise DriftError(
                f"Out-of-band schema drift detected in {target_schema!r} "
                f"({total} difference(s)); inspect check_drift() or pass "
                "policy=MigrationPolicy(allow_drift=True).",
                report=report,
            )
    plan_scope = ManagedScope(
        target_schema=target_schema,
        tables=phys_tables,
        schemas=managed,
        ignore_tables=eff_ignore,
        roles=phys_roles,
        extensions=phys_exts,
        known_invalid_indexes=snapshot_invalid_index_keys(live),
    )
    plan = await plan_with_snapshot(
        pool,
        plan_scope,
        title=clean_title,
        online=policy.online,
        before_snapshot=live,
        live_violations=live_violations,
    )
    if plan.is_empty:
        return None
    if not latest_loaded:
        latest = await latest_applied(pool, target_schema=target_schema)
    rec, _ = await execute_plan(
        pool,
        plan,
        scope=plan_scope,
        mode=MigrationModeEnum.SYNC,
        parent_version=latest.version if latest is not None else None,
        policy=policy,
    )
    return rec


async def upgrade_schema(
    pool: Pool,
    migrations: Sequence[Migration],
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    tables: Sequence[AnyTable] | Registry | FrozenRegistry = (),
    to: str | None = None,
    policy: MigrationPolicy = _DEFAULT_POLICY,
) -> list[MigrationRecord]:
    """Mode B: apply ordered `pgm.Migration` values with checksum & snapshot hash verification."""
    require_write_pool(pool)
    phys_tables, phys_roles, phys_exts = unpack_schema_source(tables)
    target_schema, managed, all_records, applied, compiled = await prepare_pending_plans(
        pool,
        migrations,
        schema=schema,
        schemas=schemas,
        tables=tables,
        to=to,
        policy=policy,
        dry_run=False,
    )
    results: list[MigrationRecord] = []
    parent_version = applied[-1].version if applied else None
    prev_after_hash = applied[-1].after_snapshot_hash if applied else None
    failed_steps_map = await _load_failed_steps_if_needed(
        pool, target_schema, all_records, applied, compiled
    )
    before_snapshot: SchemaSnapshot | None = None
    exec_scope = ManagedScope(
        target_schema=target_schema,
        tables=phys_tables,
        schemas=managed,
        ignore_tables=policy.ignore_tables,
        roles=phys_roles,
        extensions=phys_exts,
    )
    for mig, plan in compiled:
        already_applied_steps = failed_steps_map.get((mig.version, plan.checksum), frozenset())
        if mig.before_snapshot_hash is not None and not already_applied_steps:
            live_before = (
                before_snapshot
                if before_snapshot is not None
                else await introspect_for_tables(
                    pool,
                    target_schema,
                    phys_tables,
                    policy.ignore_tables,
                    type_tables(phys_tables),
                    schemas=managed,
                    roles=exec_scope.role_names,
                )
            )
            verify_live_snapshot_hash(
                live_before, mig.before_snapshot_hash, phase="before", slug=plan.slug
            )
            before_snapshot = live_before
        step_scope = (
            replace(
                exec_scope,
                known_invalid_indexes=snapshot_invalid_index_keys(before_snapshot),
            )
            if before_snapshot is not None
            else exec_scope
        )
        exec_plan = _with_before_hash(plan, mig.before_snapshot_hash or prev_after_hash)
        after_hash = mig.after_snapshot_hash
        slug = exec_plan.slug
        rec, before_snapshot = await execute_plan(
            pool,
            exec_plan,
            scope=step_scope,
            mode=MigrationModeEnum.VERSIONED,
            parent_version=parent_version,
            policy=policy,
            verify_after=(
                (
                    lambda snap, h=after_hash, s=slug: verify_live_snapshot_hash(
                        snap, h, phase="after", slug=s
                    )
                )
                if after_hash is not None
                else None
            ),
            already_applied_steps=already_applied_steps,
        )
        results.append(rec)
        parent_version = rec.version
        prev_after_hash = rec.after_snapshot_hash
    return results


async def baseline_schema(
    pool: Pool,
    tables: Sequence[AnyTable] | Registry | FrozenRegistry = (),
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    title: str = "baseline",
    as_of: Migration | None = None,
    ignore_tables: frozenset[str] = frozenset(),
) -> MigrationRecord:
    """Adopt an existing schema (e.g. from `create_all()`) into `_pgdorm.migration_record`."""
    require_write_pool(pool)
    phys_tables, phys_roles, phys_exts = unpack_schema_source(tables)
    clean_title = validate_migration_title(title)
    target_schema = resolve_schema(pool, schema, tables=phys_tables, schemas=schemas)
    managed = resolve_managed_schemas(target_schema, phys_tables, schemas)
    existing, live_violations = await _fetch_records_and_fks(pool, target_schema, managed)
    if existing:
        raise HistoryDivergenceError(
            f"Cannot baseline schema {target_schema!r}: already has {len(existing)} applied "
            "migration(s)."
        )
    raw_desired = (
        snapshot_from_tables(
            *phys_tables,
            schema=target_schema,
            roles=phys_roles,
            extensions=phys_exts,
        )
        if phys_tables
        else None
    )
    raise_if_fk_violations(managed, desired=raw_desired, live_violations=live_violations)
    live = await introspect_for_tables(
        pool,
        target_schema,
        phys_tables,
        ignore_tables,
        type_tables(phys_tables),
        schemas=managed,
        roles=tuple(r.name for r in phys_roles),
    )
    if as_of is not None and as_of.after_snapshot_hash is not None:
        verify_live_snapshot_hash(live, as_of.after_snapshot_hash, phase="after", slug=as_of.slug)
    ver = as_of.version if as_of is not None else new_migration_version()
    plan = compile_plan([], schema=target_schema, version=ver, title=clean_title, online=False)
    migration_record_id = await acquire_running(
        pool,
        target_schema=target_schema,
        plan=plan,
        mode=MigrationModeEnum.BASELINE,
        parent_version=None,
        start_detail=f"Baselining schema {target_schema!r} at {ver!r}",
    )
    return await complete_migration(
        pool,
        migration_record_id=migration_record_id,
        snapshot=live,
        duration_ms=0,
        detail=f"Baselined schema {target_schema!r} at {ver!r}",
        event_type=MigrationEventTypeEnum.BASELINE,
    )
