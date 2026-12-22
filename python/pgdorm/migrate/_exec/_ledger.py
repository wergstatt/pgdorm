"""`_pgdorm` migration ledger writes, lease acquisition/renewal, and completion transitions."""

import os
import socket
from datetime import UTC, datetime, timedelta

from pgdorm._pgdorm import UniqueViolationError
from pgdorm.migrate._catalog import (
    HistoryDivergenceError,
    MigrationEventTypeEnum,
    MigrationLockError,
    MigrationModeEnum,
    SchemaSnapshot,
)
from pgdorm.migrate._exec._ledger_queries import (
    ACTIVE_LEASE,
    STALE_LEDGER_SQLSTATES,
    _applied_and_failed_query,
    _applied_query,
    ensure_pgdorm_schema,
    fetch_failed_attempt_steps,
    forget_layout,
    is_stale_ledger_error,
    knows_current_layout,
    latest_applied,
    latest_failed_after,
    ledger_fingerprint,
    ledger_tables_exist,
    list_applied,
    list_applied_and_failed,
    migration_events,
    migration_history,
    migration_steps,
    read_ledger,
    remember_current_layout,
    stamped_layout_is_current,
    table_exists,
)
from pgdorm.migrate._exec._policy import StepRecordEvent
from pgdorm.migrate._exec._schema import (
    HazardLevelType,
    LockModeType,
    MigrationEventRecord,
    MigrationEventType,
    MigrationModeType,
    MigrationRecord,
    MigrationStatusType,
    MigrationStepRecord,
)
from pgdorm.migrate._plan import MigrationPlan
from pgdorm.query import Insert, Update, currval, insert, update
from pgdorm.runtime import Pipeline, Pool

__all__ = [
    "ACTIVE_LEASE",
    "STALE_LEDGER_SQLSTATES",
    "_applied_and_failed_query",
    "_applied_query",
    "_renew_lease_query",
    "acquire_running",
    "complete_migration",
    "ensure_pgdorm_schema",
    "fail_migration",
    "fetch_failed_attempt_steps",
    "forget_layout",
    "is_stale_ledger_error",
    "knows_current_layout",
    "latest_applied",
    "latest_failed_after",
    "ledger_fingerprint",
    "ledger_tables_exist",
    "list_applied",
    "list_applied_and_failed",
    "migration_events",
    "migration_history",
    "migration_steps",
    "read_ledger",
    "record_step",
    "record_step_with_lease",
    "remember_current_layout",
    "stamped_layout_is_current",
    "table_exists",
]


def _runner_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


def _snapshot_managed_schemas(snapshot: SchemaSnapshot) -> list[str]:
    found = {
        snapshot.schema,
        *snapshot.schemas,
        *(t.schema or snapshot.schema for t in snapshot.tables.values()),
    }
    return sorted(found)


def _steal_expired_lease_query(target_schema: str, now_utc: datetime) -> Update[MigrationRecord]:
    return (
        update(MigrationRecord)
        .set(
            migration_status_type_id=MigrationStatusType.FAILED,
            finished_at=now_utc,
            error_detail="Migration lease expired and was reclaimed",
        )
        .where(
            (MigrationRecord.target_schema == target_schema)
            & (MigrationRecord.migration_status_type_id == MigrationStatusType.RUNNING)
            & (MigrationRecord.lease_expires_at < now_utc)
        )
    )


def _event_insert(
    event_type: MigrationEventTypeEnum,
    detail: str | None,
    *,
    migration_record_id: int | None = None,
    step_index: int | None = None,
    duration_ms: int | None = None,
) -> Insert[MigrationEventRecord]:
    """An event row; without `migration_record_id` it joins the row inserted earlier this Sync."""
    stmt = insert(MigrationEventRecord).values(
        MigrationEventRecord(
            migration_record_id=currval(MigrationRecord.migration_record_id)
            if migration_record_id is None
            else migration_record_id,
            migration_event_type_id=MigrationEventType(event_type),
            step_index=step_index,
            duration_ms=duration_ms,
            detail=detail,
        )
    )
    return (
        stmt.allow_unprobeable(
            reason="uses currval() chained to preceding pipelined migration INSERT in 1 RTT"
        )
        if migration_record_id is None
        else stmt
    )


def _renew_lease_query(migration_record_id: int, lease_seconds: int) -> Update[MigrationRecord]:
    new_expiry = datetime.now(UTC) + timedelta(seconds=lease_seconds)
    return (
        update(MigrationRecord)
        .set(lease_expires_at=new_expiry)
        .where(
            (MigrationRecord.migration_record_id == migration_record_id)
            & (MigrationRecord.migration_status_type_id == MigrationStatusType.RUNNING)
        )
    )


async def acquire_running(
    pool: Pool,
    *,
    target_schema: str,
    plan: MigrationPlan,
    mode: MigrationModeEnum,
    parent_version: str | None,
    start_detail: str,
    lease_seconds: int = 300,
    verify_parent: bool = False,
) -> int:
    """Reclaim an expired lease, insert the RUNNING row and its START event in one round trip."""
    await ensure_pgdorm_schema(pool)
    now_utc = datetime.now(UTC)
    steal = _steal_expired_lease_query(target_schema, now_utc)
    row = MigrationRecord(
        target_schema=target_schema,
        version=plan.version,
        parent_version=parent_version,
        title=plan.title,
        migration_mode_type_id=MigrationModeType(mode),
        migration_status_type_id=MigrationStatusType.RUNNING,
        checksum=plan.checksum,
        before_snapshot_hash=plan.before_snapshot_hash,
        locked_by=_runner_id(),
        lease_expires_at=now_utc + timedelta(seconds=lease_seconds),
    )
    try:
        async with pool.pipeline() as pipe:
            pipe.add(steal)
            inserted = pipe.add(insert(MigrationRecord).values(row).returning(MigrationRecord))
            pipe.add(_event_insert(MigrationEventTypeEnum.START, start_detail))
            latest_h = (
                pipe.add(_applied_query(target_schema, desc=True).limit(1))
                if verify_parent
                else None
            )
    except UniqueViolationError as exc:
        raise MigrationLockError(
            f"Another migration is currently running for schema {target_schema!r}"
        ) from exc
    record_id = inserted.one().migration_record_id
    if latest_h is not None:
        actual = latest_h.one_or_none()
        actual_ver = actual.version if actual is not None else None
        if actual_ver != parent_version:
            detail = (
                f"Concurrent migration changed {target_schema!r} head from "
                f"{parent_version!r} to {actual_ver!r} before lock acquisition"
            )
            await fail_migration(
                pool, migration_record_id=record_id, duration_ms=0, error_detail=detail
            )
            raise HistoryDivergenceError(f"{detail}; re-read history and retry.")
    return record_id


def _enqueue_step_record(pipe: Pipeline, record: StepRecordEvent) -> None:
    step = record.step
    pipe.add(
        insert(MigrationStepRecord).values(
            MigrationStepRecord(
                migration_record_id=record.migration_record_id,
                step_index=record.step_index,
                op_kind=step.op_kind,
                target_table=step.target_table,
                sql_text=step.sql,
                lock_mode_type_id=LockModeType(step.lock_mode),
                hazard_level_type_id=HazardLevelType(step.hazard_level),
                transactional=step.transactional,
                migration_status_type_id=MigrationStatusType(record.status),
                duration_ms=record.duration_ms,
                error_detail=record.error_detail,
            )
        )
    )
    pipe.add(
        _event_insert(
            record.event_type,
            record.detail,
            migration_record_id=record.migration_record_id,
            step_index=record.step_index,
            duration_ms=record.duration_ms,
        )
    )


async def record_step(pool: Pool, *, record: StepRecordEvent) -> None:
    """Record a step row plus its event (STEP_OK / STEP_FAIL) in one round trip."""
    async with pool.pipeline() as pipe:
        _enqueue_step_record(pipe, record)


async def record_step_with_lease(
    pool: Pool, *, record: StepRecordEvent, lease_seconds: int
) -> None:
    """Renew lease and record an applied step + STEP_OK event in one round trip."""
    async with pool.pipeline() as pipe:
        h_renew = pipe.add(_renew_lease_query(record.migration_record_id, lease_seconds))
        _enqueue_step_record(pipe, record)
    if h_renew.rows_affected == 0:
        raise MigrationLockError(
            f"Migration lease for record {record.migration_record_id} was lost or reclaimed"
        )


async def complete_migration(
    pool: Pool,
    *,
    migration_record_id: int,
    snapshot: SchemaSnapshot,
    duration_ms: int,
    detail: str,
    event_type: MigrationEventTypeEnum = MigrationEventTypeEnum.COMPLETE,
) -> MigrationRecord:
    """Mark the migration APPLIED and append its completion event in one round trip."""
    done_q = (
        update(MigrationRecord)
        .set(
            migration_status_type_id=MigrationStatusType.APPLIED,
            managed_schemas=_snapshot_managed_schemas(snapshot),
            after_snapshot_hash=snapshot.canonical_hash(),
            finished_at=datetime.now(UTC),
            duration_ms=duration_ms,
            locked_by=None,
            lease_expires_at=None,
        )
        .where(
            (MigrationRecord.migration_record_id == migration_record_id)
            & (MigrationRecord.migration_status_type_id == MigrationStatusType.RUNNING)
        )
        .returning(MigrationRecord)
    )
    async with pool.pipeline() as pipe:
        done = pipe.add(done_q)
        pipe.add(
            _event_insert(
                event_type,
                detail,
                migration_record_id=migration_record_id,
                duration_ms=duration_ms,
            )
        )
    rec = done.one_or_none()
    if rec is None:
        raise MigrationLockError(
            f"Migration lease for record {migration_record_id} was lost before completion"
        )
    return rec


async def fail_migration(
    pool: Pool, *, migration_record_id: int, duration_ms: int, error_detail: str
) -> None:
    await pool.execute(
        update(MigrationRecord)
        .set(
            migration_status_type_id=MigrationStatusType.FAILED,
            finished_at=datetime.now(UTC),
            duration_ms=duration_ms,
            locked_by=None,
            lease_expires_at=None,
            error_detail=error_detail,
        )
        .where(MigrationRecord.migration_record_id == migration_record_id)
    )
