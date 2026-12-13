from collections.abc import Mapping, Sequence
from dataclasses import replace

from pgdorm.migrate._catalog import (
    ChecksumMismatchError,
    DriftError,
    DriftReport,
    HistoryDivergenceError,
    MigrationError,
    MigrationEventTypeEnum,
    MigrationModeEnum,
    SchemaSnapshot,
    check_desired_fk_closure,
    enforce_closed_world_fks,
    format_fk_closure_error,
    snapshot_from_tables,
)
from pgdorm.migrate._exec._batch import (
    HazardPolicy,
    ManagedScope,
    MigrationPolicy,
    introspect_for_tables,
    plan_with_snapshot,
    should_manage_objects,
    type_tables,
    unpack_table_source,
)
from pgdorm.migrate._exec._ledger import (
    acquire_running,
    complete_migration,
    latest_applied,
    list_applied,
    list_applied_and_dirty_failed,
)
from pgdorm.migrate._exec._schema import MigrationModeType, MigrationRecord
from pgdorm.migrate._exec._step_exec import enforce_hazards, execute_plan, execute_step
from pgdorm.migrate._exec._verify import (
    build_drift_report,
    check_migration_ops_fk_closure,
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
    compute_checksum,
    new_migration_version,
    validate_migration_title,
    validate_migration_versions,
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

_DEFAULT_POLICY = MigrationPolicy()


def _verify_applied_versioned(
    applied_versioned: Sequence[MigrationRecord],
    local_by_version: dict[str, Migration],
    *,
    verify_checksums: bool,
    allow_newer_migrations: bool,
    max_local_version: str | None,
) -> None:
    for rec in applied_versioned:
        local = local_by_version.get(rec.version)
        if local is None:
            if allow_newer_migrations and (
                max_local_version is None or rec.version > max_local_version
            ):
                continue
            raise HistoryDivergenceError(
                f"Applied migration {rec.version!r} ({rec.title}) is missing from local "
                "migrations list."
            )
        if (
            verify_checksums
            and (expected_sum := compute_checksum(local.version, local.ops)) != rec.checksum
        ):
            raise ChecksumMismatchError(
                f"Checksum mismatch for applied migration {local.version!r} ({local.title}): "
                f"DB has {str(rec.checksum)[:8]}..., local has {str(expected_sum)[:8]}..."
            )


def _filter_pending_with_baseline(
    migrations: Sequence[Migration],
    applied_versions: set[str],
    baseline_rec: MigrationRecord | None,
    local_by_version: Mapping[str, Migration],
) -> list[Migration]:
    if baseline_rec is None:
        return [m for m in migrations if m.version not in applied_versions]
    if baseline_rec.version in local_by_version:
        return [
            m
            for m in migrations
            if m.version > baseline_rec.version and m.version not in applied_versions
        ]
    pre_baseline = [
        m
        for m in migrations
        if m.version <= baseline_rec.version and m.version not in applied_versions
    ]
    if pre_baseline:
        first = pre_baseline[0]
        raise HistoryDivergenceError(
            f"Unapplied local migration {first.version!r} ({first.title}) sorts <= "
            f"baseline version {baseline_rec.version!r}; mint a newer version with "
            "`pgm.new_migration_version()` or re-baseline with `baseline --as-of <version>`."
        )
    return [m for m in migrations if m.version not in applied_versions]


def resolve_pending_migrations(
    migrations: Sequence[Migration],
    applied: Sequence[MigrationRecord],
    *,
    verify_checksums: bool,
    allow_newer_migrations: bool = False,
) -> list[Migration]:
    """Validate linear history + checksums and return ordered unapplied migrations."""
    validate_migration_versions([m.version for m in migrations])
    applied_versioned = [
        r for r in applied if r.migration_mode_type_id is MigrationModeType.VERSIONED
    ]
    baseline_rec = next(
        (r for r in reversed(applied) if r.migration_mode_type_id is MigrationModeType.BASELINE),
        None,
    )
    local_by_version = {m.version: m for m in migrations}
    _verify_applied_versioned(
        applied_versioned,
        local_by_version,
        verify_checksums=verify_checksums,
        allow_newer_migrations=allow_newer_migrations,
        max_local_version=max(local_by_version) if local_by_version else None,
    )

    applied_versions = {r.version for r in applied}
    pending = _filter_pending_with_baseline(
        migrations, applied_versions, baseline_rec, local_by_version
    )
    if applied_versioned:
        latest_applied_ver = applied_versioned[-1].version
        if (
            out_of_order := next((m for m in pending if m.version < latest_applied_ver), None)
        ) is not None:
            raise HistoryDivergenceError(
                f"Unapplied migration {out_of_order.version!r} ({out_of_order.title}) precedes "
                f"already-applied version {latest_applied_ver!r}; versions must be append-only."
            )
    return pending


async def apply_ddl(
    conn: Pool | Transaction,
    *ops: MigrationOp,
    schema: str | None = None,
    online: bool = True,
) -> MigrationPlan:
    """Compile and execute typed `MigrationOp`s directly without writing to the ledger."""
    target_schema = schema or conn._search_path or "public"
    forbid_reserved_schema(target_schema)
    plan = compile_plan(ops, schema=target_schema, online=online)
    for step in plan.steps:
        await execute_step(conn, step)
    return plan


def _snapshot_schemas(snap: SchemaSnapshot) -> tuple[str, ...]:
    found = {snap.schema, *snap.schemas, *(t.schema or snap.schema for t in snap.tables.values())}
    return tuple(sorted(found))


async def check_drift(
    pool: Pool,
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    tables: Sequence[AnyTable] | Registry | FrozenRegistry = (),
    ignore_tables: frozenset[str] = frozenset(),
) -> DriftReport:
    """Compare last `_pgdorm.migration` snapshot against live `pg_catalog` state."""
    require_write_pool(pool)
    phys_tables, _, _ = unpack_table_source(tables)
    target_schema = resolve_schema(pool, schema)
    latest = await latest_applied(pool, target_schema=target_schema)
    eff_schemas: Sequence[str] | None = schemas
    if eff_schemas is None and not phys_tables and latest is not None:
        eff_schemas = _snapshot_schemas(latest[1])
    live = await introspect_for_tables(
        pool,
        target_schema,
        phys_tables,
        ignore_tables,
        type_tables(phys_tables),
        schemas=eff_schemas,
    )
    return build_drift_report(target_schema, live, latest[1] if latest is not None else None)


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
    phys_tables, views, routines = unpack_table_source(
        tables, views=policy.views, routines=policy.routines
    )
    target_schema = resolve_schema(pool, schema)
    eff_schemas = schemas if schemas is not None else policy.schemas
    managed = resolve_managed_schemas(
        target_schema, phys_tables, eff_schemas, views=views, routines=routines
    )
    scope = ManagedScope(
        target_schema=target_schema,
        tables=phys_tables,
        schemas=managed,
        ignore_tables=ignore_tables | policy.ignore_tables,
        views=views,
        routines=routines,
        manage_objects=should_manage_objects(
            tables, phys_tables, views, routines, explicit=policy.manage_objects
        ),
    )
    eff_online = policy.online if online is None else online
    return await plan_with_snapshot(pool, scope, title=title, online=eff_online)


async def sync_schema(
    pool: Pool,
    tables: Sequence[AnyTable] | Registry | FrozenRegistry,
    *,
    title: str,
    schema: str | None = None,
    allow_destructive: bool = False,
    allow_breaking: bool = False,
    allow_drift: bool = False,
    policy: MigrationPolicy = _DEFAULT_POLICY,
) -> MigrationRecord | None:
    """Mode A: zero-file declarative sync returning the persisted `_pgdorm.migration` record."""
    require_write_pool(pool)
    clean_title = validate_migration_title(title)
    phys_tables, views, routines = unpack_table_source(
        tables, views=policy.views, routines=policy.routines
    )
    target_schema = resolve_schema(pool, schema)
    managed = resolve_managed_schemas(
        target_schema, phys_tables, policy.schemas, views=views, routines=routines
    )
    eff_ignore = policy.ignore_tables
    if phys_tables:
        raw_check = snapshot_from_tables(
            *phys_tables, views=views, routines=routines, schema=target_schema
        )
        if outward := check_desired_fk_closure(raw_check, frozenset(managed)):
            raise MigrationError(format_fk_closure_error(outward, managed))
    live = await introspect_for_tables(
        pool,
        target_schema,
        phys_tables,
        eff_ignore,
        type_tables(phys_tables),
        schemas=managed,
    )
    latest: tuple[MigrationRecord, SchemaSnapshot] | None = None
    latest_loaded = False
    if not (allow_drift or policy.allow_drift):
        latest = await latest_applied(pool, target_schema=target_schema)
        latest_loaded = True
        report = build_drift_report(target_schema, live, latest[1] if latest is not None else None)
        if not report.in_sync:
            total = (
                len(report.items)
                + len(report.invalid_indexes)
                + len(report.unvalidated_constraints)
            )
            raise DriftError(
                f"Out-of-band schema drift detected in {target_schema!r} "
                f"({total} difference(s)); inspect check_drift() or pass allow_drift=True.",
                report=report,
            )
    plan_scope = ManagedScope(
        target_schema=target_schema,
        tables=phys_tables,
        schemas=managed,
        ignore_tables=eff_ignore,
        views=views,
        routines=routines,
        manage_objects=should_manage_objects(
            tables, phys_tables, views, routines, explicit=policy.manage_objects
        ),
    )
    plan = await plan_with_snapshot(
        pool, plan_scope, title=clean_title, online=policy.online, before_snapshot=live
    )
    if plan.is_empty:
        return None
    if not latest_loaded:
        latest = await latest_applied(pool, target_schema=target_schema)
    rec, _ = await execute_plan(
        pool,
        plan,
        scope=ManagedScope(
            target_schema=target_schema,
            tables=phys_tables,
            schemas=policy.schemas,
            ignore_tables=eff_ignore,
            views=views,
            routines=routines,
        ),
        mode=MigrationModeEnum.SYNC,
        parent_version=latest[0].version if latest is not None else None,
        hazards=HazardPolicy(
            allow_destructive=allow_destructive or policy.allow_destructive,
            allow_breaking=allow_breaking or policy.allow_breaking,
        ),
        lock_policy=policy.lock_policy,
    )
    return rec


def _raise_if_dirty_failed(dirty: MigrationRecord | None, *, target_schema: str) -> None:
    if dirty is not None:
        raise HistoryDivergenceError(
            f"Dirty failed migration {dirty.slug!r} (id={dirty.migration_id}) exists in schema "
            f"{target_schema!r}; inspect `pgdorm migration history` and `pgdorm drift` before "
            "upgrading."
        )


def _with_before_hash(plan: MigrationPlan, eff_before_hash: str | None) -> MigrationPlan:
    if eff_before_hash is not None and plan.before_snapshot_hash != eff_before_hash:
        return replace(plan, before_snapshot_hash=eff_before_hash)
    return plan


def _filter_pending_to(
    pending: list[Migration], migrations: Sequence[Migration], to: str | None
) -> list[Migration]:
    if to is None:
        return pending
    known_versions = {m.version for m in migrations}
    if to not in known_versions:
        raise MigrationError(
            f"Unknown target migration version {to!r}; available: {sorted(known_versions)!r}"
        )
    return [m for m in pending if m.version <= to]


async def upgrade_schema(
    pool: Pool,
    migrations: Sequence[Migration],
    *,
    schema: str | None = None,
    tables: Sequence[AnyTable] | Registry | FrozenRegistry = (),
    to: str | None = None,
    allow_destructive: bool = False,
    allow_breaking: bool = False,
    policy: MigrationPolicy = _DEFAULT_POLICY,
) -> list[MigrationRecord]:
    """Mode B: apply ordered `pgm.Migration` values with checksum & snapshot hash verification."""
    require_write_pool(pool)
    phys_tables, views, routines = unpack_table_source(
        tables, views=policy.views, routines=policy.routines
    )
    target_schema = resolve_schema(pool, schema)
    applied, dirty = await list_applied_and_dirty_failed(
        pool, target_schema=target_schema, include_forward_partial=False
    )
    _raise_if_dirty_failed(dirty, target_schema=target_schema)
    pending = _filter_pending_to(
        resolve_pending_migrations(
            migrations,
            applied,
            verify_checksums=policy.verify_checksums,
            allow_newer_migrations=policy.allow_newer_migrations,
        ),
        migrations,
        to,
    )
    managed = resolve_managed_schemas(
        target_schema,
        phys_tables,
        policy.schemas,
        pending_ops=[op for m in pending for op in m.ops],
        views=views,
        routines=routines,
    )
    await enforce_closed_world_fks(pool, managed)
    results: list[MigrationRecord] = []
    parent_version = applied[-1].version if applied else None
    prev_after_hash = applied[-1].after_snapshot_hash if applied else None
    eff_destructive = allow_destructive or policy.allow_destructive
    eff_breaking = allow_breaking or policy.allow_breaking
    compiled = [
        (
            m,
            replace(
                compile_plan(
                    m.ops,
                    schema=target_schema,
                    version=m.version,
                    title=m.title,
                    online=policy.online,
                ),
                before_snapshot_hash=m.before_snapshot_hash,
                after_snapshot_hash=m.after_snapshot_hash,
            ),
        )
        for m in pending
    ]
    for mig, plan in compiled:
        check_migration_ops_fk_closure(mig.ops, frozenset(managed), target_schema)
        enforce_hazards(plan, allow_destructive=eff_destructive, allow_breaking=eff_breaking)
    before_snapshot: SchemaSnapshot | None = None
    exec_scope = ManagedScope(
        target_schema=target_schema,
        tables=phys_tables,
        schemas=managed,
        ignore_tables=policy.ignore_tables,
        views=views,
        routines=routines,
    )
    hazards = HazardPolicy(allow_destructive=eff_destructive, allow_breaking=eff_breaking)
    for mig, plan in compiled:
        if mig.before_snapshot_hash is not None:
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
                )
            )
            verify_live_snapshot_hash(
                live_before, mig.before_snapshot_hash, phase="before", slug=plan.slug
            )
        exec_plan = _with_before_hash(plan, mig.before_snapshot_hash or prev_after_hash)
        after_hash = mig.after_snapshot_hash
        slug = exec_plan.slug
        rec, before_snapshot = await execute_plan(
            pool,
            exec_plan,
            scope=exec_scope,
            mode=MigrationModeEnum.VERSIONED,
            parent_version=parent_version,
            hazards=hazards,
            lock_policy=policy.lock_policy,
            verify_after=(
                (
                    lambda snap, h=after_hash, s=slug: verify_live_snapshot_hash(
                        snap, h, phase="after", slug=s
                    )
                )
                if after_hash is not None
                else None
            ),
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
    """Adopt an existing schema (e.g. from `create_all()`) into `_pgdorm.migration`."""
    require_write_pool(pool)
    phys_tables, views, routines = unpack_table_source(tables)
    clean_title = validate_migration_title(title)
    target_schema = resolve_schema(pool, schema)
    if existing := await list_applied(pool, target_schema=target_schema):
        raise HistoryDivergenceError(
            f"Cannot baseline schema {target_schema!r}: already has {len(existing)} applied "
            "migration(s)."
        )
    eff_schemas = (
        schemas
        if schemas is not None
        else (
            resolve_managed_schemas(
                target_schema, phys_tables, None, views=views, routines=routines
            )
            if isinstance(tables, (Registry, FrozenRegistry))
            else None
        )
    )
    live = await introspect_for_tables(
        pool,
        target_schema,
        phys_tables,
        ignore_tables,
        type_tables(phys_tables),
        schemas=eff_schemas,
    )
    ver = as_of.version if as_of is not None else new_migration_version()
    plan = compile_plan([], schema=target_schema, version=ver, title=clean_title, online=False)
    migration_id = await acquire_running(
        pool,
        target_schema=target_schema,
        plan=plan,
        mode=MigrationModeEnum.BASELINE,
        parent_version=None,
        start_detail=f"Baselining schema {target_schema!r} at {ver!r}",
    )
    return await complete_migration(
        pool,
        migration_id=migration_id,
        snapshot=live,
        duration_ms=0,
        detail=f"Baselined schema {target_schema!r} at {ver!r}",
        event_type=MigrationEventTypeEnum.BASELINE,
    )
