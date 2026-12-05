import os
import socket
from datetime import UTC, datetime, timedelta
from typing import assert_never
from uuid import UUID

from pgdorm._pgdorm import RustCompiledDdl, UniqueViolationError
from pgdorm.migrate._catalog import (
    PGDORM_SCHEMA,
    DdlAction,
    HazardLevel,
    LockMode,
    MigrationEventTypeEnum,
    MigrationLockError,
    MigrationModeEnum,
    MigrationStatusEnum,
    PgNamespace,
    PythonAction,
    QueryAction,
    SchemaSnapshot,
    introspect_schema,
    snapshot_from_tables,
)
from pgdorm.migrate._exec._ledger_layout import (
    knows_current_layout,
    remember_current_layout,
    stamp_layout,
    stamped_layout_is_current,
)
from pgdorm.migrate._exec._schema import (
    PGDORM_LEDGER_TABLES,
    HazardLevelType,
    LockModeType,
    MigrationEventRecord,
    MigrationEventType,
    MigrationModeType,
    MigrationRecord,
    MigrationStatusType,
    MigrationStepRecord,
)
from pgdorm.migrate._plan import MigrationPlan, compile_plan, diff_snapshots, op_to_dict
from pgdorm.query import insert, select, update
from pgdorm.runtime import Pool

_PGDORM_TYPE_TABLES = tuple(t for t in PGDORM_LEDGER_TABLES if t.__pg_is_type_table__)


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
    lease_seconds: int = 300,
    steal_expired_lease: bool = True,
) -> int:
    await ensure_pgdorm_schema(pool)
    now_utc = datetime.now(UTC)
    expires = now_utc + timedelta(seconds=lease_seconds)

    if steal_expired_lease:  # pragma: no branch - enabled by default for PgBouncer safety
        await pool.execute(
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
        locked_by=_runner_id(),
        lease_expires_at=expires,
    )
    try:
        inserted = await pool.one(insert(MigrationRecord).values(row).returning(MigrationRecord))
    except UniqueViolationError as exc:
        raise MigrationLockError(
            f"Another migration is currently running for schema {target_schema!r}"
        ) from exc
    return inserted.migration_id


async def record_step(
    pool: Pool,
    *,
    migration_id: int,
    step_index: int,
    op_kind: str,
    target_table: str | None,
    sql_text: str | None,
    lock_mode: LockMode,
    hazard_level: HazardLevel,
    transactional: bool,
    status: MigrationStatusEnum,
    duration_ms: int,
    error_detail: str | None = None,
) -> None:
    await pool.execute(
        insert(MigrationStepRecord).values(
            MigrationStepRecord(
                migration_id=migration_id,
                step_index=step_index,
                op_kind=op_kind,
                target_table=target_table,
                sql_text=sql_text,
                lock_mode_type_id=LockModeType(lock_mode),
                hazard_level_type_id=HazardLevelType(hazard_level),
                transactional=transactional,
                migration_status_type_id=MigrationStatusType(status),
                duration_ms=duration_ms,
                error_detail=error_detail,
            )
        )
    )


async def record_event(
    pool: Pool,
    *,
    migration_id: int,
    event_type: MigrationEventTypeEnum,
    step_index: int | None = None,
    duration_ms: int | None = None,
    detail: str | None = None,
) -> None:
    await pool.execute(
        insert(MigrationEventRecord).values(
            MigrationEventRecord(
                migration_id=migration_id,
                migration_event_type_id=MigrationEventType(event_type),
                step_index=step_index,
                duration_ms=duration_ms,
                detail=detail,
            )
        )
    )


async def complete_migration(
    pool: Pool, *, migration_id: int, snapshot: SchemaSnapshot, duration_ms: int
) -> MigrationRecord:
    return await pool.one(
        update(MigrationRecord)
        .set(
            migration_status_type_id=MigrationStatusType.APPLIED,
            schema_snapshot=snapshot.to_dict(),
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
        finished_at=datetime.now(UTC),
        duration_ms=0,
    )
    inserted = await pool.one(insert(MigrationRecord).values(row).returning(MigrationRecord))
    await record_event(
        pool,
        migration_id=inserted.migration_id,
        event_type=MigrationEventTypeEnum.BASELINE,
        detail=f"Baselined schema {target_schema!r} at {version!r}",
    )
    return inserted
