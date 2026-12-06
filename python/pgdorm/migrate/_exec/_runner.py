from collections.abc import Sequence

from pgdorm.migrate._catalog import (
    DriftError,
    DriftReport,
    HistoryDivergenceError,
    MigrationError,
    MigrationModeEnum,
    SchemaSnapshot,
    check_desired_fk_closure,
    enforce_closed_world_fks,
    format_fk_closure_error,
    snapshot_from_tables,
)
from pgdorm.migrate._exec._batch import introspect_for_tables, plan_with_snapshot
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
    build_drift_report,
    check_migration_ops_fk_closure,
    require_write_pool,
    resolve_managed_schemas,
    resolve_schema,
    verify_live_snapshot_hash,
    verify_snapshot_hash,
)
from pgdorm.migrate._plan import (
    Migration,
    MigrationOp,
    MigrationPlan,
    compile_plan,
    compute_checksum,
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


def _snapshot_schemas(snap: SchemaSnapshot) -> tuple[str, ...]:
    found = {snap.schema, *snap.schemas, *(t.schema or snap.schema for t in snap.tables.values())}
    return tuple(sorted(found))


async def check_drift(
    pool: Pool,
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    tables: Sequence[AnyTable] = (),
    ignore_tables: frozenset[str] = frozenset(),
) -> DriftReport:
    """Compare last `_pgdorm.migration` snapshot against live `pg_catalog` state."""
    require_write_pool(pool)
    target_schema = resolve_schema(pool, schema)
    latest = await latest_applied(pool, target_schema=target_schema)
    eff_schemas: Sequence[str] | None = schemas
    if eff_schemas is None and not tables and latest is not None:
        eff_schemas = _snapshot_schemas(latest[1])
    live = await introspect_for_tables(
        pool, target_schema, tables, ignore_tables, type_tables(tables), schemas=eff_schemas
    )
    return build_drift_report(target_schema, live, latest[1] if latest is not None else None)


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
    require_write_pool(pool)
    target_schema = resolve_schema(pool, schema)
    managed = resolve_managed_schemas(target_schema, tables, schemas)
    return await plan_with_snapshot(
        pool,
        tables,
        target_schema=target_schema,
        managed=managed,
        title=title,
        online=online,
        ignore_tables=ignore_tables,
        tts=type_tables(tables),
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
    require_write_pool(pool)
    clean_title = validate_migration_title(title)
    target_schema = resolve_schema(pool, schema)
    managed = resolve_managed_schemas(target_schema, tables, schemas)
    if tables:
        raw_check = snapshot_from_tables(*tables, schema=target_schema)
        outward = check_desired_fk_closure(raw_check, frozenset(managed))
        if outward:
            raise MigrationError(format_fk_closure_error(outward, managed))
    live = await introspect_for_tables(
        pool, target_schema, tables, ignore_tables, type_tables(tables), schemas=managed
    )
    latest: tuple[MigrationRecord, SchemaSnapshot] | None = None
    latest_loaded = False
    if not allow_drift:
        latest = await latest_applied(pool, target_schema=target_schema)
        latest_loaded = True
        report = build_drift_report(target_schema, live, latest[1] if latest is not None else None)
        if report.items:
            raise DriftError(
                f"Out-of-band schema drift detected in {target_schema!r} "
                f"({len(report.items)} difference(s)); inspect check_drift() or pass "
                "allow_drift=True.",
                report=report,
            )
    plan = await plan_with_snapshot(
        pool,
        tables,
        target_schema=target_schema,
        managed=managed,
        title=clean_title,
        online=online,
        ignore_tables=ignore_tables,
        tts=type_tables(tables),
        before_snapshot=live,
    )
    if plan.is_empty:
        return None
    if not latest_loaded:
        latest = await latest_applied(pool, target_schema=target_schema)
    rec, _ = await execute_plan(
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
    return rec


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
    require_write_pool(pool)
    target_schema = resolve_schema(pool, schema)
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
    parent_version = applied[-1].version if applied else None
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
    before_snapshot: SchemaSnapshot | None = None
    for mig, plan in compiled:
        if mig.before_snapshot_hash is not None:
            live_before = (
                before_snapshot
                if before_snapshot is not None
                else await introspect_for_tables(
                    pool, target_schema, tables, ignore_tables, type_tables(tables), schemas=managed
                )
            )
            verify_live_snapshot_hash(
                live_before, mig.before_snapshot_hash, phase="before", slug=plan.slug
            )
        rec, before_snapshot = await execute_plan(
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
    require_write_pool(pool)
    clean_title = validate_migration_title(title)
    target_schema = resolve_schema(pool, schema)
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
