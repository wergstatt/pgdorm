"""Shared typed PostgreSQL and ORM enumerations (`pgdorm.enums`)."""

from datetime import date, timedelta
from enum import StrEnum


class AsofDirection(StrEnum):
    BACKWARD = "backward"
    FORWARD = "forward"
    BACKWARD_STRICT = "backward_strict"
    FORWARD_STRICT = "forward_strict"


class CheckStatus(StrEnum):
    PASS = "pass"  # noqa: S105
    WARN = "warn"
    FAIL = "fail"
    SKIP = "skip"


class ConstraintKind(StrEnum):
    FK = "fk"
    PK = "pk"
    UNIQUE = "unique"
    CHECK = "check"
    TEMPORAL = "temporal"
    EXCLUDE = "exclude"
    UNKNOWN = "unknown"


class DefaultPrivilegeObject(StrEnum):
    TABLES = "TABLES"
    SEQUENCES = "SEQUENCES"


class DeferMode(StrEnum):
    NOT_DEFERRABLE = "not_deferrable"
    IMMEDIATE = "immediate"
    DEFERRED = "deferred"

    @property
    def is_deferrable(self) -> bool:
        return self is not DeferMode.NOT_DEFERRABLE

    @property
    def is_initially_deferred(self) -> bool:
        return self is DeferMode.DEFERRED


class ExtractField(StrEnum):
    CENTURY = "CENTURY"
    DAY = "DAY"
    DECADE = "DECADE"
    DOW = "DOW"
    DOY = "DOY"
    EPOCH = "EPOCH"
    HOUR = "HOUR"
    ISODOW = "ISODOW"
    ISOYEAR = "ISOYEAR"
    JULIAN = "JULIAN"
    MICROSECONDS = "MICROSECONDS"
    MILLENNIUM = "MILLENNIUM"
    MILLISECONDS = "MILLISECONDS"
    MINUTE = "MINUTE"
    MONTH = "MONTH"
    QUARTER = "QUARTER"
    SECOND = "SECOND"
    TIMEZONE = "TIMEZONE"
    TIMEZONE_HOUR = "TIMEZONE_HOUR"
    TIMEZONE_MINUTE = "TIMEZONE_MINUTE"
    WEEK = "WEEK"
    YEAR = "YEAR"


class FrameBoundKind(StrEnum):
    UNBOUNDED_PRECEDING = "unbounded_preceding"
    CURRENT_ROW = "current_row"
    UNBOUNDED_FOLLOWING = "unbounded_following"


class FrameOffsetDir(StrEnum):
    PRECEDING = "preceding"
    FOLLOWING = "following"


class FrameUnits(StrEnum):
    ROWS = "rows"
    RANGE = "range"
    GROUPS = "groups"


class GeneratedMode(StrEnum):
    VIRTUAL = "virtual"
    STORED = "stored"


class GroupByKind(StrEnum):
    EXPR = "expr"
    ROLLUP = "rollup"
    CUBE = "cube"
    GROUPING_SETS = "grouping_sets"


class IndexMethod(StrEnum):
    BTREE = "btree"
    GIN = "gin"
    GIST = "gist"
    BRIN = "brin"
    HASH = "hash"


class IndexOrder(StrEnum):
    ASC = ""
    DESC = "DESC"
    ASC_NULLS_FIRST = "ASC NULLS FIRST"
    DESC_NULLS_LAST = "DESC NULLS LAST"


class IsolationLevel(StrEnum):
    READ_COMMITTED = "read_committed"
    REPEATABLE_READ = "repeatable_read"
    SERIALIZABLE = "serializable"


class JoinKind(StrEnum):
    INNER = "inner"
    LEFT = "left"
    RIGHT = "right"
    FULL = "full"
    CROSS = "cross"


class JsonMode(StrEnum):
    CLIENT = "client"
    SERVER = "server"


class LateralJoinKind(StrEnum):
    INNER = "inner"
    LEFT = "left"
    CROSS = "cross"


class LexemeWeight(StrEnum):
    A = "A"
    B = "B"
    C = "C"
    D = "D"


class OnCommit(StrEnum):
    DELETE_ROWS = "delete_rows"
    DROP = "drop"


class OnDelete(StrEnum):
    NO_ACTION = "no_action"
    RESTRICT = "restrict"
    CASCADE = "cascade"
    SET_NULL = "set_null"
    SET_DEFAULT = "set_default"


class PartitionStrategy(StrEnum):
    RANGE = "range"
    LIST = "list"
    HASH = "hash"


class PgInfinity(StrEnum):
    POSITIVE = "infinity"
    NEGATIVE = "-infinity"

    def __lt__(self, other: object) -> bool:
        if isinstance(other, PgInfinity):
            return self is PgInfinity.NEGATIVE and other is PgInfinity.POSITIVE
        if isinstance(other, (date, timedelta)):
            return self is PgInfinity.NEGATIVE
        return NotImplemented

    def __le__(self, other: object) -> bool:
        if isinstance(other, PgInfinity):
            return self is PgInfinity.NEGATIVE or other is PgInfinity.POSITIVE
        if isinstance(other, (date, timedelta)):
            return self is PgInfinity.NEGATIVE
        return NotImplemented

    def __gt__(self, other: object) -> bool:
        if isinstance(other, PgInfinity):
            return self is PgInfinity.POSITIVE and other is PgInfinity.NEGATIVE
        if isinstance(other, (date, timedelta)):
            return self is PgInfinity.POSITIVE
        return NotImplemented

    def __ge__(self, other: object) -> bool:
        if isinstance(other, PgInfinity):
            return self is PgInfinity.POSITIVE or other is PgInfinity.NEGATIVE
        if isinstance(other, (date, timedelta)):
            return self is PgInfinity.POSITIVE
        return NotImplemented


class PolicyCmd(StrEnum):
    ALL = "ALL"
    SELECT = "SELECT"
    INSERT = "INSERT"
    UPDATE = "UPDATE"
    DELETE = "DELETE"


class PoolMode(StrEnum):
    DIRECT = "direct"
    SESSION = "session"
    TRANSACTION = "transaction"


class Privilege(StrEnum):
    USAGE = "USAGE"
    CREATE = "CREATE"
    SELECT = "SELECT"
    INSERT = "INSERT"
    UPDATE = "UPDATE"
    DELETE = "DELETE"
    TRUNCATE = "TRUNCATE"
    REFERENCES = "REFERENCES"
    TRIGGER = "TRIGGER"
    ALL = "ALL"


class RowLockMode(StrEnum):
    UPDATE = "update"
    NO_KEY_UPDATE = "no_key_update"
    SHARE = "share"
    KEY_SHARE = "key_share"


class RowLockWait(StrEnum):
    WAIT = "wait"
    NOWAIT = "nowait"
    SKIP_LOCKED = "skip_locked"


class SearchOrder(StrEnum):
    DEPTH = "depth"
    BREADTH = "breadth"


class SetOpKind(StrEnum):
    UNION = "union"
    UNION_ALL = "union_all"
    INTERSECT = "intersect"
    INTERSECT_ALL = "intersect_all"
    EXCEPT = "except"
    EXCEPT_ALL = "except_all"


class SqlBranchKind(StrEnum):
    WHERE_CLAUSE = "where_clause"
    WHERE_PREDICATE = "where_predicate"
    HAVING_CLAUSE = "having_clause"
    HAVING_PREDICATE = "having_predicate"
    AGG_FILTER_CLAUSE = "agg_filter_clause"
    AGG_FILTER_PREDICATE = "agg_filter_predicate"
    CASE_ARM = "case_arm"
    CASE_PREDICATE = "case_predicate"
    COALESCE_ARG = "coalesce_arg"
    NULLIF_OUTCOME = "nullif_outcome"
    JOIN_MATCH = "join_match"
    JOIN_PREDICATE = "join_predicate"
    SET_OP_BRANCH = "set_op_branch"
    RECURSIVE_CTE = "recursive_cte"
    DML_MATCH = "dml_match"
    ON_CONFLICT_OUTCOME = "on_conflict_outcome"
    MERGE_ARM = "merge_arm"
    INCLUDE_CHILDREN = "include_children"
    SEEK_CURSOR = "seek_cursor"
    OPTIMISTIC_LOCK = "optimistic_lock"
    GREATEST_LEAST_ARG = "greatest_least_arg"
    LIMIT_OFFSET = "limit_offset"
    DISTINCT_OUTCOME = "distinct_outcome"
    ARRAY_PRED_OUTCOME = "array_pred_outcome"


class TableLockMode(StrEnum):
    ACCESS_SHARE = "access_share"
    ROW_SHARE = "row_share"
    ROW_EXCLUSIVE = "row_exclusive"
    SHARE_UPDATE_EXCLUSIVE = "share_update_exclusive"
    SHARE = "share"
    SHARE_ROW_EXCLUSIVE = "share_row_exclusive"
    EXCLUSIVE = "exclusive"
    ACCESS_EXCLUSIVE = "access_exclusive"


class UniqueNulls(StrEnum):
    DISTINCT = "distinct"
    NOT_DISTINCT = "not_distinct"


class Volatility(StrEnum):
    IMMUTABLE = "immutable"
    STABLE = "stable"
    VOLATILE = "volatile"


__all__ = [
    "AsofDirection",
    "CheckStatus",
    "ConstraintKind",
    "DefaultPrivilegeObject",
    "DeferMode",
    "ExtractField",
    "FrameBoundKind",
    "FrameOffsetDir",
    "FrameUnits",
    "GeneratedMode",
    "GroupByKind",
    "IndexMethod",
    "IndexOrder",
    "IsolationLevel",
    "JoinKind",
    "JsonMode",
    "LateralJoinKind",
    "LexemeWeight",
    "OnCommit",
    "OnDelete",
    "PartitionStrategy",
    "PgInfinity",
    "PolicyCmd",
    "PoolMode",
    "Privilege",
    "RowLockMode",
    "RowLockWait",
    "SearchOrder",
    "SetOpKind",
    "SqlBranchKind",
    "TableLockMode",
    "UniqueNulls",
    "Volatility",
]
