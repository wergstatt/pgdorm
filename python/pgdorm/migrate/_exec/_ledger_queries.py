"""Read/write queries against `_pgdm` migration ledger tables."""

from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from uuid import UUID

from pgdorm.migrate._catalog import (
    PGDORM_SCHEMA,
    PgAttribute,
    PgClass,
    PgNamespace,
    SchemaSnapshot,
)
from pgdorm.migrate._exec._ledger import (
    _BOOTSTRAPPED_POOLS,
    _OUTDATED_LEDGER_SQLSTATE,
    MigrationLease,
    _is_missing_ledger_error,
    _pool_token,
    _raise_if_active_running,
    ensure_pgdorm_schema,
    latest_by_status_query,
    maybe_cancel_reclaimed,
    unpack_latest_by_status,
)
from pgdorm.migrate._exec._ledger_models import (
    MigrationEventRecord,
    MigrationRecord,
    MigrationStatusType,
    MigrationStepRecord,
)
from pgdorm.migrate._exec._policy import StepKey, StepRecordEvent
from pgdorm.model import ColBase, TableInfo
from pgdorm.query import Select, insert, select
from pgdorm.runtime import Pool, PostgresError, ReadPool, sqlstate_of

_RECORDED_SNAPSHOTS: dict[str, SchemaSnapshot] = {}


def _reraise_unless_missing_ledger(pool: ReadPool, exc: Exception) -> None:
    if not _is_missing_ledger_error(exc):
        raise exc
    _BOOTSTRAPPED_POOLS.discard(_pool_token(pool))


async def maybe_upgrade_ledger_on_42703(pool: Pool, exc: Exception) -> bool:
    """Self-migrate an outdated `_pgdm` schema on `42703` for writable migration commands."""
    if sqlstate_of(exc) != _OUTDATED_LEDGER_SQLSTATE:
        return False
    _BOOTSTRAPPED_POOLS.discard(_pool_token(pool))
    await ensure_pgdorm_schema(pool)
    return True


def remember_recorded_snapshot(snapshot_hash: str, snap: SchemaSnapshot) -> None:
    """Cache a live post-migration snapshot by its canonical hash for accurate drift diffs."""
    if len(_RECORDED_SNAPSHOTS) > 256:
        _RECORDED_SNAPSHOTS.clear()
    _RECORDED_SNAPSHOTS[snapshot_hash] = snap


def lookup_recorded_snapshot(snapshot_hash: str | None) -> SchemaSnapshot | None:
    """Return the cached post-migration `SchemaSnapshot` for `snapshot_hash`, if known."""
    if snapshot_hash is None:
        return None
    return _RECORDED_SNAPSHOTS.get(snapshot_hash)


async def _run_ledger_write_read[T](pool: Pool, fn: Callable[[], Awaitable[T]], default: T) -> T:
    retried = False
    while True:
        try:
            return await fn()
        except PostgresError as exc:
            if not retried and await maybe_upgrade_ledger_on_42703(pool, exc):
                retried = True
                continue
            _reraise_unless_missing_ledger(pool, exc)
            return default


async def _live_record_columns(pool: ReadPool) -> set[str]:
    rows = await pool.all(
        select(PgAttribute)
        .columns(PgAttribute.attname)
        .join(PgClass, on=PgAttribute.attrelid == PgClass.oid)
        .join(PgNamespace, on=PgClass.relnamespace == PgNamespace.oid)
        .where(
            PgNamespace.nspname == PGDORM_SCHEMA,
            PgClass.relname == "migration_record",
            PgAttribute.attnum > 0,
            PgAttribute.attisdropped == False,  # noqa: E712
        )
        .allow_seq_scan(reason="pg_catalog column probe for read-only ledger compatibility")
    )
    return {str(r[0]) for r in rows}


async def _read_records_compat(
    pool: ReadPool, stmt: Select[MigrationRecord]
) -> list[MigrationRecord]:
    live_cols = await _live_record_columns(pool)
    meta = TableInfo.of(MigrationRecord)
    present = [(name, col) for name, col in meta.columns.items() if name in live_cols]
    col_names = [name for name, _ in present]
    rows = await pool.all(stmt.columns(*(col for _, col in present)))
    return [MigrationRecord(**dict(zip(col_names, row, strict=True))) for row in rows]


def status_record_query(schema: str, status: MigrationStatusType) -> Select[MigrationRecord]:
    """Build a latest-row query on `_pgdm.migration_record` for `(schema, status)`."""
    return (
        select(MigrationRecord)
        .where(
            MigrationRecord.target_schema == schema,
            MigrationRecord.migration_status_type_id == status,
        )
        .order_by(MigrationRecord.migration_record_id.desc())
        .limit(1)
    )


async def latest_applied(
    pool: ReadPool,
    *,
    schema: str | None = None,
    target_schema: str | None = None,
) -> MigrationRecord | None:
    """Return the most recently applied `MigrationRecord` for `schema`, or None."""
    stmt = status_record_query(schema or target_schema or "public", MigrationStatusType.APPLIED)
    try:
        return await pool.one_or_none(stmt)
    except PostgresError as exc:
        if sqlstate_of(exc) == _OUTDATED_LEDGER_SQLSTATE:
            rows = await _read_records_compat(pool, stmt)
            return rows[0] if rows else None
        _reraise_unless_missing_ledger(pool, exc)
        return None


async def reclaim_and_fetch_latest(
    pool: Pool, *, schema: str
) -> tuple[MigrationRecord | None, MigrationRecord | None]:
    """Reclaim expired leases, reject active runners, and fetch latest APPLIED & FAILED in 1 RTT."""

    async def _fetch() -> tuple[list[Sequence[object]], list[MigrationRecord]]:
        async with pool.pipeline() as pipe:
            h_reclaim = pipe.add(MigrationLease.reclaim_stmt(schema))
            h_latest = pipe.add(latest_by_status_query(schema))
        return list(h_reclaim.all()), list(h_latest.all())

    reclaimed, rows = await _run_ledger_write_read(pool, _fetch, ([], []))
    await maybe_cancel_reclaimed(pool, reclaimed)
    active, applied, failed = unpack_latest_by_status(rows)
    _raise_if_active_running(active, schema)
    return applied, failed


async def find_already_applied_steps(
    pool: ReadPool,
    *,
    target_schema: str,
    version: str,
    checksum: UUID | None = None,
) -> dict[StepKey, int]:
    """Return per-step applied counts across prior FAILED attempts after latest APPLIED."""
    del checksum
    applied = await latest_applied(pool, schema=target_schema)
    min_id = applied.migration_record_id if applied is not None else 0
    try:
        failed_recs = await pool.all(
            select(MigrationRecord)
            .columns(MigrationRecord.migration_record_id)
            .where(
                MigrationRecord.target_schema == target_schema,
                MigrationRecord.version == version,
                MigrationRecord.migration_status_type_id == MigrationStatusType.FAILED,
                MigrationRecord.migration_record_id > min_id,
            )
        )
    except PostgresError as exc:
        _reraise_unless_missing_ledger(pool, exc)
        return {}
    rec_ids = [r[0] for r in failed_recs]
    if not rec_ids:
        return {}
    rows = await pool.all(
        select(MigrationStepRecord)
        .columns(
            MigrationStepRecord.migration_record_id,
            MigrationStepRecord.op_kind,
            MigrationStepRecord.target_table,
            MigrationStepRecord.sql_text,
            MigrationStepRecord.transactional,
        )
        .where(
            MigrationStepRecord.migration_record_id.in_any(rec_ids),
            MigrationStepRecord.migration_status_type_id == MigrationStatusType.APPLIED,
        )
    )
    per_attempt: dict[int, Counter[StepKey]] = {}
    for rec_id, op_kind, target_table, sql_text, tx in rows:
        key = StepKey(
            op_kind=op_kind, target_table=target_table, sql_text=sql_text, transactional=tx
        )
        per_attempt.setdefault(rec_id, Counter())[key] += 1
    merged: dict[StepKey, int] = {}
    for counts in per_attempt.values():
        for key, count in counts.items():
            merged[key] = max(merged.get(key, 0), count)
    return merged


async def record_step_event(pool: Pool, ev: StepRecordEvent) -> None:
    """Persist a `MigrationStepRecord` and matching `MigrationEventRecord` in 1 RTT."""
    async with pool.pipeline() as pipe:
        pipe.add(
            insert(MigrationStepRecord).values(
                MigrationStepRecord(
                    migration_record_id=ev.migration_record_id,
                    step_index=ev.step_index,
                    op_kind=ev.step.op_kind,
                    target_table=ev.step.target_table,
                    sql_text=ev.step.sql,
                    lock_mode_type_id=int(ev.step.lock_mode),
                    hazard_level_type_id=int(ev.step.hazard_level),
                    transactional=ev.step.transactional,
                    migration_status_type_id=int(ev.status),
                    duration_ms=ev.duration_ms,
                    error_detail=ev.error_detail,
                )
            )
        )
        pipe.add(
            insert(MigrationEventRecord).values(
                MigrationEventRecord(
                    migration_record_id=ev.migration_record_id,
                    migration_event_type_id=int(ev.event_type),
                    step_index=ev.step_index,
                    duration_ms=ev.duration_ms,
                    detail=ev.error_detail,
                )
            )
        )


async def migration_history(
    pool: ReadPool,
    *,
    schema: str | None = None,
) -> list[MigrationRecord]:
    """Return persisted `MigrationRecord` rows ordered chronologically."""
    q = select(MigrationRecord).order_by(MigrationRecord.migration_record_id)
    if schema is not None:
        q = q.where(MigrationRecord.target_schema == schema)
    try:
        return list(await pool.all(q))
    except PostgresError as exc:
        if sqlstate_of(exc) == _OUTDATED_LEDGER_SQLSTATE:
            return await _read_records_compat(pool, q)
        _reraise_unless_missing_ledger(pool, exc)
        return []


async def _ledger_children[T](
    pool: ReadPool,
    q: Select[T],
    rec_id_col: ColBase[int],
    *,
    migration_record_id: int | None,
    schema: str | None,
) -> list[T]:
    if migration_record_id is not None:
        q = q.where(rec_id_col == migration_record_id)
    elif schema is not None:
        q = q.join(MigrationRecord, on=rec_id_col == MigrationRecord.migration_record_id).where(
            MigrationRecord.target_schema == schema
        )
    try:
        return list(await pool.all(q))
    except PostgresError as exc:
        _reraise_unless_missing_ledger(pool, exc)
        return []


async def migration_steps(
    pool: ReadPool, *, migration_record_id: int | None = None, schema: str | None = None
) -> list[MigrationStepRecord]:
    """Return recorded step rows for a migration record or target schema."""
    q = select(MigrationStepRecord).order_by(
        MigrationStepRecord.migration_record_id, MigrationStepRecord.step_index
    )
    return await _ledger_children(
        pool,
        q,
        MigrationStepRecord.migration_record_id,
        migration_record_id=migration_record_id,
        schema=schema,
    )


async def migration_events(
    pool: ReadPool, *, migration_record_id: int | None = None, schema: str | None = None
) -> list[MigrationEventRecord]:
    """Return recorded audit event rows for a migration record or target schema."""
    q = select(MigrationEventRecord).order_by(MigrationEventRecord.migration_event_record_id)
    return await _ledger_children(
        pool,
        q,
        MigrationEventRecord.migration_record_id,
        migration_record_id=migration_record_id,
        schema=schema,
    )
