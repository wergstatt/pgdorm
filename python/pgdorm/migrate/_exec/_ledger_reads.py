"""Ledger reads: `_pgdorm` history answered as empty when no ledger exists yet."""

from pgdorm.migrate._catalog import SchemaSnapshot
from pgdorm.migrate._exec._ledger_layout import read_ledger
from pgdorm.migrate._exec._schema import (
    MigrationEventRecord,
    MigrationRecord,
    MigrationStatusType,
    MigrationStepRecord,
)
from pgdorm.query import select
from pgdorm.runtime import Pool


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
