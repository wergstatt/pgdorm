from datetime import datetime
from uuid import UUID

from pgdorm.enums import OnDelete
from pgdorm.migrate._catalog import (
    PGDORM_SCHEMA,
    HazardLevel,
    LockMode,
    MigrationEventTypeEnum,
    MigrationModeEnum,
    MigrationStatusEnum,
)
from pgdorm.migrate._plan import format_migration_slug
from pgdorm.model import (
    Col,
    Index,
    Jsonb,
    JsonObject,
    Table,
    TableConstraint,
    TypeTable,
    col,
    fk,
    identity,
    now,
    pk,
)


class MigrationModeType(TypeTable, schema=PGDORM_SCHEMA, enum=MigrationModeEnum):
    migration_mode_type_id: Col[MigrationModeEnum] = pk()


class MigrationStatusType(TypeTable, schema=PGDORM_SCHEMA, enum=MigrationStatusEnum):
    migration_status_type_id: Col[MigrationStatusEnum] = pk()


class MigrationEventType(TypeTable, schema=PGDORM_SCHEMA, enum=MigrationEventTypeEnum):
    migration_event_type_id: Col[MigrationEventTypeEnum] = pk()


class HazardLevelType(TypeTable, schema=PGDORM_SCHEMA, enum=HazardLevel):
    hazard_level_type_id: Col[HazardLevel] = pk()


class LockModeType(TypeTable, schema=PGDORM_SCHEMA, enum=LockMode):
    lock_mode_type_id: Col[LockMode] = pk()


class Migration(Table, schema=PGDORM_SCHEMA):
    """Persisted migration execution record in `_pgdorm.migration`."""

    migration_id: Col[int] = pk(default=identity())
    target_schema: Col[str] = col()
    version: Col[str] = col()
    parent_version: Col[str | None] = col(default=None)
    title: Col[str] = col()
    migration_mode_type_id: Col[MigrationModeEnum] = fk(MigrationModeType.migration_mode_type_id)
    migration_status_type_id: Col[MigrationStatusEnum] = fk(
        MigrationStatusType.migration_status_type_id
    )
    checksum: Col[UUID] = col()
    ops_json: Col[Jsonb[list[JsonObject]]] = col()
    schema_snapshot: Col[Jsonb[JsonObject]] = col()
    locked_by: Col[str | None] = col(default=None)
    lease_expires_at: Col[datetime | None] = col(default=None)
    started_at: Col[datetime] = col(default=now(), server_managed=True)
    finished_at: Col[datetime | None] = col(default=None)
    duration_ms: Col[int | None] = col(default=None)
    error_detail: Col[str | None] = col(default=None)

    @property
    def slug(self) -> str:
        return format_migration_slug(self.version, self.title)

    # Partial unique indexes enforcing PgBouncer-safe mutual exclusion & linear applied history.
    @classmethod
    def __constraints__(cls) -> tuple[TableConstraint, ...]:
        return (
            Index(
                cls.target_schema,
                unique=True,
                where=cls.migration_status_type_id == MigrationStatusEnum.RUNNING,
            ),
            Index(
                cls.target_schema,
                unique=True,
                where=(
                    cls.parent_version.is_null()
                    & (cls.migration_status_type_id == MigrationStatusEnum.APPLIED)
                ),
            ),
            Index(
                cls.target_schema,
                cls.parent_version,
                unique=True,
                where=(
                    cls.parent_version.is_not_null()
                    & (cls.migration_status_type_id == MigrationStatusEnum.APPLIED)
                ),
            ),
            Index(
                cls.target_schema,
                cls.version,
                unique=True,
                where=cls.migration_status_type_id == MigrationStatusEnum.APPLIED,
            ),
        )


class MigrationStep(Table, schema=PGDORM_SCHEMA):
    """Persisted per-step DDL/Python execution row in `_pgdorm.migration_step`."""

    migration_step_id: Col[int] = pk(default=identity())
    migration_id: Col[int] = fk(Migration.migration_id, on_delete=OnDelete.CASCADE)
    step_index: Col[int] = col()
    op_kind: Col[str] = col()
    target_table: Col[str | None] = col(default=None)
    sql_text: Col[str | None] = col(default=None)
    lock_mode_type_id: Col[LockMode] = fk(LockModeType.lock_mode_type_id)
    hazard_level_type_id: Col[HazardLevel] = fk(HazardLevelType.hazard_level_type_id)
    transactional: Col[bool] = col()
    migration_status_type_id: Col[MigrationStatusEnum] = fk(
        MigrationStatusType.migration_status_type_id
    )
    duration_ms: Col[int | None] = col(default=None)
    executed_at: Col[datetime] = col(default=now(), server_managed=True)
    error_detail: Col[str | None] = col(default=None)


class MigrationEvent(Table, schema=PGDORM_SCHEMA):
    """Immutable append-only migration audit event in `_pgdorm.migration_event`."""

    migration_event_id: Col[int] = pk(default=identity())
    migration_id: Col[int] = fk(Migration.migration_id, on_delete=OnDelete.CASCADE)
    migration_event_type_id: Col[MigrationEventTypeEnum] = fk(
        MigrationEventType.migration_event_type_id
    )
    step_index: Col[int | None] = col(default=None)
    duration_ms: Col[int | None] = col(default=None)
    detail: Col[str | None] = col(default=None)
    created_at: Col[datetime] = col(default=now(), server_managed=True)


# Public aliases avoiding collision with `Migration` / `MigrationStep` operation dataclasses.
MigrationMode = MigrationModeType
MigrationStatus = MigrationStatusType
MigrationRecord = Migration
MigrationStepRecord = MigrationStep
MigrationEventRecord = MigrationEvent

PGDORM_LEDGER_TABLES: tuple[type[Table], ...] = (
    MigrationModeType,
    MigrationStatusType,
    MigrationEventType,
    HazardLevelType,
    LockModeType,
    Migration,
    MigrationStep,
    MigrationEvent,
)
