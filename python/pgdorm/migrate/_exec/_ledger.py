"""`_pgdorm` migration ledger bootstrap, layout stamp cache, writes, and history reads."""

import hashlib
import json
import os
import socket
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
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
from pgdorm.migrate._plan import MigrationPlan, compile_plan, diff_snapshots
from pgdorm.query import (
    Insert,
    Select,
    Update,
    currval,
    insert,
    select,
    update,
)
from pgdorm.runtime import Pool, ReadPool, Transaction

_PGDORM_TYPE_TABLES = tuple(t for t in PGDORM_LEDGER_TABLES if t.__pg_is_type_table__)

# undefined_table, invalid_schema_name, undefined_column: the ledger changed under this pool.
STALE_LEDGER_SQLSTATES = frozenset({"42P01", "3F000", "42703"})
_KNOWN_LAYOUT: WeakKeyDictionary[ReadPool, UUID] = WeakKeyDictionary()
ACTIVE_LEASE: ContextVar[tuple[int, int] | None] = ContextVar("pgdorm_active_lease", default=None)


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
        .where((PgNamespace.nspname == PGDORM_SCHEMA) & (PgClass.relname == "migration_record"))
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


def _snapshot_managed_schemas(snapshot: SchemaSnapshot) -> list[str]:
    found = {
        snapshot.schema,
        *snapshot.schemas,
        *(t.schema or snapshot.schema for t in snapshot.tables.values()),
    }
    return sorted(found)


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
                    case PythonAction():  # pragma: no cover - pure DDL
                        raise AssertionError("Bootstrap plan contains non-DDL step")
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
    return inserted.one().migration_record_id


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


async def renew_lease(pool: Pool, *, migration_record_id: int, lease_seconds: int = 300) -> None:
    """Extend `lease_expires_at` on the active RUNNING migration row (1 RTT)."""
    new_expiry = datetime.now(UTC) + timedelta(seconds=lease_seconds)
    await pool.execute(
        update(MigrationRecord)
        .set(lease_expires_at=new_expiry)
        .where(
            (MigrationRecord.migration_record_id == migration_record_id)
            & (MigrationRecord.migration_status_type_id == MigrationStatusType.RUNNING)
        )
    )


async def record_step(
    pool: Pool,
    *,
    migration_record_id: int,
    step_index: int,
    step: MigrationStep,
    status: MigrationStatusEnum,
    duration_ms: int,
    error_detail: str | None = None,
    event: tuple[MigrationEventTypeEnum, str | None],
) -> None:
    """Record a step row, plus its `event` (STEP_OK / STEP_FAIL) in the same round trip."""
    event_type, detail = event
    async with pool.pipeline() as pipe:
        pipe.add(
            insert(MigrationStepRecord).values(
                MigrationStepRecord(
                    migration_record_id=migration_record_id,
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
        pipe.add(
            _event_insert(
                event_type,
                detail,
                migration_record_id=migration_record_id,
                step_index=step_index,
                duration_ms=duration_ms,
            )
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
        .where(MigrationRecord.migration_record_id == migration_record_id)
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
    return done.one()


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


def _applied_query(target_schema: str, *, desc: bool = False) -> Select[MigrationRecord]:
    order = (
        MigrationRecord.migration_record_id.desc()
        if desc
        else MigrationRecord.migration_record_id.asc()
    )
    return (
        select(MigrationRecord)
        .where(
            (MigrationRecord.target_schema == target_schema)
            & (MigrationRecord.migration_status_type_id == MigrationStatusType.APPLIED)
        )
        .order_by(order)
    )


async def latest_applied(pool: Pool, *, target_schema: str) -> MigrationRecord | None:
    return await read_ledger(
        pool, lambda: pool.one_or_none(_applied_query(target_schema, desc=True).limit(1)), None
    )


async def list_applied(pool: Pool, *, target_schema: str) -> list[MigrationRecord]:
    return await read_ledger(pool, lambda: pool.all(_applied_query(target_schema)), [])


async def _applied_step_indices_for_failed_attempts(
    pool: Pool,
    target_schema: str,
    version: str,
    checksum: UUID,
) -> frozenset[int]:
    """Return step indices already APPLIED in prior FAILED attempts after the latest APPLIED."""
    latest = await latest_applied(pool, target_schema=target_schema)
    min_id = latest.migration_record_id if latest is not None else 0
    query = (
        select(MigrationStepRecord)
        .join(MigrationRecord)
        .where(
            (MigrationRecord.target_schema == target_schema)
            & (MigrationRecord.migration_status_type_id == MigrationStatusType.FAILED)
            & (MigrationRecord.migration_record_id > min_id)
            & (MigrationRecord.version == version)
            & (MigrationRecord.checksum == checksum)
            & (MigrationStepRecord.migration_status_type_id == MigrationStatusType.APPLIED)
        )
    )
    rows = await read_ledger(pool, lambda: pool.all(query), [])
    return frozenset(row.step_index for row in rows)


async def migration_history(pool: Pool, *, schema: str | None = None) -> list[MigrationRecord]:
    """Return all `_pgdorm.migration_record` rows for `schema` as hydrated `MigrationRecord`s."""
    query = (
        select(MigrationRecord)
        .where(MigrationRecord.target_schema == _target_schema(pool, schema))
        .order_by(MigrationRecord.migration_record_id.asc())
    )
    return await read_ledger(pool, lambda: pool.all(query), [])


async def migration_steps(
    pool: Pool, *, schema: str | None = None, migration_record_id: int | None = None
) -> list[MigrationStepRecord]:
    base = select(MigrationStepRecord)
    query = (
        base.where(MigrationStepRecord.migration_record_id == migration_record_id).order_by(
            MigrationStepRecord.migration_step_record_id.asc()
        )
        if migration_record_id is not None
        else base.join(MigrationRecord)
        .where(MigrationRecord.target_schema == _target_schema(pool, schema))
        .order_by(
            MigrationStepRecord.migration_record_id.asc(),
            MigrationStepRecord.migration_step_record_id.asc(),
        )
    )
    return await read_ledger(pool, lambda: pool.all(query), [])


async def migration_events(
    pool: Pool, *, schema: str | None = None, migration_record_id: int | None = None
) -> list[MigrationEventRecord]:
    base = select(MigrationEventRecord)
    query = (
        base.where(MigrationEventRecord.migration_record_id == migration_record_id)
        if migration_record_id is not None
        else base.join(MigrationRecord).where(
            MigrationRecord.target_schema == _target_schema(pool, schema)
        )
    ).order_by(MigrationEventRecord.migration_event_record_id.asc())
    return await read_ledger(pool, lambda: pool.all(query), [])
