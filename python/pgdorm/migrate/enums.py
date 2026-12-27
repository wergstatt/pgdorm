"""Typed enumerations for `pgdorm.migrate`."""

from enum import IntEnum, StrEnum

from pgdorm.enums import (
    ConstraintKind,
    DefaultPrivilegeObject,
    IndexMethod,
    IndexOrder,
    OnDelete,
    PartitionStrategy,
    PolicyCmd,
    Privilege,
    UniqueNulls,
)


class CollationProvider(StrEnum):
    """PostgreSQL collation provider (`CREATE COLLATION (... provider = ...)`)."""

    ICU = "icu"
    LIBC = "libc"


class DependencyState(StrEnum):
    """Target state of an `OperationDependency` in topological ordering."""

    PRESENT = "present"
    ABSENT = "absent"


class GrantTargetKind(StrEnum):
    """Target object category for declarative RBAC grant snapshots."""

    SCHEMA = "schema"
    TABLE = "table"
    SEQUENCES = "sequences"
    DEFAULT_TABLES = "default_tables"
    DEFAULT_SEQUENCES = "default_sequences"


class HazardLevel(IntEnum):
    """Risk classification for migration operations and execution steps."""

    SAFE = 1
    LOCK_SENSITIVE = 2
    BREAKING = 3
    DESTRUCTIVE = 4

    @property
    def label(self) -> str:
        return self.name.lower()


class LockMode(IntEnum):
    """PostgreSQL table lock strength acquired by a migration step."""

    NONE = 1
    ACCESS_SHARE = 2
    ROW_SHARE = 3
    ROW_EXCLUSIVE = 4
    SHARE_UPDATE_EXCLUSIVE = 5
    SHARE = 6
    SHARE_ROW_EXCLUSIVE = 7
    EXCLUSIVE = 8
    ACCESS_EXCLUSIVE = 9

    @property
    def label(self) -> str:
        return self.name.replace("_", " ")


class MigrationModeEnum(IntEnum):
    """How a migration record was applied to the `_pgdorm` ledger."""

    SYNC = 1
    VERSIONED = 2
    BASELINE = 3


class MigrationStatusEnum(IntEnum):
    """Execution status of a migration or step in the `_pgdorm` ledger."""

    RUNNING = 1
    APPLIED = 2
    FAILED = 3


class MigrationEventTypeEnum(IntEnum):
    """Audit event kind logged in `_pgdorm.migration_event_record`."""

    START = 1
    STEP_OK = 2
    STEP_SKIP = 3
    STEP_FAIL = 4
    COMPLETE = 5
    BASELINE = 6
    DRIFT = 7


__all__ = [
    "CollationProvider",
    "ConstraintKind",
    "DefaultPrivilegeObject",
    "DependencyState",
    "GrantTargetKind",
    "HazardLevel",
    "IndexMethod",
    "IndexOrder",
    "LockMode",
    "MigrationEventTypeEnum",
    "MigrationModeEnum",
    "MigrationStatusEnum",
    "OnDelete",
    "PartitionStrategy",
    "PolicyCmd",
    "Privilege",
    "UniqueNulls",
]
