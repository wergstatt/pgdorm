from datetime import datetime
from uuid import UUID

from pgdorm.enums import OnDelete
from pgdorm.migrate._catalog import PGDORM_SCHEMA
from pgdorm.migrate._plan import format_migration_slug
from pgdorm.model import (
    AnyTable,
    Col,
    Index,
    Table,
    TableConstraint,
    TypeTable,
    col,
    fk,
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


class MigrationEventType(TypeTable, schema=PGDORM_SCHEMA):
    START = 1
    STEP_OK = 2
    STEP_FAIL = 3
    COMPLETE = 4
    BASELINE = 5
    DRIFT = 6
    STEP_SKIP = 7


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


class MigrationRecord(Table, schema=PGDORM_SCHEMA):
    """Persisted migration execution record in `_pgdorm.migration_record`."""

    migration_record_id: Col[int] = pk()
    target_schema: Col[str] = col()
    version: Col[str] = col()
    parent_version: Col[str | None] = col(default=None)
    title: Col[str] = col()
    migration_mode_type_id: Col[MigrationModeType]
    migration_status_type_id: Col[MigrationStatusType]
    checksum: Col[UUID] = col()
    managed_schemas: Col[list[str] | None] = col(default=None)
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


class MigrationStepRecord(Table, schema=PGDORM_SCHEMA):
    """Persisted per-step DDL/Python execution row in `_pgdorm.migration_step_record`."""

    migration_step_record_id: Col[int] = pk()
    migration_record_id: Col[int] = fk(
        MigrationRecord.migration_record_id, on_delete=OnDelete.CASCADE
    )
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


class MigrationEventRecord(Table, schema=PGDORM_SCHEMA):
    """Immutable append-only migration audit event in `_pgdorm.migration_event_record`."""

    migration_event_record_id: Col[int] = pk()
    migration_record_id: Col[int] = fk(
        MigrationRecord.migration_record_id, on_delete=OnDelete.CASCADE
    )
    migration_event_type_id: Col[MigrationEventType]
    step_index: Col[int | None] = col(default=None)
    duration_ms: Col[int | None] = col(default=None)
    detail: Col[str | None] = col(default=None)
    created_at: Col[datetime] = col(default=now(), server_managed=True)


class LedgerLayout(Table, schema=PGDORM_SCHEMA):
    """Single-row fingerprint of the `_pgdorm` layout, letting a pool skip re-introspecting it."""

    ledger_layout_id: Col[int] = pk()
    fingerprint: Col[UUID] = col()


class LegacyMigrationRecord(Table, schema=PGDORM_SCHEMA):
    """Imported provenance row for migrations adopted from external tools."""

    legacy_migration_record_id: Col[int] = pk()
    adopted_migration_record_id: Col[int] = fk(
        MigrationRecord.migration_record_id, on_delete=OnDelete.CASCADE
    )
    target_schema: Col[str] = col()
    source_tool: Col[str] = col()
    legacy_id: Col[str] = col()
    app_label: Col[str | None] = col(default=None)
    title: Col[str | None] = col(default=None)
    parent_ids: Col[list[str]] = col()
    applied_at: Col[datetime | None] = col(default=None)
    adopted_at: Col[datetime] = col(default=now(), server_managed=True)


MigrationMode = MigrationModeType
MigrationStatus = MigrationStatusType

PGDORM_LEDGER_TABLES: tuple[AnyTable, ...] = (
    MigrationModeType,
    MigrationStatusType,
    MigrationEventType,
    HazardLevelType,
    LockModeType,
    MigrationRecord,
    MigrationStepRecord,
    MigrationEventRecord,
    LedgerLayout,
    LegacyMigrationRecord,
)
