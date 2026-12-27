"""Read/write queries against `_pgdm` migration ledger tables."""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Protocol, runtime_checkable
from uuid import UUID

from pgdorm.migrate._catalog import MigrationLockError, SchemaSnapshot
from pgdorm.migrate._exec._ledger_models import (
    LegacyMigrationRecord,
    MigrationEventRecord,
    MigrationRecord,
    MigrationStatusType,
    MigrationStepRecord,
)
from pgdorm.migrate._exec._policy import StepRecordEvent
from pgdorm.migrate.enums import MigrationEventTypeEnum, MigrationStatusEnum
from pgdorm.model import Int4, cast, func, lit
from pgdorm.query import insert, select, select_expr, update
from pgdorm.runtime import Pool, PostgresError, ReadPool

_MISSING_LEDGER_SQLSTATES: frozenset[str] = frozenset({"42P01", "3F000", "42703"})
_BOOTSTRAPPED_POOLS: set[tuple[int, str]] = set()
_RECORDED_SNAPSHOTS: dict[str, SchemaSnapshot] = {}


@runtime_checkable
class _HasEngine(Protocol):
    _engine: object


@runtime_checkable
class _HasDsn(Protocol):
    @property
    def dsn(self) -> str: ...


@runtime_checkable
class _HasSqlstate(Protocol):
    sqlstate: str | None


def _pool_token(pool: object) -> tuple[int, str]:
    eng = pool._engine if isinstance(pool, _HasEngine) else pool
    dsn = (
        pool.dsn
        if isinstance(pool, _HasDsn) and pool.dsn
        else (eng.dsn if isinstance(eng, _HasDsn) and eng.dsn else "")
    )
    return (id(eng), dsn)


def _is_missing_ledger_error(exc: Exception) -> bool:
    return isinstance(exc, _HasSqlstate) and exc.sqlstate in _MISSING_LEDGER_SQLSTATES


def _reraise_unless_missing_ledger(pool: ReadPool, exc: Exception) -> None:
    if not _is_missing_ledger_error(exc):
        raise exc
    _BOOTSTRAPPED_POOLS.discard(_pool_token(pool))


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


async def latest_applied(
    pool: ReadPool,
    *,
    schema: str | None = None,
    target_schema: str | None = None,
) -> MigrationRecord | None:
    """Return the most recently applied `MigrationRecord` for `schema`, or None."""
    eff_schema = schema or target_schema or "public"
    try:
        return await pool.one_or_none(
            select(MigrationRecord)
            .where(
                MigrationRecord.target_schema == eff_schema,
                MigrationRecord.migration_status_type_id == MigrationStatusType.APPLIED,
            )
            .order_by(MigrationRecord.migration_record_id.desc())
            .limit(1)
        )
    except PostgresError as exc:
        _reraise_unless_missing_ledger(pool, exc)
        return None


async def latest_applied_and_failed(
    pool: ReadPool,
    *,
    schema: str,
) -> tuple[MigrationRecord | None, MigrationRecord | None]:
    """Fetch latest APPLIED and latest FAILED record for `schema` in 1 RTT."""
    try:
        async with pool.pipeline() as pipe:
            h_app = pipe.add(
                select(MigrationRecord)
                .where(
                    MigrationRecord.target_schema == schema,
                    MigrationRecord.migration_status_type_id == MigrationStatusType.APPLIED,
                )
                .order_by(MigrationRecord.migration_record_id.desc())
                .limit(1)
            )
            h_fail = pipe.add(
                select(MigrationRecord)
                .where(
                    MigrationRecord.target_schema == schema,
                    MigrationRecord.migration_status_type_id == MigrationStatusType.FAILED,
                )
                .order_by(MigrationRecord.migration_record_id.desc())
                .limit(1)
            )
    except PostgresError as exc:
        _reraise_unless_missing_ledger(pool, exc)
        return None, None
    applied = h_app.one_or_none()
    failed = h_fail.one_or_none()
    if (
        failed is not None
        and applied is not None
        and failed.migration_record_id <= applied.migration_record_id
    ):
        failed = None
    return applied, failed


async def find_already_applied_steps(
    pool: ReadPool,
    *,
    target_schema: str,
    version: str,
    checksum: UUID,
) -> frozenset[int]:
    """Return step indices already APPLIED in prior FAILED attempts after latest APPLIED."""
    applied = await latest_applied(pool, schema=target_schema)
    min_id = applied.migration_record_id if applied is not None else 0
    try:
        failed_recs = await pool.all(
            select(MigrationRecord)
            .columns(MigrationRecord.migration_record_id)
            .where(
                MigrationRecord.target_schema == target_schema,
                MigrationRecord.version == version,
                MigrationRecord.checksum == checksum,
                MigrationRecord.migration_status_type_id == MigrationStatusType.FAILED,
                MigrationRecord.migration_record_id > min_id,
            )
        )
    except PostgresError as exc:
        _reraise_unless_missing_ledger(pool, exc)
        return frozenset()
    rec_ids = [r[0] for r in failed_recs]
    if not rec_ids:
        return frozenset()
    rows = await pool.all(
        select(MigrationStepRecord)
        .columns(MigrationStepRecord.step_index)
        .where(
            MigrationStepRecord.migration_record_id.in_any(rec_ids),
            MigrationStepRecord.migration_status_type_id == MigrationStatusType.APPLIED,
        )
    )
    return frozenset(int(r[0]) for r in rows)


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


async def complete_migration(
    pool: Pool,
    migration_record_id: int,
    *,
    after_snapshot_hash: str | None = None,
    snapshot: SchemaSnapshot | None = None,
    duration_ms: int | None = None,
    detail: str | None = None,
) -> MigrationRecord:
    """Mark a RUNNING migration record `APPLIED` and append a `COMPLETE` audit event in 1 RTT."""
    now = datetime.now(UTC)
    eff_hash = (
        after_snapshot_hash
        if after_snapshot_hash is not None
        else (snapshot.canonical_hash() if snapshot is not None else None)
    )
    upd = (
        update(MigrationRecord)
        .set(
            migration_status_type_id=int(MigrationStatusEnum.APPLIED),
            finished_at=now,
            locked_by=None,
            lease_expires_at=None,
            duration_ms=duration_ms,
            **({"after_snapshot_hash": eff_hash} if eff_hash is not None else {}),
        )
        .where(
            MigrationRecord.migration_record_id == migration_record_id,
            MigrationRecord.migration_status_type_id == MigrationStatusType.RUNNING,
        )
        .returning(MigrationRecord)
    )
    ev_ins = insert(MigrationEventRecord).from_select(
        select(MigrationRecord)
        .columns(
            MigrationRecord.migration_record_id,
            cast(lit(int(MigrationEventTypeEnum.COMPLETE)), Int4),
            cast(lit(duration_ms), Int4),
            cast(lit(detail), "text", returns=str),
        )
        .where(
            MigrationRecord.migration_record_id == migration_record_id,
            MigrationRecord.finished_at == now,
        ),
        (
            MigrationEventRecord.migration_record_id,
            MigrationEventRecord.migration_event_type_id,
            MigrationEventRecord.duration_ms,
            MigrationEventRecord.detail,
        ),
    )
    async with pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        h_rec = pipe.add(upd)
        pipe.add(ev_ins)
    rec = h_rec.one_or_none()
    if rec is None:
        raise MigrationLockError(
            f"Cannot complete migration record {migration_record_id}: lease no longer RUNNING"
        )
    return rec


async def fail_migration(
    pool: Pool,
    migration_record_id: int,
    *,
    error_detail: str,
    duration_ms: int | None = None,
) -> MigrationRecord | None:
    """Mark a migration record `FAILED` with diagnostic details and release its lease."""
    return await pool.one_or_none(
        update(MigrationRecord)
        .set(
            migration_status_type_id=int(MigrationStatusEnum.FAILED),
            finished_at=datetime.now(UTC),
            locked_by=None,
            lease_expires_at=None,
            duration_ms=duration_ms,
            error_detail=error_detail,
        )
        .where(MigrationRecord.migration_record_id == migration_record_id)
        .returning(MigrationRecord)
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
        _reraise_unless_missing_ledger(pool, exc)
        return []


async def migration_steps(
    pool: ReadPool,
    *,
    migration_record_id: int | None = None,
    schema: str | None = None,
) -> list[MigrationStepRecord]:
    """Return recorded step rows for a migration record or target schema."""
    q = select(MigrationStepRecord).order_by(
        MigrationStepRecord.migration_record_id, MigrationStepRecord.step_index
    )
    if migration_record_id is not None:
        q = q.where(MigrationStepRecord.migration_record_id == migration_record_id)
    elif schema is not None:
        q = q.join(
            MigrationRecord,
            on=MigrationStepRecord.migration_record_id == MigrationRecord.migration_record_id,
        ).where(MigrationRecord.target_schema == schema)
    try:
        return list(await pool.all(q))
    except PostgresError as exc:
        _reraise_unless_missing_ledger(pool, exc)
        return []


async def migration_events(
    pool: ReadPool,
    *,
    migration_record_id: int | None = None,
    schema: str | None = None,
) -> list[MigrationEventRecord]:
    """Return recorded audit event rows for a migration record or target schema."""
    q = select(MigrationEventRecord).order_by(MigrationEventRecord.migration_event_record_id)
    if migration_record_id is not None:
        q = q.where(MigrationEventRecord.migration_record_id == migration_record_id)
    elif schema is not None:
        q = q.join(
            MigrationRecord,
            on=MigrationEventRecord.migration_record_id == MigrationRecord.migration_record_id,
        ).where(MigrationRecord.target_schema == schema)
    try:
        return list(await pool.all(q))
    except PostgresError as exc:
        _reraise_unless_missing_ledger(pool, exc)
        return []


async def cancel_stale_backends(pool: Pool, pids: Sequence[int]) -> None:
    """Cancel PostgreSQL backends that held expired migration leases (excluding own PID)."""
    unique_pids = tuple(dict.fromkeys(pids))
    async with pool.transaction() as tx:
        my_pid = int(await tx.scalar(select_expr(func("pg_backend_pid", returns=int))))
        targets = [pid for pid in unique_pids if pid != my_pid]
        if targets:
            async with tx.pipeline(commit=True) as pipe:
                for pid in targets:
                    pipe.add(
                        select_expr(
                            func("pg_cancel_backend", cast(lit(pid), Int4))
                        ).allow_unprobeable(
                            reason="cancel stale backend after reclaiming expired migration lease"
                        )
                    )


async def maybe_cancel_reclaimed(pool: Pool, rows: Sequence[Sequence[object]]) -> None:
    """Cancel any non-null backend PIDs returned from an expired-lease reclaim update."""
    reclaimed = [r[0] for r in rows if isinstance(r[0], int)]
    if reclaimed:
        await cancel_stale_backends(pool, reclaimed)


async def set_lease_backend_pid(pool: Pool, migration_record_id: int, backend_pid: int) -> bool:
    """Record active backend PID on a RUNNING lease; return False if lease was lost."""
    row = await pool.one_or_none(
        update(MigrationRecord)
        .set(backend_pid=backend_pid)
        .where(
            MigrationRecord.migration_record_id == migration_record_id,
            MigrationRecord.migration_status_type_id == MigrationStatusType.RUNNING,
        )
        .returning(MigrationRecord.migration_record_id)
    )
    return row is not None


async def is_lease_running(pool: ReadPool, migration_record_id: int) -> bool:
    """Return True if `migration_record_id` is still in `RUNNING` status."""
    row = await pool.one_or_none(
        select(MigrationRecord)
        .columns(MigrationRecord.migration_status_type_id)
        .where(MigrationRecord.migration_record_id == migration_record_id)
    )
    return row is not None and int(row[0]) == int(MigrationStatusEnum.RUNNING)


async def adopted_history(
    pool: ReadPool,
    *,
    schema: str | None = None,
) -> list[LegacyMigrationRecord]:
    """Return imported Alembic / Django legacy migration provenance records."""
    q = select(LegacyMigrationRecord).order_by(LegacyMigrationRecord.legacy_migration_record_id)
    if schema is not None:
        q = q.where(LegacyMigrationRecord.target_schema == schema)
    try:
        return list(await pool.all(q))
    except PostgresError as exc:
        _reraise_unless_missing_ledger(pool, exc)
        return []
