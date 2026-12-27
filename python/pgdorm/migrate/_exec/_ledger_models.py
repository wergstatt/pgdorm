"""Self-hosted `_pgdm` migration ledger ORM table and lookup-table definitions."""

from datetime import datetime
from uuid import UUID

from pgdorm.enums import OnDelete
from pgdorm.migrate._catalog import PGDORM_SCHEMA
from pgdorm.migrate._plan import format_migration_slug
from pgdorm.model import Col, Index, Table, TypeTable, col, created_at, fk, pk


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
    STEP_SKIP = 3
    STEP_FAIL = 4
    COMPLETE = 5
    BASELINE = 6
    DRIFT = 7


class LockModeType(TypeTable, schema=PGDORM_SCHEMA):
    NONE = 1
    ACCESS_SHARE = 2
    ROW_SHARE = 3
    ROW_EXCLUSIVE = 4
    SHARE_UPDATE_EXCLUSIVE = 5
    SHARE = 6
    SHARE_ROW_EXCLUSIVE = 7
    EXCLUSIVE = 8
    ACCESS_EXCLUSIVE = 9


class HazardLevelType(TypeTable, schema=PGDORM_SCHEMA):
    SAFE = 1
    LOCK_SENSITIVE = 2
    BREAKING = 3
    DESTRUCTIVE = 4


MigrationMode = MigrationModeType
MigrationStatus = MigrationStatusType


class LedgerLayout(Table, schema=PGDORM_SCHEMA):
    ledger_layout_id: Col[int] = pk()
    layout_version: Col[int] = col()
    fingerprint: Col[UUID] = col()
    updated_at: Col[datetime] = created_at()


class MigrationRecord(Table, schema=PGDORM_SCHEMA):
    migration_record_id: Col[int] = pk()
    target_schema: Col[str] = col()
    version: Col[str] = col()
    parent_version: Col[str | None] = col(default=None)
    title: Col[str] = col()
    migration_mode_type_id: Col[MigrationModeType] = fk(
        MigrationModeType, on_delete=OnDelete.RESTRICT
    )
    migration_status_type_id: Col[MigrationStatusType] = fk(
        MigrationStatusType, on_delete=OnDelete.RESTRICT
    )
    checksum: Col[UUID] = col()
    managed_schemas: Col[list[str] | None] = col(default=None)
    before_snapshot_hash: Col[str | None] = col(default=None)
    after_snapshot_hash: Col[str | None] = col(default=None)
    locked_by: Col[str | None] = col(default=None)
    lease_expires_at: Col[datetime | None] = col(default=None)
    backend_pid: Col[int | None] = col(default=None)
    started_at: Col[datetime] = created_at()
    finished_at: Col[datetime | None] = col(default=None)
    duration_ms: Col[int | None] = col(default=None)
    error_detail: Col[str | None] = col(default=None)

    @property
    def slug(self) -> str:
        return format_migration_slug(self.version, self.title)

    @classmethod
    def __constraints__(cls) -> tuple[Index, ...]:
        return (
            Index(
                cls.target_schema,
                name="uq__migration_record__running_schema",
                unique=True,
                where=cls.migration_status_type_id == MigrationStatusType.RUNNING,
            ),
        )


class MigrationStepRecord(Table, schema=PGDORM_SCHEMA):
    migration_step_record_id: Col[int] = pk()
    migration_record_id: Col[int] = fk(MigrationRecord, on_delete=OnDelete.CASCADE)
    step_index: Col[int] = col()
    op_kind: Col[str] = col()
    target_table: Col[str | None] = col(default=None)
    sql_text: Col[str | None] = col(default=None)
    lock_mode_type_id: Col[LockModeType] = fk(LockModeType, on_delete=OnDelete.RESTRICT)
    hazard_level_type_id: Col[HazardLevelType] = fk(HazardLevelType, on_delete=OnDelete.RESTRICT)
    transactional: Col[bool] = col()
    migration_status_type_id: Col[MigrationStatusType] = fk(
        MigrationStatusType, on_delete=OnDelete.RESTRICT
    )
    duration_ms: Col[int] = col(default=0)
    executed_at: Col[datetime] = created_at()
    error_detail: Col[str | None] = col(default=None)


class MigrationEventRecord(Table, schema=PGDORM_SCHEMA):
    migration_event_record_id: Col[int] = pk()
    migration_record_id: Col[int] = fk(MigrationRecord, on_delete=OnDelete.CASCADE)
    migration_event_type_id: Col[MigrationEventType] = fk(
        MigrationEventType, on_delete=OnDelete.RESTRICT
    )
    step_index: Col[int | None] = col(default=None)
    duration_ms: Col[int | None] = col(default=None)
    detail: Col[str | None] = col(default=None)
    created_at: Col[datetime] = created_at()


class LegacyMigrationRecord(Table, schema=PGDORM_SCHEMA):
    legacy_migration_record_id: Col[int] = pk()
    migration_record_id: Col[int] = fk(MigrationRecord, on_delete=OnDelete.CASCADE)
    target_schema: Col[str] = col()
    source: Col[str] = col()
    legacy_id: Col[str] = col()
    parent_ids: Col[str | None] = col(default=None)
    title: Col[str] = col(default="")
    source_file: Col[str] = col(default="")
    applied_at: Col[datetime | None] = col(default=None)
    imported_at: Col[datetime] = created_at()


PGDORM_LEDGER_TABLES: tuple[type[Table | TypeTable], ...] = (
    MigrationMode,
    MigrationStatus,
    MigrationEventType,
    LockModeType,
    HazardLevelType,
    LedgerLayout,
    MigrationRecord,
    MigrationStepRecord,
    MigrationEventRecord,
    LegacyMigrationRecord,
)
