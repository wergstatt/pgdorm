"""Strict `StrEnum` option types for `pgdorm.migrate` (`pgm.enums.*`)."""

from enum import StrEnum

from pgdorm.enums import ConstraintKind, PolicyCmd

__all__ = [
    "ConstraintKind",
    "DependencyState",
    "PolicyCmd",
]


class DependencyState(StrEnum):
    PRESENT = "present"
    ABSENT = "absent"
