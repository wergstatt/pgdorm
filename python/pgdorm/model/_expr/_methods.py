"""Typed SQL operator mixin, `Expr`, and named/aliased expression subclasses."""

from collections.abc import Callable, Sequence
from datetime import date, datetime
from datetime import timedelta as _td
from decimal import Decimal as _Dc
from string.templatelib import Template
from typing import Literal, Protocol, Self, TypeForm, overload

import pgdorm.model._expr._core as _c
import pgdorm.model._expr._expr_build as _eb
import pgdorm.model._expr._expr_ops as _eo
import pgdorm.model._expr._methods_array as _ma
import pgdorm.model._expr._templates as _tpl
from pgdorm._pgdorm import RustExpr
from pgdorm.model._expr._expr_ops import VE as _VE
from pgdorm.model._expr._types import CustomType
from pgdorm.model._expr._types_custom import InfixOp, PgValue, TypeFormLike

# fmt: off
_fd, _md, _lmp = _eb.build_floordiv_parts, _eb.build_mod_parts, _eb.build_like_match_parts
_btw, _ba, _atz = _eb.build_between_parts, _ma.build_array_mut_parts, _eb.build_at_tz_parts
type _RE = RustExpr
type _S = str | None
type _M[X] = _ExprOpsMixin[X]
type _MOpt[X] = _ExprOpsMixin[X] | _ExprOpsMixin[X | None]
type _NumMixin = _MOpt[_Dc] | _MOpt[float] | _MOpt[int]
type _TOp[X] = _eo.TypedOperand[X]
type _Op[X] = _eo.OptOp[X]
type _A = _c.ExprArg
type _E[X] = Expr[X]
type _EOpt[X] = Expr[X] | Expr[X | None]
type _L[X] = list[X]
type _LN[X] = list[X] | None
type _EB = Expr[bool]
type _JK = _eo.JsonKey
type _Rec = Callable[[_S], _RE]
class _CarrierFn(Protocol):
    def __call__[R](
        self, r: _RE, s: tuple[object, ...], rec: _Rec, b: _eb.SlotBinders, ty: _S, /
    ) -> _E[R]: ...
_carrier: list[_CarrierFn] = []
_register_carrier_builder = _carrier.append
class _ExprOpsMixin[T]:
    __slots__ = ()
    __hash__ = None
    def _expr_value_type(self) -> T: raise NotImplementedError  # pragma: no cover
    def _lhs_rust(self) -> RustExpr: raise NotImplementedError  # pragma: no cover
    def _to_rust_value(self) -> RustExpr: raise NotImplementedError  # pragma: no cover
    def _rhs_rust(self, other: _TOp[T]) -> RustExpr: raise NotImplementedError  # pragma: no cover
    def _expr_pg_type(self) -> str | None: raise NotImplementedError  # pragma: no cover
    def _null_cmp_error(self, op: str) -> TypeError: raise NotImplementedError  # pragma: no cover
    def _cmp(self, op: _c.CmpOp, o: object) -> _EB: return _w(*_eb.build_cmp_parts(self, op, o))
    def _nn(self, op: _c.CmpOp, o: object) -> _EB: return _w(*_eb.build_nn_cmp_parts(self, op, o))
    def _nc(self, op: Literal["=", "<>"], o: object) -> _EB:
        return _w(*_eb.build_null_cmp_parts(self, op, o))
    @overload
    def __eq__(self: _NumMixin, other: _eo.NumAny) -> _EB: ...
    @overload
    def __eq__(self, other: _TOp[T] | _VE[T | None]) -> _EB: ...
    def __eq__(self, o: object) -> _EB: return self._nc("=", o)  # ty: ignore[incompatible-method-override]
    @overload
    def __ne__(self: _NumMixin, other: _eo.NumAny) -> _EB: ...
    @overload
    def __ne__(self, other: _TOp[T] | _VE[T | None]) -> _EB: ...
    def __ne__(self, o: object) -> _EB: return self._nc("<>", o)  # ty: ignore[incompatible-method-override]
    @overload
    def __lt__(self: _NumMixin, other: _eo.NumAny) -> _EB: ...
    @overload
    def __lt__(self, other: _TOp[T] | _VE[T | None]) -> _EB: ...
    def __lt__(self, other: object) -> _EB: return self._nn("<", other)
    @overload
    def __le__(self: _NumMixin, other: _eo.NumAny) -> _EB: ...
    @overload
    def __le__(self, other: _TOp[T] | _VE[T | None]) -> _EB: ...
    def __le__(self, other: object) -> _EB: return self._nn("<=", other)
    @overload
    def __gt__(self: _NumMixin, other: _eo.NumAny) -> _EB: ...
    @overload
    def __gt__(self, other: _TOp[T] | _VE[T | None]) -> _EB: ...
    def __gt__(self, other: object) -> _EB: return self._nn(">", other)
    @overload
    def __ge__(self: _NumMixin, other: _eo.NumAny) -> _EB: ...
    @overload
    def __ge__(self, other: _TOp[T] | _VE[T | None]) -> _EB: ...
    def __ge__(self, other: object) -> _EB: return self._nn(">=", other)
    def is_null(self) -> _EB: return _un(RustExpr.is_null, self, self._lhs_rust())
    def is_not_null(self) -> _EB: return _un(RustExpr.is_not_null, self, self._lhs_rust())
    def is_distinct_from(self, o: _TOp[T]) -> _EB: return self._cmp("IS DISTINCT FROM", o)
    def is_not_distinct_from(self, o: _TOp[T]) -> _EB: return self._cmp("IS NOT DISTINCT FROM", o)
    def like(self, p: str | _VE[str]) -> _EB: return self._nn("LIKE", p)
    def not_like(self, p: str | _VE[str]) -> _EB: return self._nn("NOT LIKE", p)
    def ilike(self, p: str | _VE[str]) -> _EB: return self._nn("ILIKE", p)
    def _rhs_fn(self, o: object) -> Callable[[], RustExpr]:
        # typing-boundary: fallback scalar/UntypedParamRef delegated to subclass _rhs_rust
        return lambda: self._rhs_rust(o)  # ty: ignore[invalid-argument-type]
    def _arith_expr(self, op: _c._ArithOp, o: object, *, rev: bool = False) -> _c.ExprBase:
        return _w(*_eb.build_arith_parts(self, op, o, rev=rev))
    def _div_mod(self, fn: Callable[..., _eb.ExprParts], o: object, rev: bool) -> _c.ExprBase:
        return _w(*fn(self, o, rev=rev))
    @overload
    def __add__(self, other: _TOp[T]) -> Expr[T]: ...
    @overload
    def __add__(self, other: _VE[T | None]) -> Expr[T | None]: ...
    @overload
    def __add__[U](self: _M[U | None], other: _eo.OptOp[U]) -> Expr[U | None]: ...
    @overload
    def __add__[D: (_Dc, float, date)](self: _M[D], other: _eo.Int) -> Expr[D]: ...
    @overload
    def __add__[D: (_Dc, float, date)](self: _M[D], o: _VE[int | None]) -> Expr[D | None]: ...
    @overload
    def __add__[D: (_Dc, float, date)](self: _M[D | None], o: _eo.IntOpt) -> Expr[D | None]: ...
    @overload
    def __add__[N: (_Dc, float)](self: _M[int], other: _eo.Val[N]) -> Expr[N]: ...
    @overload
    def __add__[N: (_Dc, float)](self: _M[int], other: _VE[N | None]) -> Expr[N | None]: ...
    @overload
    def __add__[N: (_Dc, float)](self: _M[int | None], other: _eo.Val[N]) -> Expr[N | None]: ...
    @overload
    def __add__(self: _M[datetime], other: _eo.Td) -> Expr[datetime]: ...
    @overload
    def __add__(self: _M[datetime | None], other: _eo.Td) -> Expr[datetime | None]: ...
    def __add__(self, other: object) -> _c.ExprBase: return self._arith_expr("+", other)
    @overload
    def __sub__(self: _M[datetime], other: _eo.Dt) -> Expr[_td]: ...
    @overload
    def __sub__(self: _M[datetime | None], other: _eo.Dt) -> Expr[_td | None]: ...
    @overload
    def __sub__(self: _M[date], other: _eo.Date) -> Expr[int]: ...
    @overload
    def __sub__(self: _M[date | None], other: _eo.Date) -> Expr[int | None]: ...
    @overload
    def __sub__(self, other: _TOp[T]) -> Expr[T]: ...
    @overload
    def __sub__(self, other: _VE[T | None]) -> Expr[T | None]: ...
    @overload
    def __sub__[U](self: _M[U | None], other: _eo.OptOp[U]) -> Expr[U | None]: ...
    @overload
    def __sub__[D: (_Dc, float, date)](self: _M[D], other: _eo.Int) -> Expr[D]: ...
    @overload
    def __sub__[D: (_Dc, float, date)](self: _M[D], o: _VE[int | None]) -> Expr[D | None]: ...
    @overload
    def __sub__[D: (_Dc, float, date)](self: _M[D | None], o: _eo.IntOpt) -> Expr[D | None]: ...
    @overload
    def __sub__[N: (_Dc, float)](self: _M[int], other: _eo.Val[N]) -> Expr[N]: ...
    @overload
    def __sub__[N: (_Dc, float)](self: _M[int], other: _VE[N | None]) -> Expr[N | None]: ...
    @overload
    def __sub__[N: (_Dc, float)](self: _M[int | None], other: _eo.Val[N]) -> Expr[N | None]: ...
    @overload
    def __sub__(self: _M[datetime], other: _eo.Td) -> Expr[datetime]: ...
    @overload
    def __sub__(self: _M[datetime | None], other: _eo.Td) -> Expr[datetime | None]: ...
    def __sub__(self, other: object) -> _c.ExprBase: return self._arith_expr("-", other)
    @overload
    def __mul__(self, other: _TOp[T]) -> Expr[T]: ...
    @overload
    def __mul__(self, other: _VE[T | None]) -> Expr[T | None]: ...
    @overload
    def __mul__[U](self: _M[U | None], other: _eo.OptOp[U]) -> Expr[U | None]: ...
    @overload
    def __mul__[S: (_Dc, float, _td)](self: _M[S], o: _eo.Int) -> Expr[S]: ...
    @overload
    def __mul__[S: (_Dc, float, _td)](self: _M[S], o: _VE[int | None]) -> Expr[S | None]: ...
    @overload
    def __mul__[S: (_Dc, float, _td)](self: _M[S | None], o: _eo.IntOpt) -> Expr[S | None]: ...
    @overload
    def __mul__(self: _M[_td], other: float | _VE[float]) -> Expr[_td]: ...
    @overload
    def __mul__[N: (_Dc, float)](self: _M[int], other: _eo.Val[N]) -> Expr[N]: ...
    @overload
    def __mul__[N: (_Dc, float)](self: _M[int], other: _VE[N | None]) -> Expr[N | None]: ...
    @overload
    def __mul__[N: (_Dc, float)](self: _M[int | None], other: _eo.Val[N]) -> Expr[N | None]: ...
    @overload
    def __mul__(self: _M[int] | _M[float], other: _eo.Td) -> Expr[_td]: ...
    @overload
    def __mul__(self: _M[int | None] | _M[float | None], o: _eo.Td) -> Expr[_td | None]: ...
    def __mul__(self, other: object) -> _c.ExprBase: return self._arith_expr("*", other)
    @overload
    def __truediv__(self, other: _TOp[T]) -> Expr[T]: ...
    @overload
    def __truediv__(self, other: _VE[T | None]) -> Expr[T | None]: ...
    @overload
    def __truediv__[U](self: _M[U | None], other: _eo.OptOp[U]) -> Expr[U | None]: ...
    @overload
    def __truediv__[S: (_Dc, float, _td)](self: _M[S], o: _eo.Int) -> Expr[S]: ...
    @overload
    def __truediv__[S: (_Dc, float, _td)](self: _M[S], o: _VE[int | None]) -> Expr[S | None]: ...
    @overload
    def __truediv__[S: (_Dc, float, _td)](self: _M[S | None], o: _eo.IntOpt) -> Expr[S | None]: ...
    @overload
    def __truediv__(self: _M[_td], other: float | _VE[float]) -> Expr[_td]: ...
    @overload
    def __truediv__[N: (_Dc, float)](self: _M[int], other: _eo.Val[N]) -> Expr[N]: ...
    @overload
    def __truediv__[N: (_Dc, float)](self: _M[int], other: _VE[N | None]) -> Expr[N | None]: ...
    @overload
    def __truediv__[N: (_Dc, float)](self: _M[int | None], o: _eo.Val[N]) -> Expr[N | None]: ...
    def __truediv__(self, other: object) -> _c.ExprBase: return self._arith_expr("/", other)
    @overload
    def __radd__(self, other: _TOp[T]) -> Expr[T]: ...
    @overload
    def __radd__[U](self: _M[U | None], other: U) -> Expr[U | None]: ...
    @overload
    def __radd__[N: (_Dc, float)](self: _M[N], other: N | int) -> Expr[N]: ...
    @overload
    def __radd__[N: (_Dc, float)](self: _M[N | None], other: N | int) -> Expr[N | None]: ...
    @overload
    def __radd__[N: (_Dc, float)](self: _M[int], other: N) -> Expr[N]: ...
    @overload
    def __radd__[N: (_Dc, float)](self: _M[int | None], other: N) -> Expr[N | None]: ...
    def __radd__(self, other: object) -> _c.ExprBase: return self._arith_expr("+", other, rev=True)
    @overload
    def __rsub__(self, other: _TOp[T]) -> Expr[T]: ...
    @overload
    def __rsub__[U](self: _M[U | None], other: U) -> Expr[U | None]: ...
    @overload
    def __rsub__[N: (_Dc, float)](self: _M[N], other: N | int) -> Expr[N]: ...
    @overload
    def __rsub__[N: (_Dc, float)](self: _M[N | None], other: N | int) -> Expr[N | None]: ...
    @overload
    def __rsub__[N: (_Dc, float)](self: _M[int], other: N) -> Expr[N]: ...
    @overload
    def __rsub__[N: (_Dc, float)](self: _M[int | None], other: N) -> Expr[N | None]: ...
    def __rsub__(self, other: object) -> _c.ExprBase: return self._arith_expr("-", other, rev=True)
    @overload
    def __rmul__(self, other: _TOp[T]) -> Expr[T]: ...
    @overload
    def __rmul__[U](self: _M[U | None], other: U) -> Expr[U | None]: ...
    @overload
    def __rmul__[S: (_Dc, float, _td)](self: _M[S], other: int) -> Expr[S]: ...
    @overload
    def __rmul__[S: (_Dc, float, _td)](self: _M[S | None], o: int) -> Expr[S | None]: ...
    @overload
    def __rmul__(self: _M[_td], other: float) -> Expr[_td]: ...
    @overload
    def __rmul__[N: (_Dc, float)](self: _M[int], other: N) -> Expr[N]: ...
    @overload
    def __rmul__[N: (_Dc, float)](self: _M[int | None], other: N) -> Expr[N | None]: ...
    def __rmul__(self, other: object) -> _c.ExprBase: return self._arith_expr("*", other, rev=True)
    @overload
    def __rtruediv__(self, other: _TOp[T]) -> Expr[T]: ...
    @overload
    def __rtruediv__[U](self: _M[U | None], other: U) -> Expr[U | None]: ...
    @overload
    def __rtruediv__[N: (_Dc, float)](self: _M[N], other: N | int) -> Expr[N]: ...
    @overload
    def __rtruediv__[N: (_Dc, float)](self: _M[N | None], other: N | int) -> Expr[N | None]: ...
    @overload
    def __rtruediv__[N: (_Dc, float)](self: _M[int], other: N) -> Expr[N]: ...
    @overload
    def __rtruediv__[N: (_Dc, float)](self: _M[int | None], other: N) -> Expr[N | None]: ...
    def __rtruediv__(self, o: object) -> _c.ExprBase: return self._arith_expr("/", o, rev=True)
    @overload
    def __floordiv__[N: (int, float, _Dc)](self: _M[N], other: _TOp[N]) -> Expr[N]: ...
    @overload
    def __floordiv__[N: (int, float, _Dc)](self: _M[N], o: _VE[N | None]) -> Expr[N | None]: ...
    @overload
    def __floordiv__[N: (int, float, _Dc)](self: _M[N | None], o: _Op[N]) -> Expr[N | None]: ...
    @overload
    def __floordiv__[N: (_Dc, float)](self: _M[N], other: _eo.Int) -> Expr[N]: ...
    @overload
    def __floordiv__[N: (_Dc, float)](self: _M[N], other: _VE[int | None]) -> Expr[N | None]: ...
    @overload
    def __floordiv__[N: (_Dc, float)](self: _M[N | None], o: _eo.IntOpt) -> Expr[N | None]: ...
    @overload
    def __floordiv__[N: (_Dc, float)](self: _M[int], other: _eo.Val[N]) -> Expr[N]: ...
    @overload
    def __floordiv__[N: (_Dc, float)](self: _M[int], other: _VE[N | None]) -> Expr[N | None]: ...
    @overload
    def __floordiv__[N: (_Dc, float)](self: _M[int | None], o: _eo.FDivN[N]) -> Expr[N | None]: ...
    @overload
    def __floordiv__(self: _M[int | _Dc | None], o: _eo.FDivRhs) -> Expr[int | _Dc | None]: ...
    def __floordiv__(self, other: object) -> _c.ExprBase: return self._div_mod(_fd, other, False)
    @overload
    def __rfloordiv__[N: (int, float, _Dc)](self: _M[N], other: _TOp[N]) -> Expr[N]: ...
    @overload
    def __rfloordiv__[N: (int, float, _Dc)](self: _M[N | None], other: N) -> Expr[N | None]: ...
    @overload
    def __rfloordiv__[N: (_Dc, float)](self: _M[N], other: N | int) -> Expr[N]: ...
    @overload
    def __rfloordiv__[N: (_Dc, float)](self: _M[N | None], other: N | int) -> Expr[N | None]: ...
    @overload
    def __rfloordiv__[N: (_Dc, float)](self: _M[int], other: N) -> Expr[N]: ...
    @overload
    def __rfloordiv__[N: (_Dc, float)](self: _M[int | None], other: N) -> Expr[N | None]: ...
    @overload
    def __rfloordiv__(self: _M[int | _Dc | None], o: int | _Dc) -> Expr[int | _Dc | None]: ...
    def __rfloordiv__(self, o: object) -> _c.ExprBase: return self._div_mod(_fd, o, True)
    @overload
    def __mod__[N: (int, float, _Dc)](self: _M[N], other: _TOp[N]) -> Expr[N]: ...
    @overload
    def __mod__[N: (int, float, _Dc)](self: _M[N], o: _VE[N | None]) -> Expr[N | None]: ...
    @overload
    def __mod__[N: (int, float, _Dc)](self: _M[N | None], o: _Op[N]) -> Expr[N | None]: ...
    @overload
    def __mod__[N: (_Dc, float)](self: _M[N], o: _eo.Int) -> Expr[N]: ...
    @overload
    def __mod__[N: (_Dc, float)](self: _M[int], o: _eo.Val[N]) -> Expr[N]: ...
    def __mod__(self, other: object) -> _c.ExprBase: return self._div_mod(_md, other, False)
    @overload
    def __rmod__[N: (int, float, _Dc)](self: _M[N], other: N) -> Expr[N]: ...
    @overload
    def __rmod__[N: (int, float, _Dc)](self: _M[N | None], other: N) -> Expr[N | None]: ...
    @overload
    def __rmod__[N: (_Dc, float)](self: _M[N], other: int) -> Expr[N]: ...
    @overload
    def __rmod__[N: (_Dc, float)](self: _M[int], other: N) -> Expr[N]: ...
    def __rmod__(self, o: object) -> _c.ExprBase: return self._div_mod(_md, o, True)
    def concat(self, other: _TOp[T]) -> _E[T]:
        r = self._rhs_rust(other)
        return _bin("||", self, self._lhs_rust(), other, r, self._expr_pg_type())
    def between(self, lo: _TOp[T], hi: _TOp[T]) -> _EB: return _w(*_btw(self, lo, hi, neg=False))
    def not_between(self, lo: _TOp[T], hi: _TOp[T]) -> _EB: return _w(*_btw(self, lo, hi, neg=True))
    def _isb(self, v: bool, neg: bool) -> _EB:
        return _un(lambda r: RustExpr.is_bool(r, v, neg), self, self._lhs_rust())
    def is_true(self) -> _EB: return self._isb(True, False)
    def is_false(self) -> _EB: return self._isb(False, False)
    def is_not_true(self) -> _EB: return self._isb(True, True)
    def is_not_false(self) -> _EB: return self._isb(False, True)
    def not_ilike(self, p: str | _VE[str]) -> _EB: return self._nn("NOT ILIKE", p)
    def regex(self, p: str | _VE[str]) -> _EB: return self._nn("~", p)
    def iregex(self, p: str | _VE[str]) -> _EB: return self._nn("~*", p)
    def not_regex(self, p: str | _VE[str]) -> _EB: return self._nn("!~", p)
    def not_iregex(self, p: str | _VE[str]) -> _EB: return self._nn("!~*", p)
    def _lm(self, v: object, p: str, s: str, cs: bool, m: str) -> _EB:
        return _w(*_lmp(self, v, prefix=p, suffix=s, case_sensitive=cs, method=m))
    def startswith(self: _MOpt[str], prefix: str, *, case_sensitive: bool = True) -> _EB:
        return self._lm(prefix, "", "%", case_sensitive, "startswith")
    def endswith(self: _MOpt[str], suffix: str, *, case_sensitive: bool = True) -> _EB:
        return self._lm(suffix, "%", "", case_sensitive, "endswith")
    def like_template(self: _MOpt[str], template: Template) -> _EB:
        return _w(*_tpl.build_like_template_parts(self, template, True))
    def ilike_template(self: _MOpt[str], template: Template) -> _EB:
        return _w(*_tpl.build_like_template_parts(self, template, False))
    def overlaps(self, other: _TOp[T]) -> _EB:
        return _bin("&&", self, self._lhs_rust(), other, self._rhs_rust(other))
    def _arr[R](self, fn: _ma.ArrayMutFunc, *ops: object) -> _E[R]: return _w(*_ba(fn, self, *ops))
    def array_append[E](self: _MOpt[_L[E]], elem: _TOp[E]) -> _E[_L[E]]:
        return self._arr("array_append", elem)
    def array_prepend[E](self: _MOpt[_L[E]], elem: _TOp[E]) -> _E[_L[E]]:
        return self._arr("array_prepend", elem)
    @overload
    def array_cat[E](self: _M[_L[E]], other: _Op[_L[E]]) -> _E[_L[E]]: ...
    @overload
    def array_cat[E](self: _M[_LN[E]], other: _TOp[_L[E]]) -> _E[_L[E]]: ...
    @overload
    def array_cat[E](self: _M[_LN[E]], other: _VE[_LN[E]]) -> _E[_LN[E]]: ...
    def array_cat[E](self: _MOpt[_L[E]], other: _Op[_L[E]]) -> _EOpt[_L[E]]:
        return self._arr("array_cat", other)
    @overload
    def array_remove[E](self: _M[_L[E]], elem: _TOp[E]) -> _E[_L[E]]: ...
    @overload
    def array_remove[E](self: _M[_LN[E]], elem: _TOp[E]) -> _E[_LN[E]]: ...
    def array_remove[E](self: _MOpt[_L[E]], elem: _TOp[E]) -> _EOpt[_L[E]]:
        return self._arr("array_remove", elem)
    @overload
    def array_replace[E](self: _M[_L[E]], old: _TOp[E], new: _TOp[E]) -> _E[_L[E]]: ...
    @overload
    def array_replace[E](self: _M[_LN[E]], old: _TOp[E], new: _TOp[E]) -> _E[_LN[E]]: ...
    def array_replace[E](self: _MOpt[_L[E]], old: _TOp[E], new: _TOp[E]) -> _EOpt[_L[E]]:
        return self._arr("array_replace", old, new)
    @overload
    def contains(self: _MOpt[str], other: str, *, case_sensitive: bool = True) -> _EB: ...
    @overload
    def contains(self, other: _A) -> _EB: ...
    def contains(self, other: _A, *, case_sensitive: bool | None = None) -> _EB:
        return _w(*_eb.build_contains_parts(self, other, case_sensitive=case_sensitive))
    def contained_by(self, other: _A) -> _EB: return _w(*_eb.build_contained_by_parts(self, other))
    def inet_contained_by(self, other: _A) -> _EB: return self._cmp("<<", other)
    def inet_contained_by_or_eq(self, other: _A) -> _EB: return self._cmp("<<=", other)
    def inet_contains(self, other: _A) -> _EB: return self._cmp(">>", other)
    def inet_contains_or_eq(self, other: _A) -> _EB: return self._cmp(">>=", other)
    def _bt[R](self, op: _c.BinaryExprOp, o: object, rhs: _RE, ty: str) -> _E[R]:
        return _w(*_bp(op, self, self._lhs_rust(), o, rhs, inherit_decorator=False), ty)
    def ltree_ancestor_of(self, o: _A) -> _EB: return self._bt("@>", o, _rp(o, "ltree"), "bool")
    def ltree_descendant_of(self, o: _A) -> _EB: return self._bt("<@", o, _rp(o, "ltree"), "bool")
    def ltree_match(self, p: _A) -> _EB: return self._bt("~", p, _rp(p, "lquery"), "bool")
    def ltree_concat(self, o: _A) -> _E[str]: return self._bt("||", o, _rp(o, "ltree"), "ltree")
    def ts_match(self, q: _eo.TsArg) -> _EB: return self._bt("@@", q, _rp(q, "tsquery"), "bool")
    def json_get(self, k: _JK) -> _E[_eo.JsonVal]: return self._bt("->", k, _jk(k), "jsonb")
    def json_text(self, k: _JK) -> _E[str | None]: return self._bt("->>", k, _jk(k), "text")
    def json_contains(self, v: object) -> _EB: return self._bt("@>", v, _jc(v), "bool")
    def json_has_key(self, k: _eo.JsonStrKey) -> _EB: return self._bt("?", k, _jsk(k), "bool")
    def json_has_any_key(self, ks: _eo.StrSeq) -> _EB:
        return self._bt("?|", ks, _jks(ks, method="json_has_any_key"), "bool")
    def json_has_all_keys(self, ks: _eo.StrSeq) -> _EB:
        return self._bt("?&", ks, _jks(ks, method="json_has_all_keys"), "bool")
    def op[R = PgValue](self, operator: InfixOp[R], rhs: _A) -> _E[R]:
        return _w(*_eb.build_custom_op_parts(self, operator, rhs))
    def collate(self, collation: str) -> _E[T]:
        return _un(_eb.build_collate_fn(collation), self, self._lhs_rust(), self._expr_pg_type())
    def at_time_zone(self, tz: str | _E[str]) -> _E[datetime]: return _w(*_atz(self, tz))
    @overload
    def cast[R: PgValue](self, pg_type: str | CustomType, *, returns: type[R]) -> _E[R]: ...
    @overload
    def cast(self, pg_type: str | CustomType, *, returns: None = None) -> _E[PgValue]: ...
    @overload
    def cast[R: PgValue](self, pg_type: TypeForm[R]) -> _E[R]: ...
    def cast[R: PgValue](
        self, pg_type: str | CustomType | TypeFormLike, *, returns: type[R] | None = None
    ) -> _E[R] | _E[PgValue]:
        return _w(*_eb.build_cast_expr_parts(self, pg_type, has_returns=returns is not None))
    def __and__(self: _M[bool], o: _M[bool]) -> _EB:
        return _bin("AND", self, self._to_rust_value(), o, o._to_rust_value())
    def __or__(self: _M[bool], o: _M[bool]) -> _EB:
        return _bin("OR", self, self._to_rust_value(), o, o._to_rust_value())
    def __invert__(self: _M[bool]) -> _EB: return _un(RustExpr.not_, self, self._to_rust_value())
    @overload
    def __neg__[N: (int, float, _Dc, _td)](self: _M[N]) -> _E[N]: ...
    @overload
    def __neg__[N: (int, float, _Dc, _td)](self: _M[N | None]) -> _E[N | None]: ...
    def __neg__(self) -> _c.ExprBase:
        return _un(RustExpr.neg, self, self._lhs_rust(), self._expr_pg_type())
_rp, _jk, _jc = _c._to_rust_or_param, _c._json_key_rust, _c._json_contains_rust
_jsk, _jks, _bp = _c._json_str_key_rust, _c._json_keys_rust, _eb.build_binary_parts
_bi, _csb, _cwb = _eb.build_in_any_parts, _eb.collect_slot_binders, _eb.collect_window_slot_binders
class Expr[T = PgValue](_c.ExprBase, _ExprOpsMixin[T], _eo.ValueExpr[T]):
    __slots__ = ()
    def _rhs_rust(self, other: _TOp[T]) -> RustExpr: return self._coerce_rhs(other)
    def alias(self, name: str) -> AliasedExpr[T]: return _mae(self, AliasedExpr, name)
    def _with_func(self, spec: _eo._FuncCallSpec, extra: _eb.SlotBinders = ()) -> Self:
        return _eb.clone_expr_with_func(self, spec, extra)
    def filter(self, predicate: _M[bool]) -> Self:
        return self._with_func(_c._apply_filter_spec(self._func, predicate), _csb(predicate))
    def within_group(self, *order_by: _eo.OrderSpec | _eo.Orderable) -> Self:
        return self._with_func(_c._apply_within_group_spec(self._func, order_by), _csb(*order_by))
    def over(
        self, *, partition_by: _c.PartitionByArg = (), order_by: _c.OrderByArg = (),
        frame: _eo.WindowFrame | None = None,
    ) -> Self:
        s = _c._apply_over_spec(self._func, partition_by, order_by, frame)
        return self._with_func(s, _cwb(partition_by, order_by))
    def in_any(self, values: _eo.InAnyArg[T]) -> _EB:
        return _w(*_bi(self, self._cmp_lhs(), self._pg_type, values), None)
    def ne_all(self, values: Sequence[T]) -> _EB:
        return _un(lambda r: _eb.build_ne_all_rust(r, self._pg_type, values), self, self._cmp_lhs())
class NamedExpr[T = PgValue](Expr[T], _eb.NamedExprBase):
    __slots__ = ()
class AliasedExpr[T = PgValue](NamedExpr[T]):
    __slots__ = ()
def _wrap_expr[R](r: _RE, s: tuple[object, ...], rec: _Rec, b: _eb.SlotBinders, ty: _S) -> Expr[R]:
    return _carrier[0](r, s, rec, b, ty) if s else Expr(r, pg_type=ty, slot_binders=b)
_w, _mae = _wrap_expr, _eb.make_aliased_expr
def _bin[R](op: _c.BinaryExprOp, a: object, lr: _RE, b: object, rr: _RE, ty: _S = None) -> Expr[R]:
    return _w(*_bp(op, a, lr, b, rr), ty)
def _un[R](fn: Callable[[_RE], _RE], src: object, sr: _RE, ty: _S = None) -> Expr[R]:
    return _w(*_eb.build_unary_parts(fn, src, sr), ty)
# fmt: on
