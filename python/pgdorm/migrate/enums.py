"""Strict `StrEnum` option types for `pgdorm.migrate` (`pgdm.enums.*`)."""

from enum import StrEnum

from pgdorm.enums import (
    ConstraintKind,
    DefaultPrivilegeObject,
    IndexMethod,
    IndexOrder,
    PartitionStrategy,
    PolicyCmd,
    Privilege,
)

__all__ = [
    "CollationProvider",
    "ConstraintKind",
    "DefaultPrivilegeObject",
    "DependencyState",
    "GrantTargetKind",
    "IndexMethod",
    "IndexOrder",
    "PartitionStrategy",
    "PolicyCmd",
    "Privilege",
]


class DependencyState(StrEnum):
    PRESENT = "present"
    ABSENT = "absent"


class CollationProvider(StrEnum):
    ICU = "icu"
    LIBC = "libc"
    BUILTIN = "builtin"


class GrantTargetKind(StrEnum):
    SCHEMA = "schema"
    TABLE = "table"
    SEQUENCES = "sequences"
    DEFAULT_TABLES = "default_tables"
    DEFAULT_SEQUENCES = "default_sequences"
