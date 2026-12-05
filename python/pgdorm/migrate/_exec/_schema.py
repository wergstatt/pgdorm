from datetime import datetime
from uuid import UUID

from pgdorm.enums import OnDelete
from pgdorm.migrate._catalog import PGDORM_SCHEMA
from pgdorm.migrate._plan import format_migration_slug
from pgdorm.model import (
    AnyTable,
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


class MigrationModeType(TypeTable, schema=PGDORM_SCHEMA):
    SYNC = 1
    VERSIONED = 2
    BASELINE = 3


class MigrationStatusType(TypeTable, schema=PGDORM_SCHEMA):
    RUNNING = 1
    APPLIED = 2
    FAILED = 3
    ROLLED_BACK = 4


class MigrationEventType(TypeTable, schema=PGDORM_SCHEMA):
    START = 1
    STEP_OK = 2
    STEP_FAIL = 3
    COMPLETE = 4
    ROLLBACK = 5
    BASELINE = 6
    DRIFT = 7


class HazardLevelType(TypeTable, schema=PGDORM_SCHEMA):
    SAFE = 1
    LOCK_SENSITIVE = 2
    BREAKING = 3
    DESTRUCTIVE = 4


class LockModeType(TypeTable, schema=PGDORM_SCHEMA):
    NONE = 1
    SHARE_UPDATE_EXCLUSIVE = 2
    SHARE = 3
    SHARE_ROW_EXCLUSIVE = 4
    ACCESS_EXCLUSIVE = 5


class Migration(Table, schema=PGDORM_SCHEMA):
    """Persisted migration execution record in `_pgdorm.migration`."""

    migration_id: Col[int] = pk(default=identity())
    target_schema: Col[str] = col()
    version: Col[str] = col()
    parent_version: Col[str | None] = col(default=None)
    title: Col[str] = col()
    migration_mode_type_id: Col[MigrationModeType]
    migration_status_type_id: Col[MigrationStatusType]
    checksum: Col[UUID] = col()
    ops_json: Col[Jsonb[list[JsonObject]]] = col()
    schema_snapshot: Col[Jsonb[JsonObject]] = col()
    before_snapshot_hash: Col[str | None] = col(default=None)
    after_snapshot_hash: Col[str | None] = col(default=None)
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
                where=cls.migration_status_type_id == MigrationStatusType.RUNNING,
            ),
            Index(
                cls.target_schema,
                unique=True,
                where=(
                    cls.parent_version.is_null()
                    & (cls.migration_status_type_id == MigrationStatusType.APPLIED)
                ),
            ),
            Index(
                cls.target_schema,
                cls.parent_version,
                unique=True,
                where=(
                    cls.parent_version.is_not_null()
                    & (cls.migration_status_type_id == MigrationStatusType.APPLIED)
                ),
            ),
            Index(
                cls.target_schema,
                cls.version,
                unique=True,
                where=cls.migration_status_type_id == MigrationStatusType.APPLIED,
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
    lock_mode_type_id: Col[LockModeType]
    hazard_level_type_id: Col[HazardLevelType]
    transactional: Col[bool] = col()
    migration_status_type_id: Col[MigrationStatusType]
    duration_ms: Col[int | None] = col(default=None)
    executed_at: Col[datetime] = col(default=now(), server_managed=True)
    error_detail: Col[str | None] = col(default=None)


class MigrationEvent(Table, schema=PGDORM_SCHEMA):
    """Immutable append-only migration audit event in `_pgdorm.migration_event`."""

    migration_event_id: Col[int] = pk(default=identity())
    migration_id: Col[int] = fk(Migration.migration_id, on_delete=OnDelete.CASCADE)
    migration_event_type_id: Col[MigrationEventType]
    step_index: Col[int | None] = col(default=None)
    duration_ms: Col[int | None] = col(default=None)
    detail: Col[str | None] = col(default=None)
    created_at: Col[datetime] = col(default=now(), server_managed=True)


class LedgerLayout(Table, schema=PGDORM_SCHEMA):
    """Single-row fingerprint of the `_pgdorm` layout, letting a pool skip re-introspecting it."""

    ledger_layout_id: Col[int] = pk()
    fingerprint: Col[UUID] = col()


# Public aliases avoiding collision with `Migration` / `MigrationStep` operation dataclasses.
MigrationMode = MigrationModeType
MigrationStatus = MigrationStatusType
MigrationRecord = Migration
MigrationStepRecord = MigrationStep
MigrationEventRecord = MigrationEvent

PGDORM_LEDGER_TABLES: tuple[AnyTable, ...] = (
    MigrationModeType,
    MigrationStatusType,
    MigrationEventType,
    HazardLevelType,
    LockModeType,
    Migration,
    MigrationStep,
    MigrationEvent,
    LedgerLayout,
)
