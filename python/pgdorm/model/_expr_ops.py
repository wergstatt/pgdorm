import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from typing import Protocol, runtime_checkable

from pgdorm._pgdorm import RustExpr
from pgdorm.model._types import (
    SCALAR_PG_TYPES,
    PgValue,
    QueryBuildError,
)
from pgdorm.model._window import WindowFrame

_FUNC_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)?$")

# Pooled connections skip per-checkout RESET ALL / DISCARD ALL by design, so pg.func()
# forbids session-mutating functions that would leak state to the next borrower.
_SESSION_MUTATING_FUNCS = frozenset(
    {
        "pg_advisory_lock",
        "pg_advisory_lock_shared",
        "pg_try_advisory_lock",
        "pg_try_advisory_lock_shared",
        "pg_advisory_unlock",
        "pg_advisory_unlock_shared",
        "pg_advisory_unlock_all",
        "dblink_connect",
        "dblink_connect_u",
        "dblink_disconnect",
    }
)


class ValueExpr[T]:
    __slots__ = ()

    def _pg_value_type(self) -> T:
        raise NotImplementedError  # pragma: no cover

    def _to_rust_value(self) -> RustExpr:
        raise NotImplementedError  # pragma: no cover


@runtime_checkable
class _ToRustValue(Protocol):
    def _to_rust_value(self) -> RustExpr: ...


class _Orderable(Protocol):
    def asc(self) -> OrderSpec: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class ParamRefBase:
    name: str
    pg_type: str | None = None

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
    {**SCALAR_PG_TYPES, bytearray: "bytea", dict: "jsonb", list: "jsonb"}
)


def _infer_scalar_pg_type(value: PgValue) -> str:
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


@dataclass(frozen=True, kw_only=True, slots=True)
class WindowCompileSpec:
    partition_by: list[RustExpr] | None = None
    order_by: list[OrderSpec] | None = None
    frame: tuple[str, tuple[str, int | None], tuple[str, int | None] | None] | None = None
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
            return RustExpr.func(
                self.name,
                list(self.args),
                distinct=self.distinct,
                filter=self.filter_expr,
                window=WindowCompileSpec(within_group=list(self.within_group)),
            )
        if self.agg_order_by:
            return RustExpr.func(
                self.name,
                list(self.args),
                distinct=self.distinct,
                filter=self.filter_expr,
                window=WindowCompileSpec(agg_order_by=list(self.agg_order_by)),
            )
        order_list = list(self.order_by) if self.order_by is not None else None
        part_list = list(self.partition_by) if self.partition_by is not None else None
        frame_spec = self.frame._to_rust_spec() if self.frame is not None else None
        window = (
            WindowCompileSpec(partition_by=part_list, order_by=order_list, frame=frame_spec)
            if part_list is not None or order_list is not None or frame_spec is not None
            else None
        )
        return RustExpr.func(
            self.name,
            list(self.args),
            distinct=self.distinct,
            filter=self.filter_expr,
            window=window,
        )


def _check_session_safe_func(name: str, args: Sequence[object]) -> None:
    fn = name.rsplit(".", 1)[-1].lower()
    if fn in _SESSION_MUTATING_FUNCS or fn.startswith("lo_"):
        raise QueryBuildError(
            f"pg.func({name!r}, ...) is forbidden because it mutates session state across pooled "
            "connections; use transaction-scoped alternatives (e.g. tx.advisory_xact_lock())."
        )
    if fn == "set_config" and (len(args) < 3 or args[2] is not True):
        raise QueryBuildError(
            "pg.func('set_config', ...) requires literal True for is_local so settings stay "
            "transaction-scoped; use pool.transaction(local_settings=...) or Connection.set_config "
            "inside an after_connect hook."
        )


type _VE[X] = ValueExpr[X]
type _Val[X] = X | ValueExpr[X]
type _NumScalar = int | float | Decimal
type _NumExpr = ValueExpr[int] | ValueExpr[float] | ValueExpr[Decimal]
type _NumNullExpr = ValueExpr[int | None] | ValueExpr[float | None] | ValueExpr[Decimal | None]
type _NumAny = _NumScalar | _NumExpr | _NumNullExpr | UntypedParamRef
type _Scale = int | float | ValueExpr[int] | ValueExpr[float]
type _Td = timedelta | ValueExpr[timedelta]
type _Dt = datetime | ValueExpr[datetime]
type _Date = date | ValueExpr[date]
type _Int = int | ValueExpr[int]
type _IntOpt = _Int | ValueExpr[int | None]
type _OptOp[U] = TypedOperand[U] | ValueExpr[U | None]


def _to_rust_arg(item: object) -> RustExpr:
    if isinstance(item, _ToRustValue):
        return item._to_rust_value()
    # typing-boundary: non-_ToRustValue scalar expression argument is a PgValue
    return RustExpr.param(item, _infer_scalar_pg_type(item))  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
