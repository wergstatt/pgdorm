# mypy: disable-error-code="overload-overlap,override"
# Stdlib `datetime` subclasses `date` (overlap) and SQL `__eq__`/`__ne__` return `Expr[bool]`.
from collections.abc import Sequence
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Self, cast, disjoint_base, overload

from pgdorm._pgdorm import RustExpr
from pgdorm.model._arith import resolve_arith_pg_types, resolve_cmp_param_pg_type
from pgdorm.model._expr_ops import (
    _VE,
    OrderSpec,
    ParamRef,
    ParamRefBase,
    TypedOperand,
    UntypedParamRef,
    ValueExpr,
    _Date,
    _Dt,
    _FuncCallSpec,
    _infer_scalar_pg_type,
    _Int,
    _IntOpt,
    _NumAny,
    _OptOp,
    _Orderable,
    _Td,
    _to_rust_arg,
    _ToRustValue,
    _Val,
)
from pgdorm.model._types import JsonValue, PgValue
from pgdorm.model._window import WindowFrame

type ExprArg = ExprBase | _ToRustValue | ParamRefBase | PgValue
type _M[X] = _ExprOpsMixin[X]
type _MOpt[X] = _ExprOpsMixin[X] | _ExprOpsMixin[X | None]
type _NumMixin = _MOpt[Decimal] | _MOpt[float] | _MOpt[int]


class _ExprOpsMixin[T]:
    __slots__ = ()

    def _lhs_rust(self) -> RustExpr:
        raise NotImplementedError  # pragma: no cover

    def _rhs_rust(self, other: T | ValueExpr[T] | UntypedParamRef) -> RustExpr:
        raise NotImplementedError  # pragma: no cover

    def _expr_pg_type(self) -> str | None:
        raise NotImplementedError  # pragma: no cover

    def _null_cmp_error(self, op: str) -> TypeError:
        raise NotImplementedError  # pragma: no cover

    def _cmp_rhs(self, other: object) -> RustExpr:
        if not isinstance(other, _ToRustValue):
            override = resolve_cmp_param_pg_type(self._expr_pg_type(), other)
            if override is not None:
                # typing-boundary: mixed numeric scalar override verified by _arith
                return RustExpr.param(other, override)  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
        # typing-boundary: overloaded operand delegated to subclass _rhs_rust
        return self._rhs_rust(other)  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]

    def _cmp(self, op: str, other: object) -> Expr[bool]:
        return Expr(RustExpr.binary(self._lhs_rust(), op, self._cmp_rhs(other)))

    # fmt: off
    @overload
    def __eq__(self: _NumMixin, other: _NumAny) -> Expr[bool]: ...
    @overload
    def __eq__(self, other: TypedOperand[T] | _VE[T | None]) -> Expr[bool]: ...
    def __eq__(self, other: object) -> Expr[bool]:  # ty: ignore[incompatible-method-override]
        if other is None:
            raise self._null_cmp_error("==")
        return self._cmp("=", other)

    @overload
    def __ne__(self: _NumMixin, other: _NumAny) -> Expr[bool]: ...
    @overload
    def __ne__(self, other: TypedOperand[T] | _VE[T | None]) -> Expr[bool]: ...
    def __ne__(self, other: object) -> Expr[bool]:  # ty: ignore[incompatible-method-override]
        if other is None:
            raise self._null_cmp_error("!=")
        return self._cmp("<>", other)

    @overload
    def __lt__(self: _NumMixin, other: _NumAny) -> Expr[bool]: ...
    @overload
    def __lt__(self, other: TypedOperand[T] | ValueExpr[T | None]) -> Expr[bool]: ...
    def __lt__(self, other: object) -> Expr[bool]:
        return self._cmp("<", other)

    @overload
    def __le__(self: _NumMixin, other: _NumAny) -> Expr[bool]: ...
    @overload
    def __le__(self, other: TypedOperand[T] | ValueExpr[T | None]) -> Expr[bool]: ...
    def __le__(self, other: object) -> Expr[bool]:
        return self._cmp("<=", other)

    @overload
    def __gt__(self: _NumMixin, other: _NumAny) -> Expr[bool]: ...
    @overload
    def __gt__(self, other: TypedOperand[T] | ValueExpr[T | None]) -> Expr[bool]: ...
    def __gt__(self, other: object) -> Expr[bool]:
        return self._cmp(">", other)

    @overload
    def __ge__(self: _NumMixin, other: _NumAny) -> Expr[bool]: ...
    @overload
    def __ge__(self, other: TypedOperand[T] | ValueExpr[T | None]) -> Expr[bool]: ...
    def __ge__(self, other: object) -> Expr[bool]:
        return self._cmp(">=", other)
    # fmt: on

    def is_null(self) -> Expr[bool]:
        return Expr(RustExpr.is_null(self._lhs_rust()))

    def is_not_null(self) -> Expr[bool]:
        return Expr(RustExpr.is_not_null(self._lhs_rust()))

    def is_distinct_from(self, other: TypedOperand[T]) -> Expr[bool]:
        return Expr(RustExpr.binary(self._lhs_rust(), "IS DISTINCT FROM", self._rhs_rust(other)))

    def is_not_distinct_from(self, other: TypedOperand[T]) -> Expr[bool]:
        return Expr(
            RustExpr.binary(self._lhs_rust(), "IS NOT DISTINCT FROM", self._rhs_rust(other))
        )

    def like(self, pattern: str) -> Expr[bool]:
        return Expr(RustExpr.binary(self._lhs_rust(), "LIKE", RustExpr.param(pattern, "text")))

    def not_like(self, pattern: str) -> Expr[bool]:
        return Expr(RustExpr.binary(self._lhs_rust(), "NOT LIKE", RustExpr.param(pattern, "text")))

    def ilike(self, pattern: str) -> Expr[bool]:
        return Expr(RustExpr.binary(self._lhs_rust(), "ILIKE", RustExpr.param(pattern, "text")))

    def _arith_expr(self, op: str, other: object, *, rev: bool = False) -> ExprBase:
        res_pg, other_pg = resolve_arith_pg_types(self._expr_pg_type(), op, other, rev=rev)
        if isinstance(other, _ToRustValue):
            other_rust = other._to_rust_value()
        elif other_pg is not None and not isinstance(other, (str, bytes)):
            # typing-boundary: numeric/temporal scalar bound with promoted PG type
            other_rust = RustExpr.param(other, other_pg)  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
        else:
            # typing-boundary: fallback scalar/UntypedParamRef delegated to subclass _rhs_rust
            other_rust = self._rhs_rust(other)  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
        lhs, rhs = (other_rust, self._lhs_rust()) if rev else (self._lhs_rust(), other_rust)
        return Expr(RustExpr.binary(lhs, op, rhs), pg_type=res_pg)

    # fmt: off
    @overload
    def __add__(self, other: TypedOperand[T]) -> Expr[T]: ...
    @overload
    def __add__(self, other: _VE[T | None]) -> Expr[T | None]: ...
    @overload
    def __add__[U](self: _M[U | None], other: _OptOp[U]) -> Expr[U | None]: ...
    @overload
    def __add__[D: (Decimal, float, date)](self: _M[D], other: _Int) -> Expr[D]: ...
    @overload
    def __add__[D: (Decimal, float, date)](self: _M[D], rhs: _VE[int | None]) -> Expr[D | None]: ...
    @overload
    def __add__[D: (Decimal, float, date)](self: _M[D | None], rhs: _IntOpt) -> Expr[D | None]: ...
    @overload
    def __add__[N: (Decimal, float)](self: _M[int], other: _Val[N]) -> Expr[N]: ...
    @overload
    def __add__[N: (Decimal, float)](self: _M[int], other: _VE[N | None]) -> Expr[N | None]: ...
    @overload
    def __add__[N: (Decimal, float)](self: _M[int | None], other: _Val[N]) -> Expr[N | None]: ...
    @overload
    def __add__(self: _M[datetime], other: _Td) -> Expr[datetime]: ...
    @overload
    def __add__(self: _M[datetime | None], other: _Td) -> Expr[datetime | None]: ...
    def __add__(self, other: object) -> ExprBase:
        return self._arith_expr("+", other)

    @overload
    def __sub__(self: _M[datetime], other: _Dt) -> Expr[timedelta]: ...
    @overload
    def __sub__(self: _M[datetime | None], other: _Dt) -> Expr[timedelta | None]: ...
    @overload
    def __sub__(self: _M[date], other: _Date) -> Expr[int]: ...
    @overload
    def __sub__(self: _M[date | None], other: _Date) -> Expr[int | None]: ...
    @overload
    def __sub__(self, other: TypedOperand[T]) -> Expr[T]: ...
    @overload
    def __sub__(self, other: _VE[T | None]) -> Expr[T | None]: ...
    @overload
    def __sub__[U](self: _M[U | None], other: _OptOp[U]) -> Expr[U | None]: ...
    @overload
    def __sub__[D: (Decimal, float, date)](self: _M[D], other: _Int) -> Expr[D]: ...
    @overload
    def __sub__[D: (Decimal, float, date)](self: _M[D], rhs: _VE[int | None]) -> Expr[D | None]: ...
    @overload
    def __sub__[D: (Decimal, float, date)](self: _M[D | None], rhs: _IntOpt) -> Expr[D | None]: ...
    @overload
    def __sub__[N: (Decimal, float)](self: _M[int], other: _Val[N]) -> Expr[N]: ...
    @overload
    def __sub__[N: (Decimal, float)](self: _M[int], other: _VE[N | None]) -> Expr[N | None]: ...
    @overload
    def __sub__[N: (Decimal, float)](self: _M[int | None], other: _Val[N]) -> Expr[N | None]: ...
    @overload
    def __sub__(self: _M[datetime], other: _Td) -> Expr[datetime]: ...
    @overload
    def __sub__(self: _M[datetime | None], other: _Td) -> Expr[datetime | None]: ...
    def __sub__(self, other: object) -> ExprBase:
        return self._arith_expr("-", other)

    @overload
    def __mul__(self, other: TypedOperand[T]) -> Expr[T]: ...
    @overload
    def __mul__(self, other: _VE[T | None]) -> Expr[T | None]: ...
    @overload
    def __mul__[U](self: _M[U | None], other: _OptOp[U]) -> Expr[U | None]: ...
    @overload
    def __mul__[S: (Decimal, float, timedelta)](self: _M[S], other: _Int) -> Expr[S]: ...
    @overload
    def __mul__[S: (Decimal, float, timedelta)](
        self: _M[S], other: _VE[int | None]
    ) -> Expr[S | None]: ...
    @overload
    def __mul__[S: (Decimal, float, timedelta)](
        self: _M[S | None], other: _IntOpt
    ) -> Expr[S | None]: ...
    @overload
    def __mul__(self: _M[timedelta], other: float | _VE[float]) -> Expr[timedelta]: ...
    @overload
    def __mul__[N: (Decimal, float)](self: _M[int], other: _Val[N]) -> Expr[N]: ...
    @overload
    def __mul__[N: (Decimal, float)](self: _M[int], other: _VE[N | None]) -> Expr[N | None]: ...
    @overload
    def __mul__[N: (Decimal, float)](self: _M[int | None], other: _Val[N]) -> Expr[N | None]: ...
    @overload
    def __mul__(self: _M[int] | _M[float], other: _Td) -> Expr[timedelta]: ...
    @overload
    def __mul__(self: _M[int | None] | _M[float | None], other: _Td) -> Expr[timedelta | None]: ...
    def __mul__(self, other: object) -> ExprBase:
        return self._arith_expr("*", other)

    @overload
    def __truediv__(self, other: TypedOperand[T]) -> Expr[T]: ...
    @overload
    def __truediv__(self, other: _VE[T | None]) -> Expr[T | None]: ...
    @overload
    def __truediv__[U](self: _M[U | None], other: _OptOp[U]) -> Expr[U | None]: ...
    @overload
    def __truediv__[S: (Decimal, float, timedelta)](self: _M[S], other: _Int) -> Expr[S]: ...
    @overload
    def __truediv__[S: (Decimal, float, timedelta)](
        self: _M[S], rhs: _VE[int | None]
    ) -> Expr[S | None]: ...
    @overload
    def __truediv__[S: (Decimal, float, timedelta)](
        self: _M[S | None], rhs: _IntOpt
    ) -> Expr[S | None]: ...
    @overload
    def __truediv__(self: _M[timedelta], other: float | _VE[float]) -> Expr[timedelta]: ...
    @overload
    def __truediv__[N: (Decimal, float)](self: _M[int], other: _Val[N]) -> Expr[N]: ...
    @overload
    def __truediv__[N: (Decimal, float)](self: _M[int], other: _VE[N | None]) -> Expr[N | None]: ...
    @overload
    def __truediv__[N: (Decimal, float)](self: _M[int | None], rhs: _Val[N]) -> Expr[N | None]: ...
    def __truediv__(self, other: object) -> ExprBase:
        return self._arith_expr("/", other)

    @overload
    def __radd__(self, other: TypedOperand[T]) -> Expr[T]: ...
    @overload
    def __radd__[U](self: _M[U | None], other: U) -> Expr[U | None]: ...
    @overload
    def __radd__[N: (Decimal, float)](self: _M[N], other: N | int) -> Expr[N]: ...
    @overload
    def __radd__[N: (Decimal, float)](self: _M[N | None], other: N | int) -> Expr[N | None]: ...
    @overload
    def __radd__[N: (Decimal, float)](self: _M[int], other: N) -> Expr[N]: ...
    @overload
    def __radd__[N: (Decimal, float)](self: _M[int | None], other: N) -> Expr[N | None]: ...
    def __radd__(self, other: object) -> ExprBase:
        return self._arith_expr("+", other, rev=True)

    @overload
    def __rsub__(self, other: TypedOperand[T]) -> Expr[T]: ...
    @overload
    def __rsub__[U](self: _M[U | None], other: U) -> Expr[U | None]: ...
    @overload
    def __rsub__[N: (Decimal, float)](self: _M[N], other: N | int) -> Expr[N]: ...
    @overload
    def __rsub__[N: (Decimal, float)](self: _M[N | None], other: N | int) -> Expr[N | None]: ...
    @overload
    def __rsub__[N: (Decimal, float)](self: _M[int], other: N) -> Expr[N]: ...
    @overload
    def __rsub__[N: (Decimal, float)](self: _M[int | None], other: N) -> Expr[N | None]: ...
    def __rsub__(self, other: object) -> ExprBase:
        return self._arith_expr("-", other, rev=True)

    @overload
    def __rmul__(self, other: TypedOperand[T]) -> Expr[T]: ...
    @overload
    def __rmul__[U](self: _M[U | None], other: U) -> Expr[U | None]: ...
    @overload
    def __rmul__[S: (Decimal, float, timedelta)](self: _M[S], other: int) -> Expr[S]: ...
    @overload
    def __rmul__[S: (Decimal, float, timedelta)](
        self: _M[S | None], other: int
    ) -> Expr[S | None]: ...
    @overload
    def __rmul__(self: _M[timedelta], other: float) -> Expr[timedelta]: ...
    @overload
    def __rmul__[N: (Decimal, float)](self: _M[int], other: N) -> Expr[N]: ...
    @overload
    def __rmul__[N: (Decimal, float)](self: _M[int | None], other: N) -> Expr[N | None]: ...
    def __rmul__(self, other: object) -> ExprBase:
        return self._arith_expr("*", other, rev=True)

    @overload
    def __rtruediv__(self, other: TypedOperand[T]) -> Expr[T]: ...
    @overload
    def __rtruediv__[U](self: _M[U | None], other: U) -> Expr[U | None]: ...
    @overload
    def __rtruediv__[N: (Decimal, float)](self: _M[N], other: N | int) -> Expr[N]: ...
    @overload
    def __rtruediv__[N: (Decimal, float)](self: _M[N | None], other: N | int) -> Expr[N | None]: ...
    @overload
    def __rtruediv__[N: (Decimal, float)](self: _M[int], other: N) -> Expr[N]: ...
    @overload
    def __rtruediv__[N: (Decimal, float)](self: _M[int | None], other: N) -> Expr[N | None]: ...
    def __rtruediv__(self, other: object) -> ExprBase:
        return self._arith_expr("/", other, rev=True)
    # fmt: on

    def __mod__(self, other: TypedOperand[T]) -> Expr[T]:
        return Expr(
            RustExpr.binary(self._lhs_rust(), "%", self._rhs_rust(other)),
            pg_type=self._expr_pg_type(),
        )

    def concat(self, other: TypedOperand[T]) -> Expr[T]:
        return Expr(
            RustExpr.binary(self._lhs_rust(), "||", self._rhs_rust(other)),
            pg_type=self._expr_pg_type(),
        )

    def between(self, low: TypedOperand[T], high: TypedOperand[T]) -> Expr[bool]:
        return Expr(
            RustExpr.between(self._lhs_rust(), self._rhs_rust(low), self._rhs_rust(high), False)
        )

    def not_between(self, low: TypedOperand[T], high: TypedOperand[T]) -> Expr[bool]:
        return Expr(
            RustExpr.between(self._lhs_rust(), self._rhs_rust(low), self._rhs_rust(high), True)
        )

    def _jbin[R](self, op: str, val: object, ty: str, out: str | None = None) -> Expr[R]:
        # typing-boundary: JSON/text[] operator rhs is a PgValue scalar or list[str]
        rhs = RustExpr.param(val, ty)  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
        return Expr(RustExpr.binary(self._lhs_rust(), op, rhs), pg_type=out)

    # fmt: off
    def is_true(self) -> Expr[bool]: return Expr(RustExpr.is_bool(self._lhs_rust(), True, False))
    def is_false(self) -> Expr[bool]: return Expr(RustExpr.is_bool(self._lhs_rust(), False, False))
    def is_not_true(self) -> Expr[bool]: return Expr(RustExpr.is_bool(self._lhs_rust(), True, True))
    def is_not_false(self) -> Expr[bool]:
        return Expr(RustExpr.is_bool(self._lhs_rust(), False, True))
    def json_get(self, k: str | int) -> Expr[JsonValue]:
        return self._jbin("->", k, "int4" if isinstance(k, int) else "text", "jsonb")
    def json_text(self, k: str | int) -> Expr[str | None]:
        return self._jbin("->>", k, "int4" if isinstance(k, int) else "text", "text")
    def json_path(self, p: Sequence[str]) -> Expr[JsonValue]:
        return self._jbin("#>", list(p), "text[]", "jsonb")
    def json_has_key(self, key: str) -> Expr[bool]: return self._jbin("?", key, "text")
    def json_path_exists(self, jp: str) -> Expr[bool]: return self._jbin("@?", jp, "text")
    def not_ilike(self, p: str | ValueExpr[str]) -> Expr[bool]: return self._cmp("NOT ILIKE", p)
    def regex(self, p: str | ValueExpr[str]) -> Expr[bool]: return self._cmp("~", p)
    def iregex(self, p: str | ValueExpr[str]) -> Expr[bool]: return self._cmp("~*", p)
    def not_regex(self, p: str | ValueExpr[str]) -> Expr[bool]: return self._cmp("!~", p)
    def not_iregex(self, p: str | ValueExpr[str]) -> Expr[bool]: return self._cmp("!~*", p)
    def contained_by(self, other: ExprArg) -> Expr[bool]: return self._cmp("<@", other)
    def json_path_text(self, *p: str) -> Expr[str | None]:
        return self._jbin("#>>", list(p), "text[]", "text")
    def json_has_any_key(self, ks: Sequence[str]) -> Expr[bool]:
        return self._jbin("?|", list(ks), "text[]")
    def json_has_all_keys(self, ks: Sequence[str]) -> Expr[bool]:
        return self._jbin("?&", list(ks), "text[]")
    def json_delete(self, k: str | int) -> Expr[JsonValue]:
        return self._jbin("json_minus", k, "int4" if isinstance(k, int) else "text", "jsonb")
    def json_delete_path(self, p: Sequence[str]) -> Expr[JsonValue]:
        return self._jbin("#-", list(p), "text[]", "jsonb")
    # fmt: on

    def ts_match(self, query: str | ValueExpr[str] | ValueExpr[str | None]) -> Expr[bool]:
        rhs = (
            query._to_rust_value()
            if isinstance(query, _ToRustValue)
            else RustExpr.param(query, "tsquery")
        )
        return Expr(RustExpr.binary(self._lhs_rust(), "@@", rhs), pg_type="bool")

    def collate(self, collation: str) -> Expr[T]:
        return Expr(RustExpr.collate(self._lhs_rust(), collation), pg_type=self._expr_pg_type())

    def at_time_zone(self, tz: str | Expr[str]) -> Expr[datetime]:
        rhs = tz._rust if isinstance(tz, ExprBase) else RustExpr.param(tz, "text")
        return Expr(RustExpr.at_time_zone(self._lhs_rust(), rhs))


@disjoint_base
class ExprBase:
    __slots__ = ("_alias", "_col_ref", "_func", "_pg_type", "_rust", "_tuple_types")

    def __init__(
        self,
        rust_expr: RustExpr,
        *,
        pg_type: str | None = None,
        alias: str | None = None,
        col_ref: tuple[str | None, str] | None = None,
        tuple_types: tuple[str, ...] | None = None,
        func: _FuncCallSpec | None = None,
    ) -> None:
        self._rust = rust_expr
        self._pg_type = pg_type
        self._alias = alias
        self._col_ref = col_ref
        self._tuple_types = tuple_types
        self._func = func

    def _cmp_lhs(self) -> RustExpr:
        return RustExpr.column(self._alias, None) if self._alias is not None else self._rust

    def _to_rust_value(self) -> RustExpr:
        return self._rust

    def _lhs_rust(self) -> RustExpr:
        return self._cmp_lhs()

    def _expr_pg_type(self) -> str | None:
        return self._pg_type

    def _null_cmp_error(self, op: str) -> TypeError:
        alt = (
            "`.is_null()` or `.is_not_distinct_from(val)`"
            if op == "=="
            else "`.is_not_null()` or `.is_distinct_from(val)`"
        )
        return TypeError(f"Comparing Expr {op} None is forbidden; use {alt}.")

    def _coerce_rhs(self, other: ExprArg) -> RustExpr:
        if isinstance(other, ParamRefBase):
            pg_ty = other.pg_type or self._pg_type
            if pg_ty is None:
                raise TypeError(f"pg.param({other.name!r}) requires an explicit Python or PG type")
            return RustExpr.param_slot(other.name, pg_ty)
        if isinstance(other, ExprBase):
            return other._cmp_lhs()
        if isinstance(other, _ToRustValue):
            return other._to_rust_value()
        if self._tuple_types is not None and isinstance(other, tuple):
            if len(other) != len(self._tuple_types):
                raise ValueError(
                    f"Tuple comparison arity mismatch: expected {len(self._tuple_types)} "
                    f"values, got {len(other)}"
                )
            items = [
                RustExpr.param(val, ty) for val, ty in zip(other, self._tuple_types, strict=True)
            ]
            return RustExpr.tuple_(items)
        return RustExpr.param(other, self._pg_type or _infer_scalar_pg_type(other))

    def _order_spec(self, *, descending: bool, nulls_first: bool, nulls_last: bool) -> OrderSpec:
        col = self._alias or (self._col_ref[1] if self._col_ref is not None else "")
        return OrderSpec(
            column=col,
            descending=descending,
            nulls_first=nulls_first,
            nulls_last=nulls_last,
            expr=self._rust,
        )

    # fmt: off
    def asc(self, *, nulls_first: bool = False, nulls_last: bool = False) -> OrderSpec:
        return self._order_spec(descending=False, nulls_first=nulls_first, nulls_last=nulls_last)
    def desc(self, *, nulls_first: bool = False, nulls_last: bool = False) -> OrderSpec:
        return self._order_spec(descending=True, nulls_first=nulls_first, nulls_last=nulls_last)
    @overload
    def cast[R: PgValue](self, pg_type: str, *, returns: type[R]) -> Expr[R]: ...
    @overload
    def cast(self, pg_type: str, *, returns: None = None) -> Expr[PgValue]: ...
    def cast[R: PgValue](
        self, pg_type: str, *, returns: type[R] | None = None
    ) -> Expr[R] | Expr[PgValue]:
        _ = returns
        return Expr(RustExpr.cast(self._rust, pg_type), pg_type=pg_type)
    # fmt: on


class Expr[T = PgValue](ExprBase, _ExprOpsMixin[T], ValueExpr[T]):
    __slots__ = ()

    def _rhs_rust(self, other: TypedOperand[T]) -> RustExpr:
        # typing-boundary: unbounded Expr[T] operand allows TypeDecorator PyT alongside PgValue
        return self._coerce_rhs(cast(ExprArg, other))

    # fmt: off
    def alias(self, name: str) -> Self:
        return type(self)(self._rust, pg_type=self._pg_type, alias=name,
            col_ref=self._col_ref, tuple_types=self._tuple_types, func=self._func)
    def filter(self, predicate: Expr[bool]) -> Self:
        if self._func is None:
            raise TypeError("`.filter(...)` can only be applied to aggregate expressions")
        spec = replace(self._func, filter_expr=predicate._rust)
        return type(self)(spec.to_rust(), pg_type=self._pg_type, alias=self._alias, func=spec)
    def within_group(self, *order_by: OrderSpec | _Orderable) -> Self:
        if self._func is None:
            raise TypeError("`.within_group(...)` can only be applied to aggregate expressions")
        if not order_by:
            raise ValueError("`.within_group(...)` requires at least one OrderSpec")
        specs = tuple(o if isinstance(o, OrderSpec) else o.asc() for o in order_by)
        spec = replace(self._func, within_group=specs)
        return type(self)(spec.to_rust(), pg_type=self._pg_type, alias=self._alias, func=spec)
    # fmt: on

    def over(
        self,
        *,
        partition_by: Sequence[ExprArg] = (),
        order_by: Sequence[OrderSpec] = (),
        frame: WindowFrame | None = None,
    ) -> Self:
        if self._func is None:
            raise TypeError("`.over(...)` can only be applied to aggregate or window functions")
        if frame is not None and not isinstance(frame, WindowFrame):
            raise TypeError(
                "`.over(frame=...)` requires a typed pg.WindowFrame "
                "(raw SQL frame strings are forbidden)"
            )
        spec = replace(
            self._func,
            partition_by=tuple(_to_rust_arg(p) for p in partition_by),
            order_by=tuple(order_by),
            frame=frame,
        )
        return type(self)(spec.to_rust(), pg_type=self._pg_type, alias=self._alias, func=spec)

    def in_any(
        self, values: Sequence[T] | ParamRef[Sequence[T]] | ParamRef[list[T]] | UntypedParamRef
    ) -> Expr[bool]:
        if isinstance(values, ParamRefBase):
            pg_ty = values.pg_type or self._pg_type
            if pg_ty is None:
                raise TypeError(f"pg.param({values.name!r}) requires an explicit Python or PG type")
            return Expr(RustExpr.eq_any_slot(self._cmp_lhs(), values.name, pg_ty))
        vals: list[PgValue] = list(values)  # type: ignore[arg-type]  # ty: ignore[invalid-assignment]
        elem_ty = self._pg_type or (_infer_scalar_pg_type(vals[0]) if vals else "text")
        return Expr(RustExpr.eq_any(self._cmp_lhs(), vals, elem_ty))

    # fmt: off
    def __and__(self: Expr[bool], other: Expr[bool]) -> Expr[bool]:
        return Expr(RustExpr.binary(self._rust, "AND", other._rust))
    def __or__(self: Expr[bool], other: Expr[bool]) -> Expr[bool]:
        return Expr(RustExpr.binary(self._rust, "OR", other._rust))
    def __invert__(self: Expr[bool]) -> Expr[bool]: return Expr(RustExpr.not_(self._rust))
    # fmt: on
