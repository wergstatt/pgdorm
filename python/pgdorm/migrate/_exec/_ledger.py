"""`_pgdorm` migration ledger bootstrap, layout stamp cache, writes, and history reads."""

import hashlib
import json
import os
import socket
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import assert_never
from uuid import UUID
from weakref import WeakKeyDictionary

from pgdorm._pgdorm import PostgresError, RustCompiledDdl, UniqueViolationError
from pgdorm.migrate._catalog import (
    PGDORM_SCHEMA,
    DdlAction,
    MigrationEventTypeEnum,
    MigrationLockError,
    MigrationModeEnum,
    MigrationStatusEnum,
    MigrationStep,
    PgClass,
    PgNamespace,
    PythonAction,
    QueryAction,
    SchemaSnapshot,
    introspect_schema,
    snapshot_from_tables,
)
from pgdorm.migrate._exec._schema import (
    PGDORM_LEDGER_TABLES,
    HazardLevelType,
    LedgerLayout,
    LockModeType,
    MigrationEventRecord,
    MigrationEventType,
    MigrationModeType,
    MigrationRecord,
    MigrationStatusType,
    MigrationStepRecord,
)
from pgdorm.migrate._plan import MigrationPlan, compile_plan, diff_snapshots, op_to_dict
from pgdorm.query import (
    Insert,
    Returning,
    Select,
    Update,
    currval,
    insert,
    not_exists,
    select,
    update,
)
from pgdorm.runtime import Pool, ReadPool, Transaction

_PGDORM_TYPE_TABLES = tuple(t for t in PGDORM_LEDGER_TABLES if t.__pg_is_type_table__)

# undefined_table, invalid_schema_name, undefined_column: the ledger changed under this pool.
STALE_LEDGER_SQLSTATES = frozenset({"42P01", "3F000", "42703"})
_KNOWN_LAYOUT: WeakKeyDictionary[ReadPool, UUID] = WeakKeyDictionary()


@cache
def ledger_fingerprint() -> UUID:
    snapshot = snapshot_from_tables(*PGDORM_LEDGER_TABLES, schema=PGDORM_SCHEMA).to_dict()
    raw = json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return UUID(bytes=hashlib.md5(raw, usedforsecurity=False).digest())


def knows_current_layout(pool: ReadPool) -> bool:
    return _KNOWN_LAYOUT.get(pool) == ledger_fingerprint()


def remember_current_layout(pool: ReadPool) -> None:
    _KNOWN_LAYOUT[pool] = ledger_fingerprint()


def forget_layout(pool: ReadPool) -> None:
    _KNOWN_LAYOUT.pop(pool, None)


def is_stale_ledger_error(exc: PostgresError) -> bool:
    return exc.sqlstate in STALE_LEDGER_SQLSTATES


async def stamped_layout_is_current(pool: ReadPool) -> bool:
    """Read the stamp (1 RTT) and remember it when it matches; a missing ledger reads as stale."""
    try:
        row = await pool.one_or_none(select(LedgerLayout))
    except PostgresError as exc:
        if not is_stale_ledger_error(exc):  # pragma: no cover - non-ledger failures propagate
            raise
        return False
    if row is None or row.fingerprint != ledger_fingerprint():
        return False
    remember_current_layout(pool)
    return True


async def stamp_layout(tx: Transaction) -> None:
    stamp = LedgerLayout(ledger_layout_id=1, fingerprint=ledger_fingerprint())
    await tx.execute(
        insert(LedgerLayout)
        .values(stamp)
        .on_conflict_do_update(
            LedgerLayout.ledger_layout_id, update_cols=[LedgerLayout.fingerprint]
        )
    )


async def ledger_tables_exist(pool: ReadPool) -> bool:
    """Whether a ledger exists at all, stamped or not (a ledger written by an older pgdorm)."""
    if knows_current_layout(pool) or await stamped_layout_is_current(pool):
        return True
    rows = await pool.all(
        select(PgClass)
        .columns(PgClass.relname)
        .join(PgNamespace)
        .where((PgNamespace.nspname == PGDORM_SCHEMA) & (PgClass.relname == "migration"))
    )
    return bool(rows)


async def read_ledger[R](pool: ReadPool, read: Callable[[], Awaitable[R]], empty: R) -> R:
    """Run a ledger read, answering `empty` when no ledger exists (retrying once if stale)."""
    for attempt in range(2):
        try:
            return await read() if await ledger_tables_exist(pool) else empty
        except PostgresError as exc:
            if attempt or not is_stale_ledger_error(exc):  # pragma: no cover
                raise
            forget_layout(pool)
    return empty  # pragma: no cover


def _runner_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


def _target_schema(pool: Pool, schema: str | None) -> str:
    return schema or pool._search_path or "public"


async def ensure_pgdorm_schema(pool: Pool) -> None:
    """Create or self-migrate `_pgdorm`; free once this pool has seen the current layout stamp."""
    if knows_current_layout(pool) or await stamped_layout_is_current(pool):
        return
    desired = snapshot_from_tables(*PGDORM_LEDGER_TABLES, schema=PGDORM_SCHEMA)
    # Serialize bootstrap/self-migration across concurrent workers via PgBouncer-safe advisory lock.
    async with pool.transaction() as tx:
        await tx.advisory_xact_lock("pgdorm:_pgdorm_bootstrap")
        if (
            await tx.one_or_none(select(PgNamespace).where(PgNamespace.nspname == PGDORM_SCHEMA))
            is None
        ):
            await tx._execute_ddl(RustCompiledDdl.create_schema(PGDORM_SCHEMA, if_not_exists=True))
        live = await introspect_schema(tx, PGDORM_SCHEMA, type_tables=_PGDORM_TYPE_TABLES)
        if ops := diff_snapshots(live, desired):
            plan = compile_plan(
                ops,
                schema=PGDORM_SCHEMA,
                version="self_bootstrap",
                title="ensure_pgdorm_schema",
                online=False,
            )
            for step in plan.steps:
                match step.action:
                    case DdlAction(ddl=d):
                        await tx._execute_ddl(d)
                    case QueryAction(query=q):
                        await tx._execute_compiled(q)
                    case PythonAction(fn=fn):  # pragma: no cover - _pgdorm bootstrap is pure DDL
                        await fn(tx)
                    case _:
                        assert_never(step.action)
        await stamp_layout(tx)
    remember_current_layout(pool)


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


async def acquire_running(
    pool: Pool,
    *,
    target_schema: str,
    plan: MigrationPlan,
    mode: MigrationModeEnum,
    parent_version: str | None,
    start_detail: str,
    lease_seconds: int = 300,
    steal_expired_lease: bool = True,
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
        ops_json=[op_to_dict(op) for op in plan.ops],
        schema_snapshot={},
        before_snapshot_hash=plan.before_snapshot_hash,
        locked_by=_runner_id(),
        lease_expires_at=now_utc + timedelta(seconds=lease_seconds),
    )
    try:
        # One Sync is one implicit transaction: a live lease rolls the reclaim back with it.
        async with pool.pipeline() as pipe:
            if steal_expired_lease:  # pragma: no branch - enabled by default for PgBouncer safety
                pipe.add(steal)
            inserted = pipe.add(insert(MigrationRecord).values(row).returning(MigrationRecord))
            pipe.add(_event_insert(MigrationEventTypeEnum.START, start_detail))
    except UniqueViolationError as exc:
        raise MigrationLockError(
            f"Another migration is currently running for schema {target_schema!r}"
        ) from exc
    return inserted.one().migration_id


def _event_insert(
    event_type: MigrationEventTypeEnum,
    detail: str | None,
    *,
    migration_id: int | None = None,
    step_index: int | None = None,
    duration_ms: int | None = None,
) -> Insert[MigrationEventRecord]:
    """An event row; without `migration_id` it joins the migration inserted earlier this Sync."""
    stmt = insert(MigrationEventRecord).values(
        MigrationEventRecord(
            migration_id=currval(MigrationRecord.migration_id)
            if migration_id is None
            else migration_id,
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
        if migration_id is None
        else stmt
    )


async def record_step(
    pool: Pool,
    *,
    migration_id: int,
    step_index: int,
    step: MigrationStep,
    status: MigrationStatusEnum,
    duration_ms: int,
    error_detail: str | None = None,
    event: tuple[MigrationEventTypeEnum, str | None] | None = None,
) -> None:
    """Record a step row, plus its `event` (STEP_OK / STEP_FAIL) in the same round trip."""
    async with pool.pipeline() as pipe:
        pipe.add(
            insert(MigrationStepRecord).values(
                MigrationStepRecord(
                    migration_id=migration_id,
                    step_index=step_index,
                    op_kind=step.op_kind,
                    target_table=step.target_table,
                    sql_text=step.sql,
                    lock_mode_type_id=LockModeType(step.lock_mode),
                    hazard_level_type_id=HazardLevelType(step.hazard_level),
                    transactional=step.transactional,
                    migration_status_type_id=MigrationStatusType(status),
                    duration_ms=duration_ms,
                    error_detail=error_detail,
                )
            )
        )
        if event is not None:
            event_type, detail = event
            pipe.add(
                _event_insert(
                    event_type,
                    detail,
                    migration_id=migration_id,
                    step_index=step_index,
                    duration_ms=duration_ms,
                )
            )


async def complete_migration(
    pool: Pool, *, migration_id: int, snapshot: SchemaSnapshot, duration_ms: int, detail: str
) -> MigrationRecord:
    """Mark the migration APPLIED and append its COMPLETE event in one round trip."""
    done_q = (
        update(MigrationRecord)
        .set(
            migration_status_type_id=MigrationStatusType.APPLIED,
            schema_snapshot=snapshot.to_dict(),
            after_snapshot_hash=snapshot.canonical_hash(),
            finished_at=datetime.now(UTC),
            duration_ms=duration_ms,
            locked_by=None,
            lease_expires_at=None,
        )
        .where(MigrationRecord.migration_id == migration_id)
        .returning(MigrationRecord)
    )
    async with pool.pipeline() as pipe:
        done = pipe.add(done_q)
        pipe.add(
            _event_insert(
                MigrationEventTypeEnum.COMPLETE,
                detail,
                migration_id=migration_id,
                duration_ms=duration_ms,
            )
        )
    return done.one()


async def _set_migration_status(
    pool: Pool,
    *,
    migration_id: int,
    status: MigrationStatusType,
    duration_ms: int,
    error_detail: str,
) -> None:
    await pool.execute(
        update(MigrationRecord)
        .set(
            migration_status_type_id=status,
            finished_at=datetime.now(UTC),
            duration_ms=duration_ms,
            locked_by=None,
            lease_expires_at=None,
            error_detail=error_detail,
        )
        .where(MigrationRecord.migration_id == migration_id)
    )


async def fail_migration(
    pool: Pool, *, migration_id: int, duration_ms: int, error_detail: str
) -> None:
    await _set_migration_status(
        pool,
        migration_id=migration_id,
        status=MigrationStatusType.FAILED,
        duration_ms=duration_ms,
        error_detail=error_detail,
    )


async def begin_rollback(
    pool: Pool, *, target_schema: str, migration_id: int, lease_seconds: int = 300
) -> MigrationRecord:
    """Reclaim expired leases and transition the latest APPLIED row to RUNNING in 1 RTT."""
    await ensure_pgdorm_schema(pool)
    now_utc = datetime.now(UTC)
    newer = MigrationRecord.alias("newer")
    claim = (
        update(MigrationRecord)
        .set(
            migration_status_type_id=MigrationStatusType.RUNNING,
            locked_by=_runner_id(),
            lease_expires_at=now_utc + timedelta(seconds=lease_seconds),
        )
        .where(
            (MigrationRecord.migration_id == migration_id)
            & (MigrationRecord.migration_status_type_id == MigrationStatusType.APPLIED)
            & not_exists(
                select(newer).where(
                    (newer.target_schema == target_schema)
                    & (newer.migration_status_type_id == MigrationStatusType.APPLIED)
                    & (newer.migration_id > migration_id)
                )
            )
        )
        .returning(MigrationRecord)
    )
    try:
        async with pool.pipeline() as pipe:
            pipe.add(_steal_expired_lease_query(target_schema, now_utc))
            claimed = pipe.add(claim)
    except UniqueViolationError as exc:
        raise MigrationLockError(
            f"Another migration is currently running for schema {target_schema!r}"
        ) from exc
    if not (rows := claimed.all()):
        raise MigrationLockError(
            f"Migration id={migration_id} is no longer in APPLIED state or has been superseded "
            "by a newer applied migration (concurrent upgrade, rollback, or state change)."
        )
    return rows[0]


def _complete_rollback_queries(
    *, migration_id: int, duration_ms: int, detail: str
) -> tuple[Returning[MigrationRecord], Insert[MigrationEventRecord]]:
    done_q = (
        update(MigrationRecord)
        .set(
            migration_status_type_id=MigrationStatusType.ROLLED_BACK,
            finished_at=datetime.now(UTC),
            duration_ms=duration_ms,
            locked_by=None,
            lease_expires_at=None,
            error_detail=None,
        )
        .where(MigrationRecord.migration_id == migration_id)
        .returning(MigrationRecord)
    )
    event_q = _event_insert(
        MigrationEventTypeEnum.ROLLBACK,
        detail,
        migration_id=migration_id,
        duration_ms=duration_ms,
    )
    return done_q, event_q


async def complete_rollback(
    pool: Pool, *, migration_id: int, duration_ms: int, detail: str
) -> MigrationRecord:
    """Mark the migration ROLLED_BACK and append its ROLLBACK event in one round trip."""
    done_q, event_q = _complete_rollback_queries(
        migration_id=migration_id, duration_ms=duration_ms, detail=detail
    )
    async with pool.pipeline() as pipe:
        done = pipe.add(done_q)
        pipe.add(event_q)
    return done.one()


async def complete_rollback_in_tx(
    tx: Transaction, *, migration_id: int, duration_ms: int, detail: str
) -> MigrationRecord:
    """Atomically mark ROLLED_BACK and log its ROLLBACK event inside an active DDL transaction."""
    done_q, event_q = _complete_rollback_queries(
        migration_id=migration_id, duration_ms=duration_ms, detail=detail
    )
    async with tx.pipeline(commit=False) as pipe:
        done = pipe.add(done_q)
        pipe.add(event_q)
    return done.one()


async def abort_rollback(
    pool: Pool, *, migration_id: int, duration_ms: int, error_detail: str
) -> None:
    """Restore a RUNNING rollback back to APPLIED when failure occurred before any DDL committed."""
    await _set_migration_status(
        pool,
        migration_id=migration_id,
        status=MigrationStatusType.APPLIED,
        duration_ms=duration_ms,
        error_detail=error_detail,
    )


async def list_applied_and_dirty_failed(
    pool: Pool,
    *,
    target_schema: str,
    include_forward_partial: bool = True,
) -> tuple[list[MigrationRecord], MigrationRecord | None]:
    """Read APPLIED history and detect any newer dirty FAILED migration in 1 RTT."""
    query = (
        select(MigrationRecord)
        .where(
            (MigrationRecord.target_schema == target_schema)
            & MigrationRecord.migration_status_type_id.in_any(
                [MigrationStatusType.APPLIED, MigrationStatusType.FAILED]
            )
        )
        .order_by(MigrationRecord.migration_id.asc())
    )
    rows = await read_ledger(pool, lambda: pool.all(query), [])
    applied = [r for r in rows if r.migration_status_type_id is MigrationStatusType.APPLIED]
    latest_id = applied[-1].migration_id if applied else 0
    for rec in reversed(rows):
        if rec.migration_id <= latest_id:
            break
        if rec.schema_snapshot:
            return applied, rec
        if include_forward_partial:
            steps = await migration_steps(pool, migration_id=rec.migration_id)
            if any(
                s.migration_status_type_id is MigrationStatusType.APPLIED or not s.transactional
                for s in steps
            ):
                return applied, rec
    return applied, None


async def record_baseline(
    pool: Pool,
    *,
    target_schema: str,
    version: str,
    title: str,
    checksum: UUID,
    snapshot: SchemaSnapshot,
) -> MigrationRecord:
    """Atomically acquire the RUNNING slot, mark BASELINE APPLIED, and emit its event in 1 RTT."""
    await ensure_pgdorm_schema(pool)
    row = MigrationRecord(
        target_schema=target_schema,
        version=version,
        parent_version=None,
        title=title,
        migration_mode_type_id=MigrationModeType.BASELINE,
        migration_status_type_id=MigrationStatusType.RUNNING,
        checksum=checksum,
        ops_json=[],
        schema_snapshot=snapshot.to_dict(),
        after_snapshot_hash=snapshot.canonical_hash(),
        finished_at=datetime.now(UTC),
        duration_ms=0,
    )
    finish = (
        update(MigrationRecord)
        .set(migration_status_type_id=MigrationStatusType.APPLIED)
        .where(
            (MigrationRecord.target_schema == target_schema)
            & (MigrationRecord.migration_status_type_id == MigrationStatusType.RUNNING)
        )
        .returning(MigrationRecord)
    )
    try:
        async with pool.pipeline() as pipe:
            pipe.add(insert(MigrationRecord).values(row))
            applied = pipe.add(finish)
            pipe.add(
                _event_insert(
                    MigrationEventTypeEnum.BASELINE,
                    f"Baselined schema {target_schema!r} at {version!r}",
                )
            )
    except UniqueViolationError as exc:
        raise MigrationLockError(
            f"Another migration is currently running for schema {target_schema!r}"
        ) from exc
    return applied.one()


def _applied_query(target_schema: str, *, desc: bool = False) -> Select[MigrationRecord]:
    order = MigrationRecord.migration_id.desc() if desc else MigrationRecord.migration_id.asc()
    return (
        select(MigrationRecord)
        .where(
            (MigrationRecord.target_schema == target_schema)
            & (MigrationRecord.migration_status_type_id == MigrationStatusType.APPLIED)
        )
        .order_by(order)
    )


async def latest_applied(
    pool: Pool, *, target_schema: str
) -> tuple[MigrationRecord, SchemaSnapshot] | None:
    row = await read_ledger(
        pool, lambda: pool.one_or_none(_applied_query(target_schema, desc=True).limit(1)), None
    )
    return None if row is None else (row, SchemaSnapshot.from_dict(row.schema_snapshot))


async def list_applied(pool: Pool, *, target_schema: str) -> list[MigrationRecord]:
    return await read_ledger(pool, lambda: pool.all(_applied_query(target_schema)), [])


async def migration_history(pool: Pool, *, schema: str | None = None) -> list[MigrationRecord]:
    """Return all `_pgdorm.migration` rows for `schema` as hydrated `MigrationRecord`s."""
    query = (
        select(MigrationRecord)
        .where(MigrationRecord.target_schema == _target_schema(pool, schema))
        .order_by(MigrationRecord.migration_id.asc())
    )
    return await read_ledger(pool, lambda: pool.all(query), [])


async def migration_steps(
    pool: Pool, *, schema: str | None = None, migration_id: int | None = None
) -> list[MigrationStepRecord]:
    base = select(MigrationStepRecord)
    query = (
        base.where(MigrationStepRecord.migration_id == migration_id).order_by(
            MigrationStepRecord.migration_step_id.asc()
        )
        if migration_id is not None
        else base.join(MigrationRecord)
        .where(MigrationRecord.target_schema == _target_schema(pool, schema))
        .order_by(
            MigrationStepRecord.migration_id.asc(),
            MigrationStepRecord.migration_step_id.asc(),
        )
    )
    return await read_ledger(pool, lambda: pool.all(query), [])


async def migration_events(
    pool: Pool, *, schema: str | None = None, migration_id: int | None = None
) -> list[MigrationEventRecord]:
    base = select(MigrationEventRecord)
    query = (
        base.where(MigrationEventRecord.migration_id == migration_id)
        if migration_id is not None
        else base.join(MigrationRecord).where(
            MigrationRecord.target_schema == _target_schema(pool, schema)
        )
    ).order_by(MigrationEventRecord.migration_event_id.asc())
    return await read_ledger(pool, lambda: pool.all(query), [])
