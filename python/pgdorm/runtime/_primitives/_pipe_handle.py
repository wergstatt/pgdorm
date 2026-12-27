"""Deferred pipeline handle (`PipeHandle`) and 1-column scalar extraction helper."""

from collections.abc import Callable, Sequence
from typing import cast, overload

from pgdorm.model import (
    MultipleResultsError,
    NoResultError,
    OptimisticLockError,
    QueryBuildError,
)

type _MissingErr = type[BaseException] | Callable[[], BaseException] | None


@overload
def extract_scalar_row[V](row: tuple[V]) -> V: ...


@overload
def extract_scalar_row(row: object) -> object: ...


def extract_scalar_row(row: object) -> object:
    if not isinstance(row, tuple):
        raise QueryBuildError(f"scalar() requires a 1-column tuple row, got {type(row).__name__}")
    if len(row) != 1:
        raise QueryBuildError(f"scalar() requires a 1-column row, got tuple of length {len(row)}")
    return row[0]


def _format_card_msg(expected: str, count: int, table: str | None, tag: str | None) -> str:
    parts = [f"Expected {expected}"]
    if table:
        parts.append(f"from '{table}'")
    if tag:
        parts.append(f"[tag={tag}]")
    return " ".join(parts) + f", got {count}"


def _make_missing_exc(
    msg: str,
    *,
    table: str | None,
    tag: str | None,
    shape_hash: int | None,
    error: _MissingErr,
) -> BaseException:
    if error is None:
        return NoResultError(msg, tag=tag, table=table, shape_hash=shape_hash)
    if isinstance(error, type) and issubclass(error, BaseException):
        return error(msg)
    if callable(error):
        exc = error()
        if not isinstance(exc, BaseException):
            raise TypeError(f"error= factory must return a BaseException, got {type(exc).__name__}")
        return exc
    raise TypeError(f"error= expects an exception class or callable, got {type(error).__name__}")


class PipeHandle[T]:
    """Deferred result handle populated when its enclosing Pipeline flushes."""

    __slots__ = (
        "_flushed",
        "_optimistic_lock_msg",
        "_rows",
        "_rows_affected",
        "_shape_hash",
        "_table",
        "_tag",
        "_unwrap_scalar",
    )

    def __init__(
        self,
        *,
        unwrap_scalar: bool = False,
        table: str | None = None,
        tag: str | None = None,
        shape_hash: int | None = None,
        optimistic_lock_msg: str | None = None,
    ) -> None:
        self._flushed = False
        self._rows: list[T] = []
        self._rows_affected = 0
        self._unwrap_scalar = unwrap_scalar
        self._table = table
        self._tag = tag
        self._shape_hash = shape_hash
        self._optimistic_lock_msg = optimistic_lock_msg

    def _bind_meta(
        self,
        *,
        table: str | None,
        tag: str | None,
        shape_hash: int | None,
        optimistic_lock_msg: str | None = None,
    ) -> None:
        self._table = table
        self._tag = tag
        self._shape_hash = shape_hash
        self._optimistic_lock_msg = optimistic_lock_msg

    def _resolve(self, rows: Sequence[object], rows_affected: int) -> None:
        resolved = [extract_scalar_row(r) for r in rows] if self._unwrap_scalar else list(rows)
        # typing-boundary: hydrated pipeline rows match PipeHandle[T] element type
        self._rows = cast("list[T]", resolved)
        self._rows_affected = rows_affected
        self._flushed = True
        if self._optimistic_lock_msg is not None and rows_affected == 0 and not self._rows:
            raise OptimisticLockError(self._optimistic_lock_msg)

    def _require_flushed(self) -> None:
        if not self._flushed:
            raise RuntimeError(
                "Pipeline has not flushed yet; exit `async with pipeline:` or await "
                "`pipe.flush()` first"
            )

    @property
    def rows_affected(self) -> int:
        self._require_flushed()
        return self._rows_affected

    def all(self) -> list[T]:
        self._require_flushed()
        return list(self._rows)

    def one(self, *, error: _MissingErr = None) -> T:
        self._require_flushed()
        if len(self._rows) == 0:
            msg = _format_card_msg("exactly 1 row", 0, self._table, self._tag)
            raise _make_missing_exc(
                msg, table=self._table, tag=self._tag, shape_hash=self._shape_hash, error=error
            )
        if len(self._rows) > 1:
            msg = _format_card_msg("exactly 1 row", len(self._rows), self._table, self._tag)
            raise MultipleResultsError(
                msg, tag=self._tag, table=self._table, shape_hash=self._shape_hash
            )
        return self._rows[0]

    def one_or_none(self) -> T | None:
        self._require_flushed()
        if len(self._rows) == 0:
            return None
        if len(self._rows) > 1:
            msg = _format_card_msg("at most 1 row", len(self._rows), self._table, self._tag)
            raise MultipleResultsError(
                msg, tag=self._tag, table=self._table, shape_hash=self._shape_hash
            )
        return self._rows[0]

    @overload
    def scalar[S](self: PipeHandle[tuple[S]], *, error: _MissingErr = None) -> S: ...

    @overload
    def scalar(self, *, error: _MissingErr = None) -> T: ...

    def scalar(self, *, error: _MissingErr = None) -> object:
        row = self.one(error=error)
        return row if self._unwrap_scalar else extract_scalar_row(row)

    @overload
    def scalar_or_none[S](self: PipeHandle[tuple[S]]) -> S | None: ...

    @overload
    def scalar_or_none(self) -> T | None: ...

    def scalar_or_none(self) -> object:
        row = self.one_or_none()
        if row is None:
            return None
        return row if self._unwrap_scalar else extract_scalar_row(row)

    @overload
    def scalars[S](self: PipeHandle[tuple[S]]) -> list[S]: ...

    @overload
    def scalars(self) -> list[T]: ...

    def scalars(self) -> list[object]:
        self._require_flushed()
        if self._unwrap_scalar:
            return list(self._rows)
        return [extract_scalar_row(r) for r in self._rows]
