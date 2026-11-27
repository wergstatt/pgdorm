import getpass
import os
import socket
from datetime import UTC, datetime, timedelta
from typing import Any

from pgdorm._pgdorm import UniqueViolationError
from pgdorm.migrate._catalog import PgClass, PgNamespace
from pgdorm.migrate._diff import diff_snapshots
from pgdorm.migrate._introspect import introspect_schema, snapshot_from_tables
from pgdorm.migrate._models import (
    PGDORM_SCHEMA,
    CliCommandEnum,
    CliOutcomeEnum,
    HazardLevel,
    LockMode,
    MigrationEventTypeEnum,
    MigrationLockError,
    MigrationModeEnum,
    MigrationPlan,
    MigrationStatusEnum,
    SchemaSnapshot,
    qualify_table,
    quote_ident,
)
from pgdorm.migrate._ops import op_to_dict
from pgdorm.migrate._planner import compile_plan
from pgdorm.migrate._schema import (
    PGDORM_LEDGER_TABLES,
    CliInvocationMigration,
    CliInvocationRecord,
    MigrationEventRecord,
    MigrationRecord,
    MigrationStepRecord,
)
from pgdorm.query import insert, select, update
from pgdorm.runtime import Pool

_PGDORM_TYPE_TABLES = tuple(t for t in PGDORM_LEDGER_TABLES if t.__pg_is_type_table__)


def _runner_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


def _actor_host() -> str:
    try:
        user = getpass.getuser()
    except OSError:
        user = "unknown"
    return f"{user}@{socket.gethostname()}:{os.getpid()}"


async def pgdorm_table_exists(pool: Pool, table_name: str = "migration") -> bool:
    """Check whether `_pgdorm.<table_name>` exists using read-only `pg_catalog` ORM models."""
    rows = await pool.all(
        select(PgClass)
        .columns(PgClass.relname)
        .join(PgNamespace)
        .where((PgNamespace.nspname == PGDORM_SCHEMA) & (PgClass.relname == table_name))
    )
    return bool(rows)


async def ensure_pgdorm_schema(pool: Pool) -> None:
    """Self-hosted bootstrap & self-migration of the internal `_pgdorm` schema."""
    qmig = qualify_table(PGDORM_SCHEMA, "migration")
    desired = snapshot_from_tables(*PGDORM_LEDGER_TABLES, schema=PGDORM_SCHEMA)

    # Serialize bootstrap/self-migration across concurrent workers via PgBouncer-safe advisory lock.
    async with pool.transaction() as tx:
        await tx.advisory_xact_lock("pgdorm:_pgdorm_bootstrap")
        existing_ns = await tx.one_or_none(
            select(PgNamespace).where(PgNamespace.nspname == PGDORM_SCHEMA)
        )
        if existing_ns is None:
            await tx._execute_ddl(f"CREATE SCHEMA IF NOT EXISTS {quote_ident(PGDORM_SCHEMA)}")

        live = await introspect_schema(tx, PGDORM_SCHEMA, type_tables=_PGDORM_TYPE_TABLES)
        ops = diff_snapshots(live, desired)
        if ops:
            plan = compile_plan(
                ops,
                schema=PGDORM_SCHEMA,
                version="self_bootstrap",
                name="ensure_pgdorm_schema",
                online=False,
            )
            for step in plan.steps:
                if step.sql is not None:
                    await tx._execute_ddl(step.sql)

        # Partial unique indexes enforcing PgBouncer-safe mutual exclusion & linear history.
        await tx._execute_ddl(
            f"CREATE UNIQUE INDEX IF NOT EXISTS _pgdorm_mig_one_running "
            f"ON {qmig} (target_schema) "
            f"WHERE migration_status_id = {int(MigrationStatusEnum.RUNNING)}"
        )
        await tx._execute_ddl(
            f"CREATE UNIQUE INDEX IF NOT EXISTS _pgdorm_mig_one_root "
            f"ON {qmig} (target_schema) "
            f"WHERE parent_version IS NULL "
            f"AND migration_status_id = {int(MigrationStatusEnum.APPLIED)}"
        )
        await tx._execute_ddl(
            f"CREATE UNIQUE INDEX IF NOT EXISTS _pgdorm_mig_linear_parent "
            f"ON {qmig} (target_schema, parent_version) "
            f"WHERE parent_version IS NOT NULL "
            f"AND migration_status_id = {int(MigrationStatusEnum.APPLIED)}"
        )
        await tx._execute_ddl(
            f"CREATE UNIQUE INDEX IF NOT EXISTS _pgdorm_mig_unique_applied "
            f"ON {qmig} (target_schema, version) "
            f"WHERE migration_status_id = {int(MigrationStatusEnum.APPLIED)}"
        )


async def latest_applied(
    pool: Pool, *, target_schema: str
) -> tuple[MigrationRecord, SchemaSnapshot] | None:
    if not await pgdorm_table_exists(pool):
        return None
    row = await pool.one_or_none(
        select(MigrationRecord)
        .where(
            (MigrationRecord.target_schema == target_schema)
            & (MigrationRecord.migration_status_id == MigrationStatusEnum.APPLIED)
        )
        .order_by(MigrationRecord.migration_id.desc())
        .limit(1)
    )
    if row is None:
        return None
    return row, SchemaSnapshot.from_dict(row.schema_snapshot)


async def list_applied(pool: Pool, *, target_schema: str) -> list[MigrationRecord]:
    if not await pgdorm_table_exists(pool):
        return []
    return await pool.all(
        select(MigrationRecord)
        .where(
            (MigrationRecord.target_schema == target_schema)
            & (MigrationRecord.migration_status_id == MigrationStatusEnum.APPLIED)
        )
        .order_by(MigrationRecord.migration_id.asc())
    )


async def migration_history(pool: Pool, *, schema: str | None = None) -> list[MigrationRecord]:
    """Return all `_pgdorm.migration` rows for `schema` as hydrated `MigrationRecord`s."""
    target_schema = schema or pool._search_path or "public"
    if not await pgdorm_table_exists(pool):
        return []
    return await pool.all(
        select(MigrationRecord)
        .where(MigrationRecord.target_schema == target_schema)
        .order_by(MigrationRecord.migration_id.asc())
    )


async def migration_steps(
    pool: Pool,
    *,
    schema: str | None = None,
    migration_id: int | None = None,
) -> list[MigrationStepRecord]:
    """Return `_pgdorm.migration_step` rows as hydrated `MigrationStepRecord`s."""
    if not await pgdorm_table_exists(pool):
        return []
    if migration_id is not None:
        return await pool.all(
            select(MigrationStepRecord)
            .where(MigrationStepRecord.migration_id == migration_id)
            .order_by(MigrationStepRecord.step_index.asc())
        )
    target_schema = schema or pool._search_path or "public"
    return await pool.all(
        select(MigrationStepRecord)
        .join(MigrationRecord)
        .where(MigrationRecord.target_schema == target_schema)
        .order_by(MigrationStepRecord.migration_id.asc(), MigrationStepRecord.step_index.asc())
    )


async def migration_events(
    pool: Pool,
    *,
    schema: str | None = None,
    migration_id: int | None = None,
) -> list[MigrationEventRecord]:
    """Return `_pgdorm.migration_event` rows as hydrated `MigrationEventRecord`s."""
    if not await pgdorm_table_exists(pool):
        return []
    if migration_id is not None:
        return await pool.all(
            select(MigrationEventRecord)
            .where(MigrationEventRecord.migration_id == migration_id)
            .order_by(MigrationEventRecord.migration_event_id.asc())
        )
    target_schema = schema or pool._search_path or "public"
    return await pool.all(
        select(MigrationEventRecord)
        .join(MigrationRecord)
        .where(MigrationRecord.target_schema == target_schema)
        .order_by(MigrationEventRecord.migration_event_id.asc())
    )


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

    if steal_expired_lease:
        await pool.execute(
            update(MigrationRecord)
            .set(
                migration_status_id=MigrationStatusEnum.FAILED,
                finished_at=now_utc,
                error_detail="Migration lease expired and was reclaimed",
            )
            .where(
                (MigrationRecord.target_schema == target_schema)
                & (MigrationRecord.migration_status_id == MigrationStatusEnum.RUNNING)
                & (MigrationRecord.lease_expires_at < now_utc)
            )
        )

    row = MigrationRecord(
        target_schema=target_schema,
        version=plan.version,
        parent_version=parent_version,
        name=plan.name,
        migration_mode_id=mode,
        migration_status_id=MigrationStatusEnum.RUNNING,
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
                lock_mode_id=lock_mode,
                hazard_level_id=hazard_level,
                transactional=transactional,
                migration_status_id=status,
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
                migration_event_type_id=event_type,
                step_index=step_index,
                duration_ms=duration_ms,
                detail=detail,
            )
        )
    )


async def complete_migration(
    pool: Pool,
    *,
    migration_id: int,
    snapshot: SchemaSnapshot,
    duration_ms: int,
) -> MigrationRecord:
    return await pool.one(
        update(MigrationRecord)
        .set(
            migration_status_id=MigrationStatusEnum.APPLIED,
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
    pool: Pool,
    *,
    migration_id: int,
    duration_ms: int,
    error_detail: str,
) -> None:
    await pool.execute(
        update(MigrationRecord)
        .set(
            migration_status_id=MigrationStatusEnum.FAILED,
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
    name: str,
    checksum: str,
    snapshot: SchemaSnapshot,
) -> MigrationRecord:
    await ensure_pgdorm_schema(pool)
    row = MigrationRecord(
        target_schema=target_schema,
        version=version,
        parent_version=None,
        name=name,
        migration_mode_id=MigrationModeEnum.BASELINE,
        migration_status_id=MigrationStatusEnum.APPLIED,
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


async def start_cli_invocation(
    pool: Pool,
    *,
    command: CliCommandEnum,
    target_schema: str,
    app_target: str,
    argv: list[str],
    flags: dict[str, Any],
) -> CliInvocationRecord:
    """Insert a RUNNING CLI audit row in `_pgdorm.cli_invocation`."""
    await ensure_pgdorm_schema(pool)
    row = CliInvocationRecord(
        cli_command_id=command,
        cli_outcome_id=CliOutcomeEnum.RUNNING,
        target_schema=target_schema,
        app_target=app_target,
        argv_json=argv,
        flags_json=flags,
        actor_host=_actor_host(),
        summary_json={},
    )
    return await pool.one(insert(CliInvocationRecord).values(row).returning(CliInvocationRecord))


async def link_cli_migration(
    pool: Pool,
    *,
    cli_invocation_id: int,
    migration_id: int,
) -> None:
    """Link a CLI audit record to a `_pgdorm.migration` row it executed."""
    await pool.execute(
        insert(CliInvocationMigration).values(
            CliInvocationMigration(
                cli_invocation_id=cli_invocation_id,
                migration_id=migration_id,
            )
        )
    )


async def finish_cli_invocation(
    pool: Pool,
    *,
    cli_invocation_id: int,
    outcome: CliOutcomeEnum,
    exit_code: int,
    duration_ms: int,
    summary: dict[str, Any],
    error_detail: str | None = None,
) -> CliInvocationRecord:
    """Finalize a CLI audit row with outcome, exit code, effect summary, and timing."""
    return await pool.one(
        update(CliInvocationRecord)
        .set(
            cli_outcome_id=outcome,
            exit_code=exit_code,
            summary_json=summary,
            error_detail=error_detail,
            finished_at=datetime.now(UTC),
            duration_ms=duration_ms,
        )
        .where(CliInvocationRecord.cli_invocation_id == cli_invocation_id)
        .returning(CliInvocationRecord)
    )


async def cli_audit_log(pool: Pool, *, schema: str | None = None) -> list[CliInvocationRecord]:
    """Return all `_pgdorm.cli_invocation` audit records for `schema`."""
    target_schema = schema or pool._search_path or "public"
    if not await pgdorm_table_exists(pool, "cli_invocation"):
        return []
    return await pool.all(
        select(CliInvocationRecord)
        .where(CliInvocationRecord.target_schema == target_schema)
        .order_by(CliInvocationRecord.cli_invocation_id.asc())
    )
