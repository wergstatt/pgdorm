"""Deferred pipeline handle (`PipeHandle`) and 1-column scalar extraction helper."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import cast, overload

from pgdorm.model import (
    MultipleResultsError,
    NoResultError,
    OptimisticLockError,
    QueryBuildError,
)

type MissingErrorArg = type[BaseException] | Callable[[], BaseException] | None


@dataclass(frozen=True, kw_only=True, slots=True)
class QueryErrorContext:
    table: str | None = None
    tag: str | None = None
    shape_hash: int | None = None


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


def format_cardinality_msg(expected: str, count: int, ctx: QueryErrorContext) -> str:
    parts = [f"Expected {expected}"]
    if ctx.table:
        parts.append(f"from '{ctx.table}'")
    if ctx.tag:
        parts.append(f"[tag={ctx.tag}]")
    return " ".join(parts) + f", got {count}"


def build_missing_error(msg: str, ctx: QueryErrorContext, error: MissingErrorArg) -> BaseException:
    if error is None:
        return NoResultError(msg, tag=ctx.tag, table=ctx.table, shape_hash=ctx.shape_hash)
    if isinstance(error, type) and issubclass(error, BaseException):
        return error(msg)
    if callable(error):
        exc = error()
        if not isinstance(exc, BaseException):
            raise TypeError(f"error= factory must return a BaseException, got {type(exc).__name__}")
        return exc
    raise TypeError(f"error= expects an exception class or callable, got {type(error).__name__}")


def require_cardinality(
    count: int,
    *,
    allow_none: bool,
    ctx: QueryErrorContext | None = None,
    error: MissingErrorArg = None,
) -> bool:
    """Validate 1-row cardinality; return True for 1, False for 0 if allow_none, else raise."""
    if count == 1:
        return True
    eff = ctx or QueryErrorContext()
    if count == 0:
        if allow_none:
            return False
        raise build_missing_error(format_cardinality_msg("exactly 1 row", 0, eff), eff, error)
    expected = "at most 1 row" if allow_none else "exactly 1 row"
    raise MultipleResultsError(
        format_cardinality_msg(expected, count, eff),
        tag=eff.tag,
        table=eff.table,
        shape_hash=eff.shape_hash,
    )


class PipeHandle[T]:
    """Deferred result handle populated when its enclosing Pipeline flushes."""

    __slots__ = (
        "_ctx_fn",
        "_ctx_stmt",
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
        self._ctx_fn: Callable[[object, int | None], QueryErrorContext] | None = None
        self._ctx_stmt: object = None

    def _bind_meta(
        self,
        *,
        table: str | None = None,
        tag: str | None = None,
        shape_hash: int | None = None,
        optimistic_lock_msg: str | None = None,
        ctx_fn: Callable[[object, int | None], QueryErrorContext] | None = None,
        ctx_item: object = None,
    ) -> None:
        self._table = table
        self._tag = tag
        self._shape_hash = shape_hash
        self._optimistic_lock_msg = optimistic_lock_msg
        self._ctx_fn = ctx_fn
        self._ctx_stmt = ctx_item

    def _resolve(self, rows: Sequence[object], rows_affected: int) -> None:
        if self._unwrap_scalar:
            resolved: list[object] = [extract_scalar_row(r) for r in rows]
        elif type(rows) is list:
            resolved = rows
        else:
            resolved = list(rows)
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

    def _error_ctx(self) -> QueryErrorContext:
        if self._ctx_fn is not None:
            ctx = self._ctx_fn(self._ctx_stmt, self._shape_hash)
            return QueryErrorContext(
                table=self._table or ctx.table,
                tag=self._tag or ctx.tag,
                shape_hash=self._shape_hash,
            )
        return QueryErrorContext(table=self._table, tag=self._tag, shape_hash=self._shape_hash)

    def one(self, *, error: MissingErrorArg = None) -> T:
        if self._flushed and len(self._rows) == 1:
            return self._rows[0]
        self._require_flushed()
        require_cardinality(len(self._rows), allow_none=False, ctx=self._error_ctx(), error=error)
        return self._rows[0]

    def one_or_none(self) -> T | None:
        self._require_flushed()
        if not require_cardinality(len(self._rows), allow_none=True, ctx=self._error_ctx()):
            return None
        return self._rows[0]

    @overload
    def scalar[S](self: PipeHandle[tuple[S]], *, error: MissingErrorArg = None) -> S: ...

    @overload
    def scalar(self, *, error: MissingErrorArg = None) -> T: ...

    def scalar(self, *, error: MissingErrorArg = None) -> object:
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
