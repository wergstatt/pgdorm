# Stdlib `datetime` subclasses `date` (overlap) and SQL `__eq__`/`__ne__` return `Expr[bool]`.
from collections.abc import Sequence
from datetime import date, datetime
from datetime import timedelta as _Td
from decimal import Decimal as _D
from typing import Literal, Self, cast, overload

import pgdorm.model._expr_base as _eb
import pgdorm.model._expr_ops as _eo
from pgdorm._pgdorm import RustExpr
from pgdorm.model._expr_base import ExprArg, ExprBase
from pgdorm.model._expr_ops import (
    VE as _VE,
)
from pgdorm.model._expr_ops import (
    OrderSpec,
    ParamRef,
    TypedOperand,
    UntypedParamRef,
    ValueExpr,
)
from pgdorm.model._types import JsonValue, PgValue
from pgdorm.model._window import WindowFrame

type _M[X] = _ExprOpsMixin[X]
type _MOpt[X] = _ExprOpsMixin[X] | _ExprOpsMixin[X | None]
type _NumMixin = _MOpt[_D] | _MOpt[float] | _MOpt[int]
type _TOp[X] = TypedOperand[X]
type _Strs = Sequence[str]
type _JV = JsonValue


class _ExprOpsMixin[T]:
    __slots__ = ()
    __hash__ = None

    # fmt: off
    def _lhs_rust(self) -> RustExpr: raise NotImplementedError  # pragma: no cover
    def _rhs_rust(self, other: T | ValueExpr[T] | UntypedParamRef) -> RustExpr:
        raise NotImplementedError  # pragma: no cover
    def _expr_pg_type(self) -> str | None: raise NotImplementedError  # pragma: no cover
    def _null_cmp_error(self, op: str) -> TypeError: raise NotImplementedError  # pragma: no cover
    # fmt: on

    def _cmp_rhs(self, other: object) -> RustExpr:
        override = _eb._resolve_cmp_rhs_override(self._expr_pg_type(), other)
        if override is not None:
            return override
        # typing-boundary: overloaded operand delegated to subclass _rhs_rust
        return self._rhs_rust(other)  # ty: ignore[invalid-argument-type]

    def _cmp(self, op: _eb.CmpOp, other: object) -> Expr[bool]:
        return Expr(RustExpr.binary(self._lhs_rust(), op, self._cmp_rhs(other)))

    # fmt: off
    @overload
    def __eq__(self: _NumMixin, other: _eo.NumAny) -> Expr[bool]: ...
    @overload
    def __eq__(self, other: TypedOperand[T] | _VE[T | None]) -> Expr[bool]: ...
    def __eq__(self, other: object) -> Expr[bool]:  # ty: ignore[incompatible-method-override]
        if other is None:
            raise self._null_cmp_error("==")
        return self._cmp("=", other)
    @overload
    def __ne__(self: _NumMixin, other: _eo.NumAny) -> Expr[bool]: ...
    @overload
    def __ne__(self, other: TypedOperand[T] | _VE[T | None]) -> Expr[bool]: ...
    def __ne__(self, other: object) -> Expr[bool]:  # ty: ignore[incompatible-method-override]
        if other is None:
            raise self._null_cmp_error("!=")
        return self._cmp("<>", other)
    @overload
    def __lt__(self: _NumMixin, other: _eo.NumAny) -> Expr[bool]: ...
    @overload
    def __lt__(self, other: TypedOperand[T] | _VE[T | None]) -> Expr[bool]: ...
    def __lt__(self, other: object) -> Expr[bool]: return self._cmp("<", other)
    @overload
    def __le__(self: _NumMixin, other: _eo.NumAny) -> Expr[bool]: ...
    @overload
    def __le__(self, other: TypedOperand[T] | _VE[T | None]) -> Expr[bool]: ...
    def __le__(self, other: object) -> Expr[bool]: return self._cmp("<=", other)
    @overload
    def __gt__(self: _NumMixin, other: _eo.NumAny) -> Expr[bool]: ...
    @overload
    def __gt__(self, other: TypedOperand[T] | _VE[T | None]) -> Expr[bool]: ...
    def __gt__(self, other: object) -> Expr[bool]: return self._cmp(">", other)
    @overload
    def __ge__(self: _NumMixin, other: _eo.NumAny) -> Expr[bool]: ...
    @overload
    def __ge__(self, other: TypedOperand[T] | _VE[T | None]) -> Expr[bool]: ...
    def __ge__(self, other: object) -> Expr[bool]: return self._cmp(">=", other)
    def is_null(self) -> Expr[bool]: return Expr(RustExpr.is_null(self._lhs_rust()))
    def is_not_null(self) -> Expr[bool]: return Expr(RustExpr.is_not_null(self._lhs_rust()))
    def is_distinct_from(self, o: _TOp[T]) -> Expr[bool]: return self._cmp("IS DISTINCT FROM", o)
    def is_not_distinct_from(self, o: _TOp[T]) -> Expr[bool]:
        return self._cmp("IS NOT DISTINCT FROM", o)
    def like(self, p: str) -> Expr[bool]: return self._jbin("LIKE", p, "text")
    def not_like(self, p: str) -> Expr[bool]: return self._jbin("NOT LIKE", p, "text")
    def ilike(self, p: str) -> Expr[bool]: return self._jbin("ILIKE", p, "text")
    # fmt: on

    def _arith_expr(self, op: _eb._ArithOp, other: object, *, rev: bool = False) -> ExprBase:
        # typing-boundary: fallback scalar/UntypedParamRef delegated to subclass _rhs_rust
        fb = lambda: self._rhs_rust(other)  # noqa: E731  # ty: ignore[invalid-argument-type]
        rust_expr, res_pg = _eb._build_arith_rust(
            self._lhs_rust(), self._expr_pg_type(), op, other, fb, rev=rev
        )
        return Expr(rust_expr, pg_type=res_pg)

    # fmt: off
    @overload
    def __add__(self, other: TypedOperand[T]) -> Expr[T]: ...
    @overload
    def __add__(self, other: _VE[T | None]) -> Expr[T | None]: ...
    @overload
    def __add__[U](self: _M[U | None], other: _eo.OptOp[U]) -> Expr[U | None]: ...
    @overload
    def __add__[D: (_D, float, date)](self: _M[D], other: _eo.Int) -> Expr[D]: ...
    @overload
    def __add__[D: (_D, float, date)](self: _M[D], o: _VE[int | None]) -> Expr[D | None]: ...
    @overload
    def __add__[D: (_D, float, date)](self: _M[D | None], o: _eo.IntOpt) -> Expr[D | None]: ...
    @overload
    def __add__[N: (_D, float)](self: _M[int], other: _eo.Val[N]) -> Expr[N]: ...
    @overload
    def __add__[N: (_D, float)](self: _M[int], other: _VE[N | None]) -> Expr[N | None]: ...
    @overload
    def __add__[N: (_D, float)](self: _M[int | None], other: _eo.Val[N]) -> Expr[N | None]: ...
    @overload
    def __add__(self: _M[datetime], other: _eo.Td) -> Expr[datetime]: ...
    @overload
    def __add__(self: _M[datetime | None], other: _eo.Td) -> Expr[datetime | None]: ...
    def __add__(self, other: object) -> ExprBase: return self._arith_expr("+", other)
    @overload
    def __sub__(self: _M[datetime], other: _eo.Dt) -> Expr[_Td]: ...
    @overload
    def __sub__(self: _M[datetime | None], other: _eo.Dt) -> Expr[_Td | None]: ...
    @overload
    def __sub__(self: _M[date], other: _eo.Date) -> Expr[int]: ...
    @overload
    def __sub__(self: _M[date | None], other: _eo.Date) -> Expr[int | None]: ...
    @overload
    def __sub__(self, other: TypedOperand[T]) -> Expr[T]: ...
    @overload
    def __sub__(self, other: _VE[T | None]) -> Expr[T | None]: ...
    @overload
    def __sub__[U](self: _M[U | None], other: _eo.OptOp[U]) -> Expr[U | None]: ...
    @overload
    def __sub__[D: (_D, float, date)](self: _M[D], other: _eo.Int) -> Expr[D]: ...
    @overload
    def __sub__[D: (_D, float, date)](self: _M[D], o: _VE[int | None]) -> Expr[D | None]: ...
    @overload
    def __sub__[D: (_D, float, date)](self: _M[D | None], o: _eo.IntOpt) -> Expr[D | None]: ...
    @overload
    def __sub__[N: (_D, float)](self: _M[int], other: _eo.Val[N]) -> Expr[N]: ...
    @overload
    def __sub__[N: (_D, float)](self: _M[int], other: _VE[N | None]) -> Expr[N | None]: ...
    @overload
    def __sub__[N: (_D, float)](self: _M[int | None], other: _eo.Val[N]) -> Expr[N | None]: ...
    @overload
    def __sub__(self: _M[datetime], other: _eo.Td) -> Expr[datetime]: ...
    @overload
    def __sub__(self: _M[datetime | None], other: _eo.Td) -> Expr[datetime | None]: ...
    def __sub__(self, other: object) -> ExprBase: return self._arith_expr("-", other)
    @overload
    def __mul__(self, other: TypedOperand[T]) -> Expr[T]: ...
    @overload
    def __mul__(self, other: _VE[T | None]) -> Expr[T | None]: ...
    @overload
    def __mul__[U](self: _M[U | None], other: _eo.OptOp[U]) -> Expr[U | None]: ...
    @overload
    def __mul__[S: (_D, float, _Td)](self: _M[S], o: _eo.Int) -> Expr[S]: ...
    @overload
    def __mul__[S: (_D, float, _Td)](self: _M[S], o: _VE[int | None]) -> Expr[S | None]: ...
    @overload
    def __mul__[S: (_D, float, _Td)](self: _M[S | None], o: _eo.IntOpt) -> Expr[S | None]: ...
    @overload
    def __mul__(self: _M[_Td], other: float | _VE[float]) -> Expr[_Td]: ...
    @overload
    def __mul__[N: (_D, float)](self: _M[int], other: _eo.Val[N]) -> Expr[N]: ...
    @overload
    def __mul__[N: (_D, float)](self: _M[int], other: _VE[N | None]) -> Expr[N | None]: ...
    @overload
    def __mul__[N: (_D, float)](self: _M[int | None], other: _eo.Val[N]) -> Expr[N | None]: ...
    @overload
    def __mul__(self: _M[int] | _M[float], other: _eo.Td) -> Expr[_Td]: ...
    @overload
    def __mul__(self: _M[int | None] | _M[float | None], o: _eo.Td) -> Expr[_Td | None]: ...
    def __mul__(self, other: object) -> ExprBase: return self._arith_expr("*", other)
    @overload
    def __truediv__(self, other: TypedOperand[T]) -> Expr[T]: ...
    @overload
    def __truediv__(self, other: _VE[T | None]) -> Expr[T | None]: ...
    @overload
    def __truediv__[U](self: _M[U | None], other: _eo.OptOp[U]) -> Expr[U | None]: ...
    @overload
    def __truediv__[S: (_D, float, _Td)](self: _M[S], o: _eo.Int) -> Expr[S]: ...
    @overload
    def __truediv__[S: (_D, float, _Td)](self: _M[S], o: _VE[int | None]) -> Expr[S | None]: ...
    @overload
    def __truediv__[S: (_D, float, _Td)](self: _M[S | None], o: _eo.IntOpt) -> Expr[S | None]: ...
    @overload
    def __truediv__(self: _M[_Td], other: float | _VE[float]) -> Expr[_Td]: ...
    @overload
    def __truediv__[N: (_D, float)](self: _M[int], other: _eo.Val[N]) -> Expr[N]: ...
    @overload
    def __truediv__[N: (_D, float)](self: _M[int], other: _VE[N | None]) -> Expr[N | None]: ...
    @overload
    def __truediv__[N: (_D, float)](self: _M[int | None], o: _eo.Val[N]) -> Expr[N | None]: ...
    def __truediv__(self, other: object) -> ExprBase: return self._arith_expr("/", other)
    @overload
    def __radd__(self, other: TypedOperand[T]) -> Expr[T]: ...
    @overload
    def __radd__[U](self: _M[U | None], other: U) -> Expr[U | None]: ...
    @overload
    def __radd__[N: (_D, float)](self: _M[N], other: N | int) -> Expr[N]: ...
    @overload
    def __radd__[N: (_D, float)](self: _M[N | None], other: N | int) -> Expr[N | None]: ...
    @overload
    def __radd__[N: (_D, float)](self: _M[int], other: N) -> Expr[N]: ...
    @overload
    def __radd__[N: (_D, float)](self: _M[int | None], other: N) -> Expr[N | None]: ...
    def __radd__(self, other: object) -> ExprBase: return self._arith_expr("+", other, rev=True)
    @overload
    def __rsub__(self, other: TypedOperand[T]) -> Expr[T]: ...
    @overload
    def __rsub__[U](self: _M[U | None], other: U) -> Expr[U | None]: ...
    @overload
    def __rsub__[N: (_D, float)](self: _M[N], other: N | int) -> Expr[N]: ...
    @overload
    def __rsub__[N: (_D, float)](self: _M[N | None], other: N | int) -> Expr[N | None]: ...
    @overload
    def __rsub__[N: (_D, float)](self: _M[int], other: N) -> Expr[N]: ...
    @overload
    def __rsub__[N: (_D, float)](self: _M[int | None], other: N) -> Expr[N | None]: ...
    def __rsub__(self, other: object) -> ExprBase: return self._arith_expr("-", other, rev=True)
    @overload
    def __rmul__(self, other: TypedOperand[T]) -> Expr[T]: ...
    @overload
    def __rmul__[U](self: _M[U | None], other: U) -> Expr[U | None]: ...
    @overload
    def __rmul__[S: (_D, float, _Td)](self: _M[S], other: int) -> Expr[S]: ...
    @overload
    def __rmul__[S: (_D, float, _Td)](self: _M[S | None], o: int) -> Expr[S | None]: ...
    @overload
    def __rmul__(self: _M[_Td], other: float) -> Expr[_Td]: ...
    @overload
    def __rmul__[N: (_D, float)](self: _M[int], other: N) -> Expr[N]: ...
    @overload
    def __rmul__[N: (_D, float)](self: _M[int | None], other: N) -> Expr[N | None]: ...
    def __rmul__(self, other: object) -> ExprBase: return self._arith_expr("*", other, rev=True)
    @overload
    def __rtruediv__(self, other: TypedOperand[T]) -> Expr[T]: ...
    @overload
    def __rtruediv__[U](self: _M[U | None], other: U) -> Expr[U | None]: ...
    @overload
    def __rtruediv__[N: (_D, float)](self: _M[N], other: N | int) -> Expr[N]: ...
    @overload
    def __rtruediv__[N: (_D, float)](self: _M[N | None], other: N | int) -> Expr[N | None]: ...
    @overload
    def __rtruediv__[N: (_D, float)](self: _M[int], other: N) -> Expr[N]: ...
    @overload
    def __rtruediv__[N: (_D, float)](self: _M[int | None], other: N) -> Expr[N | None]: ...
    def __rtruediv__(self, other: object) -> ExprBase: return self._arith_expr("/", other, rev=True)
    def _bin(self, op: Literal["%", "||"], other: TypedOperand[T]) -> Expr[T]:
        return Expr(RustExpr.binary(self._lhs_rust(), op, self._rhs_rust(other)),
                    pg_type=self._expr_pg_type())
    def __mod__(self, other: TypedOperand[T]) -> Expr[T]: return self._bin("%", other)
    def concat(self, other: TypedOperand[T]) -> Expr[T]: return self._bin("||", other)
    def _between(self, lo: TypedOperand[T], hi: TypedOperand[T], neg: bool) -> Expr[bool]:
        return Expr(RustExpr.between(self._lhs_rust(), self._rhs_rust(lo), self._rhs_rust(hi), neg))
    def between(self, lo: TypedOperand[T], hi: TypedOperand[T]) -> Expr[bool]:
        return self._between(lo, hi, False)
    def not_between(self, lo: TypedOperand[T], hi: TypedOperand[T]) -> Expr[bool]:
        return self._between(lo, hi, True)
    def _jbin[R](self, op: _eb.JsonOp, val: object, ty: str, out: str | None = None) -> Expr[R]:
        # typing-boundary: JSON/text[] operator rhs is a PgValue scalar or list[str]
        rhs = RustExpr.param(val, ty)  # ty: ignore[invalid-argument-type]
        return Expr(RustExpr.binary(self._lhs_rust(), op, rhs), pg_type=out)
    def _isb(self, v: bool, neg: bool) -> Expr[bool]:
        return Expr(RustExpr.is_bool(self._lhs_rust(), v, neg))
    def is_true(self) -> Expr[bool]: return self._isb(True, False)
    def is_false(self) -> Expr[bool]: return self._isb(False, False)
    def is_not_true(self) -> Expr[bool]: return self._isb(True, True)
    def is_not_false(self) -> Expr[bool]: return self._isb(False, True)
    def _jkey[R](self, op: _eb.JsonOp, k: str | int, out: str) -> Expr[R]:
        return self._jbin(op, k, "int4" if isinstance(k, int) else "text", out)
    def _jarr[R](self, op: _eb.JsonOp, xs: _Strs, out: str | None = None) -> Expr[R]:
        return self._jbin(op, list(xs), "text[]", out)
    def json_get(self, k: str | int) -> Expr[_JV]: return self._jkey("->", k, "jsonb")
    def json_text(self, k: str | int) -> Expr[str | None]: return self._jkey("->>", k, "text")
    def json_path(self, p: _Strs) -> Expr[_JV]: return self._jarr("#>", p, "jsonb")
    def json_has_key(self, key: str) -> Expr[bool]: return self._jbin("?", key, "text")
    def json_path_exists(self, jp: str) -> Expr[bool]: return self._jbin("@?", jp, "text")
    def not_ilike(self, p: str | ValueExpr[str]) -> Expr[bool]: return self._cmp("NOT ILIKE", p)
    def regex(self, p: str | ValueExpr[str]) -> Expr[bool]: return self._cmp("~", p)
    def iregex(self, p: str | ValueExpr[str]) -> Expr[bool]: return self._cmp("~*", p)
    def not_regex(self, p: str | ValueExpr[str]) -> Expr[bool]: return self._cmp("!~", p)
    def not_iregex(self, p: str | ValueExpr[str]) -> Expr[bool]: return self._cmp("!~*", p)
    def contained_by(self, other: ExprArg) -> Expr[bool]: return self._cmp("<@", other)
    def json_path_text(self, *p: str) -> Expr[str | None]: return self._jarr("#>>", p, "text")
    def json_has_any_key(self, ks: _Strs) -> Expr[bool]: return self._jarr("?|", ks)
    def json_has_all_keys(self, ks: _Strs) -> Expr[bool]: return self._jarr("?&", ks)
    def json_delete(self, k: str | int) -> Expr[_JV]: return self._jkey("json_minus", k, "jsonb")
    def json_delete_path(self, p: _Strs) -> Expr[_JV]: return self._jarr("#-", p, "jsonb")
    def ts_match(self, q: str | ValueExpr[str] | ValueExpr[str | None]) -> Expr[bool]:
        return Expr(RustExpr.binary(self._lhs_rust(), "@@", _eb._ts_match_rhs(q)), pg_type="bool")
    def collate(self, collation: str) -> Expr[T]:
        return Expr(RustExpr.collate(self._lhs_rust(), collation), pg_type=self._expr_pg_type())
    def at_time_zone(self, tz: str | Expr[str]) -> Expr[datetime]:
        rhs = tz._rust if isinstance(tz, ExprBase) else RustExpr.param(tz, "text")
        return Expr(RustExpr.at_time_zone(self._lhs_rust(), rhs))
    # fmt: on


class Expr[T = PgValue](ExprBase, _ExprOpsMixin[T], ValueExpr[T]):
    __slots__ = ()

    def _rhs_rust(self, other: TypedOperand[T]) -> RustExpr:
        # typing-boundary: unbounded Expr[T] operand allows TypeDecorator PyT alongside PgValue
        return self._coerce_rhs(cast(ExprArg, other))

    # fmt: off
    @overload
    def cast[R: PgValue](self, pg_type: str, *, returns: type[R]) -> Expr[R]: ...
    @overload
    def cast(self, pg_type: str, *, returns: None = None) -> Expr[PgValue]: ...
    def cast[R: PgValue](self, pg_type: str, *, returns: type[R] | None = None) -> ExprBase:
        _ = returns
        return Expr(RustExpr.cast(self._rust, pg_type), pg_type=pg_type)
    def alias(self, name: str) -> Self:
        return type(self)(self._rust, pg_type=self._pg_type, alias=name,
            col_ref=self._col_ref, tuple_types=self._tuple_types, func=self._func)
    def _with_func(self, spec: _eo._FuncCallSpec) -> Self:
        return type(self)(spec.to_rust(), pg_type=self._pg_type, alias=self._alias, func=spec)
    def filter(self, predicate: Expr[bool]) -> Self:
        return self._with_func(_eb._apply_filter_spec(self._func, predicate))
    def within_group(self, *order_by: OrderSpec | _eo.Orderable) -> Self:
        return self._with_func(_eb._apply_within_group_spec(self._func, order_by))
    def over(self, *, partition_by: Sequence[ExprArg] = (), order_by: Sequence[OrderSpec] = (),
        frame: WindowFrame | None = None) -> Self:
        return self._with_func(_eb._apply_over_spec(self._func, partition_by, order_by, frame))
    def in_any(
        self, values: Sequence[T] | ParamRef[Sequence[T]] | ParamRef[list[T]] | UntypedParamRef
    ) -> Expr[bool]:
        return Expr(_eb._build_in_any_rust(self._cmp_lhs(), self._pg_type, values))
    def __and__(self: Expr[bool], o: Expr[bool]) -> Expr[bool]:
        return Expr(RustExpr.binary(self._rust, "AND", o._rust))
    def __or__(self: Expr[bool], o: Expr[bool]) -> Expr[bool]:
        return Expr(RustExpr.binary(self._rust, "OR", o._rust))
    def __invert__(self: Expr[bool]) -> Expr[bool]: return Expr(RustExpr.not_(self._rust))
    # fmt: on
