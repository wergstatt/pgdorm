from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import overload
from uuid import UUID

from pgdorm._pgdorm import PostgresError
from pgdorm.migrate._catalog import (
    ChecksumMismatchError,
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
    cross_boundary_fk_query,
    find_live_cross_boundary_fks,
    format_fk_closure_error,
    parse_cross_boundary_fk_rows,
    raise_if_fk_violations,
    snapshot_from_tables,
)
from pgdorm.migrate._exec._batch import (
    HazardPolicy,
    ManagedScope,
    MigrationPolicy,
    introspect_for_tables,
    plan_with_snapshot,
    preserve_live_rls,
    snapshot_invalid_index_keys,
    type_tables,
    unpack_schema_source,
)
from pgdorm.migrate._exec._ledger import (
    _applied_and_failed_query,
    _applied_query,
    acquire_running,
    complete_migration,
    fetch_failed_attempt_steps,
    forget_layout,
    is_stale_ledger_error,
    knows_current_layout,
    latest_applied,
    list_applied,
    list_applied_and_failed,
)
from pgdorm.migrate._exec._schema import MigrationModeType, MigrationRecord, MigrationStatusType
from pgdorm.migrate._exec._step_exec import (
    SKIPPED_NN_CONSTRAINTS,
    enforce_hazards,
    execute_plan,
    execute_step,
)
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
    normalize_migration_ops,
    validate_migration_title,
    validate_migration_versions,
)
from pgdorm.model import AnyTable, FrozenRegistry, Registry
from pgdorm.query import Select
from pgdorm.runtime import Pool, ReadPool, Transaction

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


class _Unset:
    pass


_UNSET = _Unset()


def _select_record_query(
    target_schema: str, *, include_failed: bool, latest_only: bool
) -> Select[MigrationRecord]:
    if latest_only:
        return _applied_query(target_schema, desc=True).limit(1)
    if include_failed:
        return _applied_and_failed_query(target_schema)
    return _applied_query(target_schema)


async def _fetch_records_fallback(
    pool: ReadPool, target_schema: str, *, include_failed: bool, latest_only: bool
) -> list[MigrationRecord]:
    if latest_only:
        rec = await latest_applied(pool, target_schema=target_schema)
        return [rec] if rec is not None else []
    if include_failed:
        return await list_applied_and_failed(pool, target_schema=target_schema)
    return await list_applied(pool, target_schema=target_schema)


async def _fetch_records_and_fks(
    pool: ReadPool,
    target_schema: str,
    managed: Sequence[str],
    *,
    include_failed: bool = False,
    skip_fk: bool = False,
    latest_only: bool = False,
) -> tuple[list[MigrationRecord], tuple[CrossBoundaryFk, ...]]:
    """Fetch ledger rows and cross-boundary FKs in 1 RTT when the ledger layout is cached."""
    fk_query = None if skip_fk else cross_boundary_fk_query(managed)
    if knows_current_layout(pool) and fk_query is not None:
        rec_query = _select_record_query(
            target_schema, include_failed=include_failed, latest_only=latest_only
        )
        try:
            async with pool.pipeline() as pipe:
                h_recs = pipe.add(rec_query)
                h_fks = pipe.add(fk_query)
            return h_recs.all(), parse_cross_boundary_fk_rows(h_fks.all(), managed)
        except PostgresError as exc:  # pragma: no cover - stale ledger retry
            if not is_stale_ledger_error(exc):
                raise
            forget_layout(pool)
    records = await _fetch_records_fallback(
        pool, target_schema, include_failed=include_failed, latest_only=latest_only
    )
    violations = () if skip_fk else await find_live_cross_boundary_fks(pool, managed)
    return records, violations


async def _load_failed_steps_if_needed(
    pool: Pool,
    target_schema: str,
    all_records: Sequence[MigrationRecord],
    applied: Sequence[MigrationRecord],
    compiled: Sequence[tuple[Migration, MigrationPlan]],
) -> dict[tuple[str, UUID], frozenset[int]]:
    min_applied_id = applied[-1].migration_record_id if applied else 0
    has_recent_failure = any(
        r.migration_status_type_id is MigrationStatusType.FAILED
        and r.migration_record_id > min_applied_id
        for r in all_records
    )
    if not (has_recent_failure and compiled):
        return {}
    return await fetch_failed_attempt_steps(
        pool, target_schema, min_applied_id, [mig.version for mig, _ in compiled]
    )


def _effective_schemas(
    schemas: Sequence[str] | None, policy: MigrationPolicy
) -> Sequence[str] | None:
    return schemas if schemas is not None else policy.schemas


def validate_migrations(migrations: Sequence[object], *, caller: str) -> None:
    """Reject non-`pgm.Migration` entries (especially persisted `MigrationRecord` rows)."""
    for idx, item in enumerate(migrations):
        if isinstance(item, Migration):
            continue
        if isinstance(item, MigrationRecord):
            raise TypeError(
                f"{caller}() migrations[{idx}] is a persisted MigrationRecord "
                f"(version={item.version!r}): baseline_schema() / sync_schema() return "
                "persisted MigrationRecord rows, not pgm.Migration definitions — "
                "omit them from migrations=."
            )
        raise TypeError(
            f"{caller}() migrations[{idx}] must be a pgm.Migration definition, "
            f"got {type(item).__name__}."
        )


def _collect_chain_ops(migrations: Sequence[Migration]) -> tuple[MigrationOp, ...]:
    return tuple(op for m in migrations for op in m.ops)


def _compile_pending_plans(
    pending: Sequence[Migration],
    *,
    target_schema: str,
    online: bool,
    managed: frozenset[str],
    hazards: HazardPolicy | None,
) -> list[tuple[Migration, MigrationPlan]]:
    compiled = [
        (
            m,
            replace(
                compile_plan(
                    m.ops,
                    schema=target_schema,
                    version=m.version,
                    title=m.title,
                    online=online,
                ),
                before_snapshot_hash=m.before_snapshot_hash,
                after_snapshot_hash=m.after_snapshot_hash,
            ),
        )
        for m in pending
    ]
    for mig, plan in compiled:
        check_migration_ops_fk_closure(mig.ops, managed, target_schema)
        if hazards is not None:
            enforce_hazards(
                plan,
                allow_destructive=hazards.allow_destructive,
                allow_breaking=hazards.allow_breaking,
            )
    return compiled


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
    target_schema = schema or conn._search_path or "public"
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


async def prepare_pending_plans(
    pool: ReadPool,
    migrations: Sequence[Migration],
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    tables: Sequence[AnyTable] | Registry | FrozenRegistry = (),
    to: str | None = None,
    policy: MigrationPolicy = _DEFAULT_POLICY,
    dry_run: bool = False,
) -> tuple[
    str,
    tuple[str, ...],
    list[MigrationRecord],
    list[MigrationRecord],
    list[tuple[Migration, MigrationPlan]],
]:
    """Validate, check FK closure, and compile pending migrations (shared by upgrade & dry-run)."""
    caller = "plan_upgrade" if dry_run else "upgrade_schema"
    validate_migrations(migrations, caller=caller)
    phys_tables, _, _ = unpack_schema_source(tables)
    eff_schemas = _effective_schemas(schemas, policy)
    all_ops = _collect_chain_ops(migrations)
    target_schema = resolve_schema(
        pool, schema, tables=phys_tables, schemas=eff_schemas, ops=all_ops
    )
    managed = resolve_managed_schemas(target_schema, phys_tables, eff_schemas, ops=all_ops)
    all_records, live_violations = await _fetch_records_and_fks(
        pool, target_schema, managed, include_failed=not dry_run
    )
    applied = [r for r in all_records if r.migration_status_type_id is MigrationStatusType.APPLIED]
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
    raise_if_fk_violations(managed, live_violations=live_violations)
    hazards = (
        None
        if dry_run
        else HazardPolicy(
            allow_destructive=policy.allow_destructive,
            allow_breaking=policy.allow_breaking,
        )
    )
    compiled = _compile_pending_plans(
        pending,
        target_schema=target_schema,
        online=policy.online,
        managed=frozenset(managed),
        hazards=hazards,
    )
    return target_schema, managed, all_records, applied, compiled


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
