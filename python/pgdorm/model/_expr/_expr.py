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
from pgdorm.model._expr import _setting as _s
from pgdorm.model._expr._expr_base import ExprBase, coerce_bool_predicate
from pgdorm.model._expr._pg_markers import CustomType, InfixOp, Interval, JsonValue

type BoolPredicate = Expr[bool] | Expr[bool | None]
type ValueExpr[T] = Expr[T]
type ExprArg[T] = T | Expr[T]
type _C[T] = (
    T | Expr[T] | Expr[T | None] | _s.ParamRef[T] | _s.ParamRef[T | None] | _s.UntypedParamRef
)
type _IS[T] = Sequence[T] | Expr[list[T]] | _s.ParamRef[list[T]] | _s.UntypedParamRef
type _IA = int | Expr[int] | _s.ParamRef[int]
type _IO = int | Expr[int] | Expr[int | None] | _s.ParamRef[int] | _s.ParamRef[int | None]
type _DA = int | Decimal | Expr[int] | Expr[Decimal] | _s.ParamRef[int] | _s.ParamRef[Decimal]
type _FA = float | Expr[int] | Expr[float] | _s.ParamRef[int] | _s.ParamRef[float]
type _TA = (
    timedelta
    | Interval
    | Expr[timedelta]
    | Expr[Interval]
    | _s.ParamRef[timedelta]
    | _s.ParamRef[Interval]
)


class Expr[T](ExprBase):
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
        own = getattr(self, "_slot_binders", ())
        return Expr(node, pg_type=ty, slot_binders=(*own, *extra) if extra else own)

    def _wb(self, pair: _eb._NodeBinders) -> Expr[bool]:
        return self._mk(pair[0], "bool", pair[1])

    def _wt[R](self, triple: _eb._NodeTyBinders) -> Expr[R]:
        return self._mk(triple[0], triple[1], triple[2])

    def _bb(self, op: str, other: object, expected: str | None) -> Expr[bool]:
        return self._wb(_ed.typed_bin(self, op, other, expected))

    __hash__ = object.__hash__

    @overload
    def __eq__[V](self: Expr[V | None], other: _C[V]) -> Expr[bool]: ...
    @overload
    def __eq__(self, other: _C[T]) -> Expr[bool]: ...
    def __eq__(self, other: object) -> Expr[bool]:  # ty: ignore[incompatible-method-override]
        return self._wb(_ed.cmp(self, "=", other))

    _eq_raw = __eq__

    @overload
    def __ne__[V](self: Expr[V | None], other: _C[V]) -> Expr[bool]: ...
    @overload
    def __ne__(self, other: _C[T]) -> Expr[bool]: ...
    def __ne__(self, other: object) -> Expr[bool]:  # ty: ignore[incompatible-method-override]
        return self._wb(_ed.cmp(self, "<>", other))

    def __lt__(self, other: _C[T]) -> Expr[bool]:
        return self._wb(_ed.cmp(self, "<", other))

    def __le__(self, other: _C[T]) -> Expr[bool]:
        return self._wb(_ed.cmp(self, "<=", other))

    def __gt__(self, other: _C[T]) -> Expr[bool]:
        return self._wb(_ed.cmp(self, ">", other))

    def __ge__(self, other: _C[T]) -> Expr[bool]:
        return self._wb(_ed.cmp(self, ">=", other))

    def __and__(self: BoolPredicate, other: BoolPredicate) -> Expr[bool]:  # ty: ignore[incompatible-method-override]
        return self._wb(_ed.bool_op(self, "AND", other))

    def __or__(self: BoolPredicate, other: BoolPredicate) -> Expr[bool]:  # ty: ignore[incompatible-method-override]
        return self._wb(_ed.bool_op(self, "OR", other))

    def __invert__(self: BoolPredicate) -> Expr[bool]:  # ty: ignore[incompatible-method-override]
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

    def is_distinct_from(self, other: object) -> Expr[bool]:
        return self._wb(_ed.is_distinct(self, other, negated=False))

    def is_not_distinct_from(self, other: object) -> Expr[bool]:
        return self._wb(_ed.is_distinct(self, other, negated=True))

    def between(self, low: object, high: object) -> Expr[bool]:
        return self._wb(_ed.between(self, low, high, negated=False))

    def not_between(self, low: object, high: object) -> Expr[bool]:
        return self._wb(_ed.between(self, low, high, negated=True))

    def in_any(self, values: _IS[T]) -> Expr[bool]:
        return self._wb(_ed.in_any(self, values, negated=False))

    def ne_all(self, values: _IS[T]) -> Expr[bool]:
        return self._wb(_ed.in_any(self, values, negated=True))

    def like(self, pattern: object) -> Expr[bool]:
        return self._wb(_ed.like(self, pattern, ilike=False, negated=False))

    def not_like(self, pattern: object) -> Expr[bool]:
        return self._wb(_ed.like(self, pattern, ilike=False, negated=True))

    def ilike(self, pattern: object) -> Expr[bool]:
        return self._wb(_ed.like(self, pattern, ilike=True, negated=False))

    def not_ilike(self, pattern: object) -> Expr[bool]:
        return self._wb(_ed.like(self, pattern, ilike=True, negated=True))

    def regex(self, pattern: object) -> Expr[bool]:
        return self._wb(_ed.regex(self, pattern, op="~", ctx="regex()"))

    def not_regex(self, pattern: object) -> Expr[bool]:
        return self._wb(_ed.regex(self, pattern, op="!~", ctx="not_regex()"))

    def iregex(self, pattern: object) -> Expr[bool]:
        return self._wb(_ed.regex(self, pattern, op="~*", ctx="iregex()"))

    def not_iregex(self, pattern: object) -> Expr[bool]:
        return self._wb(_ed.regex(self, pattern, op="!~*", ctx="not_iregex()"))

    def startswith(self, prefix: str, *, case_sensitive: bool = True) -> Expr[bool]:
        return self._mk(_ed.startswith(self, prefix, case_sensitive), "bool")

    def endswith(self, suffix: str, *, case_sensitive: bool = True) -> Expr[bool]:
        return self._mk(_ed.endswith(self, suffix, case_sensitive), "bool")

    def like_template(self, template: Template) -> Expr[bool]:
        return self._mk(_ed.like_tmpl(self, template, ilike=False), "bool")

    def ilike_template(self, template: Template) -> Expr[bool]:
        return self._mk(_ed.like_tmpl(self, template, ilike=True), "bool")

    def concat(self, other: object) -> Expr[str]:
        n, b = _ed.typed_bin(self, "||", other, "text")
        return self._mk(n, "text", b)

    def collate(self, collation: str) -> Expr[str]:
        return self._mk(_ed.collate(self, collation), self._pg_type)

    def at_time_zone(self, tz: object) -> Expr[datetime]:
        return self._wt(_ed.at_tz(self, tz))

    def contains(self, other: object, *, case_sensitive: bool = True) -> Expr[bool]:
        return self._wb(_ed.contains(self, other, case_sensitive=case_sensitive))

    def contained_by(self, other: object) -> Expr[bool]:
        return self._wb(_ed.contained_by(self, other))

    def overlaps(self, other: object) -> Expr[bool]:
        return self._wb(_ed.overlaps(self, other))

    def array_append(self, elem: object) -> Expr[list[object]]:
        return self._wt(_ed.arr_mut(self, "array_append", elem))

    def array_prepend(self, elem: object) -> Expr[list[object]]:
        return self._wt(_ed.arr_mut(self, "array_prepend", elem))

    def array_cat(self, other: object) -> Expr[list[object]]:
        return self._wt(_ed.arr_mut(self, "array_cat", other))

    def array_remove(self, elem: object) -> Expr[list[object]]:
        return self._wt(_ed.arr_mut(self, "array_remove", elem))

    def array_replace(self, old: object, new: object) -> Expr[list[object]]:
        return self._wt(_ed.arr_mut(self, "array_replace", old, new))

    def json_get(self, key: object) -> Expr[JsonValue]:
        n, b = _ed.json_key(self, "->", key)
        return self._mk(n, "jsonb", b)

    def json_text(self, key: object) -> Expr[str | None]:
        n, b = _ed.json_key(self, "->>", key)
        return self._mk(n, "text", b)

    def json_contains(self, value: object) -> Expr[bool]:
        return self._bb("@>", value, "jsonb")

    def json_has_key(self, key: object) -> Expr[bool]:
        return self._wb(_ed.json_has_key(self, key))

    def json_has_any_key(self, keys: Sequence[str] | object) -> Expr[bool]:
        return self._wb(_ed.json_keys(self, "?|", keys))

    def json_has_all_keys(self, keys: Sequence[str] | object) -> Expr[bool]:
        return self._wb(_ed.json_keys(self, "?&", keys))

    def ts_match(self, query: object) -> Expr[bool]:
        return self._bb("@@", query, "tsquery")

    def ltree_ancestor_of(self, other: object) -> Expr[bool]:
        return self._bb("@>", other, "custom:ltree")

    def ltree_descendant_of(self, other: object) -> Expr[bool]:
        return self._bb("<@", other, "custom:ltree")

    def ltree_match(self, pattern: object) -> Expr[bool]:
        return self._bb("~", pattern, "custom:lquery")

    def ltree_concat(self, other: object) -> Expr[str]:
        n, b = _ed.typed_bin(self, "||", other, "custom:ltree")
        return self._mk(n, "custom:ltree", b)

    def inet_contained_by(self, other: object) -> Expr[bool]:
        return self._bb("<<", other, "cidr")

    def inet_contained_by_or_eq(self, other: object) -> Expr[bool]:
        return self._bb("<<=", other, "cidr")

    def inet_contains(self, other: object) -> Expr[bool]:
        return self._bb(">>", other, "inet")

    def inet_contains_or_eq(self, other: object) -> Expr[bool]:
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

    def __neg__(self) -> Expr[T]:
        return self._mk(_a.UnaryOpNode(op="-", operand=self._as_expr_node()), self._pg_type)

    @overload
    def __add__(self: Expr[int], other: _IA) -> Expr[int]: ...
    @overload
    def __add__(self: Expr[int | None], other: _IO) -> Expr[int | None]: ...
    @overload
    def __add__(self: Expr[Decimal], other: _DA) -> Expr[Decimal]: ...
    @overload
    def __add__(self: Expr[float], other: _FA) -> Expr[float]: ...
    @overload
    def __add__[D: (datetime, timedelta, Interval)](self: Expr[D], other: _TA) -> Expr[D]: ...
    @overload
    def __add__(self: Expr[date], other: _IA | _TA) -> Expr[date]: ...
    def __add__(self, other: object) -> Expr[object]:
        return self._wt(_ed.arith(self, "+", other))

    def __radd__(self, other: object) -> Expr[object]:
        return self._wt(_ed.arith(self, "+", other, reverse=True))

    @overload
    def __sub__[N: (int, Decimal, float)](self: Expr[N], other: N | Expr[N]) -> Expr[N]: ...
    @overload
    def __sub__(self, other: object) -> Expr[object]: ...
    def __sub__(self, other: object) -> Expr[object]:
        return self._wt(_ed.arith(self, "-", other))

    def __rsub__(self, other: object) -> Expr[object]:
        return self._wt(_ed.arith(self, "-", other, reverse=True))

    @overload
    def __mul__[N: (int, Decimal, float)](self: Expr[N], other: N | Expr[N]) -> Expr[N]: ...
    @overload
    def __mul__(self, other: object) -> Expr[object]: ...
    def __mul__(self, other: object) -> Expr[object]:
        return self._wt(_ed.arith(self, "*", other))

    def __rmul__(self, other: object) -> Expr[object]:
        return self._wt(_ed.arith(self, "*", other, reverse=True))

    def __truediv__(self, other: object) -> Expr[object]:
        return self._wt(_ed.arith(self, "/", other))

    def __rtruediv__(self, other: object) -> Expr[object]:
        return self._wt(_ed.arith(self, "/", other, reverse=True))

    @overload
    def __floordiv__(self: Expr[int], other: _IA) -> Expr[int]: ...
    @overload
    def __floordiv__(self: Expr[int], other: Expr[int | None]) -> Expr[int | None]: ...
    @overload
    def __floordiv__(self: Expr[int | None], other: _IO) -> Expr[int | None]: ...
    @overload
    def __floordiv__(self: Expr[Decimal], other: _DA) -> Expr[Decimal]: ...
    @overload
    def __floordiv__(self: Expr[Decimal | None], other: _DA) -> Expr[Decimal | None]: ...
    @overload
    def __floordiv__(self: Expr[float], other: _FA) -> Expr[float]: ...
    @overload
    def __floordiv__(self: Expr[float | None], other: _FA) -> Expr[float | None]: ...
    @overload
    def __floordiv__(
        self: Expr[int | Decimal | None], other: _IA
    ) -> Expr[int | Decimal | None]: ...
    @overload
    def __floordiv__[N: (Decimal, float)](self: Expr[int], other: N | Expr[N]) -> Expr[N]: ...
    def __floordiv__(self, other: object) -> Expr[object]:
        return self._wt(_ed.floordiv(self, other))

    @overload
    def __rfloordiv__(self: Expr[int], other: int) -> Expr[int]: ...
    @overload
    def __rfloordiv__(self: Expr[int | None], other: int) -> Expr[int | None]: ...
    @overload
    def __rfloordiv__(
        self: Expr[int | Decimal | None], other: int
    ) -> Expr[int | Decimal | None]: ...
    @overload
    def __rfloordiv__(self: Expr[int] | Expr[Decimal], other: Decimal) -> Expr[Decimal]: ...
    @overload
    def __rfloordiv__(self: Expr[int] | Expr[float], other: float) -> Expr[float]: ...
    def __rfloordiv__(self, other: object) -> Expr[object]:
        return self._wt(_ed.floordiv(self, other, reverse=True))

    @overload
    def __mod__(self: Expr[int], other: _IA) -> Expr[int]: ...
    @overload
    def __mod__(self: Expr[Decimal], other: _DA) -> Expr[Decimal]: ...
    @overload
    def __mod__(self: Expr[float], other: _FA) -> Expr[float]: ...
    def __mod__(self, other: object) -> Expr[object]:
        return self._wt(_ed.mod(self, other))

    @overload
    def __rmod__(self: Expr[int], other: int) -> Expr[int]: ...
    @overload
    def __rmod__(self: Expr[Decimal], other: int | Decimal) -> Expr[Decimal]: ...
    @overload
    def __rmod__(self: Expr[float], other: float) -> Expr[float]: ...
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
        return self._mk(_ed.window_for(self, partition_by, order_by, frame), self._pg_type)


class NamedExpr[T](Expr[T]):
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
        self._col_ref = col_ref
        self._name = _ed.resolve_named_name(node, name, col_ref)

    @property
    def name(self) -> str:
        return self._name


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
    "ValueExpr",
    "coerce_bool_predicate",
]
