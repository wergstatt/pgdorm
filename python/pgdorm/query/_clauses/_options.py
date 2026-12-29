"""Immutable clause option value objects for `pgdorm.query`."""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from pgdorm.enums import (
    FrameBoundKind,
    FrameOffsetDir,
    FrameUnits,
    RowLockMode,
    RowLockWait,
    SearchOrder,
)
from pgdorm.model import (
    AliasedExpr,
    ColBase,
    NamedExpr,
    NamedExprBase,
    ParamRef,
    QueryBuildError,
    UntypedParamRef,
    WindowFrame,
)

type _IntFrameBound = FrameBoundKind | tuple[int, FrameOffsetDir]
type FrameBound = FrameBoundKind | tuple[int | float | Decimal | timedelta, FrameOffsetDir]
type ClauseCol = ColBase | NamedExprBase | str
type LimitArg = int | ParamRef[int] | UntypedParamRef

_BIGINT_MAX = (1 << 63) - 1
_INT_PARAM_PG_TYPES = frozenset({"int2", "int4", "int8"})


def rows_between(start: _IntFrameBound, end: _IntFrameBound | None = None) -> WindowFrame:
    """Construct a typed `ROWS` window frame."""
    return WindowFrame(units=FrameUnits.ROWS, start=start, end=end)


def range_between(start: FrameBound, end: FrameBound | None = None) -> WindowFrame:
    """Construct a typed `RANGE` window frame."""
    return WindowFrame(units=FrameUnits.RANGE, start=start, end=end)


def groups_between(start: _IntFrameBound, end: _IntFrameBound | None = None) -> WindowFrame:
    """Construct a typed `GROUPS` window frame."""
    return WindowFrame(units=FrameUnits.GROUPS, start=start, end=end)


@dataclass(frozen=True, kw_only=True, slots=True)
class RowLock:
    """Typed row-level locking clause (`FOR UPDATE` / `SHARE` / `NOWAIT` / `SKIP LOCKED`)."""

    mode: RowLockMode = RowLockMode.UPDATE
    wait: RowLockWait = RowLockWait.WAIT
    of: tuple[object, ...] = ()


def _validate_clause_col(item: object, *, owner: str) -> object:
    if isinstance(item, (ColBase, AliasedExpr, NamedExpr)):
        return item
    if isinstance(item, str) and item.strip():
        return item.strip()
    raise QueryBuildError(
        f"{owner} expects Col, aliased Expr, or non-empty column name, got {item!r}"
    )


def _normalize_clause_cols(raw: object, *, owner: str) -> tuple[object, ...]:
    if raw is None:
        return ()
    if isinstance(raw, (ColBase, AliasedExpr, NamedExpr)):
        return (raw,)
    if isinstance(raw, str):
        return (_validate_clause_col(raw, owner=owner),)
    if isinstance(raw, Sequence):
        return tuple(_validate_clause_col(it, owner=owner) for it in raw)
    raise QueryBuildError(
        f"{owner} expects Col, aliased Expr, or sequence of columns, got {type(raw).__name__}"
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class SearchClause:
    """PostgreSQL recursive CTE `SEARCH {DEPTH|BREADTH} FIRST BY ... SET ...` clause."""

    order: SearchOrder
    by: ClauseCol | Sequence[ClauseCol]
    set_col: str

    def __post_init__(self) -> None:
        if not isinstance(self.order, SearchOrder):
            raise TypeError(
                f"SearchClause.order must be SearchOrder, got {type(self.order).__name__}"
            )
        cols = _normalize_clause_cols(self.by, owner="SearchClause.by")
        if not cols:
            raise QueryBuildError("SearchClause.by requires at least one column")
        object.__setattr__(self, "by", cols)
        if not isinstance(self.set_col, str) or not self.set_col.strip():
            raise QueryBuildError("SearchClause.set_col requires a non-empty output column name")


@dataclass(frozen=True, kw_only=True, slots=True)
class CycleClause:
    """PostgreSQL recursive CTE `CYCLE ... SET ... USING ...` clause."""

    columns: ClauseCol | Sequence[ClauseCol]
    set_col: str = "is_cycle"
    using_col: str = "path"
    mark_value: bool | str | int = True
    default_value: bool | str | int = False

    def __post_init__(self) -> None:
        cols = _normalize_clause_cols(self.columns, owner="CycleClause.columns")
        if not cols:
            raise QueryBuildError("CycleClause.columns requires at least one column")
        object.__setattr__(self, "columns", cols)
        if not isinstance(self.set_col, str) or not self.set_col.strip():
            raise QueryBuildError("CycleClause.set_col requires a non-empty output column name")
        if not isinstance(self.using_col, str) or not self.using_col.strip():
            raise QueryBuildError("CycleClause.using_col requires a non-empty output column name")
        if self.set_col.strip() == self.using_col.strip():
            raise QueryBuildError("CycleClause set_col and using_col must differ")


@dataclass(frozen=True, kw_only=True, slots=True)
class StageOptions:
    """Options for temp-table staging (`CREATE TEMP TABLE` + `INSERT` + optional index/ANALYZE)."""

    index_on: tuple[ColBase | str, ...] = ()
    analyze: bool = True
    by_name: bool = False
    exclude: Sequence[ColBase | str] | None = None

    def __post_init__(self) -> None:
        if self.exclude is not None:
            if not self.by_name:
                raise QueryBuildError("StageOptions(exclude=...) requires by_name=True")
            if isinstance(self.exclude, (str, bytes)):
                raise QueryBuildError(
                    "StageOptions(exclude=...) must be a sequence, not a bare str"
                )


def validate_timeout_ms(duration: float | timedelta) -> int:
    """Validate a positive finite timeout duration and return milliseconds."""
    if isinstance(duration, bool) or not isinstance(duration, (int, float, timedelta)):
        raise TypeError(
            f"timeout() expects float seconds or timedelta, got {type(duration).__name__}"
        )
    secs = duration.total_seconds() if isinstance(duration, timedelta) else float(duration)
    if not math.isfinite(secs) or secs <= 0:
        raise ValueError(f"timeout() requires a positive finite duration, got {duration!r}")
    return max(1, round(secs * 1000))


def validate_non_negative_bigint(value: object, *, label: str) -> int:
    """Validate a non-negative integer bounded by PostgreSQL BIGINT max."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{label} requires a non-negative integer, got {value!r}")
    if value > _BIGINT_MAX:
        raise ValueError(f"{label} exceeds PostgreSQL BIGINT max ({_BIGINT_MAX}): {value}")
    return value


def validate_reason(reason: object, *, exc_type: type[Exception]) -> str:
    """Validate and trim a non-empty audit reason string."""
    if not isinstance(reason, str) or not reason.strip():
        raise exc_type("requires a non-empty reason")
    return reason.strip()


def _validate_count_or_param(count: object, *, label: str) -> LimitArg:
    if isinstance(count, ParamRef):
        if count.pg_type not in _INT_PARAM_PG_TYPES:
            raise QueryBuildError(
                f"{label} parameter {count.name!r} must have an integer type, got {count.pg_type!r}"
            )
        return count
    if isinstance(count, UntypedParamRef):
        return count
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise QueryBuildError(f"{label} requires a non-negative integer, got {count!r}")
    return validate_non_negative_bigint(count, label=label)


def validate_offset_arg(count: object) -> LimitArg:
    """Validate `.offset(count)` argument (non-negative int or integer param)."""
    return _validate_count_or_param(count, label="offset()")


def validate_limit_args(
    count: object,
    *,
    allow_unordered: bool = False,
    reason: str | None = None,
) -> tuple[LimitArg, str | None]:
    """Validate `.limit(count, *, allow_unordered=False, reason=None)` arguments."""
    lim = _validate_count_or_param(count, label="limit()")
    if not isinstance(allow_unordered, bool):
        raise QueryBuildError(
            f"limit(allow_unordered=...) must be a bool, got {type(allow_unordered).__name__}"
        )
    if allow_unordered:
        return lim, validate_reason(reason, exc_type=QueryBuildError)
    if reason is not None:
        raise QueryBuildError("limit(reason=...) requires allow_unordered=True")
    return lim, None
