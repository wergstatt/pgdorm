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
from pgdorm.query import Insert, Returning, currval, insert, select, update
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
    try:
        return await _read_if_present(pool, read, empty)
    except PostgresError as exc:
        if not is_stale_ledger_error(exc):  # pragma: no cover - non-ledger failures propagate
            raise
    forget_layout(pool)
    return await _read_if_present(pool, read, empty)


async def _read_if_present[R](pool: ReadPool, read: Callable[[], Awaitable[R]], empty: R) -> R:
    return await read() if await ledger_tables_exist(pool) else empty


def _runner_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


def _has_legacy_name_col(live: SchemaSnapshot) -> bool:
    mig = live.tables.get("migration")
    return mig is not None and any(c.name == "name" for c in mig.columns)


async def ensure_pgdorm_schema(pool: Pool) -> None:
    """Create or self-migrate `_pgdorm`; free once this pool has seen the current layout stamp."""
    if knows_current_layout(pool) or await stamped_layout_is_current(pool):
        return
    desired = snapshot_from_tables(*PGDORM_LEDGER_TABLES, schema=PGDORM_SCHEMA)
    # Serialize bootstrap/self-migration across concurrent workers via PgBouncer-safe advisory lock.
    async with pool.transaction() as tx:
        await tx.advisory_xact_lock("pgdorm:_pgdorm_bootstrap")
        existing_ns = await tx.one_or_none(
            select(PgNamespace).where(PgNamespace.nspname == PGDORM_SCHEMA)
        )
        if existing_ns is None:
            await tx._execute_ddl(RustCompiledDdl.create_schema(PGDORM_SCHEMA, if_not_exists=True))
        live = await introspect_schema(tx, PGDORM_SCHEMA, type_tables=_PGDORM_TYPE_TABLES)
        if _has_legacy_name_col(live):  # pragma: no cover - pre-0.13.1 _pgdorm ledger upgrade
            await tx._execute_ddl(
                RustCompiledDdl.rename_column(PGDORM_SCHEMA, "migration", "name", "title")
            )
            live = await introspect_schema(tx, PGDORM_SCHEMA, type_tables=_PGDORM_TYPE_TABLES)
        ops = diff_snapshots(live, desired)
        if ops:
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
    expires = now_utc + timedelta(seconds=lease_seconds)
    steal = (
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
        lease_expires_at=expires,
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
    return insert(MigrationEventRecord).values(
        MigrationEventRecord(
            migration_id=(
                currval(MigrationRecord.migration_id) if migration_id is None else migration_id
            ),
            migration_event_type_id=MigrationEventType(event_type),
            step_index=step_index,
            duration_ms=duration_ms,
            detail=detail,
        )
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
    async with pool.pipeline() as pipe:
        done = pipe.add(_completion(migration_id, snapshot, duration_ms))
        pipe.add(
            _event_insert(
                MigrationEventTypeEnum.COMPLETE,
                detail,
                migration_id=migration_id,
                duration_ms=duration_ms,
            )
        )
    return done.one()


def _completion(
    migration_id: int, snapshot: SchemaSnapshot, duration_ms: int
) -> Returning[MigrationRecord]:
    return (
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


async def fail_migration(
    pool: Pool, *, migration_id: int, duration_ms: int, error_detail: str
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
        .where(MigrationRecord.migration_id == migration_id)
    )


async def record_baseline(
    pool: Pool,
    *,
    target_schema: str,
    version: str,
    title: str,
    checksum: UUID,
    snapshot: SchemaSnapshot,
) -> MigrationRecord:
    await ensure_pgdorm_schema(pool)
    row = MigrationRecord(
        target_schema=target_schema,
        version=version,
        parent_version=None,
        title=title,
        migration_mode_type_id=MigrationModeType.BASELINE,
        migration_status_type_id=MigrationStatusType.APPLIED,
        checksum=checksum,
        ops_json=[],
        schema_snapshot=snapshot.to_dict(),
        after_snapshot_hash=snapshot.canonical_hash(),
        finished_at=datetime.now(UTC),
        duration_ms=0,
    )
    async with pool.pipeline() as pipe:
        inserted = pipe.add(insert(MigrationRecord).values(row).returning(MigrationRecord))
        pipe.add(
            _event_insert(
                MigrationEventTypeEnum.BASELINE,
                f"Baselined schema {target_schema!r} at {version!r}",
            )
        )
    return inserted.one()


async def latest_applied(
    pool: Pool, *, target_schema: str
) -> tuple[MigrationRecord, SchemaSnapshot] | None:
    query = (
        select(MigrationRecord)
        .where(
            (MigrationRecord.target_schema == target_schema)
            & (MigrationRecord.migration_status_type_id == MigrationStatusType.APPLIED)
        )
        .order_by(MigrationRecord.migration_id.desc())
        .limit(1)
    )
    row = await read_ledger(pool, lambda: pool.one_or_none(query), None)
    if row is None:
        return None
    return row, SchemaSnapshot.from_dict(row.schema_snapshot)


async def list_applied(pool: Pool, *, target_schema: str) -> list[MigrationRecord]:
    query = (
        select(MigrationRecord)
        .where(
            (MigrationRecord.target_schema == target_schema)
            & (MigrationRecord.migration_status_type_id == MigrationStatusType.APPLIED)
        )
        .order_by(MigrationRecord.migration_id.asc())
    )
    return await read_ledger(pool, lambda: pool.all(query), [])


async def migration_history(pool: Pool, *, schema: str | None = None) -> list[MigrationRecord]:
    """Return all `_pgdorm.migration` rows for `schema` as hydrated `MigrationRecord`s."""
    target_schema = schema or pool._search_path or "public"
    query = (
        select(MigrationRecord)
        .where(MigrationRecord.target_schema == target_schema)
        .order_by(MigrationRecord.migration_id.asc())
    )
    return await read_ledger(pool, lambda: pool.all(query), [])


async def migration_steps(
    pool: Pool, *, schema: str | None = None, migration_id: int | None = None
) -> list[MigrationStepRecord]:
    if migration_id is not None:
        query = (
            select(MigrationStepRecord)
            .where(MigrationStepRecord.migration_id == migration_id)
            .order_by(MigrationStepRecord.step_index.asc())
        )
    else:
        query = (
            select(MigrationStepRecord)
            .join(MigrationRecord)
            .where(MigrationRecord.target_schema == (schema or pool._search_path or "public"))
            .order_by(MigrationStepRecord.migration_id.asc(), MigrationStepRecord.step_index.asc())
        )
    return await read_ledger(pool, lambda: pool.all(query), [])


async def migration_events(
    pool: Pool, *, schema: str | None = None, migration_id: int | None = None
) -> list[MigrationEventRecord]:
    if migration_id is not None:
        query = (
            select(MigrationEventRecord)
            .where(MigrationEventRecord.migration_id == migration_id)
            .order_by(MigrationEventRecord.migration_event_id.asc())
        )
    else:
        query = (
            select(MigrationEventRecord)
            .join(MigrationRecord)
            .where(MigrationRecord.target_schema == (schema or pool._search_path or "public"))
            .order_by(MigrationEventRecord.migration_event_id.asc())
        )
    return await read_ledger(pool, lambda: pool.all(query), [])
