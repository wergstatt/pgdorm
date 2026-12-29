"""Non-generic expression base (`ExprBase`), `BoolPredicate`, and boolean coercion guard."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from ipaddress import (
    IPv4Address,
    IPv4Interface,
    IPv4Network,
    IPv6Address,
    IPv6Interface,
    IPv6Network,
)
from typing import Never, Protocol, runtime_checkable

from pgdorm._compat import disjoint_base
from pgdorm.model._expr import _ast as _a
from pgdorm.model._expr import _pg_markers as _pm
from pgdorm.model._expr import _render as _ds
from pgdorm.model._expr._ast import OrderSpec
from pgdorm.model._expr._setting import ParamRef, SlotBinder, UntypedParamRef, ValueExpr

type _Binders = tuple[tuple[str, SlotBinder], ...]
type NodeBinders = tuple[_a.ExprNode, _Binders]
type NodeTyBinders = tuple[_a.ExprNode, str | None, _Binders]
type PBy = ExprBase | str | Sequence[ExprBase | str] | None
type OBy = OrderSpec | ExprBase | Sequence[OrderSpec | ExprBase] | None
type _V[T] = ValueExpr[T]
type _P[T] = ParamRef[T]
type _TOp[T] = T | _V[T] | UntypedParamRef
type Op[T] = _TOp[T] | _V[T | None]
type C[T] = T | _V[T] | _V[T | None] | UntypedParamRef
type IS[T] = Sequence[T] | _V[list[T]] | _P[Sequence[T]] | UntypedParamRef
type _NumScalar = int | float | Decimal
type _NumV = _V[int] | _V[float] | _V[Decimal]
type _NumNullV = _V[int | None] | _V[float | None] | _V[Decimal | None]
type NumAny = _NumScalar | _NumV | _NumNullV | UntypedParamRef
type _Int = int | _V[int]
type _IntOpt = _Int | _V[int | None]
type Td = timedelta | _pm.Interval | _V[timedelta] | _V[_pm.Interval]
type Dt = datetime | _V[datetime]
type Date = date | _V[date]
type StrArg = str | _V[str] | _V[str | None] | UntypedParamRef
type _InetRecv = (
    IPv4Network | IPv6Network | IPv4Interface | IPv6Interface | IPv4Address | IPv6Address
)
type InetArg = _pm.InetScalar | _V[_pm.InetScalar] | _V[_pm.InetScalar | None] | UntypedParamRef
type FDivRhs = _IntOpt | Decimal | _V[Decimal] | _V[Decimal | None]
type FDivN[N] = N | _V[N] | _V[N | None]
type _SumNum = int | Decimal | None
type SumRhs = (
    int | Decimal | _V[int] | _V[Decimal] | _V[int | None] | _V[Decimal | None] | _V[_SumNum]
)
type L[E] = list[E]
type LN[E] = list[E] | None


@dataclass(frozen=True, kw_only=True, slots=True)
class ExprMeta:
    """Propagated source-column, slot-binder, and extension-schema metadata on derived `Expr`s."""

    source_col: ExprBase | None = None
    col_binder: SlotBinder | None = None
    ext_schema: str | None = None
    tuple_binders: tuple[SlotBinder | None, ...] = ()
    tuple_ext_schemas: tuple[str | None, ...] = ()


@runtime_checkable
class _HasExtension(Protocol):
    @property
    def extension(self) -> _pm.Extension | None: ...


def _extension_of(obj: object) -> _pm.Extension | None:
    return obj.extension if isinstance(obj, _HasExtension) else None


class _ExprRecv[T](Protocol):
    """Covariant receiver bound for domain operators (works across ty, basedpyright, and mypy)."""

    def _expr_value_type(self) -> T: ...
    @property
    def _pg_type(self) -> str | None: ...
    @property
    def _slot_binders(self) -> _Binders: ...
    def _as_expr_node(self) -> _a.ExprNode: ...
    def _col_slot_binder(self) -> SlotBinder | None: ...
    def _expr_ext_schema(self) -> str | None: ...


type StrSelf = _ExprRecv[str | None]
type InetSelf = _ExprRecv[_InetRecv | None]


@disjoint_base
class ExprBase:
    """Common non-generic base for `Col[T]` and `Expr[T]` holding shared SQL metadata & helpers."""

    __slots__ = ()
    _pg_type: str | None
    _slot_binders: _Binders
    _is_null_lit: bool
    _source_col: ExprBase | None = None
    _col_binder: SlotBinder | None = None
    _ext_schema: str | None = None
    _tuple_binders: tuple[SlotBinder | None, ...] = ()
    _tuple_ext_schemas: tuple[str | None, ...] = ()

    def _as_expr_node(self) -> _a.ExprNode:
        raise NotImplementedError

    @property
    def node(self) -> _a.ExprNode:
        return self._as_expr_node()

    def to_expr_node(self) -> _a.ExprNode:
        return self._as_expr_node()

    def _col_slot_binder(self) -> SlotBinder | None:
        if self._col_binder is not None:
            return self._col_binder
        return None if self._source_col is None else self._source_col._col_slot_binder()

    def _raw_ext_schema(self) -> str | None:
        if self._ext_schema is not None:
            return self._ext_schema
        ext = _extension_of(self)
        if ext is not None and ext.schema not in (None, "public"):
            return ext.schema
        return None if self._source_col is None else self._source_col._raw_ext_schema()

    def _expr_ext_schema(self) -> str | None:
        if self._pg_type is not None and self._pg_type.endswith("[]"):
            return None
        return self._raw_ext_schema()

    def to_ddl_sql(self) -> str:
        return _ds.to_ddl_sql(self._as_expr_node())

    def to_policy_sql(self) -> str:
        return _ds.to_policy_sql(self._as_expr_node())

    @property
    def _tuple_types(self) -> tuple[str, ...]:
        n = self._as_expr_node()
        if isinstance(n, _a.TupleNode):
            return tuple(i.node_pg_type() or "text" for i in n.items)
        return ()

    @property
    def _subqueries(self) -> tuple[object, ...]:
        return _ds.collect_subquery_nodes(self._as_expr_node())

    def policy_subqueries(self) -> tuple[_a.PolicySubqueryCheck, ...]:
        return _ds.policy_subqueries(self._as_expr_node())

    def contains_aggregate(self) -> bool:
        return _ds.contains_aggregate(self._as_expr_node())

    def contains_window(self) -> bool:
        return _ds.contains_window(self._as_expr_node())

    def __bool__(self) -> bool:
        raise TypeError(
            "Boolean truth value of SQL Col/Expr is undefined; use &, |, ~, or .is_null()."
        )

    def __getattr__(self, name: Never) -> Never:
        if name in ("in_", "is_in"):
            raise AttributeError(
                f"{type(self).__name__!r} has no attribute {name!r}. "
                "Did you mean '.in_any()'? (pgdorm emits '= ANY($1)' for constant SQL shape)"
            )
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")

    __hash__ = object.__hash__

    def alias(self, name: str) -> ExprBase:
        raise NotImplementedError

    def asc(self, *, nulls_first: bool | None = None, nulls_last: bool | None = None) -> OrderSpec:
        return OrderSpec(
            expr=self, descending=False, nulls_first=nulls_first, nulls_last=nulls_last
        )

    def desc(self, *, nulls_first: bool | None = None, nulls_last: bool | None = None) -> OrderSpec:
        return OrderSpec(expr=self, descending=True, nulls_first=nulls_first, nulls_last=nulls_last)


class NamedExprBase(ExprBase):
    """Non-generic base for `NamedExpr[T]` / `AliasedExpr[T]` carrying the SQL column/alias name."""

    __slots__ = ()
    _name: str

    @property
    def name(self) -> str:
        return self._name


def coerce_bool_predicate(val: object, *, context: str) -> ExprBase:
    """Validate that `val` is a boolean `Expr[bool]` or `Col[bool]` (never a raw string or int)."""
    if not isinstance(val, ExprBase):
        raise TypeError(
            f"{context} requires a typed pg.Expr[bool] or pg.Col[bool], got {type(val).__name__}"
        )
    if val._pg_type is not None and val._pg_type != "bool":
        msg = f"{context} requires a boolean pg.Expr[bool] or pg.Col[bool], got {val._pg_type!r}"
        raise TypeError(msg)
    return val
