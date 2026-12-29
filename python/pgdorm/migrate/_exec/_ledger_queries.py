"""Read/write queries against `_pgdm` migration ledger tables."""

from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from uuid import UUID

from pgdorm.migrate._catalog import (
    MigrationError,
    MigrationLockError,
    SchemaSnapshot,
)
from pgdorm.migrate._exec._ledger import (
    _BOOTSTRAPPED_POOLS,
    _OUTDATED_LEDGER_SQLSTATE,
    _is_missing_ledger_error,
    _pool_token,
    ensure_pgdorm_schema,
)
from pgdorm.migrate._exec._ledger_models import (
    MigrationEventRecord,
    MigrationRecord,
    MigrationStatusType,
    MigrationStepRecord,
)
from pgdorm.migrate._exec._policy import StepKey, StepRecordEvent
from pgdorm.migrate.enums import MigrationEventTypeEnum, MigrationStatusEnum
from pgdorm.model import Int4, cast, lit
from pgdorm.query import insert, select, update
from pgdorm.runtime import Pool, PostgresError, ReadPool, sqlstate_of

_RECORDED_SNAPSHOTS: dict[str, SchemaSnapshot] = {}


def _reraise_unless_missing_ledger(pool: ReadPool, exc: Exception) -> None:
    if not _is_missing_ledger_error(exc):
        raise exc
    _BOOTSTRAPPED_POOLS.discard(_pool_token(pool))


async def maybe_upgrade_ledger_on_42703(pool: ReadPool, exc: Exception) -> bool:
    """Self-migrate an outdated `_pgdm` schema on `42703` when given a writable `Pool`."""
    if sqlstate_of(exc) != _OUTDATED_LEDGER_SQLSTATE:
        return False
    if isinstance(pool, Pool):
        _BOOTSTRAPPED_POOLS.discard(_pool_token(pool))
        await ensure_pgdorm_schema(pool)
        return True
    raise MigrationError(
        "Internal '_pgdm' ledger schema is outdated; run ensure_pgdorm_schema() "
        "or a migration command with a read-write Pool to upgrade it."
    ) from exc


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


async def _run_ledger_read[T](pool: ReadPool, fn: Callable[[], Awaitable[T]], default: T) -> T:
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


def prune_stale_failed(
    applied: MigrationRecord | None, failed: MigrationRecord | None
) -> MigrationRecord | None:
    if (
        failed is not None
        and applied is not None
        and failed.migration_record_id <= applied.migration_record_id
    ):
        return None
    return failed


async def latest_applied(
    pool: ReadPool,
    *,
    schema: str | None = None,
    target_schema: str | None = None,
) -> MigrationRecord | None:
    """Return the most recently applied `MigrationRecord` for `schema`, or None."""
    eff_schema = schema or target_schema or "public"
    stmt = (
        select(MigrationRecord)
        .where(
            MigrationRecord.target_schema == eff_schema,
            MigrationRecord.migration_status_type_id == MigrationStatusType.APPLIED,
        )
        .order_by(MigrationRecord.migration_record_id.desc())
        .limit(1)
    )
    return await _run_ledger_read(pool, lambda: pool.one_or_none(stmt), None)


async def latest_applied_and_failed(
    pool: ReadPool,
    *,
    schema: str,
) -> tuple[MigrationRecord | None, MigrationRecord | None]:
    """Fetch latest APPLIED and latest FAILED record for `schema` in 1 RTT."""

    async def _fetch() -> tuple[MigrationRecord | None, MigrationRecord | None]:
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
        applied = h_app.one_or_none()
        return applied, prune_stale_failed(applied, h_fail.one_or_none())

    return await _run_ledger_read(pool, _fetch, (None, None))


async def find_already_applied_steps(
    pool: ReadPool,
    *,
    target_schema: str,
    version: str,
    checksum: UUID,
) -> dict[StepKey, int]:
    """Return per-step applied counts across prior FAILED attempts after latest APPLIED."""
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
    for rec_id, op_kind, target_table, sql_text, transactional in rows:
        key = StepKey(
            op_kind=op_kind,
            target_table=target_table,
            sql_text=sql_text,
            transactional=transactional,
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
    return list(await _run_ledger_read(pool, lambda: pool.all(q), ()))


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
