from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from typing import Any

from pgdorm.migrate._models import (
    MigrationEventTypeEnum,
    MigrationModeEnum,
    MigrationStatusEnum,
)
from pgdorm.schema import Col, Jsonb, Table, TypeTable, col, fk, identity, now, pk


@dataclass(frozen=True, kw_only=True, slots=True)
class LedgerModels:
    """Normalized `pgdorm` Table/TypeTable definitions bound to a specific ledger schema."""

    schema: str
    mode: Any
    status: Any
    event_type: Any
    migration: Any
    step: Any
    event: Any

    @property
    def all_tables(self) -> tuple[type[Table], ...]:
        return (self.mode, self.status, self.event_type, self.migration, self.step, self.event)


@lru_cache(maxsize=64)
def get_ledger_models(ledger_schema: str) -> LedgerModels:
    """Build and cache normalized `pgdorm` models for the migration ledger in `ledger_schema`."""

    class MigrationModeTable(
        TypeTable,
        schema=ledger_schema,
        name="pgdorm_migration_mode",
        enum=MigrationModeEnum,
    ):
        pgdorm_migration_mode_id: Col[MigrationModeEnum] = pk()

    class MigrationStatusTable(
        TypeTable,
        schema=ledger_schema,
        name="pgdorm_migration_status",
        enum=MigrationStatusEnum,
    ):
        pgdorm_migration_status_id: Col[MigrationStatusEnum] = pk()

    class MigrationEventTypeTable(
        TypeTable,
        schema=ledger_schema,
        name="pgdorm_migration_event_type",
        enum=MigrationEventTypeEnum,
    ):
        pgdorm_migration_event_type_id: Col[MigrationEventTypeEnum] = pk()

    class MigrationRecordTable(Table, schema=ledger_schema, name="pgdorm_migration"):
        pgdorm_migration_id: Col[int] = pk(default=identity())
        target_schema: Col[str]
        version: Col[str]
        parent_version: Col[str | None] = col(default=None)
        name: Col[str]
        pgdorm_migration_mode_id: Col[MigrationModeEnum] = fk(
            MigrationModeTable.pgdorm_migration_mode_id
        )
        pgdorm_migration_status_id: Col[MigrationStatusEnum] = fk(
            MigrationStatusTable.pgdorm_migration_status_id
        )
        checksum: Col[str]
        ops_json: Col[Jsonb[list[dict[str, Any]]]]
        schema_snapshot: Col[Jsonb[dict[str, Any]]]
        locked_by: Col[str | None] = col(default=None)
        lease_expires_at: Col[datetime | None] = col(default=None)
        started_at: Col[datetime] = col(default=now(), server_managed=True)
        finished_at: Col[datetime | None] = col(default=None)
        duration_ms: Col[int | None] = col(default=None)
        error_detail: Col[str | None] = col(default=None)

    class MigrationStepTable(Table, schema=ledger_schema, name="pgdorm_migration_step"):
        pgdorm_migration_step_id: Col[int] = pk(default=identity())
        pgdorm_migration_id: Col[int] = fk(
            MigrationRecordTable.pgdorm_migration_id, on_delete="cascade"
        )
        step_index: Col[int]
        op_kind: Col[str]
        target_table: Col[str | None] = col(default=None)
        sql_text: Col[str | None] = col(default=None)
        lock_mode: Col[str]
        hazard_level: Col[str]
        transactional: Col[bool]
        pgdorm_migration_status_id: Col[MigrationStatusEnum] = fk(
            MigrationStatusTable.pgdorm_migration_status_id
        )
        duration_ms: Col[int | None] = col(default=None)
        executed_at: Col[datetime] = col(default=now(), server_managed=True)
        error_detail: Col[str | None] = col(default=None)

    class MigrationEventTable(Table, schema=ledger_schema, name="pgdorm_migration_event"):
        pgdorm_migration_event_id: Col[int] = pk(default=identity())
        pgdorm_migration_id: Col[int] = fk(
            MigrationRecordTable.pgdorm_migration_id, on_delete="cascade"
        )
        pgdorm_migration_event_type_id: Col[MigrationEventTypeEnum] = fk(
            MigrationEventTypeTable.pgdorm_migration_event_type_id
        )
        step_index: Col[int | None] = col(default=None)
        duration_ms: Col[int | None] = col(default=None)
        detail: Col[str | None] = col(default=None)
        created_at: Col[datetime] = col(default=now(), server_managed=True)

    return LedgerModels(
        schema=ledger_schema,
        mode=MigrationModeTable,
        status=MigrationStatusTable,
        event_type=MigrationEventTypeTable,
        migration=MigrationRecordTable,
        step=MigrationStepTable,
        event=MigrationEventTable,
    )
