"""Core exception hierarchy for schema linting, query building, and result cardinality."""

from decimal import Decimal
from enum import Enum
from typing import Self

type EnumMemberValue = int | str | bytes | float | Decimal | bool | None


class PgdormError(Exception):
    """Base exception for all pgdorm errors."""


class SchemaLintError(PgdormError):
    """Raised when a Table, TypeTable, constraint, or Registry violates schema guardrails."""


class QueryBuildError(PgdormError, ValueError):
    """Raised when constructing or compiling an invalid query or expression."""


class EmptyPatchError(QueryBuildError):
    """Raised when an empty `Patch[T]` (with zero dirty fields) is applied to an UPDATE."""


def _unpickle_cardinality_error[E: _QueryCardinalityError](
    cls: type[E],
    message: str,
    tag: str | None,
    table: str | None,
    shape_hash: int | None,
) -> E:
    return cls(message, tag=tag, table=table, shape_hash=shape_hash)


class _QueryCardinalityError(PgdormError, LookupError):
    """Base error carrying optional structured query context without leaking bind values."""

    tag: str | None
    table: str | None
    shape_hash: int | None

    def __init__(
        self,
        message: str = "",
        *,
        tag: str | None = None,
        table: str | None = None,
        shape_hash: int | None = None,
    ) -> None:
        super().__init__(message)
        self.tag = tag
        self.table = table
        self.shape_hash = shape_hash

    def __reduce__(
        self,
    ) -> tuple[object, tuple[type[Self], str, str | None, str | None, int | None]]:
        msg = str(self.args[0]) if self.args else ""
        return (
            _unpickle_cardinality_error,
            (type(self), msg, self.tag, self.table, self.shape_hash),
        )


class NoResultError(_QueryCardinalityError):
    """Raised when `.one()` or `.scalar()` receives zero rows."""


class MultipleResultsError(_QueryCardinalityError):
    """Raised when `.one()`, `.one_or_none()`, or `.scalar()` receives more than one row."""


class OptimisticLockError(PgdormError):
    """Raised when an optimistic-locked UPDATE/DELETE affects zero rows."""


class UnknownEnumMemberError(PgdormError, ValueError):
    """Raised when PostgreSQL returns a TypeTable or Enum value unknown to this app version."""

    enum_type: type[Enum]
    value: EnumMemberValue
    table: str | None
    column: str | None

    def __init__(
        self,
        enum_type: type[Enum],
        value: EnumMemberValue,
        *,
        table: str | None = None,
        column: str | None = None,
    ) -> None:
        self.enum_type = enum_type
        self.value = value
        self.table = table
        self.column = column
        loc = f"{table}.{column}" if table and column else (column or table or enum_type.__name__)
        super().__init__(
            f"Unknown {enum_type.__name__} member {value!r} for {loc}: "
            "the database returned a member that this application version does not know "
            "(deploy the new member before writing it)."
        )
