"""Strict `StrEnum` option types for `pgdorm.migrate` (`pgm.enums.*`)."""

from enum import StrEnum

from pgdorm.enums import ConstraintKind

__all__ = [
    "ConstraintKind",
    "DependencyState",
    "PolicyCmd",
]


class DependencyState(StrEnum):
    PRESENT = "present"
    ABSENT = "absent"


class PolicyCmd(StrEnum):
    ALL = "ALL"
    SELECT = "SELECT"
    INSERT = "INSERT"
    UPDATE = "UPDATE"
    DELETE = "DELETE"
