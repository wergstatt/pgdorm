"""Typed SQL expression hierarchy (`Expr[T]`, `NamedExpr[T]`, `AliasedExpr[T]`)."""

from datetime import date, datetime, time
from datetime import timedelta as _td
from decimal import Decimal as _Dec
from string.templatelib import Template
from typing import overload

from pgdorm._compat import TypeForm
from pgdorm.model._expr import _ast as _a
from pgdorm.model._expr import _expr_base as _eb
from pgdorm.model._expr import _expr_domain as _ed
from pgdorm.model._expr import _setting as _s
from pgdorm.model._expr._expr_base import _V, IS, LN, C, ExprBase, InetSelf, L, Op, StrSelf, _TOp
from pgdorm.model._expr._geom import Box, Point
from pgdorm.model._expr._pg_markers import CustomType, InfixOp, Range
from pgdorm.model._expr._pg_markers import Interval as _Iv
from pgdorm.model._expr._setting import ValueExpr

type BoolPredicate = Expr[bool] | Expr[bool | None]
type ExprArg[T] = T | ValueExpr[T]
type _EOpt[T] = Expr[T] | Expr[T | None]
type _NumSelf = _EOpt[int] | _EOpt[float] | _EOpt[_Dec] | Expr[int | _Dec | None]


def _mk_expr[R](
    src: _eb._ExprRecv[object],
    node: _a.ExprNode,
    ty: str | None,
    extra: _eb._Binders = (),
    *,
    meta: _eb.ExprMeta | None = None,
) -> Expr[R]:
    own = src._slot_binders
    binders = (*own, *extra) if extra else own
    if meta is not None and (meta.source_col or meta.col_binder or meta.ext_schema):
        return BoundExpr(node, pg_type=ty, slot_binders=binders, meta=meta)
    return Expr(node, pg_type=ty, slot_binders=binders)


def _wb_expr(src: _eb._ExprRecv[object], pair: _eb.NodeBinders) -> Expr[bool]:
    return _mk_expr(src, pair[0], "bool", pair[1])


def _dop_expr[R](src: _eb._ExprRecv[object], name: str, other: object) -> Expr[R]:
    n, ty, extra = _ed.domain_binop(src, name, other)
    return _mk_expr(src, n, ty, extra)


class Expr[T](ExprBase, ValueExpr[T]):
    """Typed PostgreSQL SQL expression wrapping a frozen algebraic `ExprNode`."""

    __slots__ = ("_is_null_lit", "_node", "_pg_type", "_slot_binders")

    def __init__(
        self,
        node: _a.ExprNode,
        *,
        pg_type: str | None = None,
        is_null_lit: bool = False,
        slot_binders: _eb._Binders = (),
    ) -> None:
        self._node, self._pg_type = node, pg_type
        self._is_null_lit, self._slot_binders = is_null_lit, slot_binders

    def _as_expr_node(self) -> _a.ExprNode:
        return self._node

    def __repr__(self) -> str:
        return f"Expr({self._node!r})"

    def _wt[R](self, triple: _eb.NodeTyBinders, *, meta: _eb.ExprMeta | None = None) -> Expr[R]:
        return _mk_expr(self, triple[0], triple[1], triple[2], meta=meta)

    def _arr[R](self, fn: str, *args: object) -> Expr[R]:
        meta = _eb.ExprMeta(col_binder=self._col_slot_binder(), ext_schema=self._raw_ext_schema())
        return self._wt(_ed.arr_mut(self, fn, *args), meta=meta)

    __hash__ = object.__hash__

    @overload
    def __eq__(self: _NumSelf, other: _eb.NumAny) -> Expr[bool]: ...
    @overload
    def __eq__[V](self: Expr[V | None], other: C[V]) -> Expr[bool]: ...
    @overload
    def __eq__(self, other: C[T]) -> Expr[bool]: ...
    # typing-boundary: SQL DSL overrides object.__eq__ to return Expr[bool]
    def __eq__(self, other: object) -> Expr[bool]:  # ty: ignore[incompatible-method-override]
        return _wb_expr(self, _ed.cmp(self, "=", other))

    @overload
    def __ne__(self: _NumSelf, other: _eb.NumAny) -> Expr[bool]: ...
    @overload
    def __ne__[V](self: Expr[V | None], other: C[V]) -> Expr[bool]: ...
    @overload
    def __ne__(self, other: C[T]) -> Expr[bool]: ...
    # typing-boundary: SQL DSL overrides object.__ne__ to return Expr[bool]
    def __ne__(self, other: object) -> Expr[bool]:  # ty: ignore[incompatible-method-override]
        return _wb_expr(self, _ed.cmp(self, "<>", other))

    @overload
    def __lt__(self: _NumSelf, other: _eb.NumAny) -> Expr[bool]: ...
    @overload
    def __lt__[V](self: Expr[V | None], other: C[V]) -> Expr[bool]: ...
    @overload
    def __lt__(self, other: C[T]) -> Expr[bool]: ...
    def __lt__(self, other: object) -> Expr[bool]:
        return _wb_expr(self, _ed.cmp(self, "<", other))

    @overload
    def __le__(self: _NumSelf, other: _eb.NumAny) -> Expr[bool]: ...
    @overload
    def __le__[V](self: Expr[V | None], other: C[V]) -> Expr[bool]: ...
    @overload
    def __le__(self, other: C[T]) -> Expr[bool]: ...
    def __le__(self, other: object) -> Expr[bool]:
        return _wb_expr(self, _ed.cmp(self, "<=", other))

    @overload
    def __gt__(self: _NumSelf, other: _eb.NumAny) -> Expr[bool]: ...
    @overload
    def __gt__[V](self: Expr[V | None], other: C[V]) -> Expr[bool]: ...
    @overload
    def __gt__(self, other: C[T]) -> Expr[bool]: ...
    def __gt__(self, other: object) -> Expr[bool]:
        return _wb_expr(self, _ed.cmp(self, ">", other))

    @overload
    def __ge__(self: _NumSelf, other: _eb.NumAny) -> Expr[bool]: ...
    @overload
    def __ge__[V](self: Expr[V | None], other: C[V]) -> Expr[bool]: ...
    @overload
    def __ge__(self, other: C[T]) -> Expr[bool]: ...
    def __ge__(self, other: object) -> Expr[bool]:
        return _wb_expr(self, _ed.cmp(self, ">=", other))

    def __and__(self: BoolPredicate, other: BoolPredicate) -> Expr[bool]:
        return _wb_expr(self, _ed.bool_op(self, "AND", other))

    def __or__(self: BoolPredicate, other: BoolPredicate) -> Expr[bool]:
        return _wb_expr(self, _ed.bool_op(self, "OR", other))

    def __invert__(self: BoolPredicate) -> Expr[bool]:
        return _mk_expr(self, _ed.bool_not(self), "bool")

    def is_null(self) -> Expr[bool]:
        return _mk_expr(self, _a.IsNullNode(expr=self._as_expr_node()), "bool")

    def is_not_null(self) -> Expr[bool]:
        return _mk_expr(self, _a.IsNullNode(expr=self._as_expr_node(), negated=True), "bool")

    def is_true(self: BoolPredicate) -> Expr[bool]:
        return _mk_expr(self, _ed.is_bool(self, True, False), "bool")

    def is_not_true(self: BoolPredicate) -> Expr[bool]:
        return _mk_expr(self, _ed.is_bool(self, True, True), "bool")

    def is_false(self: BoolPredicate) -> Expr[bool]:
        return _mk_expr(self, _ed.is_bool(self, False, False), "bool")

    def is_not_false(self: BoolPredicate) -> Expr[bool]:
        return _mk_expr(self, _ed.is_bool(self, False, True), "bool")

    @overload
    def is_distinct_from[V](self: Expr[V | None], other: C[V] | None) -> Expr[bool]: ...
    @overload
    def is_distinct_from(self, other: C[T] | None) -> Expr[bool]: ...
    def is_distinct_from(self, other: object) -> Expr[bool]:
        return _wb_expr(self, _ed.is_distinct(self, other, negated=False))

    @overload
    def is_not_distinct_from[V](self: Expr[V | None], other: C[V] | None) -> Expr[bool]: ...
    @overload
    def is_not_distinct_from(self, other: C[T] | None) -> Expr[bool]: ...
    def is_not_distinct_from(self, other: object) -> Expr[bool]:
        return _wb_expr(self, _ed.is_distinct(self, other, negated=True))

    @overload
    def between[V](self: Expr[V | None], low: C[V], high: C[V]) -> Expr[bool]: ...
    @overload
    def between(self, low: C[T], high: C[T]) -> Expr[bool]: ...
    def between(self, low: object, high: object) -> Expr[bool]:
        return _wb_expr(self, _ed.between(self, low, high, negated=False))

    @overload
    def not_between[V](self: Expr[V | None], low: C[V], high: C[V]) -> Expr[bool]: ...
    @overload
    def not_between(self, low: C[T], high: C[T]) -> Expr[bool]: ...
    def not_between(self, low: object, high: object) -> Expr[bool]:
        return _wb_expr(self, _ed.between(self, low, high, negated=True))

    def in_any(self, values: IS[T]) -> Expr[bool]:
        return _wb_expr(self, _ed.in_any(self, values, negated=False))

    def ne_all(self, values: IS[T]) -> Expr[bool]:
        return _wb_expr(self, _ed.in_any(self, values, negated=True))

    def like(self: StrSelf, pattern: _eb.StrArg) -> Expr[bool]:
        return _wb_expr(self, _ed.like(self, pattern, ilike=False, negated=False))

    def not_like(self: StrSelf, pattern: _eb.StrArg) -> Expr[bool]:
        return _wb_expr(self, _ed.like(self, pattern, ilike=False, negated=True))

    def ilike(self: StrSelf, pattern: _eb.StrArg) -> Expr[bool]:
        return _wb_expr(self, _ed.like(self, pattern, ilike=True, negated=False))

    def not_ilike(self: StrSelf, pattern: _eb.StrArg) -> Expr[bool]:
        return _wb_expr(self, _ed.like(self, pattern, ilike=True, negated=True))

    def regex(self: StrSelf, pattern: _eb.StrArg) -> Expr[bool]:
        return _dop_expr(self, "regex", pattern)

    def not_regex(self: StrSelf, pattern: _eb.StrArg) -> Expr[bool]:
        return _dop_expr(self, "not_regex", pattern)

    def iregex(self: StrSelf, pattern: _eb.StrArg) -> Expr[bool]:
        return _dop_expr(self, "iregex", pattern)

    def not_iregex(self: StrSelf, pattern: _eb.StrArg) -> Expr[bool]:
        return _dop_expr(self, "not_iregex", pattern)

    def startswith(self: StrSelf, prefix: str, *, case_sensitive: bool = True) -> Expr[bool]:
        return _mk_expr(self, _ed.startswith(self, prefix, case_sensitive), "bool")

    def endswith(self: StrSelf, suffix: str, *, case_sensitive: bool = True) -> Expr[bool]:
        return _mk_expr(self, _ed.endswith(self, suffix, case_sensitive), "bool")

    def like_template(self: StrSelf, template: Template) -> Expr[bool]:
        return _mk_expr(self, _ed.like_tmpl(self, template, ilike=False), "bool")

    def ilike_template(self: StrSelf, template: Template) -> Expr[bool]:
        return _mk_expr(self, _ed.like_tmpl(self, template, ilike=True), "bool")

    def concat(self: StrSelf, other: _eb.StrArg) -> Expr[str]:
        return _dop_expr(self, "concat", other)

    @overload
    def collate(self: _eb._ExprRecv[str], collation: str) -> Expr[str]: ...
    @overload
    def collate(self: StrSelf, collation: str) -> Expr[str | None]: ...
    def collate(self, collation: str) -> Expr[T]:
        meta = _eb.ExprMeta(col_binder=self._col_slot_binder(), ext_schema=self._expr_ext_schema())
        return _mk_expr(self, _ed.collate(self, collation), self._pg_type, meta=meta)

    @overload
    def at_time_zone(self: _EOpt[datetime], tz: _eb.StrArg) -> Expr[datetime]: ...
    @overload
    def at_time_zone(self: _EOpt[time], tz: _eb.StrArg) -> Expr[time]: ...
    def at_time_zone(self, tz: _eb.StrArg) -> Expr[datetime] | Expr[time]:
        return self._wt(_ed.at_tz(self, tz))

    @overload
    def contains(self: StrSelf, other: str, *, case_sensitive: bool = True) -> Expr[bool]: ...
    @overload
    def contains[E](self: _EOpt[L[E]], other: C[L[E]]) -> Expr[bool]: ...
    @overload
    def contains[E](self: _EOpt[Range[E]], other: C[Range[E]]) -> Expr[bool]: ...
    @overload
    def contains[E](self: _EOpt[Range[E]], other: C[E]) -> Expr[bool]: ...
    @overload
    def contains(self: _EOpt[Box], other: C[Box] | C[Point]) -> Expr[bool]: ...
    def contains(self, other: object, *, case_sensitive: bool | None = None) -> Expr[bool]:
        return _wb_expr(self, _ed.contains(self, other, case_sensitive=case_sensitive))

    @overload
    def contained_by[E](self: _EOpt[L[E]], other: C[L[E]]) -> Expr[bool]: ...
    @overload
    def contained_by[E](self: _EOpt[Range[E]], other: C[Range[E]]) -> Expr[bool]: ...
    @overload
    def contained_by(self: _EOpt[Point] | _EOpt[Box], other: C[Box]) -> Expr[bool]: ...
    def contained_by(self, other: object) -> Expr[bool]:
        return _wb_expr(self, _ed.contained_by(self, other))

    @overload
    def overlaps[E](self: _EOpt[L[E]], other: C[L[E]]) -> Expr[bool]: ...
    @overload
    def overlaps[E](self: _EOpt[Range[E]], other: C[Range[E]]) -> Expr[bool]: ...
    @overload
    def overlaps(self: _EOpt[Box], other: C[Box]) -> Expr[bool]: ...
    def overlaps(self, other: object) -> Expr[bool]:
        return _dop_expr(self, "overlaps", other)

    def array_append[E](self: _EOpt[L[E]], elem: _TOp[E]) -> Expr[L[E]]:
        return self._arr("array_append", elem)

    def array_prepend[E](self: _EOpt[L[E]], elem: _TOp[E]) -> Expr[L[E]]:
        return self._arr("array_prepend", elem)

    @overload
    def array_cat[E](self: Expr[L[E]], other: Op[L[E]]) -> Expr[L[E]]: ...
    @overload
    def array_cat[E](self: Expr[LN[E]], other: _TOp[L[E]]) -> Expr[L[E]]: ...
    @overload
    def array_cat[E](self: Expr[LN[E]], other: _V[LN[E]]) -> Expr[LN[E]]: ...
    def array_cat(self, other: object) -> Expr[list[object]]:
        return self._arr("array_cat", other)

    @overload
    def array_remove[E](self: Expr[L[E]], elem: _TOp[E]) -> Expr[L[E]]: ...
    @overload
    def array_remove[E](self: Expr[LN[E]], elem: _TOp[E]) -> Expr[LN[E]]: ...
    def array_remove(self, elem: object) -> Expr[list[object]]:
        return self._arr("array_remove", elem)

    @overload
    def array_replace[E](self: Expr[L[E]], old: _TOp[E], new: _TOp[E]) -> Expr[L[E]]: ...
    @overload
    def array_replace[E](self: Expr[LN[E]], old: _TOp[E], new: _TOp[E]) -> Expr[LN[E]]: ...
    def array_replace(self, old: object, new: object) -> Expr[list[object]]:
        return self._arr("array_replace", old, new)

    def array_get[E](self: _EOpt[L[E]], index: _eb._IntOpt) -> Expr[E | None]:
        meta = _eb.ExprMeta(col_binder=_ed.arr_elem_binder(self), ext_schema=self._raw_ext_schema())
        return self._wt(_ed.arr_get(self, index), meta=meta)

    def array_slice[E](
        self: _EOpt[L[E]], lower: _eb._IntOpt | None = None, upper: _eb._IntOpt | None = None
    ) -> Expr[L[E] | None]:
        meta = _eb.ExprMeta(col_binder=self._col_slot_binder(), ext_schema=self._raw_ext_schema())
        return self._wt(_ed.arr_slice(self, lower, upper), meta=meta)

    @overload
    def __getitem__[E](self: _EOpt[L[E]], key: _eb._IntOpt) -> Expr[E | None]: ...
    @overload
    def __getitem__[E](self: _EOpt[L[E]], key: slice) -> Expr[L[E] | None]: ...
    def __getitem__(self, key: object) -> Expr[object]:
        n, ty, b, cb = _ed.arr_getitem(self, key)
        return _mk_expr(
            self, n, ty, b, meta=_eb.ExprMeta(col_binder=cb, ext_schema=self._raw_ext_schema())
        )

    def ts_match(self: StrSelf, query: _eb.StrArg) -> Expr[bool]:
        return _dop_expr(self, "ts_match", query)

    def ltree_ancestor_of(self: StrSelf, other: _eb.StrArg) -> Expr[bool]:
        return _dop_expr(self, "ltree_ancestor_of", other)

    def ltree_descendant_of(self: StrSelf, other: _eb.StrArg) -> Expr[bool]:
        return _dop_expr(self, "ltree_descendant_of", other)

    def ltree_match(self: StrSelf, pattern: _eb.StrArg) -> Expr[bool]:
        return _dop_expr(self, "ltree_match", pattern)

    def ltree_concat(self: StrSelf, other: _eb.StrArg) -> Expr[str]:
        return _dop_expr(self, "ltree_concat", other)

    def inet_contained_by(self: InetSelf, other: _eb.InetArg) -> Expr[bool]:
        return _dop_expr(self, "inet_contained_by", other)

    def inet_contained_by_or_eq(self: InetSelf, other: _eb.InetArg) -> Expr[bool]:
        return _dop_expr(self, "inet_contained_by_or_eq", other)

    def inet_contains(self: InetSelf, other: _eb.InetArg) -> Expr[bool]:
        return _dop_expr(self, "inet_contains", other)

    def inet_contains_or_eq(self: InetSelf, other: _eb.InetArg) -> Expr[bool]:
        return _dop_expr(self, "inet_contains_or_eq", other)

    def op[R](self, operator: InfixOp[R], other: object) -> Expr[R]:
        return self._wt(_ed.infix_op(self, operator, other))

    @overload
    def cast[R](self, target: TypeForm[R], *, returns: None = None) -> Expr[R]: ...
    @overload
    def cast[R](self, target: str | CustomType, *, returns: TypeForm[R]) -> Expr[R]: ...
    def cast(self, target: object, *, returns: object = None) -> Expr[object]:
        n, ty = _ed.cast_node(self, target, returns=returns)
        return _mk_expr(self, n, ty, meta=_eb.ExprMeta(ext_schema=_ed.cast_ext_schema(target)))

    @overload
    def __neg__[N: (int, float, _Dec, _td, _Iv)](self: Expr[N]) -> Expr[N]: ...
    @overload
    def __neg__[N: (int, float, _Dec, _td, _Iv)](
        self: Expr[N | None],
    ) -> Expr[N | None]: ...
    def __neg__(self) -> Expr[object]:
        return _mk_expr(self, _a.UnaryOpNode(op="-", operand=self._as_expr_node()), self._pg_type)

    @overload
    def __add__[N: (int, _Dec, float, _td, _Iv)](self: Expr[N], other: _TOp[N]) -> Expr[N]: ...
    @overload
    def __add__[N: (int, _Dec, float, _td, _Iv)](
        self: Expr[N], other: _V[N | None]
    ) -> Expr[N | None]: ...
    @overload
    def __add__[N: (int, _Dec, float, _td, _Iv)](
        self: Expr[N | None], other: Op[N]
    ) -> Expr[N | None]: ...
    @overload
    def __add__[D: (_Dec, float, date)](self: Expr[D], other: _eb._Int) -> Expr[D]: ...
    @overload
    def __add__[D: (_Dec, float, date)](self: Expr[D], other: _V[int | None]) -> Expr[D | None]: ...
    @overload
    def __add__[D: (_Dec, float, date)](
        self: Expr[D | None], other: _eb._IntOpt
    ) -> Expr[D | None]: ...
    @overload
    def __add__[N: (_Dec, float)](self: Expr[int], other: N | _V[N]) -> Expr[N]: ...
    @overload
    def __add__[N: (_Dec, float)](self: Expr[int], other: _V[N | None]) -> Expr[N | None]: ...
    @overload
    def __add__[N: (_Dec, float)](self: Expr[int | None], other: N | _V[N]) -> Expr[N | None]: ...
    @overload
    def __add__(self: Expr[int] | Expr[_Dec], other: _V[_eb._SumNum]) -> Expr[_eb._SumNum]: ...
    @overload
    def __add__(self: Expr[_eb._SumNum], other: _eb.SumRhs) -> Expr[_eb._SumNum]: ...
    @overload
    def __add__(self: Expr[datetime], other: _eb.Td) -> Expr[datetime]: ...
    @overload
    def __add__(self: Expr[datetime | None], other: _eb.Td) -> Expr[datetime | None]: ...
    @overload
    def __add__(self: Expr[date], other: _eb.Td) -> Expr[date]: ...
    def __add__(self, other: object) -> Expr[object]:
        return self._wt(_ed.arith(self, "+", other))

    @overload
    def __radd__[N: (int, _td, _Iv)](self: Expr[N], other: _TOp[N]) -> Expr[N]: ...
    @overload
    def __radd__[N: (int, _td, _Iv)](self: Expr[N | None], other: N) -> Expr[N | None]: ...
    @overload
    def __radd__[N: (_Dec, float)](self: Expr[N], other: _TOp[N] | int) -> Expr[N]: ...
    @overload
    def __radd__[N: (_Dec, float)](self: Expr[N | None], other: N | int) -> Expr[N | None]: ...
    @overload
    def __radd__[N: (_Dec, float)](self: Expr[int], other: N) -> Expr[N]: ...
    @overload
    def __radd__[N: (_Dec, float)](self: Expr[int | None], other: N) -> Expr[N | None]: ...
    @overload
    def __radd__(self: Expr[_eb._SumNum], other: int | _Dec) -> Expr[_eb._SumNum]: ...
    def __radd__(self, other: object) -> Expr[object]:
        return self._wt(_ed.arith(self, "+", other, reverse=True))

    @overload
    def __sub__(self: Expr[datetime], other: _eb.Dt) -> Expr[_td]: ...
    @overload
    def __sub__(self: Expr[datetime], other: _V[datetime | None]) -> Expr[_td | None]: ...
    @overload
    def __sub__(
        self: Expr[datetime | None], other: _eb.Dt | _V[datetime | None]
    ) -> Expr[_td | None]: ...
    @overload
    def __sub__(self: Expr[date], other: _eb.Date) -> Expr[int]: ...
    @overload
    def __sub__(self: Expr[date], other: _V[date | None]) -> Expr[int | None]: ...
    @overload
    def __sub__(self: Expr[date | None], other: _eb.Date | _V[date | None]) -> Expr[int | None]: ...
    @overload
    def __sub__[N: (int, _Dec, float, _td, _Iv)](self: Expr[N], other: _TOp[N]) -> Expr[N]: ...
    @overload
    def __sub__[N: (int, _Dec, float, _td, _Iv)](
        self: Expr[N], other: _V[N | None]
    ) -> Expr[N | None]: ...
    @overload
    def __sub__[N: (int, _Dec, float, _td, _Iv)](
        self: Expr[N | None], other: Op[N]
    ) -> Expr[N | None]: ...
    @overload
    def __sub__[D: (_Dec, float, date)](self: Expr[D], other: _eb._Int) -> Expr[D]: ...
    @overload
    def __sub__[D: (_Dec, float, date)](self: Expr[D], other: _V[int | None]) -> Expr[D | None]: ...
    @overload
    def __sub__[D: (_Dec, float, date)](
        self: Expr[D | None], other: _eb._IntOpt
    ) -> Expr[D | None]: ...
    @overload
    def __sub__[N: (_Dec, float)](self: Expr[int], other: N | _V[N]) -> Expr[N]: ...
    @overload
    def __sub__[N: (_Dec, float)](self: Expr[int], other: _V[N | None]) -> Expr[N | None]: ...
    @overload
    def __sub__[N: (_Dec, float)](self: Expr[int | None], other: N | _V[N]) -> Expr[N | None]: ...
    @overload
    def __sub__(self: Expr[int] | Expr[_Dec], other: _V[_eb._SumNum]) -> Expr[_eb._SumNum]: ...
    @overload
    def __sub__(self: Expr[_eb._SumNum], other: _eb.SumRhs) -> Expr[_eb._SumNum]: ...
    @overload
    def __sub__(self: Expr[datetime], other: _eb.Td) -> Expr[datetime]: ...
    @overload
    def __sub__(self: Expr[datetime | None], other: _eb.Td) -> Expr[datetime | None]: ...
    def __sub__(self, other: object) -> Expr[object]:
        return self._wt(_ed.arith(self, "-", other))

    @overload
    def __rsub__[N: (int, _td, _Iv)](self: Expr[N], other: _TOp[N]) -> Expr[N]: ...
    @overload
    def __rsub__[N: (int, _td, _Iv)](self: Expr[N | None], other: N) -> Expr[N | None]: ...
    @overload
    def __rsub__[N: (_Dec, float)](self: Expr[N], other: _TOp[N] | int) -> Expr[N]: ...
    @overload
    def __rsub__[N: (_Dec, float)](self: Expr[N | None], other: N | int) -> Expr[N | None]: ...
    @overload
    def __rsub__[N: (_Dec, float)](self: Expr[int], other: N) -> Expr[N]: ...
    @overload
    def __rsub__[N: (_Dec, float)](self: Expr[int | None], other: N) -> Expr[N | None]: ...
    @overload
    def __rsub__(self: Expr[_eb._SumNum], other: int | _Dec) -> Expr[_eb._SumNum]: ...
    def __rsub__(self, other: object) -> Expr[object]:
        return self._wt(_ed.arith(self, "-", other, reverse=True))

    @overload
    def __mul__[N: (int, _Dec, float)](self: Expr[N], other: _TOp[N]) -> Expr[N]: ...
    @overload
    def __mul__[N: (int, _Dec, float)](self: Expr[N], other: _V[N | None]) -> Expr[N | None]: ...
    @overload
    def __mul__[N: (int, _Dec, float)](self: Expr[N | None], other: Op[N]) -> Expr[N | None]: ...
    @overload
    def __mul__[S: (_Dec, float, _td, _Iv)](self: Expr[S], other: _eb._Int) -> Expr[S]: ...
    @overload
    def __mul__[S: (_Dec, float, _td, _Iv)](
        self: Expr[S], other: _V[int | None]
    ) -> Expr[S | None]: ...
    @overload
    def __mul__[S: (_Dec, float, _td, _Iv)](
        self: Expr[S | None], other: _eb._IntOpt
    ) -> Expr[S | None]: ...
    @overload
    def __mul__(self: Expr[_td], other: float | _V[float]) -> Expr[_td]: ...
    @overload
    def __mul__[N: (_Dec, float)](self: Expr[int], other: N | _V[N]) -> Expr[N]: ...
    @overload
    def __mul__[N: (_Dec, float)](self: Expr[int], other: _V[N | None]) -> Expr[N | None]: ...
    @overload
    def __mul__[N: (_Dec, float)](self: Expr[int | None], other: N | _V[N]) -> Expr[N | None]: ...
    @overload
    def __mul__(self: Expr[int] | Expr[float], other: _eb.Td) -> Expr[_td]: ...
    @overload
    def __mul__(self: Expr[int | None] | Expr[float | None], other: _eb.Td) -> Expr[_td | None]: ...
    @overload
    def __mul__(self: Expr[int] | Expr[_Dec], other: _V[_eb._SumNum]) -> Expr[_eb._SumNum]: ...
    @overload
    def __mul__(self: Expr[_eb._SumNum], other: _eb.SumRhs) -> Expr[_eb._SumNum]: ...
    def __mul__(self, other: object) -> Expr[object]:
        return self._wt(_ed.arith(self, "*", other))

    @overload
    def __rmul__(self: Expr[int], other: _TOp[int]) -> Expr[int]: ...
    @overload
    def __rmul__(self: Expr[int | None], other: int) -> Expr[int | None]: ...
    @overload
    def __rmul__[N: (_Dec, float)](self: Expr[N], other: _TOp[N] | int) -> Expr[N]: ...
    @overload
    def __rmul__[N: (_Dec, float)](self: Expr[N | None], other: N | int) -> Expr[N | None]: ...
    @overload
    def __rmul__[S: (_td, _Iv)](self: Expr[S], other: int) -> Expr[S]: ...
    @overload
    def __rmul__[S: (_td, _Iv)](self: Expr[S | None], other: int) -> Expr[S | None]: ...
    @overload
    def __rmul__(self: Expr[_td], other: float) -> Expr[_td]: ...
    @overload
    def __rmul__[N: (_Dec, float)](self: Expr[int], other: N) -> Expr[N]: ...
    @overload
    def __rmul__[N: (_Dec, float)](self: Expr[int | None], other: N) -> Expr[N | None]: ...
    @overload
    def __rmul__(self: Expr[_eb._SumNum], other: int | _Dec) -> Expr[_eb._SumNum]: ...
    def __rmul__(self, other: object) -> Expr[object]:
        return self._wt(_ed.arith(self, "*", other, reverse=True))

    @overload
    def __truediv__(self: Expr[int], other: _TOp[int]) -> Expr[_Dec]: ...
    @overload
    def __truediv__(self: Expr[int], other: _V[int | None]) -> Expr[_Dec | None]: ...
    @overload
    def __truediv__(self: Expr[int | None], other: Op[int]) -> Expr[_Dec | None]: ...
    @overload
    def __truediv__[N: (_Dec, float)](self: Expr[N], other: _TOp[N]) -> Expr[N]: ...
    @overload
    def __truediv__[N: (_Dec, float)](self: Expr[N], other: _V[N | None]) -> Expr[N | None]: ...
    @overload
    def __truediv__[N: (_Dec, float)](self: Expr[N | None], other: Op[N]) -> Expr[N | None]: ...
    @overload
    def __truediv__[S: (_Dec, float, _td, _Iv)](self: Expr[S], other: _eb._Int) -> Expr[S]: ...
    @overload
    def __truediv__[S: (_Dec, float, _td, _Iv)](
        self: Expr[S], other: _V[int | None]
    ) -> Expr[S | None]: ...
    @overload
    def __truediv__[S: (_Dec, float, _td, _Iv)](
        self: Expr[S | None], other: _eb._IntOpt
    ) -> Expr[S | None]: ...
    @overload
    def __truediv__(self: Expr[_td], other: float | _V[float]) -> Expr[_td]: ...
    @overload
    def __truediv__[N: (_Dec, float)](self: Expr[int], other: N | _V[N]) -> Expr[N]: ...
    @overload
    def __truediv__[N: (_Dec, float)](self: Expr[int], other: _V[N | None]) -> Expr[N | None]: ...
    @overload
    def __truediv__[N: (_Dec, float)](
        self: Expr[int | None], other: N | _V[N]
    ) -> Expr[N | None]: ...
    @overload
    def __truediv__(self: Expr[int] | Expr[_Dec], other: _V[_eb._SumNum]) -> Expr[_Dec | None]: ...
    @overload
    def __truediv__(self: Expr[_eb._SumNum], other: _eb.SumRhs) -> Expr[_Dec | None]: ...
    def __truediv__(self, other: object) -> Expr[object]:
        return self._wt(_ed.arith(self, "/", other))

    @overload
    def __rtruediv__(self: Expr[int], other: _TOp[int]) -> Expr[_Dec]: ...
    @overload
    def __rtruediv__(self: Expr[int | None], other: int) -> Expr[_Dec | None]: ...
    @overload
    def __rtruediv__[N: (_Dec, float)](self: Expr[N], other: _TOp[N] | int) -> Expr[N]: ...
    @overload
    def __rtruediv__[N: (_Dec, float)](self: Expr[N | None], other: N | int) -> Expr[N | None]: ...
    @overload
    def __rtruediv__[N: (_Dec, float)](self: Expr[int], other: N) -> Expr[N]: ...
    @overload
    def __rtruediv__[N: (_Dec, float)](self: Expr[int | None], other: N) -> Expr[N | None]: ...
    @overload
    def __rtruediv__(self: Expr[_eb._SumNum], other: int | _Dec) -> Expr[_Dec | None]: ...
    def __rtruediv__(self, other: object) -> Expr[object]:
        return self._wt(_ed.arith(self, "/", other, reverse=True))

    @overload
    def __floordiv__[N: (int, float, _Dec)](self: Expr[N], other: _TOp[N]) -> Expr[N]: ...
    @overload
    def __floordiv__[N: (int, float, _Dec)](
        self: Expr[N], other: _V[N | None]
    ) -> Expr[N | None]: ...
    @overload
    def __floordiv__[N: (int, float, _Dec)](
        self: Expr[N | None], other: Op[N]
    ) -> Expr[N | None]: ...
    @overload
    def __floordiv__[N: (_Dec, float)](self: Expr[N], other: _eb._Int) -> Expr[N]: ...
    @overload
    def __floordiv__[N: (_Dec, float)](self: Expr[N], other: _V[int | None]) -> Expr[N | None]: ...
    @overload
    def __floordiv__[N: (_Dec, float)](
        self: Expr[N | None], other: _eb._IntOpt
    ) -> Expr[N | None]: ...
    @overload
    def __floordiv__[N: (_Dec, float)](self: Expr[int], other: N | _V[N]) -> Expr[N]: ...
    @overload
    def __floordiv__[N: (_Dec, float)](self: Expr[int], other: _V[N | None]) -> Expr[N | None]: ...
    @overload
    def __floordiv__[N: (_Dec, float)](
        self: Expr[int | None], other: _eb.FDivN[N]
    ) -> Expr[N | None]: ...
    @overload
    def __floordiv__(self: Expr[_eb._SumNum], other: _eb.FDivRhs) -> Expr[_eb._SumNum]: ...
    def __floordiv__(self, other: object) -> Expr[object]:
        return self._wt(_ed.floordiv(self, other))

    @overload
    def __rfloordiv__(self: Expr[int], other: _TOp[int]) -> Expr[int]: ...
    @overload
    def __rfloordiv__(self: Expr[int | None], other: int) -> Expr[int | None]: ...
    @overload
    def __rfloordiv__[N: (_Dec, float)](self: Expr[N], other: _TOp[N] | int) -> Expr[N]: ...
    @overload
    def __rfloordiv__[N: (_Dec, float)](self: Expr[N | None], other: N | int) -> Expr[N | None]: ...
    @overload
    def __rfloordiv__[N: (_Dec, float)](self: Expr[int], other: N) -> Expr[N]: ...
    @overload
    def __rfloordiv__[N: (_Dec, float)](self: Expr[int | None], other: N) -> Expr[N | None]: ...
    @overload
    def __rfloordiv__(self: Expr[_eb._SumNum], other: int | _Dec) -> Expr[_eb._SumNum]: ...
    def __rfloordiv__(self, other: object) -> Expr[object]:
        return self._wt(_ed.floordiv(self, other, reverse=True))

    @overload
    def __mod__[N: (int, float, _Dec)](self: Expr[N], other: _TOp[N]) -> Expr[N]: ...
    @overload
    def __mod__[N: (int, float, _Dec)](self: Expr[N], other: _V[N | None]) -> Expr[N | None]: ...
    @overload
    def __mod__[N: (int, float, _Dec)](self: Expr[N | None], other: Op[N]) -> Expr[N | None]: ...
    @overload
    def __mod__[N: (_Dec, float)](self: Expr[N], other: _eb._Int) -> Expr[N]: ...
    @overload
    def __mod__[N: (_Dec, float)](self: Expr[int], other: N | _V[N]) -> Expr[N]: ...
    def __mod__(self, other: object) -> Expr[object]:
        return self._wt(_ed.mod(self, other))

    @overload
    def __rmod__[N: (int, float, _Dec)](self: Expr[N], other: N) -> Expr[N]: ...
    @overload
    def __rmod__[N: (int, float, _Dec)](self: Expr[N | None], other: N) -> Expr[N | None]: ...
    @overload
    def __rmod__[N: (_Dec, float)](self: Expr[N], other: int) -> Expr[N]: ...
    @overload
    def __rmod__[N: (_Dec, float)](self: Expr[int], other: N) -> Expr[N]: ...
    def __rmod__(self, other: object) -> Expr[object]:
        return self._wt(_ed.mod(self, other, reverse=True))

    def _alias_with(self, name: str, source_col: ExprBase | None = None) -> AliasedExpr[T]:
        src = source_col if source_col is not None else self._source_col
        meta = _eb.ExprMeta(
            source_col=src, col_binder=self._col_binder, ext_schema=self._raw_ext_schema()
        )
        return AliasedExpr(
            self._node,
            alias_name=_ed.validate_alias(name),
            pg_type=self._pg_type,
            slot_binders=self._slot_binders,
            meta=meta,
        )

    def alias(self, name: str) -> AliasedExpr[T]:
        return self._alias_with(name)

    def filter(self, predicate: BoolPredicate) -> Expr[T]:
        n, b = _ed.filter_node(self, predicate)
        return _mk_expr(self, n, self._pg_type, b)

    def within_group(self, *order_by: _a.OrderSpec | ExprBase) -> Expr[T]:
        n, b = _ed.within_group_node(self, order_by)
        return _mk_expr(self, n, self._pg_type, b)

    def over(
        self,
        *,
        partition_by: _eb.PBy = None,
        order_by: _eb.OBy = None,
        frame: _s.WindowFrame | None = None,
    ) -> Expr[T]:
        n, b = _ed.window_for(self, partition_by, order_by, frame)
        return _mk_expr(self, n, self._pg_type, b)


class BoundExpr[T](Expr[T]):
    """`Expr[T]` carrying source-column, slot-binder, or extension-schema metadata."""

    __slots__ = (
        "_col_binder",
        "_ext_schema",
        "_source_col",
        "_tuple_binders",
        "_tuple_ext_schemas",
    )

    def __init__(
        self,
        node: _a.ExprNode,
        *,
        pg_type: str | None = None,
        slot_binders: _eb._Binders = (),
        meta: _eb.ExprMeta | None = None,
    ) -> None:
        super().__init__(node, pg_type=pg_type, slot_binders=slot_binders)
        m = meta or _eb.ExprMeta()
        self._source_col, self._col_binder, self._ext_schema = (
            m.source_col,
            m.col_binder,
            m.ext_schema,
        )
        self._tuple_binders, self._tuple_ext_schemas = m.tuple_binders, m.tuple_ext_schemas


class NamedExpr[T](BoundExpr[T], _eb.NamedExprBase):
    __slots__ = ("_col_ref", "_name")

    def __init__(
        self,
        node: _a.ExprNode,
        *,
        name: str | None = None,
        col_ref: tuple[str, str] | None = None,
        pg_type: str | None = None,
        slot_binders: _eb._Binders = (),
        source_col: ExprBase | None = None,
        meta: _eb.ExprMeta | None = None,
    ) -> None:
        m = meta if meta is not None else _eb.ExprMeta(source_col=source_col)
        super().__init__(node, pg_type=pg_type, slot_binders=slot_binders, meta=m)
        self._col_ref, self._name = col_ref, _ed.resolve_named_name(node, name, col_ref)


class AliasedExpr[T](NamedExpr[T]):
    __slots__ = ()

    def __init__(
        self,
        node: _a.ExprNode,
        *,
        alias_name: str,
        pg_type: str | None = None,
        slot_binders: _eb._Binders = (),
        source_col: ExprBase | None = None,
        meta: _eb.ExprMeta | None = None,
    ) -> None:
        super().__init__(
            node,
            name=alias_name,
            pg_type=pg_type,
            slot_binders=slot_binders,
            source_col=source_col,
            meta=meta,
        )

    @property
    def alias_name(self) -> str:
        return self._name

    @property
    def inner(self) -> Expr[T]:
        m = _eb.ExprMeta(
            source_col=self._source_col, col_binder=self._col_binder, ext_schema=self._ext_schema
        )
        return BoundExpr(self._node, pg_type=self._pg_type, slot_binders=self._slot_binders, meta=m)
