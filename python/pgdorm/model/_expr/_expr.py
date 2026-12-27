"""Typed SQL expression hierarchy (`Expr[T]`, `NamedExpr[T]`, `AliasedExpr[T]`)."""

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from string.templatelib import Template
from typing import overload

from pgdorm._compat import TypeForm
from pgdorm.model._expr import _ast as _a
from pgdorm.model._expr import _expr_base as _eb
from pgdorm.model._expr import _expr_domain as _ed
from pgdorm.model._expr import _pg_markers as _pm
from pgdorm.model._expr import _setting as _s
from pgdorm.model._expr._expr_base import ExprBase, NamedExprBase, coerce_bool_predicate
from pgdorm.model._expr._pg_markers import CustomType, InfixOp, Interval
from pgdorm.model._expr._setting import ValueExpr

type BoolPredicate = Expr[bool] | Expr[bool | None]
type ExprArg[T] = T | ValueExpr[T]
type _V[T] = ValueExpr[T]
type _P[T] = _s.ParamRef[T]
type _TOp[T] = T | _V[T] | _s.UntypedParamRef
type _Op[T] = _TOp[T] | _V[T | None]
type _C[T] = T | _V[T] | _V[T | None] | _s.UntypedParamRef
type _IS[T] = Sequence[T] | _V[list[T]] | _P[Sequence[T]] | _s.UntypedParamRef
type _EOpt[T] = Expr[T] | Expr[T | None]
type _NumScalar = int | float | Decimal
type _NumV = _V[int] | _V[float] | _V[Decimal]
type _NumNullV = _V[int | None] | _V[float | None] | _V[Decimal | None]
type _NumAny = _NumScalar | _NumV | _NumNullV | _s.UntypedParamRef
type _NumSelf = _EOpt[int] | _EOpt[float] | _EOpt[Decimal] | Expr[int | Decimal | None]
type _Int = int | _V[int]
type _IntOpt = _Int | _V[int | None]
type _Td = timedelta | _pm.Interval | _V[timedelta] | _V[_pm.Interval]
type _Dt = datetime | _V[datetime]
type _Date = date | _V[date]
type _StrArg = str | _V[str] | _V[str | None] | _s.UntypedParamRef
type _InetArg = _pm.InetScalar | _V[_pm.InetScalar] | _V[_pm.InetScalar | None] | _s.UntypedParamRef
type _JsonArg = _pm.JsonBInput | _V[_pm.JsonBInput] | _s.UntypedParamRef
type _JsonKey = str | int | _V[str] | _V[int] | _s.UntypedParamRef
type _StrSeq = Sequence[str] | _V[list[str]] | _P[Sequence[str]] | _s.UntypedParamRef
type _FDivRhs = _IntOpt | Decimal | _V[Decimal] | _V[Decimal | None]
type _FDivN[N] = N | _V[N] | _V[N | None]
type _SumNum = int | Decimal | None
type _SumRhs = (
    int | Decimal | _V[int] | _V[Decimal] | _V[int | None] | _V[Decimal | None] | _V[_SumNum]
)
type _L[E] = list[E]
type _LN[E] = list[E] | None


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

    def _mk[R](self, node: _a.ExprNode, ty: str | None, extra: _eb._Binders = ()) -> Expr[R]:
        own = self._slot_binders
        return Expr(node, pg_type=ty, slot_binders=(*own, *extra) if extra else own)

    def _wb(self, pair: _eb._NodeBinders) -> Expr[bool]:
        return self._mk(pair[0], "bool", pair[1])

    def _wt[R](self, triple: _eb._NodeTyBinders) -> Expr[R]:
        return self._mk(triple[0], triple[1], triple[2])

    def _bb(self, op: str, other: object, expected: str | None) -> Expr[bool]:
        return self._wb(_ed.typed_bin(self, op, other, expected))

    __hash__ = object.__hash__

    @overload
    def __eq__(self: _NumSelf, other: _NumAny) -> Expr[bool]: ...
    @overload
    def __eq__[V](self: Expr[V | None], other: _C[V]) -> Expr[bool]: ...
    @overload
    def __eq__(self, other: _C[T]) -> Expr[bool]: ...
    # typing-boundary: SQL DSL overrides object.__eq__ to return Expr[bool]
    def __eq__(self, other: object) -> Expr[bool]:  # ty: ignore[incompatible-method-override]
        return self._wb(_ed.cmp(self, "=", other))

    @overload
    def __ne__(self: _NumSelf, other: _NumAny) -> Expr[bool]: ...
    @overload
    def __ne__[V](self: Expr[V | None], other: _C[V]) -> Expr[bool]: ...
    @overload
    def __ne__(self, other: _C[T]) -> Expr[bool]: ...
    # typing-boundary: SQL DSL overrides object.__ne__ to return Expr[bool]
    def __ne__(self, other: object) -> Expr[bool]:  # ty: ignore[incompatible-method-override]
        return self._wb(_ed.cmp(self, "<>", other))

    @overload
    def __lt__(self: _NumSelf, other: _NumAny) -> Expr[bool]: ...
    @overload
    def __lt__[V](self: Expr[V | None], other: _C[V]) -> Expr[bool]: ...
    @overload
    def __lt__(self, other: _C[T]) -> Expr[bool]: ...
    def __lt__(self, other: object) -> Expr[bool]:
        return self._wb(_ed.cmp(self, "<", other))

    @overload
    def __le__(self: _NumSelf, other: _NumAny) -> Expr[bool]: ...
    @overload
    def __le__[V](self: Expr[V | None], other: _C[V]) -> Expr[bool]: ...
    @overload
    def __le__(self, other: _C[T]) -> Expr[bool]: ...
    def __le__(self, other: object) -> Expr[bool]:
        return self._wb(_ed.cmp(self, "<=", other))

    @overload
    def __gt__(self: _NumSelf, other: _NumAny) -> Expr[bool]: ...
    @overload
    def __gt__[V](self: Expr[V | None], other: _C[V]) -> Expr[bool]: ...
    @overload
    def __gt__(self, other: _C[T]) -> Expr[bool]: ...
    def __gt__(self, other: object) -> Expr[bool]:
        return self._wb(_ed.cmp(self, ">", other))

    @overload
    def __ge__(self: _NumSelf, other: _NumAny) -> Expr[bool]: ...
    @overload
    def __ge__[V](self: Expr[V | None], other: _C[V]) -> Expr[bool]: ...
    @overload
    def __ge__(self, other: _C[T]) -> Expr[bool]: ...
    def __ge__(self, other: object) -> Expr[bool]:
        return self._wb(_ed.cmp(self, ">=", other))

    def __and__(self: BoolPredicate, other: BoolPredicate) -> Expr[bool]:
        return self._wb(_ed.bool_op(self, "AND", other))

    def __or__(self: BoolPredicate, other: BoolPredicate) -> Expr[bool]:
        return self._wb(_ed.bool_op(self, "OR", other))

    def __invert__(self: BoolPredicate) -> Expr[bool]:
        return self._mk(_ed.bool_not(self), "bool")

    def is_null(self) -> Expr[bool]:
        return self._mk(_a.IsNullNode(expr=self._as_expr_node()), "bool")

    def is_not_null(self) -> Expr[bool]:
        return self._mk(_a.IsNullNode(expr=self._as_expr_node(), negated=True), "bool")

    def is_true(self) -> Expr[bool]:
        return self._mk(_ed.is_bool(self, True, False), "bool")

    def is_not_true(self) -> Expr[bool]:
        return self._mk(_ed.is_bool(self, True, True), "bool")

    def is_false(self) -> Expr[bool]:
        return self._mk(_ed.is_bool(self, False, False), "bool")

    def is_not_false(self) -> Expr[bool]:
        return self._mk(_ed.is_bool(self, False, True), "bool")

    @overload
    def is_distinct_from[V](self: Expr[V | None], other: _C[V] | None) -> Expr[bool]: ...
    @overload
    def is_distinct_from(self, other: _C[T] | None) -> Expr[bool]: ...
    def is_distinct_from(self, other: object) -> Expr[bool]:
        return self._wb(_ed.is_distinct(self, other, negated=False))

    @overload
    def is_not_distinct_from[V](self: Expr[V | None], other: _C[V] | None) -> Expr[bool]: ...
    @overload
    def is_not_distinct_from(self, other: _C[T] | None) -> Expr[bool]: ...
    def is_not_distinct_from(self, other: object) -> Expr[bool]:
        return self._wb(_ed.is_distinct(self, other, negated=True))

    @overload
    def between[V](self: Expr[V | None], low: _C[V], high: _C[V]) -> Expr[bool]: ...
    @overload
    def between(self, low: _C[T], high: _C[T]) -> Expr[bool]: ...
    def between(self, low: object, high: object) -> Expr[bool]:
        return self._wb(_ed.between(self, low, high, negated=False))

    @overload
    def not_between[V](self: Expr[V | None], low: _C[V], high: _C[V]) -> Expr[bool]: ...
    @overload
    def not_between(self, low: _C[T], high: _C[T]) -> Expr[bool]: ...
    def not_between(self, low: object, high: object) -> Expr[bool]:
        return self._wb(_ed.between(self, low, high, negated=True))

    def in_any(self, values: _IS[T]) -> Expr[bool]:
        return self._wb(_ed.in_any(self, values, negated=False))

    def ne_all(self, values: _IS[T]) -> Expr[bool]:
        return self._wb(_ed.in_any(self, values, negated=True))

    def like[S: str](self: _EOpt[S], pattern: _StrArg) -> Expr[bool]:
        return self._wb(_ed.like(self, pattern, ilike=False, negated=False))

    def not_like[S: str](self: _EOpt[S], pattern: _StrArg) -> Expr[bool]:
        return self._wb(_ed.like(self, pattern, ilike=False, negated=True))

    def ilike[S: str](self: _EOpt[S], pattern: _StrArg) -> Expr[bool]:
        return self._wb(_ed.like(self, pattern, ilike=True, negated=False))

    def not_ilike[S: str](self: _EOpt[S], pattern: _StrArg) -> Expr[bool]:
        return self._wb(_ed.like(self, pattern, ilike=True, negated=True))

    def regex[S: str](self: _EOpt[S], pattern: _StrArg) -> Expr[bool]:
        return self._wb(_ed.regex(self, pattern, op="~", ctx="regex()"))

    def not_regex[S: str](self: _EOpt[S], pattern: _StrArg) -> Expr[bool]:
        return self._wb(_ed.regex(self, pattern, op="!~", ctx="not_regex()"))

    def iregex[S: str](self: _EOpt[S], pattern: _StrArg) -> Expr[bool]:
        return self._wb(_ed.regex(self, pattern, op="~*", ctx="iregex()"))

    def not_iregex[S: str](self: _EOpt[S], pattern: _StrArg) -> Expr[bool]:
        return self._wb(_ed.regex(self, pattern, op="!~*", ctx="not_iregex()"))

    def startswith(self: _EOpt[str], prefix: str, *, case_sensitive: bool = True) -> Expr[bool]:
        return self._mk(_ed.startswith(self, prefix, case_sensitive), "bool")

    def endswith(self: _EOpt[str], suffix: str, *, case_sensitive: bool = True) -> Expr[bool]:
        return self._mk(_ed.endswith(self, suffix, case_sensitive), "bool")

    def like_template(self: _EOpt[str], template: Template) -> Expr[bool]:
        return self._mk(_ed.like_tmpl(self, template, ilike=False), "bool")

    def ilike_template(self: _EOpt[str], template: Template) -> Expr[bool]:
        return self._mk(_ed.like_tmpl(self, template, ilike=True), "bool")

    def concat(self, other: _StrArg) -> Expr[str]:
        n, b = _ed.typed_bin(self, "||", other, "text")
        return self._mk(n, "text", b)

    def collate(self, collation: str) -> Expr[T]:
        return self._mk(_ed.collate(self, collation), self._pg_type)

    def at_time_zone(self, tz: _StrArg) -> Expr[datetime]:
        return self._wt(_ed.at_tz(self, tz))

    @overload
    def contains(self: _EOpt[str], other: str, *, case_sensitive: bool = True) -> Expr[bool]: ...
    @overload
    def contains(self, other: object) -> Expr[bool]: ...
    def contains(self, other: object, *, case_sensitive: bool | None = None) -> Expr[bool]:
        return self._wb(_ed.contains(self, other, case_sensitive=case_sensitive))

    def contained_by(self, other: object) -> Expr[bool]:
        return self._wb(_ed.contained_by(self, other))

    @overload
    def overlaps[V](self: Expr[V | None], other: _C[V]) -> Expr[bool]: ...
    @overload
    def overlaps(self, other: _C[T]) -> Expr[bool]: ...
    def overlaps(self, other: object) -> Expr[bool]:
        return self._wb(_ed.overlaps(self, other))

    def array_append[E](self: _EOpt[_L[E]], elem: _TOp[E]) -> Expr[_L[E]]:
        return self._wt(_ed.arr_mut(self, "array_append", elem))

    def array_prepend[E](self: _EOpt[_L[E]], elem: _TOp[E]) -> Expr[_L[E]]:
        return self._wt(_ed.arr_mut(self, "array_prepend", elem))

    @overload
    def array_cat[E](self: Expr[_L[E]], other: _Op[_L[E]]) -> Expr[_L[E]]: ...
    @overload
    def array_cat[E](self: Expr[_LN[E]], other: _TOp[_L[E]]) -> Expr[_L[E]]: ...
    @overload
    def array_cat[E](self: Expr[_LN[E]], other: _V[_LN[E]]) -> Expr[_LN[E]]: ...
    def array_cat(self, other: object) -> Expr[list[object]]:
        return self._wt(_ed.arr_mut(self, "array_cat", other))

    @overload
    def array_remove[E](self: Expr[_L[E]], elem: _TOp[E]) -> Expr[_L[E]]: ...
    @overload
    def array_remove[E](self: Expr[_LN[E]], elem: _TOp[E]) -> Expr[_LN[E]]: ...
    def array_remove(self, elem: object) -> Expr[list[object]]:
        return self._wt(_ed.arr_mut(self, "array_remove", elem))

    @overload
    def array_replace[E](self: Expr[_L[E]], old: _TOp[E], new: _TOp[E]) -> Expr[_L[E]]: ...
    @overload
    def array_replace[E](self: Expr[_LN[E]], old: _TOp[E], new: _TOp[E]) -> Expr[_LN[E]]: ...
    def array_replace(self, old: object, new: object) -> Expr[list[object]]:
        return self._wt(_ed.arr_mut(self, "array_replace", old, new))

    def json_get(self, key: _JsonKey) -> Expr[_pm.JsonValue]:
        n, b = _ed.json_key(self, "->", key)
        return self._mk(n, "jsonb", b)

    def json_text(self, key: _JsonKey) -> Expr[str | None]:
        n, b = _ed.json_key(self, "->>", key)
        return self._mk(n, "text", b)

    def json_contains(self, value: _Op[T] | _JsonArg) -> Expr[bool]:
        return self._bb("@>", value, "jsonb")

    def json_has_key(self, key: _StrArg) -> Expr[bool]:
        return self._wb(_ed.json_has_key(self, key))

    def json_has_any_key(self, keys: _StrSeq) -> Expr[bool]:
        return self._wb(_ed.json_keys(self, "?|", keys))

    def json_has_all_keys(self, keys: _StrSeq) -> Expr[bool]:
        return self._wb(_ed.json_keys(self, "?&", keys))

    def ts_match(self, query: _StrArg) -> Expr[bool]:
        return self._bb("@@", query, "tsquery")

    def ltree_ancestor_of(self, other: _StrArg) -> Expr[bool]:
        return self._bb("@>", other, "custom:ltree")

    def ltree_descendant_of(self, other: _StrArg) -> Expr[bool]:
        return self._bb("<@", other, "custom:ltree")

    def ltree_match(self, pattern: _StrArg) -> Expr[bool]:
        return self._bb("~", pattern, "custom:lquery")

    def ltree_concat(self, other: _StrArg) -> Expr[str]:
        n, b = _ed.typed_bin(self, "||", other, "custom:ltree")
        return self._mk(n, "custom:ltree", b)

    def inet_contained_by(self, other: _InetArg) -> Expr[bool]:
        return self._bb("<<", other, "cidr")

    def inet_contained_by_or_eq(self, other: _InetArg) -> Expr[bool]:
        return self._bb("<<=", other, "cidr")

    def inet_contains(self, other: _InetArg) -> Expr[bool]:
        return self._bb(">>", other, "inet")

    def inet_contains_or_eq(self, other: _InetArg) -> Expr[bool]:
        return self._bb(">>=", other, "inet")

    def op[R](self, operator: InfixOp[R], other: object) -> Expr[R]:
        return self._wt(_ed.infix_op(self, operator, other))

    @overload
    def cast[R](self, target: TypeForm[R], *, returns: None = None) -> Expr[R]: ...
    @overload
    def cast[R](self, target: str | CustomType, *, returns: TypeForm[R]) -> Expr[R]: ...
    def cast(self, target: object, *, returns: object = None) -> Expr[object]:
        n, ty = _ed.cast_node(self, target, returns=returns)
        return self._mk(n, ty)

    def __neg__[
        N: (
            int,
            float,
            Decimal,
            timedelta,
            Interval,
            int | None,
            float | None,
            Decimal | None,
            timedelta | None,
            Interval | None,
        )
    ](self: Expr[N]) -> Expr[N]:
        return self._mk(_a.UnaryOpNode(op="-", operand=self._as_expr_node()), self._pg_type)

    @overload
    def __add__[N: (int, Decimal, float, timedelta, Interval)](
        self: Expr[N], other: _TOp[N]
    ) -> Expr[N]: ...
    @overload
    def __add__[N: (int, Decimal, float, timedelta, Interval)](
        self: Expr[N], other: _V[N | None]
    ) -> Expr[N | None]: ...
    @overload
    def __add__[N: (int, Decimal, float, timedelta, Interval)](
        self: Expr[N | None], other: _Op[N]
    ) -> Expr[N | None]: ...
    @overload
    def __add__[D: (Decimal, float, date)](self: Expr[D], other: _Int) -> Expr[D]: ...
    @overload
    def __add__[D: (Decimal, float, date)](
        self: Expr[D], other: _V[int | None]
    ) -> Expr[D | None]: ...
    @overload
    def __add__[D: (Decimal, float, date)](
        self: Expr[D | None], other: _IntOpt
    ) -> Expr[D | None]: ...
    @overload
    def __add__[N: (Decimal, float)](self: Expr[int], other: N | _V[N]) -> Expr[N]: ...
    @overload
    def __add__[N: (Decimal, float)](self: Expr[int], other: _V[N | None]) -> Expr[N | None]: ...
    @overload
    def __add__[N: (Decimal, float)](
        self: Expr[int | None], other: N | _V[N]
    ) -> Expr[N | None]: ...
    @overload
    def __add__(self: Expr[int] | Expr[Decimal], other: _V[_SumNum]) -> Expr[_SumNum]: ...
    @overload
    def __add__(self: Expr[_SumNum], other: _SumRhs) -> Expr[_SumNum]: ...
    @overload
    def __add__(self: Expr[datetime], other: _Td) -> Expr[datetime]: ...
    @overload
    def __add__(self: Expr[datetime | None], other: _Td) -> Expr[datetime | None]: ...
    @overload
    def __add__(self: Expr[date], other: _Td) -> Expr[date]: ...
    def __add__(self, other: object) -> Expr[object]:
        return self._wt(_ed.arith(self, "+", other))

    @overload
    def __radd__[N: (int, Decimal, float, timedelta, Interval)](
        self: Expr[N], other: _TOp[N]
    ) -> Expr[N]: ...
    @overload
    def __radd__[N: (int, Decimal, float, timedelta, Interval)](
        self: Expr[N | None], other: N
    ) -> Expr[N | None]: ...
    @overload
    def __radd__[N: (Decimal, float)](self: Expr[N], other: N | int) -> Expr[N]: ...
    @overload
    def __radd__[N: (Decimal, float)](self: Expr[N | None], other: N | int) -> Expr[N | None]: ...
    @overload
    def __radd__[N: (Decimal, float)](self: Expr[int], other: N) -> Expr[N]: ...
    @overload
    def __radd__[N: (Decimal, float)](self: Expr[int | None], other: N) -> Expr[N | None]: ...
    @overload
    def __radd__(self: Expr[_SumNum], other: int | Decimal) -> Expr[_SumNum]: ...
    def __radd__(self, other: object) -> Expr[object]:
        return self._wt(_ed.arith(self, "+", other, reverse=True))

    @overload
    def __sub__(self: Expr[datetime], other: _Dt) -> Expr[timedelta]: ...
    @overload
    def __sub__(self: Expr[datetime], other: _V[datetime | None]) -> Expr[timedelta | None]: ...
    @overload
    def __sub__(
        self: Expr[datetime | None], other: _Dt | _V[datetime | None]
    ) -> Expr[timedelta | None]: ...
    @overload
    def __sub__(self: Expr[date], other: _Date) -> Expr[int]: ...
    @overload
    def __sub__(self: Expr[date], other: _V[date | None]) -> Expr[int | None]: ...
    @overload
    def __sub__(self: Expr[date | None], other: _Date | _V[date | None]) -> Expr[int | None]: ...
    @overload
    def __sub__[N: (int, Decimal, float, timedelta, Interval)](
        self: Expr[N], other: _TOp[N]
    ) -> Expr[N]: ...
    @overload
    def __sub__[N: (int, Decimal, float, timedelta, Interval)](
        self: Expr[N], other: _V[N | None]
    ) -> Expr[N | None]: ...
    @overload
    def __sub__[N: (int, Decimal, float, timedelta, Interval)](
        self: Expr[N | None], other: _Op[N]
    ) -> Expr[N | None]: ...
    @overload
    def __sub__[D: (Decimal, float, date)](self: Expr[D], other: _Int) -> Expr[D]: ...
    @overload
    def __sub__[D: (Decimal, float, date)](
        self: Expr[D], other: _V[int | None]
    ) -> Expr[D | None]: ...
    @overload
    def __sub__[D: (Decimal, float, date)](
        self: Expr[D | None], other: _IntOpt
    ) -> Expr[D | None]: ...
    @overload
    def __sub__[N: (Decimal, float)](self: Expr[int], other: N | _V[N]) -> Expr[N]: ...
    @overload
    def __sub__[N: (Decimal, float)](self: Expr[int], other: _V[N | None]) -> Expr[N | None]: ...
    @overload
    def __sub__[N: (Decimal, float)](
        self: Expr[int | None], other: N | _V[N]
    ) -> Expr[N | None]: ...
    @overload
    def __sub__(self: Expr[int] | Expr[Decimal], other: _V[_SumNum]) -> Expr[_SumNum]: ...
    @overload
    def __sub__(self: Expr[_SumNum], other: _SumRhs) -> Expr[_SumNum]: ...
    @overload
    def __sub__(self: Expr[datetime], other: _Td) -> Expr[datetime]: ...
    @overload
    def __sub__(self: Expr[datetime | None], other: _Td) -> Expr[datetime | None]: ...
    def __sub__(self, other: object) -> Expr[object]:
        return self._wt(_ed.arith(self, "-", other))

    @overload
    def __rsub__[N: (int, Decimal, float, timedelta, Interval)](
        self: Expr[N], other: _TOp[N]
    ) -> Expr[N]: ...
    @overload
    def __rsub__[N: (int, Decimal, float, timedelta, Interval)](
        self: Expr[N | None], other: N
    ) -> Expr[N | None]: ...
    @overload
    def __rsub__[N: (Decimal, float)](self: Expr[N], other: N | int) -> Expr[N]: ...
    @overload
    def __rsub__[N: (Decimal, float)](self: Expr[N | None], other: N | int) -> Expr[N | None]: ...
    @overload
    def __rsub__[N: (Decimal, float)](self: Expr[int], other: N) -> Expr[N]: ...
    @overload
    def __rsub__[N: (Decimal, float)](self: Expr[int | None], other: N) -> Expr[N | None]: ...
    @overload
    def __rsub__(self: Expr[_SumNum], other: int | Decimal) -> Expr[_SumNum]: ...
    def __rsub__(self, other: object) -> Expr[object]:
        return self._wt(_ed.arith(self, "-", other, reverse=True))

    @overload
    def __mul__[N: (int, Decimal, float)](self: Expr[N], other: _TOp[N]) -> Expr[N]: ...
    @overload
    def __mul__[N: (int, Decimal, float)](self: Expr[N], other: _V[N | None]) -> Expr[N | None]: ...
    @overload
    def __mul__[N: (int, Decimal, float)](
        self: Expr[N | None], other: _Op[N]
    ) -> Expr[N | None]: ...
    @overload
    def __mul__[S: (Decimal, float, timedelta, Interval)](
        self: Expr[S], other: _Int
    ) -> Expr[S]: ...
    @overload
    def __mul__[S: (Decimal, float, timedelta, Interval)](
        self: Expr[S], other: _V[int | None]
    ) -> Expr[S | None]: ...
    @overload
    def __mul__[S: (Decimal, float, timedelta, Interval)](
        self: Expr[S | None], other: _IntOpt
    ) -> Expr[S | None]: ...
    @overload
    def __mul__(self: Expr[timedelta], other: float | _V[float]) -> Expr[timedelta]: ...
    @overload
    def __mul__[N: (Decimal, float)](self: Expr[int], other: N | _V[N]) -> Expr[N]: ...
    @overload
    def __mul__[N: (Decimal, float)](self: Expr[int], other: _V[N | None]) -> Expr[N | None]: ...
    @overload
    def __mul__[N: (Decimal, float)](
        self: Expr[int | None], other: N | _V[N]
    ) -> Expr[N | None]: ...
    @overload
    def __mul__(self: Expr[int] | Expr[float], other: _Td) -> Expr[timedelta]: ...
    @overload
    def __mul__(
        self: Expr[int | None] | Expr[float | None], other: _Td
    ) -> Expr[timedelta | None]: ...
    @overload
    def __mul__(self: Expr[int] | Expr[Decimal], other: _V[_SumNum]) -> Expr[_SumNum]: ...
    @overload
    def __mul__(self: Expr[_SumNum], other: _SumRhs) -> Expr[_SumNum]: ...
    def __mul__(self, other: object) -> Expr[object]:
        return self._wt(_ed.arith(self, "*", other))

    @overload
    def __rmul__[N: (int, Decimal, float)](self: Expr[N], other: _TOp[N]) -> Expr[N]: ...
    @overload
    def __rmul__[N: (int, Decimal, float)](self: Expr[N | None], other: N) -> Expr[N | None]: ...
    @overload
    def __rmul__[S: (Decimal, float, timedelta, Interval)](
        self: Expr[S], other: int
    ) -> Expr[S]: ...
    @overload
    def __rmul__[S: (Decimal, float, timedelta, Interval)](
        self: Expr[S | None], other: int
    ) -> Expr[S | None]: ...
    @overload
    def __rmul__(self: Expr[timedelta], other: float) -> Expr[timedelta]: ...
    @overload
    def __rmul__[N: (Decimal, float)](self: Expr[int], other: N) -> Expr[N]: ...
    @overload
    def __rmul__[N: (Decimal, float)](self: Expr[int | None], other: N) -> Expr[N | None]: ...
    @overload
    def __rmul__(self: Expr[_SumNum], other: int | Decimal) -> Expr[_SumNum]: ...
    def __rmul__(self, other: object) -> Expr[object]:
        return self._wt(_ed.arith(self, "*", other, reverse=True))

    @overload
    def __truediv__[N: (int, Decimal, float)](self: Expr[N], other: _TOp[N]) -> Expr[N]: ...
    @overload
    def __truediv__[N: (int, Decimal, float)](
        self: Expr[N], other: _V[N | None]
    ) -> Expr[N | None]: ...
    @overload
    def __truediv__[N: (int, Decimal, float)](
        self: Expr[N | None], other: _Op[N]
    ) -> Expr[N | None]: ...
    @overload
    def __truediv__[S: (Decimal, float, timedelta, Interval)](
        self: Expr[S], other: _Int
    ) -> Expr[S]: ...
    @overload
    def __truediv__[S: (Decimal, float, timedelta, Interval)](
        self: Expr[S], other: _V[int | None]
    ) -> Expr[S | None]: ...
    @overload
    def __truediv__[S: (Decimal, float, timedelta, Interval)](
        self: Expr[S | None], other: _IntOpt
    ) -> Expr[S | None]: ...
    @overload
    def __truediv__(self: Expr[timedelta], other: float | _V[float]) -> Expr[timedelta]: ...
    @overload
    def __truediv__[N: (Decimal, float)](self: Expr[int], other: N | _V[N]) -> Expr[N]: ...
    @overload
    def __truediv__[N: (Decimal, float)](
        self: Expr[int], other: _V[N | None]
    ) -> Expr[N | None]: ...
    @overload
    def __truediv__[N: (Decimal, float)](
        self: Expr[int | None], other: N | _V[N]
    ) -> Expr[N | None]: ...
    @overload
    def __truediv__(self: Expr[int] | Expr[Decimal], other: _V[_SumNum]) -> Expr[_SumNum]: ...
    @overload
    def __truediv__(self: Expr[_SumNum], other: _SumRhs) -> Expr[_SumNum]: ...
    def __truediv__(self, other: object) -> Expr[object]:
        return self._wt(_ed.arith(self, "/", other))

    @overload
    def __rtruediv__[N: (int, Decimal, float)](self: Expr[N], other: _TOp[N]) -> Expr[N]: ...
    @overload
    def __rtruediv__[N: (int, Decimal, float)](
        self: Expr[N | None], other: N
    ) -> Expr[N | None]: ...
    @overload
    def __rtruediv__[N: (Decimal, float)](self: Expr[N], other: N | int) -> Expr[N]: ...
    @overload
    def __rtruediv__[N: (Decimal, float)](
        self: Expr[N | None], other: N | int
    ) -> Expr[N | None]: ...
    @overload
    def __rtruediv__[N: (Decimal, float)](self: Expr[int], other: N) -> Expr[N]: ...
    @overload
    def __rtruediv__[N: (Decimal, float)](self: Expr[int | None], other: N) -> Expr[N | None]: ...
    @overload
    def __rtruediv__(self: Expr[_SumNum], other: int | Decimal) -> Expr[_SumNum]: ...
    def __rtruediv__(self, other: object) -> Expr[object]:
        return self._wt(_ed.arith(self, "/", other, reverse=True))

    @overload
    def __floordiv__[N: (int, float, Decimal)](self: Expr[N], other: _TOp[N]) -> Expr[N]: ...
    @overload
    def __floordiv__[N: (int, float, Decimal)](
        self: Expr[N], other: _V[N | None]
    ) -> Expr[N | None]: ...
    @overload
    def __floordiv__[N: (int, float, Decimal)](
        self: Expr[N | None], other: _Op[N]
    ) -> Expr[N | None]: ...
    @overload
    def __floordiv__[N: (Decimal, float)](self: Expr[N], other: _Int) -> Expr[N]: ...
    @overload
    def __floordiv__[N: (Decimal, float)](
        self: Expr[N], other: _V[int | None]
    ) -> Expr[N | None]: ...
    @overload
    def __floordiv__[N: (Decimal, float)](
        self: Expr[N | None], other: _IntOpt
    ) -> Expr[N | None]: ...
    @overload
    def __floordiv__[N: (Decimal, float)](self: Expr[int], other: N | _V[N]) -> Expr[N]: ...
    @overload
    def __floordiv__[N: (Decimal, float)](
        self: Expr[int], other: _V[N | None]
    ) -> Expr[N | None]: ...
    @overload
    def __floordiv__[N: (Decimal, float)](
        self: Expr[int | None], other: _FDivN[N]
    ) -> Expr[N | None]: ...
    @overload
    def __floordiv__(self: Expr[_SumNum], other: _FDivRhs) -> Expr[_SumNum]: ...
    def __floordiv__(self, other: object) -> Expr[object]:
        return self._wt(_ed.floordiv(self, other))

    @overload
    def __rfloordiv__[N: (int, float, Decimal)](self: Expr[N], other: _TOp[N]) -> Expr[N]: ...
    @overload
    def __rfloordiv__[N: (int, float, Decimal)](
        self: Expr[N | None], other: N
    ) -> Expr[N | None]: ...
    @overload
    def __rfloordiv__[N: (Decimal, float)](self: Expr[N], other: N | int) -> Expr[N]: ...
    @overload
    def __rfloordiv__[N: (Decimal, float)](
        self: Expr[N | None], other: N | int
    ) -> Expr[N | None]: ...
    @overload
    def __rfloordiv__[N: (Decimal, float)](self: Expr[int], other: N) -> Expr[N]: ...
    @overload
    def __rfloordiv__[N: (Decimal, float)](self: Expr[int | None], other: N) -> Expr[N | None]: ...
    @overload
    def __rfloordiv__(self: Expr[_SumNum], other: int | Decimal) -> Expr[_SumNum]: ...
    def __rfloordiv__(self, other: object) -> Expr[object]:
        return self._wt(_ed.floordiv(self, other, reverse=True))

    @overload
    def __mod__[N: (int, float, Decimal)](self: Expr[N], other: _TOp[N]) -> Expr[N]: ...
    @overload
    def __mod__[N: (int, float, Decimal)](self: Expr[N], other: _V[N | None]) -> Expr[N | None]: ...
    @overload
    def __mod__[N: (int, float, Decimal)](
        self: Expr[N | None], other: _Op[N]
    ) -> Expr[N | None]: ...
    @overload
    def __mod__[N: (Decimal, float)](self: Expr[N], other: _Int) -> Expr[N]: ...
    @overload
    def __mod__[N: (Decimal, float)](self: Expr[int], other: N | _V[N]) -> Expr[N]: ...
    def __mod__(self, other: object) -> Expr[object]:
        return self._wt(_ed.mod(self, other))

    @overload
    def __rmod__[N: (int, float, Decimal)](self: Expr[N], other: N) -> Expr[N]: ...
    @overload
    def __rmod__[N: (int, float, Decimal)](self: Expr[N | None], other: N) -> Expr[N | None]: ...
    @overload
    def __rmod__[N: (Decimal, float)](self: Expr[N], other: int) -> Expr[N]: ...
    @overload
    def __rmod__[N: (Decimal, float)](self: Expr[int], other: N) -> Expr[N]: ...
    def __rmod__(self, other: object) -> Expr[object]:
        return self._wt(_ed.mod(self, other, reverse=True))

    def alias(self, name: str) -> AliasedExpr[T]:
        v = _ed.validate_alias(name)
        return AliasedExpr(
            self._node, alias_name=v, pg_type=self._pg_type, slot_binders=self._slot_binders
        )

    def filter(self, predicate: BoolPredicate) -> Expr[T]:
        n, b = _ed.filter_node(self, predicate)
        return self._mk(n, self._pg_type, b)

    def within_group(self, *order_by: _s.OrderSpec | ExprBase) -> Expr[T]:
        n, b = _ed.within_group_node(self, order_by)
        return self._mk(n, self._pg_type, b)

    def over(
        self,
        *,
        partition_by: _eb._PBy = None,
        order_by: _eb._OBy = None,
        frame: _s.WindowFrame | None = None,
    ) -> Expr[T]:
        n, b = _ed.window_for(self, partition_by, order_by, frame)
        return self._mk(n, self._pg_type, b)


class NamedExpr[T](Expr[T], NamedExprBase):
    __slots__ = ("_col_ref", "_name")

    def __init__(
        self,
        node: _a.ExprNode,
        *,
        name: str | None = None,
        col_ref: tuple[str, str] | None = None,
        pg_type: str | None = None,
        slot_binders: _eb._Binders = (),
    ) -> None:
        super().__init__(node, pg_type=pg_type, slot_binders=slot_binders)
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
    ) -> None:
        super().__init__(node, name=alias_name, pg_type=pg_type, slot_binders=slot_binders)

    @property
    def alias_name(self) -> str:
        return self._name

    @property
    def inner(self) -> Expr[T]:
        return Expr(self._node, pg_type=self._pg_type, slot_binders=self._slot_binders)


__all__ = [
    "AliasedExpr",
    "BoolPredicate",
    "Expr",
    "ExprArg",
    "ExprBase",
    "NamedExpr",
    "NamedExprBase",
    "ValueExpr",
    "coerce_bool_predicate",
]
