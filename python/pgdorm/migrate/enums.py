"""Strict `StrEnum` option types for `pgdorm.migrate` (`pgm.enums.*`)."""

from enum import StrEnum

from pgdorm.enums import GrantScope

__all__ = [
    "AdoptOutputFormat",
    "CommentPolicy",
    "Confidence",
    "ConstraintKind",
    "DependencyState",
    "GrantScope",
    "MigrationFormat",
    "OnboardingPhase",
    "PkStrategy",
    "RoutineKind",
    "RuleCategory",
    "ScaffoldMode",
    "SupportStatus",
    "SurrogatePkType",
]


class CommentPolicy(StrEnum):
    IGNORE_UNDECLARED = "ignore_undeclared"
    MANAGE = "manage"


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


class PkStrategy(StrEnum):
    RENAME = "rename"
    ADD_SURROGATE = "add_surrogate"
    KEEP = "keep"


class SurrogatePkType(StrEnum):
    BIGINT = "bigint"
    UUIDV7 = "uuidv7"


class ScaffoldMode(StrEnum):
    ASSIMILATE = "assimilate"


class RuleCategory(StrEnum):
    NAMING = "naming"
    PRIMARY_KEY = "primary_key"
    TYPE_TABLE = "type_table"
    TYPES = "types"
    CONSTRAINTS = "constraints"
    INDEXES = "indexes"
    UNMANAGED = "unmanaged"
    UNSUPPORTED = "unsupported"


class SupportStatus(StrEnum):
    SUPPORTED = "supported"
    MIGRATABLE = "migratable"
    UNMANAGED = "unmanaged"
    UNSUPPORTED = "unsupported"


class RoutineKind(StrEnum):
    FUNCTION = "function"
    PROCEDURE = "procedure"
    AGGREGATE = "aggregate"
    WINDOW = "window"


class Confidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"


class OnboardingPhase(StrEnum):
    PRE_DDL = "pre_ddl"
    DDL = "ddl"
    POST_DDL = "post_ddl"
    POST_COMMIT = "post_commit"


class AdoptOutputFormat(StrEnum):
    TEXT = "text"
    JSON = "json"
    SQL = "sql"


class MigrationFormat(StrEnum):
    JSON = "json"
    PYTHON = "python"
