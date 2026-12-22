import dataclasses
import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Generic, Never, Self, TypeVar, cast

from pgdorm._pgdorm import RustExpr
from pgdorm.enums import OnCommit, PoolMode, RowLockMode, RowLockWait, _require_enum
from pgdorm.model import (
    BoolPredicate,
    Col,
    ColBase,
    DiscriminatedRootInfo,
    Expr,
    ExprBase,
    OrderSpec,
    ParamRefBase,
    PgValue,
    QueryBuildError,
    Table,
    TableRef,
    TypeTable,
    coerce_bool_predicate,
)
from pgdorm.query._clauses._into_targets import (
    resolve_field_post,
    wrap_flat_into_target,
)
from pgdorm.query._clauses._joins import normalize_order_spec

type ResultRow = tuple[PgValue, ...]
type QueryRow = Table | TypeTable | ResultRow
type UpdateValue = PgValue | ExprBase | ColBase | ParamRefBase | CurrvalRef


class UnsafeDmlError(QueryBuildError):
    """Raised when an UPDATE/DELETE lacks a WHERE clause or targets a read-only / TypeTable."""


def validate_temp_table_for_pool_mode(
    table: type[Table], pool_mode: PoolMode, *, context: str, kind: str = "staging"
) -> None:
    """Validate that `table` is a `pg_temp` table safe to use with `pool_mode`."""
    _require_enum(pool_mode, PoolMode, param="pool_mode")
    if table.__pg_temp_mode__ is None:
        raise QueryBuildError(
            f"{table.__name__} must be declared with `temp=OnCommit.*` to use {context}"
        )
    if pool_mode is PoolMode.TRANSACTION and table.__pg_temp_mode__ is OnCommit.DELETE_ROWS:
        raise QueryBuildError(
            f"{table.__name__} uses `temp=OnCommit.DELETE_ROWS`, which is incompatible with "
            "pool_mode=PoolMode.TRANSACTION (PgBouncer can swap backend connections between "
            f"transactions). Declare the {kind} table with `temp=OnCommit.DROP` instead."
        )


def ensure_writable(table: type[Table], op: str) -> None:
    if getattr(table, "__pg_is_type_table__", False):
        raise UnsafeDmlError(f"Cannot {op} read-only TypeTable {table.__name__!r}.")
    if table.__pg_read_only__:
        raise UnsafeDmlError(f"Cannot {op} read_only=True table {table.__name__!r}")


def ensure_not_bare_sti_root(inst: Table) -> None:
    cls = type(inst)
    if isinstance(cls.__pg_inheritance__, DiscriminatedRootInfo) and cls.__pg_variants__:
        variants = ", ".join(sorted(v.__name__ for v in cls.__pg_variants__.values()))
        raise QueryBuildError(
            f"Cannot INSERT STI root {cls.__name__!r} directly; "
            f"instantiate a concrete variant subclass instead ({variants})."
        )


_RetT_co = TypeVar("_RetT_co", covariant=True)


class Executable(Generic[_RetT_co]):  # noqa: UP046 - covariant TypeVar for mypy fold() variance
    """Covariant base for any compilable pgdorm statement yielding rows of type `RetT`."""

    __slots__ = ()

    def _row_type(self) -> _RetT_co:
        raise NotImplementedError  # pragma: no cover

    def pipe[R](self, fn: Callable[[Self], R]) -> R:
        return fn(self)

    def apply_if[V, R](self, val: V | None, fn: Callable[[Self, V], R]) -> Self | R:
        return self if val is None else fn(self, val)

    def when[R](self, cond: bool, fn: Callable[[Self], R]) -> Self | R:
        return fn(self) if cond else self

    def fold[V](self, items: Iterable[V], fn: Callable[[Self, V], Self]) -> Self:
        acc = self
        for item in items:
            acc = fn(acc, item)
        return acc

    def __getattr__(self, name: Never) -> Never:
        attr: str = name
        if attr == "compile":
            raise AttributeError(
                f"{type(self).__name__!r} object has no attribute 'compile'. "
                "Did you mean 'pg.compile(stmt)'?"
            )
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {attr!r}")


class ReadQuery(Executable[_RetT_co]):
    """Covariant base for read-only queries allowed on `ReadPool` and `ReadTransaction`."""

    __slots__ = ()


def _parse_timeout_ms(timeout: float | timedelta) -> int:
    if isinstance(timeout, bool):
        raise TypeError(f"statement timeout must be float seconds or timedelta, got {timeout!r}")
    secs = timeout.total_seconds() if isinstance(timeout, timedelta) else float(timeout)
    if not math.isfinite(secs) or secs <= 0:
        raise ValueError(f"statement timeout must be a positive finite duration, got {timeout!r}")
    return max(1, round(secs * 1000))


@dataclass(frozen=True, kw_only=True, slots=True)
class _TimeoutMixin:
    _timeout_ms: int | None = None

    def timeout(self, duration: float | timedelta) -> Self:
        """Apply a per-statement PostgreSQL `statement_timeout` fused at 0 extra RTT."""
        return replace(self, _timeout_ms=_parse_timeout_ms(duration))


def _require_unfiltered_reason(reason: str) -> str:
    if not reason.strip():
        raise QueryBuildError("unfiltered requires a non-empty reason")
    return reason


def _require_unprobeable_reason(reason: str) -> str:
    if not isinstance(reason, str) or not (trimmed := reason.strip()):
        raise QueryBuildError("allow_unprobeable requires a non-empty reason")
    return trimmed


@dataclass(frozen=True, kw_only=True, slots=True)
class _TaggableMixin(_TimeoutMixin):
    _tag: str | None = None
    _allow_unprobeable_reason: str | None = None

    def tag(self, op_name: str) -> Self:
        return replace(self, _tag=op_name)

    def allow_unprobeable(self, *, reason: str) -> Self:
        """Explicitly acknowledge that this statement uses the Non-Verifiable SQL coverage arm."""
        return replace(self, _allow_unprobeable_reason=_require_unprobeable_reason(reason))

    def _copy_tags[Q: _TaggableMixin](self, target: Q) -> Q:
        return replace(
            target,
            _tag=self._tag,
            _timeout_ms=self._timeout_ms,
            _allow_unprobeable_reason=self._allow_unprobeable_reason,
        )


_I64_MAX = 9_223_372_036_854_775_807


@dataclass(frozen=True, kw_only=True, slots=True)
class _OrderLimitMixin(_TaggableMixin):
    _order_by: tuple[OrderSpec, ...] = ()
    _limit: int | None = None

    def order_by(self, *specs: OrderSpec | ColBase | ExprBase) -> Self:
        norm = tuple(normalize_order_spec(s) for s in specs)
        return replace(self, _order_by=(*self._order_by, *norm))

    def limit(self, n: int) -> Self:
        if isinstance(n, bool) or not isinstance(n, int) or n < 0:
            raise QueryBuildError(f"limit(n) requires a non-negative integer, got {n!r}")
        if n > _I64_MAX:
            raise QueryBuildError(f"limit(n) exceeds PostgreSQL BIGINT max ({_I64_MAX}), got {n!r}")
        return replace(self, _limit=n)

    def _copy_order_limit[Q: _OrderLimitMixin](self, target: Q) -> Q:
        return replace(self._copy_tags(target), _order_by=self._order_by, _limit=self._limit)


def _and_pred(
    cur: Expr[bool] | None, pred: BoolPredicate, *, context: str = "where(...)"
) -> Expr[bool]:
    coerced = coerce_bool_predicate(pred, context=context)
    return coerced if cur is None else (cur & coerced)


def _and_preds(
    cur: Expr[bool] | None,
    predicates: tuple[BoolPredicate | None, ...],
    *,
    context: str = "where(...)",
) -> Expr[bool] | None:
    acc = cur
    for pred in predicates:
        if pred is not None:
            acc = _and_pred(acc, pred, context=context)
    return acc


@dataclass(frozen=True, kw_only=True, slots=True)
class _WhereOrderLimitMixin(_OrderLimitMixin):
    _filter: Expr[bool] | None = None
    _unfiltered_reason: str | None = None

    def where(self, *predicates: BoolPredicate | None) -> Self:
        nxt = _and_preds(self._filter, predicates, context="Select.where(...)")
        return self if nxt is self._filter else replace(self, _filter=nxt)

    def unfiltered(self, *, reason: str) -> Self:
        """Bypass declarative table `default_filter`s (never bypasses STI discriminator scope)."""
        return replace(self, _unfiltered_reason=_require_unfiltered_reason(reason))


def build_tuple_hydration_target(cols: Sequence[ColBase | None]) -> type[object] | None:
    posts = tuple(resolve_field_post(col, None) for col in cols)
    if not any(p is not None for p in posts):
        return None
    return type("_TupleHydrate", (), {"__pg_tuple_post__": posts})


def wrap_into_if_flat(
    into_cls: type[object], col_map: Mapping[str, ColBase | None]
) -> type[object]:
    return wrap_flat_into_target(into_cls, col_map)


def row_model_fields(model: type[object]) -> tuple[str, ...]:
    """Validate a `.into(RowModel)` target and return its ordered field names (ER4)."""
    if issubclass(model, Table):
        raise TypeError(
            f"{model.__name__} is a pg.Table; select it directly with pg.select({model.__name__}) "
            "instead of .into(...)"
        )
    if dataclasses.is_dataclass(model):
        return tuple(f.name for f in dataclasses.fields(model) if f.init)
    if issubclass(model, tuple) and isinstance(nt_fields := getattr(model, "_fields", None), tuple):
        return tuple(str(f) for f in nt_fields)
    if isinstance(model_fields := getattr(model, "model_fields", None), Mapping):
        return tuple(str(k) for k in model_fields)
    raise TypeError(
        f".into(...) requires a @dataclass, NamedTuple, or Pydantic BaseModel, got {model!r}"
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class CurrvalRef:
    table: TableRef
    column: str

    def _to_rust_value(self) -> RustExpr:
        return RustExpr.currval(self.table.__pg_table__, self.column, self.table.__pg_schema__)


def currval(col: Col[int]) -> int:
    # typing-boundary: CurrvalRef sentinel typed as int for inline Table(fk=pg.currval(...))
    return cast(int, CurrvalRef(table=col.owner, column=col.name))


@dataclass(frozen=True, kw_only=True, slots=True)
class RowLockSpec:
    mode: RowLockMode
    of_tables: tuple[str, ...] = ()
    wait: RowLockWait = RowLockWait.WAIT
