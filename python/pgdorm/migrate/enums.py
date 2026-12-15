"""Strict `StrEnum` option types for `pgdorm.migrate` (`pgm.enums.*`)."""

from enum import StrEnum

__all__ = [
    "ConstraintKind",
    "DependencyState",
    "PolicyCmd",
]


class ConstraintKind(StrEnum):
    FK = "fk"
    PK = "pk"
    UNIQUE = "unique"
    CHECK = "check"
    TEMPORAL = "temporal"
    UNKNOWN = "unknown"


class DependencyState(StrEnum):
    PRESENT = "present"
    ABSENT = "absent"


class PolicyCmd(StrEnum):
    ALL = "ALL"
    SELECT = "SELECT"
    INSERT = "INSERT"
    UPDATE = "UPDATE"
    DELETE = "DELETE"
