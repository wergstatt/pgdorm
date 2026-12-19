"""Typed SQL operator mixin, `Expr`, and named/aliased expression subclasses."""

from collections.abc import Callable, Sequence
from datetime import date, datetime
from datetime import timedelta as _td
from decimal import Decimal as _Dc
from typing import Literal, Self, TypeForm, overload

import pgdorm.model._expr._expr_ops as _eo
from pgdorm._pgdorm import RustExpr
from pgdorm.model._expr._core import (
    BinaryExprOp,
    CmpOp,
    ExprArg,
    ExprBase,
    OrderByArg,
    PartitionByArg,
    _apply_filter_spec,
    _apply_over_spec,
    _apply_within_group_spec,
    _ArithOp,
    _build_arith_operands,
    _build_floordiv_rust,
    _build_in_any_rust,
    _build_ne_all_rust,
    _collect_subqueries,
    _json_contains_rust,
    _json_key_rust,
    _json_keys_rust,
    _json_str_key_rust,
    _resolve_cast_pg_type,
    _resolve_cmp_rhs_override,
    _resolve_contains_rhs,
    _resolve_rust_sp,
    _to_rust_or_param,
    _validate_expr_alias,
    _validate_infix_op,
)
from pgdorm.model._expr._expr_ops import (
    VE as _VE,
)
from pgdorm.model._expr._expr_ops import (
    OrderSpec,
    ParamRef,
    TypedOperand,
    UntypedParamRef,
    ValueExpr,
    WindowFrame,
)
from pgdorm.model._expr._types import SCALAR_PG_TYPES, CustomType
from pgdorm.model._expr._types_custom import (
    InfixOp,
    JsonValue,
    PgValue,
    TypeFormLike,
)

type _M[X] = _ExprOpsMixin[X]
type _MOpt[X] = _ExprOpsMixin[X] | _ExprOpsMixin[X | None]
type _NumMixin = _MOpt[_Dc] | _MOpt[float] | _MOpt[int]
type _TOp[X] = TypedOperand[X]
type _JsonKey = str | int | ValueExpr[str] | ValueExpr[int] | UntypedParamRef
type _StrSeq = (
    Sequence[str]
    | ValueExpr[list[str]]
    | ParamRef[Sequence[str]]
    | ParamRef[list[str]]
    | UntypedParamRef
)
type _FDivRhs = _eo.IntOpt | _eo.Val[_Dc] | _VE[_Dc | None]
type _FDivN[N] = _eo.Val[N] | _VE[N | None]


class _ExprOpsMixin[T]:
    __slots__ = ()
    __hash__ = None

    # fmt: off
    def _expr_value_type(self) -> T: raise NotImplementedError  # pragma: no cover
    def _lhs_rust(self) -> RustExpr: raise NotImplementedError  # pragma: no cover
    def _to_rust_value(self) -> RustExpr: raise NotImplementedError  # pragma: no cover
    def _rhs_rust(self, other: _TOp[T]) -> RustExpr: raise NotImplementedError  # pragma: no cover
    def _expr_pg_type(self) -> str | None: raise NotImplementedError  # pragma: no cover
    def _null_cmp_error(self, op: str) -> TypeError: raise NotImplementedError  # pragma: no cover
    def _cmp_rhs(self, other: object) -> RustExpr:
        ov = _resolve_cmp_rhs_override(self._expr_pg_type(), other)
        # typing-boundary: overloaded operand delegated to subclass _rhs_rust
        return ov if ov is not None else self._rhs_rust(other)  # ty: ignore[invalid-argument-type]
    def _cmp(self, op: CmpOp, other: object) -> Expr[bool]:
        return _binary_expr(op, self, self._lhs_rust(), other, self._cmp_rhs(other))
    def _null_cmp(self, op: Literal["=", "<>"], err_op: str, other: object) -> Expr[bool]:
        if other is None or (isinstance(other, ExprBase) and other._is_null_lit):
            raise self._null_cmp_error(err_op)
        return self._cmp(op, other)
    @overload
    def __eq__(self: _NumMixin, other: _eo.NumAny) -> Expr[bool]: ...
    @overload
    def __eq__(self, other: _TOp[T] | _VE[T | None]) -> Expr[bool]: ...
    def __eq__(self, o: object) -> Expr[bool]: return self._null_cmp("=", "==", o)  # ty: ignore[incompatible-method-override]
    @overload
    def __ne__(self: _NumMixin, other: _eo.NumAny) -> Expr[bool]: ...
    @overload
    def __ne__(self, other: _TOp[T] | _VE[T | None]) -> Expr[bool]: ...
    def __ne__(self, o: object) -> Expr[bool]: return self._null_cmp("<>", "!=", o)  # ty: ignore[incompatible-method-override]
    @overload
    def __lt__(self: _NumMixin, other: _eo.NumAny) -> Expr[bool]: ...
    @overload
    def __lt__(self, other: _TOp[T] | _VE[T | None]) -> Expr[bool]: ...
    def __lt__(self, other: object) -> Expr[bool]: return self._cmp("<", other)
    @overload
    def __le__(self: _NumMixin, other: _eo.NumAny) -> Expr[bool]: ...
    @overload
    def __le__(self, other: _TOp[T] | _VE[T | None]) -> Expr[bool]: ...
    def __le__(self, other: object) -> Expr[bool]: return self._cmp("<=", other)
    @overload
    def __gt__(self: _NumMixin, other: _eo.NumAny) -> Expr[bool]: ...
    @overload
    def __gt__(self, other: _TOp[T] | _VE[T | None]) -> Expr[bool]: ...
    def __gt__(self, other: object) -> Expr[bool]: return self._cmp(">", other)
    @overload
    def __ge__(self: _NumMixin, other: _eo.NumAny) -> Expr[bool]: ...
    @overload
    def __ge__(self, other: _TOp[T] | _VE[T | None]) -> Expr[bool]: ...
    def __ge__(self, other: object) -> Expr[bool]: return self._cmp(">=", other)
    def is_null(self) -> Expr[bool]: return _unary_expr(RustExpr.is_null, self, self._lhs_rust())
    def is_not_null(self) -> Expr[bool]:
        return _unary_expr(RustExpr.is_not_null, self, self._lhs_rust())
    def is_distinct_from(self, o: _TOp[T]) -> Expr[bool]: return self._cmp("IS DISTINCT FROM", o)
    def is_not_distinct_from(self, o: _TOp[T]) -> Expr[bool]:
        return self._cmp("IS NOT DISTINCT FROM", o)
    def like(self, p: str | _VE[str]) -> Expr[bool]: return self._cmp("LIKE", p)
    def not_like(self, p: str | _VE[str]) -> Expr[bool]: return self._cmp("NOT LIKE", p)
    def ilike(self, p: str | _VE[str]) -> Expr[bool]: return self._cmp("ILIKE", p)
    def _arith_expr(self, op: _ArithOp, other: object, *, rev: bool = False) -> ExprBase:
        # typing-boundary: fallback scalar/UntypedParamRef delegated to subclass _rhs_rust
        lo, lr, ro, rr, pg = _build_arith_operands(
            self, self._lhs_rust(), self._expr_pg_type(), op, other,
            lambda: self._rhs_rust(other), rev=rev,  # ty: ignore[invalid-argument-type]
        )
        return _binary_expr(op, lo, lr, ro, rr, pg_type=pg)
    def _floordiv_expr(self, other: object, *, rev: bool = False) -> ExprBase:
        # typing-boundary: fallback scalar/UntypedParamRef delegated to subclass _rhs_rust
        lo, lr, ro, rr, pg = _build_arith_operands(
            self, self._lhs_rust(), self._expr_pg_type(), "/", other,
            lambda: self._rhs_rust(other), rev=rev,  # ty: ignore[invalid-argument-type]
        )
        is_int = pg not in ("numeric", "float8")
        return _make_expr(
            _build_floordiv_rust(lr, rr, is_int=is_int), lo, ro,
            pg_type="int8" if is_int else pg,
            recompile=lambda sp: _build_floordiv_rust(
                _resolve_rust_sp(lo, sp, lr), _resolve_rust_sp(ro, sp, rr), is_int=is_int
            ),
        )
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
    def __add__(self, other: object) -> ExprBase: return self._arith_expr("+", other)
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
    def __sub__(self, other: object) -> ExprBase: return self._arith_expr("-", other)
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
    def __mul__(self, other: object) -> ExprBase: return self._arith_expr("*", other)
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
    def __truediv__(self, other: object) -> ExprBase: return self._arith_expr("/", other)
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
    def __radd__(self, other: object) -> ExprBase: return self._arith_expr("+", other, rev=True)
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
    def __rsub__(self, other: object) -> ExprBase: return self._arith_expr("-", other, rev=True)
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
    def __rmul__(self, other: object) -> ExprBase: return self._arith_expr("*", other, rev=True)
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
    def __rtruediv__(self, o: object) -> ExprBase: return self._arith_expr("/", o, rev=True)
    @overload
    def __floordiv__[N: (int, float, _Dc)](self: _M[N], other: _TOp[N]) -> Expr[N]: ...
    @overload
    def __floordiv__[N: (int, float, _Dc)](self: _M[N], o: _VE[N | None]) -> Expr[N | None]: ...
    @overload
    def __floordiv__[N: (int, float, _Dc)](
        self: _M[N | None], o: _eo.OptOp[N]
    ) -> Expr[N | None]: ...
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
    def __floordiv__[N: (_Dc, float)](self: _M[int | None], o: _FDivN[N]) -> Expr[N | None]: ...
    @overload
    def __floordiv__(self: _M[int | _Dc | None], o: _FDivRhs) -> Expr[int | _Dc | None]: ...
    def __floordiv__(self, other: object) -> ExprBase: return self._floordiv_expr(other)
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
    def __rfloordiv__(self, o: object) -> ExprBase: return self._floordiv_expr(o, rev=True)
    def _bin(self, op: Literal["%", "||"], other: _TOp[T]) -> Expr[T]:
        return _binary_expr(
            op, self, self._lhs_rust(), other, self._rhs_rust(other), pg_type=self._expr_pg_type()
        )
    def __mod__(self, other: _TOp[T]) -> Expr[T]: return self._bin("%", other)
    def concat(self, other: _TOp[T]) -> Expr[T]: return self._bin("||", other)
    def _between(self, lo: _TOp[T], hi: _TOp[T], neg: bool) -> Expr[bool]:
        lr, lo_r, hi_r = self._lhs_rust(), self._rhs_rust(lo), self._rhs_rust(hi)
        return _make_expr(
            RustExpr.between(lr, lo_r, hi_r, neg), self, lo, hi,
            recompile=lambda sp: RustExpr.between(
                _resolve_rust_sp(self, sp, lr), _resolve_rust_sp(lo, sp, lo_r),
                _resolve_rust_sp(hi, sp, hi_r), neg,
            ),
        )
    def between(self, lo: _TOp[T], hi: _TOp[T]) -> Expr[bool]: return self._between(lo, hi, False)
    def not_between(self, lo: _TOp[T], hi: _TOp[T]) -> Expr[bool]:
        return self._between(lo, hi, True)
    def _isb(self, v: bool, neg: bool) -> Expr[bool]:
        return _unary_expr(lambda r: RustExpr.is_bool(r, v, neg), self, self._lhs_rust())
    def is_true(self) -> Expr[bool]: return self._isb(True, False)
    def is_false(self) -> Expr[bool]: return self._isb(False, False)
    def is_not_true(self) -> Expr[bool]: return self._isb(True, True)
    def is_not_false(self) -> Expr[bool]: return self._isb(False, True)
    def not_ilike(self, p: str | _VE[str]) -> Expr[bool]: return self._cmp("NOT ILIKE", p)
    def regex(self, p: str | _VE[str]) -> Expr[bool]: return self._cmp("~", p)
    def iregex(self, p: str | _VE[str]) -> Expr[bool]: return self._cmp("~*", p)
    def not_regex(self, p: str | _VE[str]) -> Expr[bool]: return self._cmp("!~", p)
    def not_iregex(self, p: str | _VE[str]) -> Expr[bool]: return self._cmp("!~*", p)
    def overlaps(self, other: _TOp[T]) -> Expr[bool]:
        return _binary_expr("&&", self, self._lhs_rust(), other, self._rhs_rust(other))
    def contains(self, other: ExprArg) -> Expr[bool]:
        # typing-boundary: non-range fallback operand delegated to subclass _rhs_rust
        rhs = _resolve_contains_rhs(self._expr_pg_type(), other, lambda: self._rhs_rust(other))  # ty: ignore[invalid-argument-type]
        return _binary_expr("@>", self, self._lhs_rust(), other, rhs)
    def contained_by(self, other: ExprArg) -> Expr[bool]: return self._cmp("<@", other)
    def inet_contained_by(self, other: ExprArg) -> Expr[bool]: return self._cmp("<<", other)
    def inet_contained_by_or_eq(self, other: ExprArg) -> Expr[bool]: return self._cmp("<<=", other)
    def inet_contains(self, other: ExprArg) -> Expr[bool]: return self._cmp(">>", other)
    def inet_contains_or_eq(self, other: ExprArg) -> Expr[bool]: return self._cmp(">>=", other)
    def _bin_ty[R](self, op: BinaryExprOp, other: object, rhs: RustExpr, ty: str) -> Expr[R]:
        return _binary_expr(op, self, self._lhs_rust(), other, rhs, pg_type=ty)
    def ltree_ancestor_of(self, o: ExprArg) -> Expr[bool]:
        return self._bin_ty("@>", o, _to_rust_or_param(o, "ltree"), "bool")
    def ltree_descendant_of(self, o: ExprArg) -> Expr[bool]:
        return self._bin_ty("<@", o, _to_rust_or_param(o, "ltree"), "bool")
    def ltree_match(self, p: ExprArg) -> Expr[bool]:
        return self._bin_ty("~", p, _to_rust_or_param(p, "lquery"), "bool")
    def ltree_concat(self, o: ExprArg) -> Expr[str]:
        return self._bin_ty("||", o, _to_rust_or_param(o, "ltree"), "ltree")
    def ts_match(self, q: str | _VE[str] | _VE[str | None]) -> Expr[bool]:
        return self._bin_ty("@@", q, _to_rust_or_param(q, "tsquery"), "bool")
    def json_get(self, k: _JsonKey) -> Expr[JsonValue]:
        return self._bin_ty("->", k, _json_key_rust(k), "jsonb")
    def json_text(self, k: _JsonKey) -> Expr[str | None]:
        return self._bin_ty("->>", k, _json_key_rust(k), "text")
    def json_contains(self, v: object) -> Expr[bool]:
        return self._bin_ty("@>", v, _json_contains_rust(v), "bool")
    def json_has_key(self, k: str | _VE[str] | UntypedParamRef) -> Expr[bool]:
        return self._bin_ty("?", k, _json_str_key_rust(k), "bool")
    def json_has_any_key(self, ks: _StrSeq) -> Expr[bool]:
        return self._bin_ty("?|", ks, _json_keys_rust(ks, method="json_has_any_key"), "bool")
    def json_has_all_keys(self, ks: _StrSeq) -> Expr[bool]:
        return self._bin_ty("?&", ks, _json_keys_rust(ks, method="json_has_all_keys"), "bool")
    def op[R = PgValue](self, operator: InfixOp[R], rhs: ExprArg) -> Expr[R]:
        op_desc = _validate_infix_op(operator, rhs)
        lr = self._lhs_rust()
        # typing-boundary: InfixOp operand validated by PostgreSQL operator type rules
        rr = self._rhs_rust(rhs)  # ty: ignore[invalid-argument-type]
        return _make_expr(
            RustExpr.custom_op(lr, op_desc.symbol, rr), self, rhs,
            pg_type=SCALAR_PG_TYPES.get(op_desc.returns),
            recompile=lambda sp: RustExpr.custom_op(
                _resolve_rust_sp(self, sp, lr), op_desc.symbol, _resolve_rust_sp(rhs, sp, rr)
            ),
        )
    def collate(self, collation: str) -> Expr[T]:
        def _col(r: RustExpr) -> RustExpr:
            return RustExpr.collate(r, collation)
        return _unary_expr(_col, self, self._lhs_rust(), pg_type=self._expr_pg_type())
    def at_time_zone(self, tz: str | Expr[str]) -> Expr[datetime]:
        lr = self._lhs_rust()
        rr = tz._rust if isinstance(tz, ExprBase) else RustExpr.param(tz, "text")
        return _make_expr(
            RustExpr.at_time_zone(lr, rr), self, tz,
            recompile=lambda sp: RustExpr.at_time_zone(
                _resolve_rust_sp(self, sp, lr), _resolve_rust_sp(tz, sp, rr)
            ),
        )
    @overload
    def cast[R: PgValue](self, pg_type: str | CustomType, *, returns: type[R]) -> Expr[R]: ...
    @overload
    def cast(self, pg_type: str | CustomType, *, returns: None = None) -> Expr[PgValue]: ...
    @overload
    def cast[R: PgValue](self, pg_type: TypeForm[R]) -> Expr[R]: ...
    def cast[R: PgValue](
        self, pg_type: str | CustomType | TypeFormLike, *, returns: type[R] | None = None
    ) -> Expr[R] | Expr[PgValue]:
        ty = _resolve_cast_pg_type(pg_type, has_returns=returns is not None)
        return _unary_expr(lambda r: RustExpr.cast(r, ty), self, self._lhs_rust(), pg_type=ty)
    def __and__(self: _M[bool], o: _M[bool]) -> Expr[bool]:
        return _binary_expr("AND", self, self._to_rust_value(), o, o._to_rust_value())
    def __or__(self: _M[bool], o: _M[bool]) -> Expr[bool]:
        return _binary_expr("OR", self, self._to_rust_value(), o, o._to_rust_value())
    def __invert__(self: _M[bool]) -> Expr[bool]:
        return _unary_expr(RustExpr.not_, self, self._to_rust_value())
    @overload
    def __neg__[N: (int, float, _Dc, _td)](self: _M[N]) -> Expr[N]: ...
    @overload
    def __neg__[N: (int, float, _Dc, _td)](self: _M[N | None]) -> Expr[N | None]: ...
    def __neg__(self) -> ExprBase:
        return _unary_expr(RustExpr.neg, self, self._lhs_rust(), pg_type=self._expr_pg_type())
    # fmt: on


class Expr[T = PgValue](ExprBase, _ExprOpsMixin[T], ValueExpr[T]):
    __slots__ = ()

    def _rhs_rust(self, other: TypedOperand[T]) -> RustExpr:
        return self._coerce_rhs(other)

    def alias(self, name: str) -> AliasedExpr[T]:
        _validate_expr_alias(name)
        return AliasedExpr(
            self._rust,
            pg_type=self._pg_type,
            alias=name,
            col_ref=self._col_ref,
            tuple_types=self._tuple_types,
            func=self._func,
        )

    def _with_func(self, spec: _eo._FuncCallSpec) -> Self:
        return type(self)(spec.to_rust(), pg_type=self._pg_type, alias=self._alias, func=spec)

    def filter(self, predicate: _M[bool]) -> Self:
        return self._with_func(_apply_filter_spec(self._func, predicate))

    def within_group(self, *order_by: OrderSpec | _eo.Orderable) -> Self:
        return self._with_func(_apply_within_group_spec(self._func, order_by))

    def over(
        self,
        *,
        partition_by: PartitionByArg = (),
        order_by: OrderByArg = (),
        frame: WindowFrame | None = None,
    ) -> Self:
        return self._with_func(_apply_over_spec(self._func, partition_by, order_by, frame))

    def in_any(
        self, values: Sequence[T] | ParamRef[Sequence[T]] | ParamRef[list[T]] | UntypedParamRef
    ) -> Expr[bool]:
        return _unary_expr(
            lambda r: _build_in_any_rust(r, self._pg_type, values), self, self._cmp_lhs()
        )

    def ne_all(self, values: Sequence[T]) -> Expr[bool]:
        return _unary_expr(
            lambda r: _build_ne_all_rust(r, self._pg_type, values), self, self._cmp_lhs()
        )


class NamedExprBase(ExprBase):
    """Non-generic base for expressions carrying a known SQL output column name."""

    __slots__ = ()

    @property
    def name(self) -> str:
        if self._alias is not None:
            return self._alias
        assert self._col_ref is not None
        return self._col_ref[1]


class NamedExpr[T = PgValue](Expr[T], NamedExprBase):
    """Expression with a known SQL output column name (aliased expression or CTE/LATERAL ref)."""

    __slots__ = ()


class AliasedExpr[T = PgValue](NamedExpr[T]):
    """Expression explicitly bound to an SQL `AS <alias>` output column name."""

    __slots__ = ()


class _SubqueryCarrierExpr[T = PgValue, S = object](Expr[T]):
    __slots__ = ("_recompile", "_subqueries")
    _subqueries: tuple[S, ...]
    _recompile: Callable[[str | None], RustExpr]

    def __init__(
        self,
        rust: RustExpr,
        *,
        subqueries: tuple[S, ...],
        recompile: Callable[[str | None], RustExpr],
        pg_type: str | None = None,
        alias: str | None = None,
        tuple_types: tuple[str, ...] | None = None,
        func: _eo._FuncCallSpec | None = None,
    ) -> None:
        super().__init__(rust, pg_type=pg_type, alias=alias, tuple_types=tuple_types, func=func)
        self._subqueries = subqueries
        self._recompile = recompile

    def _rust_for_search_path(self, search_path: str | None) -> RustExpr:
        return self._rust if search_path is None else self._recompile(search_path)

    def alias(self, name: str) -> AliasedExpr[T]:
        _validate_expr_alias(name)
        return _AliasedSubqueryCarrierExpr(
            self._rust,
            subqueries=self._subqueries,
            recompile=self._recompile,
            pg_type=self._pg_type,
            alias=name,
            func=self._func,
        )


class _AliasedSubqueryCarrierExpr[T = PgValue, S = object](
    _SubqueryCarrierExpr[T, S], AliasedExpr[T]
):
    __slots__ = ()


def _make_expr[R](
    rust_expr: RustExpr,
    *sources: object,
    pg_type: str | None = None,
    recompile: Callable[[str | None], RustExpr],
) -> Expr[R]:
    subs = _collect_subqueries(*sources)
    if subs:
        return _SubqueryCarrierExpr(
            rust_expr, subqueries=subs, recompile=recompile, pg_type=pg_type
        )
    return Expr(rust_expr, pg_type=pg_type)


def _binary_expr[R](
    op: BinaryExprOp,
    lhs: object,
    lhs_rust: RustExpr,
    rhs: object,
    rhs_rust: RustExpr,
    *,
    pg_type: str | None = None,
) -> Expr[R]:
    rust = RustExpr.binary(lhs_rust, op, rhs_rust)
    subs = _collect_subqueries(lhs, rhs)
    if not subs:
        return Expr(rust, pg_type=pg_type)
    return _SubqueryCarrierExpr(
        rust,
        subqueries=subs,
        pg_type=pg_type,
        recompile=lambda sp: RustExpr.binary(
            _resolve_rust_sp(lhs, sp, lhs_rust), op, _resolve_rust_sp(rhs, sp, rhs_rust)
        ),
    )


def _unary_expr[R](
    fn: Callable[[RustExpr], RustExpr],
    src: object,
    src_rust: RustExpr,
    *,
    pg_type: str | None = None,
) -> Expr[R]:
    rust = fn(src_rust)
    subs = _collect_subqueries(src)
    if not subs:
        return Expr(rust, pg_type=pg_type)
    return _SubqueryCarrierExpr(
        rust,
        subqueries=subs,
        pg_type=pg_type,
        recompile=lambda sp: fn(_resolve_rust_sp(src, sp, src_rust)),
    )
