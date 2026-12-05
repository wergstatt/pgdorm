from collections.abc import Sequence
from dataclasses import replace

from pgdorm.migrate._catalog import (
    DriftError,
    DriftReport,
    HistoryDivergenceError,
    MigrationError,
    MigrationModeEnum,
    canonicalize_snapshot_with_pg,
    check_desired_fk_closure,
    enforce_closed_world_fks,
    format_fk_closure_error,
    snapshot_from_tables,
)
from pgdorm.migrate._exec._batch import introspect_for_tables
from pgdorm.migrate._exec._history import resolve_pending_migrations
from pgdorm.migrate._exec._ledger import record_baseline
from pgdorm.migrate._exec._ledger_reads import latest_applied, list_applied
from pgdorm.migrate._exec._schema import MigrationRecord
from pgdorm.migrate._exec._step_exec import (
    enforce_hazards,
    execute_plan,
    execute_step,
    type_tables,
)
from pgdorm.migrate._exec._verify import (
    check_migration_ops_fk_closure,
    resolve_managed_schemas,
    verify_live_snapshot_hash,
    verify_snapshot_hash,
)
from pgdorm.migrate._plan import (
    Migration,
    MigrationOp,
    MigrationPlan,
    compile_plan,
    compute_checksum,
    detect_drift,
    diff_snapshots,
    new_migration_version,
    validate_migration_title,
)
from pgdorm.model import AnyTable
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


async def apply_ddl(
    conn: Pool | Transaction,
    *ops: MigrationOp,
    schema: str | None = None,
    online: bool = True,
) -> MigrationPlan:
    """Compile and execute typed `MigrationOp`s directly without writing to the ledger."""
    target_schema = schema or conn._search_path or "public"
    plan = compile_plan(ops, schema=target_schema, online=online)
    for step in plan.steps:
        await execute_step(conn, step)
    return plan


def _require_write_pool(pool: Pool) -> None:
    if not isinstance(pool, Pool):
        raise TypeError("Migration operations require a read-write `pgdorm.Pool`, not `ReadPool`")


def _resolve_schema(pool: Pool, schema: str | None) -> str:
    return schema or pool._search_path or "public"


async def check_drift(
    pool: Pool,
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    tables: Sequence[AnyTable] = (),
    ignore_tables: frozenset[str] = frozenset(),
) -> DriftReport:
    """Compare last `_pgdorm.migration` snapshot against live `pg_catalog` state."""
    _require_write_pool(pool)
    target_schema = _resolve_schema(pool, schema)
    live = await introspect_for_tables(
        pool, target_schema, tables, ignore_tables, type_tables(tables), schemas=schemas
    )
    latest = await latest_applied(pool, target_schema=target_schema)
    if latest is None:
        return DriftReport(
            schema=target_schema,
            items=(),
            invalid_indexes=live.invalid_indexes,
            unvalidated_constraints=live.unvalidated_constraints,
            has_baseline=False,
        )
    return detect_drift(latest[1], live)


async def plan_migration(
    pool: Pool,
    tables: Sequence[AnyTable],
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    title: str = "plan",
    online: bool = True,
    ignore_tables: frozenset[str] = frozenset(),
) -> MigrationPlan:
    """Dry-run diff of `tables` against live `pg_catalog` and compile online steps."""
    _require_write_pool(pool)
    target_schema = _resolve_schema(pool, schema)
    managed = resolve_managed_schemas(target_schema, tables, schemas)
    live = await introspect_for_tables(
        pool, target_schema, tables, ignore_tables, type_tables(tables), schemas=managed
    )
    raw_desired = snapshot_from_tables(*tables, schema=target_schema)
    await enforce_closed_world_fks(
        pool,
        managed,
        desired=raw_desired,
        skip_live_check=(not live.tables and not ignore_tables),
    )
    canon_desired = await canonicalize_snapshot_with_pg(pool, raw_desired)
    ops = diff_snapshots(live, raw_desired, canonical_desired=canon_desired)
    after_snap = replace(
        canon_desired,
        extensions=tuple(sorted(set(live.extensions) | set(canon_desired.extensions))),
    )
    return compile_plan(
        ops,
        schema=target_schema,
        title=title,
        online=online,
        target_snapshot=after_snap,
        current_snapshot=live,
    )


async def sync_schema(
    pool: Pool,
    tables: Sequence[AnyTable],
    *,
    title: str,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    online: bool = True,
    lock_timeout: str = "2s",
    statement_timeout: str = "30s",
    lock_retries: int = 3,
    lock_retry_delay: float = 0.2,
    allow_destructive: bool = False,
    allow_breaking: bool = False,
    allow_drift: bool = False,
    lease_seconds: int = 300,
    ignore_tables: frozenset[str] = frozenset(),
) -> MigrationRecord | None:
    """Mode A: zero-file declarative sync returning the persisted `_pgdorm.migration` record."""
    _require_write_pool(pool)
    clean_title = validate_migration_title(title)
    target_schema = _resolve_schema(pool, schema)
    managed = resolve_managed_schemas(target_schema, tables, schemas)
    if tables:
        raw_check = snapshot_from_tables(*tables, schema=target_schema)
        outward = check_desired_fk_closure(raw_check, frozenset(managed))
        if outward:
            raise MigrationError(format_fk_closure_error(outward, managed))
    if not allow_drift:
        report = await check_drift(
            pool, schema=target_schema, schemas=schemas, tables=tables, ignore_tables=ignore_tables
        )
        if report.items:
            raise DriftError(
                f"Out-of-band schema drift detected in {target_schema!r} "
                f"({len(report.items)} difference(s)); inspect check_drift() or pass "
                "allow_drift=True.",
                report=report,
            )
    plan = await plan_migration(
        pool,
        tables,
        schema=target_schema,
        schemas=schemas,
        title=clean_title,
        online=online,
        ignore_tables=ignore_tables,
    )
    if plan.is_empty:
        return None
    latest = await latest_applied(pool, target_schema=target_schema)
    return await execute_plan(
        pool,
        plan,
        target_schema=target_schema,
        tables=tables,
        mode=MigrationModeEnum.SYNC,
        parent_version=latest[0].version if latest is not None else None,
        allow_destructive=allow_destructive,
        allow_breaking=allow_breaking,
        lock_timeout=lock_timeout,
        statement_timeout=statement_timeout,
        lock_retries=lock_retries,
        lock_retry_delay=lock_retry_delay,
        lease_seconds=lease_seconds,
        ignore_tables=ignore_tables,
        schemas=schemas,
    )


async def upgrade_schema(
    pool: Pool,
    migrations: Sequence[Migration],
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    tables: Sequence[AnyTable] = (),
    online: bool = True,
    lock_timeout: str = "2s",
    statement_timeout: str = "30s",
    lock_retries: int = 3,
    lock_retry_delay: float = 0.2,
    allow_destructive: bool = False,
    allow_breaking: bool = False,
    verify_checksums: bool = True,
    allow_newer_migrations: bool = False,
    lease_seconds: int = 300,
    ignore_tables: frozenset[str] = frozenset(),
) -> list[MigrationRecord]:
    """Mode B: apply ordered `pgm.Migration` values with checksum & snapshot hash verification."""
    _require_write_pool(pool)
    target_schema = _resolve_schema(pool, schema)
    applied = await list_applied(pool, target_schema=target_schema)
    pending = resolve_pending_migrations(
        migrations,
        applied,
        verify_checksums=verify_checksums,
        allow_newer_migrations=allow_newer_migrations,
    )
    managed = resolve_managed_schemas(
        target_schema, tables, schemas, pending_ops=[op for m in pending for op in m.ops]
    )
    await enforce_closed_world_fks(pool, managed)
    results: list[MigrationRecord] = []
    latest = await latest_applied(pool, target_schema=target_schema)
    parent_version = latest[0].version if latest is not None else None
    compiled = [
        (
            m,
            compile_plan(
                m.ops, schema=target_schema, version=m.version, title=m.title, online=online
            ),
        )
        for m in pending
    ]
    for mig, plan in compiled:
        check_migration_ops_fk_closure(mig.ops, frozenset(managed), target_schema)
        enforce_hazards(plan, allow_destructive=allow_destructive, allow_breaking=allow_breaking)
    for mig, plan in compiled:
        if mig.before_snapshot_hash is not None:
            live_before = await introspect_for_tables(
                pool, target_schema, tables, ignore_tables, type_tables(tables), schemas=managed
            )
            verify_live_snapshot_hash(
                live_before, mig.before_snapshot_hash, phase="before", slug=plan.slug
            )
        rec = await execute_plan(
            pool,
            plan,
            target_schema=target_schema,
            tables=tables,
            mode=MigrationModeEnum.VERSIONED,
            parent_version=parent_version,
            allow_destructive=allow_destructive,
            allow_breaking=allow_breaking,
            lock_timeout=lock_timeout,
            statement_timeout=statement_timeout,
            lock_retries=lock_retries,
            lock_retry_delay=lock_retry_delay,
            lease_seconds=lease_seconds,
            ignore_tables=ignore_tables,
            schemas=managed,
        )
        if mig.after_snapshot_hash is not None:
            verify_snapshot_hash(
                rec.after_snapshot_hash or "",
                mig.after_snapshot_hash,
                schema=target_schema,
                phase="after",
                slug=plan.slug,
            )
        results.append(rec)
        parent_version = rec.version
    return results


async def baseline_schema(
    pool: Pool,
    tables: Sequence[AnyTable] = (),
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    title: str = "baseline",
    as_of: Migration | None = None,
    ignore_tables: frozenset[str] = frozenset(),
) -> MigrationRecord:
    """Adopt an existing schema (e.g. from `create_all()`) into `_pgdorm.migration`."""
    _require_write_pool(pool)
    clean_title = validate_migration_title(title)
    target_schema = _resolve_schema(pool, schema)
    existing = await list_applied(pool, target_schema=target_schema)
    if existing:
        raise HistoryDivergenceError(
            f"Cannot baseline schema {target_schema!r}: already has {len(existing)} applied "
            "migration(s)."
        )
    live = await introspect_for_tables(
        pool, target_schema, tables, ignore_tables, type_tables(tables), schemas=schemas
    )
    ver = as_of.version if as_of is not None else new_migration_version()
    checksum = compute_checksum(ver, ())
    return await record_baseline(
        pool,
        target_schema=target_schema,
        version=ver,
        title=clean_title,
        checksum=checksum,
        snapshot=live,
    )
