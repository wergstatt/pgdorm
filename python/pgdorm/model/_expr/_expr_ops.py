import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from typing import Protocol

from pgdorm._compat import frozendict
from pgdorm._pgdorm import RustExpr, is_session_mutating_builtin
from pgdorm.enums import FrameBoundKind, FrameOffsetDir, FrameUnits, _require_enum
from pgdorm.model._expr._geom import Box, Point
from pgdorm.model._expr._types import SCALAR_PG_TYPES, Interval
from pgdorm.model._expr._types_custom import (
    BindParamProto,
    JsonValue,
    PgValue,
    QueryBuildError,
    SchemaLintError,
    is_plain_int,
    reject_setting_in_expr,
)

type _IntFrameBound = FrameBoundKind | tuple[int, FrameOffsetDir]
type FrameBound = FrameBoundKind | tuple[int | timedelta | Decimal | float, FrameOffsetDir]


def _validate_range_frame_offset(offset: object) -> None:
    match offset:
        case timedelta():
            if offset < timedelta(0):
                raise QueryBuildError(
                    f"Window frame timedelta offset must be non-negative, got {offset!r}"
                )
        case Decimal():
            if not offset.is_finite() or offset < 0:
                raise QueryBuildError(
                    f"Window frame Decimal offset must be finite and non-negative, got {offset!r}"
                )
        case float():
            if not math.isfinite(offset) or offset < 0:
                raise QueryBuildError(
                    f"Window frame float offset must be finite and non-negative, got {offset!r}"
                )
        case _:
            raise QueryBuildError(
                "Window frame offset must be a non-negative integer, timedelta, Decimal, or float, "
                f"got {offset!r}"
            )


def _validate_frame_bound(bound: FrameBound, *, units: FrameUnits) -> None:
    if isinstance(bound, tuple):
        if len(bound) != 2:
            raise QueryBuildError(
                f"Window frame offset bound must be a 2-tuple of (offset, direction), got {bound!r}"
            )
        offset, direction = bound
        _require_enum(direction, FrameOffsetDir, param="direction")
        if is_plain_int(offset):
            if offset < 0:
                raise QueryBuildError(
                    f"Window frame offset must be a non-negative integer, got {offset!r}"
                )
            return
        _validate_range_frame_offset(offset)
        if units is not FrameUnits.RANGE:
            raise QueryBuildError(
                f"Window frame offset of type {type(offset).__name__} requires FrameUnits.RANGE, "
                f"got {units!r}"
            )
        return
    _require_enum(bound, FrameBoundKind, param="bound")


@dataclass(frozen=True, kw_only=True, slots=True)
class WindowFrame:
    """Typed PostgreSQL window frame specification (forbids raw SQL frame strings)."""

    units: FrameUnits = FrameUnits.ROWS
    start: FrameBound = FrameBoundKind.UNBOUNDED_PRECEDING
    end: FrameBound | None = FrameBoundKind.CURRENT_ROW

    def __post_init__(self) -> None:
        _require_enum(self.units, FrameUnits, param="units")
        _validate_frame_bound(self.start, units=self.units)
        if self.end is not None:
            _validate_frame_bound(self.end, units=self.units)


def rows_between(start: _IntFrameBound, end: _IntFrameBound | None = None) -> WindowFrame:
    return WindowFrame(units=FrameUnits.ROWS, start=start, end=end)


def range_between(start: FrameBound, end: FrameBound | None = None) -> WindowFrame:
    return WindowFrame(units=FrameUnits.RANGE, start=start, end=end)


def groups_between(start: _IntFrameBound, end: _IntFrameBound | None = None) -> WindowFrame:
    return WindowFrame(units=FrameUnits.GROUPS, start=start, end=end)


_TS_TYPES = frozenset(
    {"timestamp", "timestamptz", "timestamp without time zone", "timestamp with time zone"}
)
_INT_TYPES = frozenset({"int2", "int4", "int8", "smallint", "integer", "bigint"})
_FLOAT_TYPES = frozenset({"float4", "float8", "real", "double precision"})
_INT32_MAX = 2_147_483_647


def _is_numeric(pg: str | None) -> bool:
    return pg is not None and (pg == "numeric" or pg.startswith("numeric("))


def _int_param_pg(val: int) -> str:
    return "int4" if -_INT32_MAX - 1 <= val <= _INT32_MAX else "int8"


_SCALAR_RHS_PG_TYPES: tuple[tuple[type[object], str], ...] = (
    (float, "float8"),
    (Decimal, "numeric"),
    (timedelta, "interval"),
    (Interval, "interval"),
    (datetime, "timestamptz"),
    (date, "date"),
)


def _rhs_pg_type(rhs: object) -> str | None:
    pg_type = getattr(rhs, "pg_type", None)
    if isinstance(pg_type, str):
        return pg_type
    expr_pg_type = getattr(rhs, "_pg_type", None)
    if isinstance(expr_pg_type, str):
        return expr_pg_type
    if isinstance(rhs, bool):
        return None
    if isinstance(rhs, int):
        return _int_param_pg(rhs)
    for py_ty, pg_name in _SCALAR_RHS_PG_TYPES:
        if isinstance(rhs, py_ty):
            return pg_name
    return None


def _resolve_date_ts(
    left: str | None, right: str | None, op: str, *, rev: bool
) -> tuple[str | None, str | None] | None:
    if left == "date" and op == "-" and right == "date":
        return "int4", "date"
    if left == "date" and op in ("+", "-") and right in _INT_TYPES:
        return "date", ("date" if rev else "int4")
    if left in _TS_TYPES and op == "-" and right in _TS_TYPES:
        return "interval", left
    if left in _TS_TYPES and op in ("+", "-") and right == "interval":
        return left, (left if rev else "interval")
    return None


def _resolve_interval(
    left: str | None, right: str | None, op: str, *, rev: bool
) -> tuple[str | None, str | None] | None:
    scalars = _INT_TYPES | _FLOAT_TYPES
    if left == "interval" and op in ("*", "/") and right in scalars:
        return "interval", ("interval" if rev else right)
    if right == "interval" and op == "*" and left in scalars:
        return "interval", (left if rev else "interval")
    return None


def resolve_arith_pg_types(
    lhs_pg: str | None, op: str, rhs: object, *, rev: bool = False
) -> tuple[str | None, str | None]:
    """Return `(result_pg_type, other_param_pg_type)` for temporal/numeric promotion."""
    rhs_pg = _rhs_pg_type(rhs)
    left, right = (rhs_pg, lhs_pg) if rev else (lhs_pg, rhs_pg)
    if temp := _resolve_date_ts(left, right, op, rev=rev) or _resolve_interval(
        left, right, op, rev=rev
    ):
        return temp
    if _is_numeric(left) or _is_numeric(right):
        return "numeric", rhs_pg
    if left in _FLOAT_TYPES or right in _FLOAT_TYPES:
        return "float8", rhs_pg
    return lhs_pg, None


def resolve_cmp_param_pg_type(lhs_pg: str | None, rhs: object) -> str | None:
    """Return an override PG type for mixed numeric comparisons (e.g. `Col[int] < Decimal`)."""
    if lhs_pg is None or isinstance(rhs, bool):
        return None
    if isinstance(rhs, Decimal) and not _is_numeric(lhs_pg):
        return "numeric"
    if isinstance(rhs, float) and lhs_pg in _INT_TYPES:
        return "float8"
    return None


_FUNC_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)?$")


class ValueExpr[T]:
    __slots__ = ()

    def _pg_value_type(self) -> T:
        raise NotImplementedError  # pragma: no cover

    def _to_rust_value(self) -> RustExpr:
        raise NotImplementedError  # pragma: no cover


def _call_to_rust_value(item: object) -> RustExpr | None:
    # perf: getattr avoids @runtime_checkable Protocol MRO walk on every predicate operand
    fn = getattr(item, "_to_rust_value", None)
    if fn is not None:
        return fn()
    return None


class Orderable(Protocol):
    def asc(self) -> OrderSpec: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class SlotBinder:
    """Bind-time `TypeDecorator` hook attached to a named `PreparedQuery` parameter slot."""

    decorator: BindParamProto
    elementwise: bool = False

    @classmethod
    def from_col(cls, col: object) -> SlotBinder | None:
        if (dec := getattr(col, "type_decorator", None)) is None:
            return None
        elem = getattr(col, "pg_type", "").endswith("[]") and not getattr(
            dec, "_binds_sequence", False
        )
        return cls(decorator=dec, elementwise=elem)

    def bind(self, value: PgValue) -> PgValue:
        if value is None:
            return None
        if self.elementwise:
            if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Sequence):
                raise TypeError(
                    f"Prepared array parameter expects a sequence, got {type(value).__name__}"
                )
            return [
                None if item is None else self.decorator.process_bind_param(item) for item in value
            ]
        return self.decorator.process_bind_param(value)


@dataclass(frozen=True, kw_only=True, slots=True)
class ParamRefBase:
    name: str
    pg_type: str | None = None
    type_decorator: BindParamProto | None = field(default=None, repr=False, compare=False)
    elementwise: bool = field(default=False, repr=False, compare=False)

    def _slot_binder(self) -> SlotBinder | None:
        if self.type_decorator is None:
            return None
        return SlotBinder(decorator=self.type_decorator, elementwise=self.elementwise)

    def _to_rust_value(self) -> RustExpr:
        if self.pg_type is None:
            raise TypeError(
                f"pg.param({self.name!r}) requires an explicit Python or PG type in this position"
            )
        return RustExpr.param_slot(self.name, self.pg_type)


@dataclass(frozen=True, kw_only=True, slots=True)
class UntypedParamRef(ParamRefBase):
    pass


@dataclass(frozen=True, kw_only=True, slots=True)
class ParamRef[T = PgValue](ParamRefBase, ValueExpr[T]):
    pass


type TypedOperand[T] = T | ValueExpr[T] | UntypedParamRef


_VALUE_PG_TYPES: frozendict[object, str] = frozendict(
    {
        **SCALAR_PG_TYPES,
        Point: "custom:point",
        Box: "custom:box",
        bytearray: "bytea",
        dict: "jsonb",
        list: "jsonb",
    }
)


def _infer_scalar_pg_type(value: object) -> str:
    if isinstance(value, Enum):
        return _infer_scalar_pg_type(value.value)
    return _VALUE_PG_TYPES.get(type(value), "text")


@dataclass(frozen=True, kw_only=True, slots=True)
class OrderSpec:
    column: str
    descending: bool = False
    nulls_first: bool = False
    nulls_last: bool = False
    table: str | None = None
    expr: RustExpr | None = None

    def __post_init__(self) -> None:
        if self.nulls_first and self.nulls_last:
            raise ValueError("OrderSpec cannot set both nulls_first=True and nulls_last=True")

    def _get_slot_binders(self) -> tuple[tuple[str, SlotBinder], ...]:
        return ()

    def _with_slot_binders(self, binders: tuple[tuple[str, SlotBinder], ...]) -> OrderSpec:
        if not binders:
            return self
        return _BoundOrderSpec(
            column=self.column,
            descending=self.descending,
            nulls_first=self.nulls_first,
            nulls_last=self.nulls_last,
            table=self.table,
            expr=self.expr,
            _slot_binders=binders,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class _BoundOrderSpec(OrderSpec):
    _slot_binders: tuple[tuple[str, SlotBinder], ...] = field(default=(), repr=False, compare=False)

    def _get_slot_binders(self) -> tuple[tuple[str, SlotBinder], ...]:
        return self._slot_binders


@dataclass(frozen=True, kw_only=True, slots=True)
class WindowCompileSpec:
    partition_by: list[RustExpr] | None = None
    order_by: list[OrderSpec] | None = None
    frame: WindowFrame | None = None
    agg_order_by: list[OrderSpec] | None = None
    within_group: list[OrderSpec] | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class _FuncCallSpec:
    name: str
    args: tuple[RustExpr, ...]
    distinct: bool = False
    filter_expr: RustExpr | None = None
    partition_by: tuple[RustExpr, ...] | None = None
    order_by: tuple[OrderSpec, ...] | None = None
    frame: WindowFrame | None = None
    agg_order_by: tuple[OrderSpec, ...] | None = None
    within_group: tuple[OrderSpec, ...] | None = None

    def to_rust(self) -> RustExpr:
        if self.within_group:
            window: WindowCompileSpec | None = WindowCompileSpec(
                within_group=list(self.within_group)
            )
        elif self.agg_order_by:
            window = WindowCompileSpec(agg_order_by=list(self.agg_order_by))
        elif self.partition_by is not None or self.order_by is not None or self.frame is not None:
            window = WindowCompileSpec(
                partition_by=list(self.partition_by) if self.partition_by is not None else None,
                order_by=list(self.order_by) if self.order_by is not None else None,
                frame=self.frame,
            )
        else:
            window = None
        return RustExpr.func(
            self.name,
            list(self.args),
            distinct=self.distinct,
            filter=self.filter_expr,
            window=window,
        )


_NILADIC_SQL_KEYWORDS = frozenset(
    {"current_catalog", "current_role", "current_schema", "current_user", "session_user"}
)


def _check_session_safe_func(name: str, args: Sequence[object]) -> None:
    bare = name.rsplit(".", 1)[-1].lower()
    if bare in _NILADIC_SQL_KEYWORDS:
        raise SchemaLintError(
            f"pg.func({name!r}) emits invalid parenthesized SQL `{bare}()`; "
            f"use pg.{bare}() instead."
        )
    if is_session_mutating_builtin(name):
        raise QueryBuildError(
            f"pg.func({name!r}, ...) is forbidden because it mutates session state across pooled "
            "connections; use transaction-scoped alternatives (e.g. tx.advisory_xact_lock())."
        )
    if bare == "set_config" and (len(args) < 3 or args[2] is not True):
        raise QueryBuildError(
            "pg.func('set_config', ...) requires literal True for is_local so settings stay "
            "transaction-scoped; use pool.transaction(TxOptions(local_settings=...)) or "
            "Connection.set_config inside an after_connect hook."
        )


type VE[X] = ValueExpr[X]
type Val[X] = X | ValueExpr[X]
type _NumScalar = int | float | Decimal
type _NumExpr = ValueExpr[int] | ValueExpr[float] | ValueExpr[Decimal]
type _NumNullExpr = ValueExpr[int | None] | ValueExpr[float | None] | ValueExpr[Decimal | None]
type NumAny = _NumScalar | _NumExpr | _NumNullExpr | UntypedParamRef
type Td = timedelta | Interval | ValueExpr[timedelta] | ValueExpr[Interval]
type Dt = datetime | ValueExpr[datetime]
type Date = date | ValueExpr[date]
type Int = int | ValueExpr[int]
type IntOpt = Int | ValueExpr[int | None]
type OptOp[U] = TypedOperand[U] | ValueExpr[U | None]
type JsonKey = str | int | ValueExpr[str] | ValueExpr[int] | UntypedParamRef
type StrSeq = (
    Sequence[str]
    | ValueExpr[list[str]]
    | ParamRef[Sequence[str]]
    | ParamRef[list[str]]
    | UntypedParamRef
)
type FDivRhs = IntOpt | Val[Decimal] | VE[Decimal | None]
type FDivN[N] = Val[N] | VE[N | None]
type JsonVal = JsonValue
type JsonStrKey = str | ValueExpr[str] | UntypedParamRef
type TsArg = str | ValueExpr[str] | ValueExpr[str | None]
type InAnyArg[X] = Sequence[X] | ParamRef[Sequence[X]] | ParamRef[list[X]] | UntypedParamRef


def _to_rust_arg(item: object) -> RustExpr:
    reject_setting_in_expr(item)
    if (rust_val := _call_to_rust_value(item)) is not None:
        return rust_val
    # typing-boundary: non-_ToRustValue scalar expression argument is a PgValue
    return RustExpr.param(item, _infer_scalar_pg_type(item))  # ty: ignore[invalid-argument-type]
