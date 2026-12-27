"""Core exception hierarchy for schema linting, query building, and result cardinality."""

from typing import Self


class PgdormError(Exception):
    """Base exception for all pgdorm errors."""


class SchemaLintError(PgdormError):
    """Raised when a Table, TypeTable, constraint, or Registry violates schema guardrails."""


class QueryBuildError(PgdormError, ValueError):
    """Raised when constructing or compiling an invalid query or expression."""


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


__all__ = [
    "MultipleResultsError",
    "NoResultError",
    "OptimisticLockError",
    "PgdormError",
    "QueryBuildError",
    "SchemaLintError",
]
