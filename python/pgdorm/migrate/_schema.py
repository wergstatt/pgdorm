from datetime import datetime

from pgdorm.migrate._models import (
    PGDORM_SCHEMA,
    CliCommandEnum,
    CliOutcomeEnum,
    HazardLevel,
    LockMode,
    MigrationEventTypeEnum,
    MigrationModeEnum,
    MigrationStatusEnum,
)
from pgdorm.schema import (
    Col,
    Index,
    Jsonb,
    JsonObject,
    Table,
    TypeTable,
    Unique,
    col,
    fk,
    identity,
    now,
    pk,
)


class MigrationMode(
    TypeTable,
    schema=PGDORM_SCHEMA,
    name="migration_mode",
    enum=MigrationModeEnum,
):
    migration_mode_id: Col[MigrationModeEnum] = pk()


class MigrationStatus(
    TypeTable,
    schema=PGDORM_SCHEMA,
    name="migration_status",
    enum=MigrationStatusEnum,
):
    migration_status_id: Col[MigrationStatusEnum] = pk()


class MigrationEventType(
    TypeTable,
    schema=PGDORM_SCHEMA,
    name="migration_event_type",
    enum=MigrationEventTypeEnum,
):
    migration_event_type_id: Col[MigrationEventTypeEnum] = pk()


class HazardLevelType(
    TypeTable,
    schema=PGDORM_SCHEMA,
    name="hazard_level",
    enum=HazardLevel,
):
    hazard_level_id: Col[HazardLevel] = pk()


class LockModeType(
    TypeTable,
    schema=PGDORM_SCHEMA,
    name="lock_mode",
    enum=LockMode,
):
    lock_mode_id: Col[LockMode] = pk()


class CliCommandType(
    TypeTable,
    schema=PGDORM_SCHEMA,
    name="cli_command",
    enum=CliCommandEnum,
):
    cli_command_id: Col[CliCommandEnum] = pk()


class CliOutcomeType(
    TypeTable,
    schema=PGDORM_SCHEMA,
    name="cli_outcome",
    enum=CliOutcomeEnum,
):
    cli_outcome_id: Col[CliOutcomeEnum] = pk()


class MigrationRecord(Table, schema=PGDORM_SCHEMA, name="migration"):
    """Persisted migration execution record in `_pgdorm.migration`."""

    migration_id: Col[int] = pk(default=identity())
    target_schema: Col[str] = col()
    version: Col[str] = col()
    parent_version: Col[str | None] = col(default=None)
    name: Col[str] = col()
    migration_mode_id: Col[MigrationModeEnum] = fk(MigrationMode.migration_mode_id)
    migration_status_id: Col[MigrationStatusEnum] = fk(MigrationStatus.migration_status_id)
    checksum: Col[str] = col()
    ops_json: Col[Jsonb[list[JsonObject]]] = col()
    schema_snapshot: Col[Jsonb[JsonObject]] = col()
    locked_by: Col[str | None] = col(default=None)
    lease_expires_at: Col[datetime | None] = col(default=None)
    started_at: Col[datetime] = col(default=now(), server_managed=True)
    finished_at: Col[datetime | None] = col(default=None)
    duration_ms: Col[int | None] = col(default=None)
    error_detail: Col[str | None] = col(default=None)

    # Partial unique indexes enforcing PgBouncer-safe mutual exclusion & linear applied history.
    __constraints__ = (
        Index(
            "target_schema",
            name="_pgdorm_mig_one_running",
            unique=True,
            where=f"migration_status_id = {int(MigrationStatusEnum.RUNNING)}",
        ),
        Index(
            "target_schema",
            name="_pgdorm_mig_one_root",
            unique=True,
            where=(
                f"(parent_version IS NULL) AND "
                f"(migration_status_id = {int(MigrationStatusEnum.APPLIED)})"
            ),
        ),
        Index(
            "target_schema",
            "parent_version",
            name="_pgdorm_mig_linear_parent",
            unique=True,
            where=(
                f"(parent_version IS NOT NULL) AND "
                f"(migration_status_id = {int(MigrationStatusEnum.APPLIED)})"
            ),
        ),
        Index(
            "target_schema",
            "version",
            name="_pgdorm_mig_unique_applied",
            unique=True,
            where=f"migration_status_id = {int(MigrationStatusEnum.APPLIED)}",
        ),
    )


class MigrationStepRecord(Table, schema=PGDORM_SCHEMA, name="migration_step"):
    """Persisted per-step DDL/Python execution row in `_pgdorm.migration_step`."""

    migration_step_id: Col[int] = pk(default=identity())
    migration_id: Col[int] = fk(MigrationRecord.migration_id, on_delete="cascade")
    step_index: Col[int] = col()
    op_kind: Col[str] = col()
    target_table: Col[str | None] = col(default=None)
    sql_text: Col[str | None] = col(default=None)
    lock_mode_id: Col[LockMode] = fk(LockModeType.lock_mode_id)
    hazard_level_id: Col[HazardLevel] = fk(HazardLevelType.hazard_level_id)
    transactional: Col[bool] = col()
    migration_status_id: Col[MigrationStatusEnum] = fk(MigrationStatus.migration_status_id)
    duration_ms: Col[int | None] = col(default=None)
    executed_at: Col[datetime] = col(default=now(), server_managed=True)
    error_detail: Col[str | None] = col(default=None)


class MigrationEventRecord(Table, schema=PGDORM_SCHEMA, name="migration_event"):
    """Immutable append-only migration audit event in `_pgdorm.migration_event`."""

    migration_event_id: Col[int] = pk(default=identity())
    migration_id: Col[int] = fk(MigrationRecord.migration_id, on_delete="cascade")
    migration_event_type_id: Col[MigrationEventTypeEnum] = fk(
        MigrationEventType.migration_event_type_id
    )
    step_index: Col[int | None] = col(default=None)
    duration_ms: Col[int | None] = col(default=None)
    detail: Col[str | None] = col(default=None)
    created_at: Col[datetime] = col(default=now(), server_managed=True)


class CliInvocationRecord(Table, schema=PGDORM_SCHEMA, name="cli_invocation"):
    """Full audit record for every `pgdorm` CLI command that interacts with the database."""

    cli_invocation_id: Col[int] = pk(default=identity())
    cli_command_id: Col[CliCommandEnum] = fk(CliCommandType.cli_command_id)
    cli_outcome_id: Col[CliOutcomeEnum] = fk(CliOutcomeType.cli_outcome_id)
    target_schema: Col[str] = col()
    app_target: Col[str] = col()
    argv_json: Col[Jsonb[list[str]]] = col()
    flags_json: Col[Jsonb[JsonObject]] = col()
    actor_host: Col[str] = col()
    exit_code: Col[int | None] = col(default=None)
    summary_json: Col[Jsonb[JsonObject]] = col()
    error_detail: Col[str | None] = col(default=None)
    started_at: Col[datetime] = col(default=now(), server_managed=True)
    finished_at: Col[datetime | None] = col(default=None)
    duration_ms: Col[int | None] = col(default=None)


class CliInvocationMigration(Table, schema=PGDORM_SCHEMA, name="cli_invocation_migration"):
    """Link table tying a CLI invocation to every `_pgdorm.migration` it created or ran."""

    cli_invocation_migration_id: Col[int] = pk(default=identity())
    cli_invocation_id: Col[int] = fk(CliInvocationRecord.cli_invocation_id, on_delete="cascade")
    migration_id: Col[int] = fk(MigrationRecord.migration_id, on_delete="cascade")
    __constraints__ = (Unique(cli_invocation_id, migration_id),)


PGDORM_LEDGER_TABLES: tuple[type[Table], ...] = (
    MigrationMode,
    MigrationStatus,
    MigrationEventType,
    HazardLevelType,
    LockModeType,
    CliCommandType,
    CliOutcomeType,
    MigrationRecord,
    MigrationStepRecord,
    MigrationEventRecord,
    CliInvocationRecord,
    CliInvocationMigration,
)
