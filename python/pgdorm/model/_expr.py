from collections.abc import Callable, Sequence
from dataclasses import replace

# Stdlib `datetime` subclasses `date` (overlap) and SQL `__eq__`/`__ne__` return `Expr[bool]`.
from datetime import date, datetime
from datetime import timedelta as _td
from decimal import Decimal as _Dc
from typing import Literal, Never, Protocol, Self, TypeForm, disjoint_base, overload

import pgdorm.model._expr_ops as _eo
from pgdorm._pgdorm import RustExpr, RustPgType
from pgdorm.model._expr_ops import (
    VE as _VE,
)
from pgdorm.model._expr_ops import (
    Orderable,
    OrderSpec,
    ParamRef,
    ParamRefBase,
    TypedOperand,
    UntypedParamRef,
    ValueExpr,
    _call_to_rust_value,
    _FuncCallSpec,
    _infer_scalar_pg_type,
    _to_rust_arg,
    resolve_arith_pg_types,
    resolve_cmp_param_pg_type,
)
from pgdorm.model._types import (
    SCALAR_PG_TYPES,
    CustomType,
    InfixOp,
    JsonValue,
    PgValue,
    QueryBuildError,
    Range,
    TypeFormLike,
    WindowFrame,
    reject_setting_in_expr,
    resolve_pg_type,
    validate_pg_type_name,
)


class _ToRustValue(Protocol):
    def _to_rust_value(self) -> RustExpr: ...


type ExprArg = ExprBase | _ToRustValue | ParamRefBase | PgValue
type PartitionByArg = ExprArg | Sequence[ExprArg]
type OrderByItem = OrderSpec | Orderable
type OrderByArg = OrderByItem | Sequence[OrderByItem]


class _NoColOrigin:
    __slots__ = ()


def _resolve_cast_pg_type(target: str | CustomType | TypeFormLike, *, has_returns: bool) -> str:
    if isinstance(target, str):
        return target
    if isinstance(target, CustomType):
        return validate_pg_type_name(target.pg_type)
    if has_returns:
        raise QueryBuildError(
            "cast(PythonType) infers the return type automatically; do not pass returns="
        )
    return resolve_pg_type(target, col_origin=_NoColOrigin).pg_type.removeprefix("custom:")


def _normalize_partition_by(partition_by: PartitionByArg) -> tuple[RustExpr, ...]:
    if isinstance(partition_by, (str, bytes, bytearray)) or not isinstance(partition_by, Sequence):
        return (_to_rust_arg(partition_by),)
    return tuple(_to_rust_arg(p) for p in partition_by)


def _normalize_order_by_arg(order_by: OrderByArg) -> tuple[OrderSpec, ...]:
    items: tuple[OrderByItem, ...] = (
        tuple(order_by)
        if isinstance(order_by, Sequence) and not isinstance(order_by, (OrderSpec, ExprBase))
        else (order_by,)
    )
    return tuple(o if isinstance(o, OrderSpec) else o.asc() for o in items)


def _raise_missing_expr_attr(cls_name: str, name: str) -> Never:
    if name in ("in_", "is_in"):
        raise AttributeError(
            f"{cls_name!r} object has no attribute {name!r}. "
            "Did you mean '.in_any()'? (pgdorm emits '= ANY($1)' for constant SQL shape)"
        )
    raise AttributeError(f"{cls_name!r} object has no attribute {name!r}")


@disjoint_base
class ExprBase:
    __slots__ = ("_alias", "_col_ref", "_func", "_is_null_lit", "_pg_type", "_rust", "_tuple_types")

    def __init__(
        self,
        rust_expr: RustExpr,
        *,
        pg_type: str | None = None,
        alias: str | None = None,
        col_ref: tuple[str | None, str] | None = None,
        tuple_types: tuple[str, ...] | None = None,
        func: _FuncCallSpec | None = None,
        is_null_lit: bool = False,
    ) -> None:
        self._rust = rust_expr
        self._pg_type = pg_type
        self._alias = alias
        self._col_ref = col_ref
        self._tuple_types = tuple_types
        self._func = func
        self._is_null_lit = is_null_lit

    def _cmp_lhs(self) -> RustExpr:
        if (
            self._alias is not None
            and self._func is not None
            and (
                self._func.partition_by is not None
                or self._func.order_by is not None
                or self._func.frame is not None
            )
        ):
            return RustExpr.column(self._alias, None)
        return self._rust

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

    def _coerce_rhs(self, other: object) -> RustExpr:
        reject_setting_in_expr(other)
        if isinstance(other, ParamRefBase):
            pg_ty = other.pg_type or self._pg_type
            if pg_ty is None:
                raise TypeError(f"pg.param({other.name!r}) requires an explicit Python or PG type")
            return RustExpr.param_slot(other.name, pg_ty)
        if isinstance(other, ExprBase):
            return other._cmp_lhs()
        if (rhs_rust := _call_to_rust_value(other)) is not None:
            return rhs_rust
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
        pg_ty = self._pg_type or _infer_scalar_pg_type(other)
        # typing-boundary: non-expr scalar operand is a PgValue or TypeDecorator PyT
        return RustExpr.param(other, pg_ty)  # ty: ignore[invalid-argument-type]

    def _rust_for_search_path(self, search_path: str | None) -> RustExpr:
        _ = search_path
        return self._rust

    def _order_spec(self, *, descending: bool, nulls_first: bool, nulls_last: bool) -> OrderSpec:
        col = self._alias or (self._col_ref[1] if self._col_ref is not None else "")
        table = (
            None
            if self._alias is not None
            else (self._col_ref[0] if self._col_ref is not None else None)
        )
        return OrderSpec(
            column=col,
            descending=descending,
            nulls_first=nulls_first,
            nulls_last=nulls_last,
            table=table,
            expr=self._rust,
        )

    def asc(self, *, nulls_first: bool = False, nulls_last: bool = False) -> OrderSpec:
        return self._order_spec(descending=False, nulls_first=nulls_first, nulls_last=nulls_last)

    def desc(self, *, nulls_first: bool = False, nulls_last: bool = False) -> OrderSpec:
        return self._order_spec(descending=True, nulls_first=nulls_first, nulls_last=nulls_last)

    def __getattr__(self, name: Never) -> Never:
        _raise_missing_expr_attr(type(self).__name__, name)


def _resolve_cmp_rhs_override(expr_pg_type: str | None, other: object) -> RustExpr | None:
    # perf: hasattr avoids @runtime_checkable Protocol MRO walk on every predicate operand
    if not hasattr(other, "_to_rust_value"):
        override = resolve_cmp_param_pg_type(expr_pg_type, other)
        if override is not None:
            # typing-boundary: mixed numeric scalar override verified by _arith
            return RustExpr.param(other, override)  # ty: ignore[invalid-argument-type]
    return None


type _ArithOp = Literal["+", "-", "*", "/", "%"]

type CmpOp = Literal[
    "=",
    "<>",
    "IS DISTINCT FROM",
    "IS NOT DISTINCT FROM",
    "<",
    "<=",
    ">",
    ">=",
    "LIKE",
    "NOT LIKE",
    "ILIKE",
    "NOT ILIKE",
    "~",
    "~*",
    "!~",
    "!~*",
    "<@",
    "<<",
    "<<=",
    ">>",
    ">>=",
]


_RANGE_ELEM_PG_TYPE: frozendict[str, RustPgType] = frozendict(
    {
        "INT4RANGE": RustPgType.parse("int4"),
        "INT8RANGE": RustPgType.parse("int8"),
        "NUMRANGE": RustPgType.parse("numeric"),
        "TSRANGE": RustPgType.parse("timestamp"),
        "TSTZRANGE": RustPgType.parse("timestamptz"),
        "DATERANGE": RustPgType.parse("date"),
    }
)


def _build_arith_operands(
    self_obj: object,
    lhs_rust: RustExpr,
    expr_pg_type: str | None,
    op: _ArithOp,
    other: object,
    fallback_rhs: Callable[[], RustExpr],
    *,
    rev: bool,
) -> tuple[object, RustExpr, object, RustExpr, str | None]:
    res_pg, other_pg = resolve_arith_pg_types(expr_pg_type, op, other, rev=rev)
    if (
        not isinstance(other, UntypedParamRef)
        and (rhs_rust := _call_to_rust_value(other)) is not None
    ):
        other_rust = rhs_rust
    elif other_pg is not None and not isinstance(other, (str, bytes)):
        # typing-boundary: numeric/temporal scalar bound with promoted PG type
        other_rust = RustExpr.param(other, other_pg)  # ty: ignore[invalid-argument-type]
    else:
        other_rust = fallback_rhs()
    if rev:
        return other, other_rust, self_obj, lhs_rust, res_pg
    return self_obj, lhs_rust, other, other_rust, res_pg


def _build_floordiv_rust(lhs: RustExpr, rhs: RustExpr, *, is_int: bool) -> RustExpr:
    num = RustExpr.cast(lhs, "numeric") if is_int else lhs
    floored = RustExpr.func("floor", [RustExpr.binary(num, "/", rhs)])
    return RustExpr.cast(floored, "int8") if is_int else floored


def _apply_filter_spec(func: _FuncCallSpec | None, predicate: _ExprOpsMixin[bool]) -> _FuncCallSpec:
    if func is None:
        raise TypeError("`.filter(...)` can only be applied to aggregate expressions")
    return replace(func, filter_expr=predicate._to_rust_value())


def _apply_within_group_spec(
    func: _FuncCallSpec | None, order_by: tuple[OrderSpec | Orderable, ...]
) -> _FuncCallSpec:
    if func is None:
        raise TypeError("`.within_group(...)` can only be applied to aggregate expressions")
    if not order_by:
        raise ValueError("`.within_group(...)` requires at least one OrderSpec")
    specs = tuple(o if isinstance(o, OrderSpec) else o.asc() for o in order_by)
    return replace(func, within_group=specs)


def _apply_over_spec(
    func: _FuncCallSpec | None,
    partition_by: PartitionByArg,
    order_by: OrderByArg,
    frame: WindowFrame | None,
) -> _FuncCallSpec:
    if func is None:
        raise TypeError("`.over(...)` can only be applied to aggregate or window functions")
    if frame is not None and not isinstance(frame, WindowFrame):
        raise TypeError(
            "`.over(frame=...)` requires a typed pg.WindowFrame "
            "(raw SQL frame strings are forbidden)"
        )
    return replace(
        func,
        partition_by=_normalize_partition_by(partition_by),
        order_by=_normalize_order_by_arg(order_by),
        frame=frame,
    )


def _build_in_any_rust(
    lhs: RustExpr, pg_type: str | None, values: Sequence[object] | ParamRefBase
) -> RustExpr:
    if isinstance(values, ParamRefBase):
        pg_ty = values.pg_type or pg_type
        if pg_ty is None:
            raise TypeError(f"pg.param({values.name!r}) requires an explicit Python or PG type")
        return RustExpr.eq_any_slot(lhs, values.name, pg_ty)
    vals: list[PgValue] = list(values)  # ty: ignore[invalid-assignment]
    elem_ty = pg_type or (_infer_scalar_pg_type(vals[0]) if vals else "text")
    return RustExpr.eq_any(lhs, vals, elem_ty)


def _build_ne_all_rust(lhs: RustExpr, pg_type: str | None, values: Sequence[object]) -> RustExpr:
    vals: list[PgValue] = list(values)  # ty: ignore[invalid-assignment]
    elem_ty = pg_type or (_infer_scalar_pg_type(vals[0]) if vals else "text")
    return RustExpr.ne_all(lhs, vals, elem_ty)


def _to_rust_or_param(other: object, pg_type: str) -> RustExpr:
    reject_setting_in_expr(other)
    if (rhs_rust := _call_to_rust_value(other)) is not None:
        return rhs_rust
    # typing-boundary: non-_ToRustValue operand is a scalar literal for the given PG type
    return RustExpr.param(other, pg_type)  # ty: ignore[invalid-argument-type]


def _coerce_param_or_rust(value: object, *, default_pg_type: str) -> RustExpr | None:
    reject_setting_in_expr(value)
    if isinstance(value, ParamRefBase):
        return RustExpr.param_slot(value.name, value.pg_type or default_pg_type)
    return _call_to_rust_value(value)


def _json_key_rust(key: object) -> RustExpr:
    if (rust := _coerce_param_or_rust(key, default_pg_type="text")) is not None:
        return rust
    if isinstance(key, str):
        return RustExpr.param(key, "text")
    if isinstance(key, int) and not isinstance(key, bool):
        return RustExpr.param(key, "int4")
    raise TypeError(f"JSONB key must be str or int, got {type(key).__name__}")


def _json_str_key_rust(key: object) -> RustExpr:
    if (rust := _coerce_param_or_rust(key, default_pg_type="text")) is not None:
        return rust
    if isinstance(key, str):
        return RustExpr.param(key, "text")
    raise TypeError(f".json_has_key(...) expects a str key, got {type(key).__name__}")


def _json_contains_rust(value: object) -> RustExpr:
    if (rust := _coerce_param_or_rust(value, default_pg_type="jsonb")) is not None:
        return rust
    # typing-boundary: JSONB containment probe accepts Pydantic model, dataclass, or JSON dict/list
    return RustExpr.param(value, "jsonb")  # ty: ignore[invalid-argument-type]


def _json_keys_rust(keys: object, *, method: str) -> RustExpr:
    if (rust := _coerce_param_or_rust(keys, default_pg_type="text[]")) is not None:
        return rust
    if isinstance(keys, (str, bytes, bytearray)) or not isinstance(keys, Sequence):
        raise TypeError(f".{method}(...) expects a sequence of str keys, got {type(keys).__name__}")
    key_list = list(keys)
    if not all(isinstance(k, str) for k in key_list):
        raise TypeError(f".{method}(...) keys must all be str")
    return RustExpr.param(key_list, "text[]")


type _M[X] = _ExprOpsMixin[X]

type _MOpt[X] = _ExprOpsMixin[X] | _ExprOpsMixin[X | None]

type _NumMixin = _MOpt[_Dc] | _MOpt[float] | _MOpt[int]

type _TOp[X] = TypedOperand[X]


class _ExprOpsMixin[T]:
    __slots__ = ()
    __hash__ = None

    # fmt: off
    def _expr_value_type(self) -> T: raise NotImplementedError  # pragma: no cover
    def _lhs_rust(self) -> RustExpr: raise NotImplementedError  # pragma: no cover
    def _to_rust_value(self) -> RustExpr: raise NotImplementedError  # pragma: no cover
    def _rhs_rust(self, other: T | ValueExpr[T] | UntypedParamRef) -> RustExpr:
        raise NotImplementedError  # pragma: no cover
    def _expr_pg_type(self) -> str | None: raise NotImplementedError  # pragma: no cover
    def _null_cmp_error(self, op: str) -> TypeError: raise NotImplementedError  # pragma: no cover
    # fmt: on

    def _cmp_rhs(self, other: object) -> RustExpr:
        override = _resolve_cmp_rhs_override(self._expr_pg_type(), other)
        if override is not None:
            return override
        # typing-boundary: overloaded operand delegated to subclass _rhs_rust
        return self._rhs_rust(other)  # ty: ignore[invalid-argument-type]

    def _cmp(self, op: CmpOp, other: object) -> Expr[bool]:
        return _binary_expr(op, self, self._lhs_rust(), other, self._cmp_rhs(other))

    # fmt: off
    @overload
    def __eq__(self: _NumMixin, other: _eo.NumAny) -> Expr[bool]: ...
    @overload
    def __eq__(self, other: TypedOperand[T] | _VE[T | None]) -> Expr[bool]: ...
    def __eq__(self, other: object) -> Expr[bool]:  # ty: ignore[incompatible-method-override]
        if other is None or (isinstance(other, ExprBase) and other._is_null_lit):
            raise self._null_cmp_error("==")
        return self._cmp("=", other)
    @overload
    def __ne__(self: _NumMixin, other: _eo.NumAny) -> Expr[bool]: ...
    @overload
    def __ne__(self, other: TypedOperand[T] | _VE[T | None]) -> Expr[bool]: ...
    def __ne__(self, other: object) -> Expr[bool]:  # ty: ignore[incompatible-method-override]
        if other is None or (isinstance(other, ExprBase) and other._is_null_lit):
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
    def is_null(self) -> Expr[bool]:
        return _unary_expr(RustExpr.is_null, self, self._lhs_rust())
    def is_not_null(self) -> Expr[bool]:
        return _unary_expr(RustExpr.is_not_null, self, self._lhs_rust())
    def is_distinct_from(self, o: _TOp[T]) -> Expr[bool]: return self._cmp("IS DISTINCT FROM", o)
    def is_not_distinct_from(self, o: _TOp[T]) -> Expr[bool]:
        return self._cmp("IS NOT DISTINCT FROM", o)
    def like(self, p: str | ValueExpr[str]) -> Expr[bool]: return self._cmp("LIKE", p)
    def not_like(self, p: str | ValueExpr[str]) -> Expr[bool]: return self._cmp("NOT LIKE", p)
    def ilike(self, p: str | ValueExpr[str]) -> Expr[bool]: return self._cmp("ILIKE", p)
    # fmt: on

    def _arith_expr(self, op: _ArithOp, other: object, *, rev: bool = False) -> ExprBase:
        def _fb() -> RustExpr:
            # typing-boundary: fallback scalar/UntypedParamRef delegated to subclass _rhs_rust
            return self._rhs_rust(other)  # ty: ignore[invalid-argument-type]

        lhs_obj, lhs_r, rhs_obj, rhs_r, res_pg = _build_arith_operands(
            self, self._lhs_rust(), self._expr_pg_type(), op, other, _fb, rev=rev
        )
        return _binary_expr(op, lhs_obj, lhs_r, rhs_obj, rhs_r, pg_type=res_pg)

    def _floordiv_expr(self, other: object, *, rev: bool = False) -> ExprBase:
        def _fb() -> RustExpr:
            # typing-boundary: fallback scalar/UntypedParamRef delegated to subclass _rhs_rust
            return self._rhs_rust(other)  # ty: ignore[invalid-argument-type]

        lhs_obj, lhs_r, rhs_obj, rhs_r, res_pg = _build_arith_operands(
            self, self._lhs_rust(), self._expr_pg_type(), "/", other, _fb, rev=rev
        )
        is_int = res_pg not in ("numeric", "float8")
        out_pg = "int8" if is_int else res_pg
        return _make_expr(
            _build_floordiv_rust(lhs_r, rhs_r, is_int=is_int),
            lhs_obj,
            rhs_obj,
            pg_type=out_pg,
            recompile=lambda sp: _build_floordiv_rust(
                _resolve_rust_sp(lhs_obj, sp, lhs_r),
                _resolve_rust_sp(rhs_obj, sp, rhs_r),
                is_int=is_int,
            ),
        )

    # fmt: off
    @overload
    def __add__(self, other: TypedOperand[T]) -> Expr[T]: ...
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
    def __sub__(self, other: TypedOperand[T]) -> Expr[T]: ...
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
    def __mul__(self, other: TypedOperand[T]) -> Expr[T]: ...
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
    def __truediv__(self, other: TypedOperand[T]) -> Expr[T]: ...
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
    def __radd__(self, other: TypedOperand[T]) -> Expr[T]: ...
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
    def __rsub__(self, other: TypedOperand[T]) -> Expr[T]: ...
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
    def __rmul__(self, other: TypedOperand[T]) -> Expr[T]: ...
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
    def __rtruediv__(self, other: TypedOperand[T]) -> Expr[T]: ...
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
    def __rtruediv__(self, other: object) -> ExprBase: return self._arith_expr("/", other, rev=True)
    @overload
    def __floordiv__[N: (int, float, _Dc)](self: _M[N], other: TypedOperand[N]) -> Expr[N]: ...
    @overload
    def __floordiv__[N: (int, float, _Dc)](self: _M[N], o: _VE[N | None]) -> Expr[N | None]: ...
    @overload
    def __floordiv__[N: (int, float, _Dc)](
        self: _M[N | None], other: _eo.OptOp[N]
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
    def __floordiv__[N: (_Dc, float)](
        self: _M[int | None], other: _eo.Val[N] | _VE[N | None]
    ) -> Expr[N | None]: ...
    @overload
    def __floordiv__(
        self: _M[int | _Dc | None],
        other: _eo.IntOpt | _eo.Val[_Dc] | _VE[_Dc | None],
    ) -> Expr[int | _Dc | None]: ...
    def __floordiv__(self, other: object) -> ExprBase: return self._floordiv_expr(other)
    @overload
    def __rfloordiv__[N: (int, float, _Dc)](self: _M[N], other: TypedOperand[N]) -> Expr[N]: ...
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
    def __rfloordiv__(
        self: _M[int | _Dc | None], other: int | _Dc
    ) -> Expr[int | _Dc | None]: ...
    def __rfloordiv__(self, other: object) -> ExprBase:
        return self._floordiv_expr(other, rev=True)
    def _bin(self, op: Literal["%", "||"], other: TypedOperand[T]) -> Expr[T]:
        return _binary_expr(
            op, self, self._lhs_rust(), other, self._rhs_rust(other), pg_type=self._expr_pg_type()
        )
    def __mod__(self, other: TypedOperand[T]) -> Expr[T]: return self._bin("%", other)
    def concat(self, other: TypedOperand[T]) -> Expr[T]: return self._bin("||", other)
    def _between(self, lo: TypedOperand[T], hi: TypedOperand[T], neg: bool) -> Expr[bool]:
        lhs_r, lo_r, hi_r = self._lhs_rust(), self._rhs_rust(lo), self._rhs_rust(hi)
        return _make_expr(
            RustExpr.between(lhs_r, lo_r, hi_r, neg),
            self,
            lo,
            hi,
            recompile=lambda sp: RustExpr.between(
                _resolve_rust_sp(self, sp, lhs_r),
                _resolve_rust_sp(lo, sp, lo_r),
                _resolve_rust_sp(hi, sp, hi_r),
                neg,
            ),
        )
    def between(self, lo: TypedOperand[T], hi: TypedOperand[T]) -> Expr[bool]:
        return self._between(lo, hi, False)
    def not_between(self, lo: TypedOperand[T], hi: TypedOperand[T]) -> Expr[bool]:
        return self._between(lo, hi, True)
    def _isb(self, v: bool, neg: bool) -> Expr[bool]:
        return _unary_expr(lambda r: RustExpr.is_bool(r, v, neg), self, self._lhs_rust())
    def is_true(self) -> Expr[bool]: return self._isb(True, False)
    def is_false(self) -> Expr[bool]: return self._isb(False, False)
    def is_not_true(self) -> Expr[bool]: return self._isb(True, True)
    def is_not_false(self) -> Expr[bool]: return self._isb(False, True)
    def not_ilike(self, p: str | ValueExpr[str]) -> Expr[bool]: return self._cmp("NOT ILIKE", p)
    def regex(self, p: str | ValueExpr[str]) -> Expr[bool]: return self._cmp("~", p)
    def iregex(self, p: str | ValueExpr[str]) -> Expr[bool]: return self._cmp("~*", p)
    def not_regex(self, p: str | ValueExpr[str]) -> Expr[bool]: return self._cmp("!~", p)
    def not_iregex(self, p: str | ValueExpr[str]) -> Expr[bool]: return self._cmp("!~*", p)
    def overlaps(self, other: TypedOperand[T]) -> Expr[bool]:
        return _binary_expr("&&", self, self._lhs_rust(), other, self._rhs_rust(other))
    def contains(self, other: ExprArg) -> Expr[bool]:
        lhs_pg = self._expr_pg_type() or ""
        elem_pg = _RANGE_ELEM_PG_TYPE.get(lhs_pg.removeprefix("custom:").upper())
        if elem_pg is not None and not (
            isinstance(other, (ParamRefBase, ExprBase, Range)) or hasattr(other, "_to_rust_value")
        ):
            rhs = RustExpr.param(other, elem_pg)
        else:
            rhs = self._rhs_rust(other)  # ty: ignore[invalid-argument-type]
        return _binary_expr("@>", self, self._lhs_rust(), other, rhs)
    def contained_by(self, other: ExprArg) -> Expr[bool]: return self._cmp("<@", other)
    def inet_contained_by(self, other: ExprArg) -> Expr[bool]: return self._cmp("<<", other)
    def inet_contained_by_or_eq(self, other: ExprArg) -> Expr[bool]: return self._cmp("<<=", other)
    def inet_contains(self, other: ExprArg) -> Expr[bool]: return self._cmp(">>", other)
    def inet_contains_or_eq(self, other: ExprArg) -> Expr[bool]: return self._cmp(">>=", other)
    def _ltree[R](
        self, op: Literal["@>", "<@", "~", "||"], other: ExprArg, rhs_ty: str, out_ty: str
    ) -> Expr[R]:
        return _binary_expr(
            op, self, self._lhs_rust(), other, _to_rust_or_param(other, rhs_ty), pg_type=out_ty
        )
    def ltree_ancestor_of(self, other: ExprArg) -> Expr[bool]:
        return self._ltree("@>", other, "ltree", "bool")
    def ltree_descendant_of(self, other: ExprArg) -> Expr[bool]:
        return self._ltree("<@", other, "ltree", "bool")
    def ltree_match(self, pattern: ExprArg) -> Expr[bool]:
        return self._ltree("~", pattern, "lquery", "bool")
    def ltree_concat(self, other: ExprArg) -> Expr[str]:
        return self._ltree("||", other, "ltree", "ltree")
    def ts_match(self, q: str | ValueExpr[str] | ValueExpr[str | None]) -> Expr[bool]:
        return _binary_expr(
            "@@", self, self._lhs_rust(), q, _to_rust_or_param(q, "tsquery"), pg_type="bool"
        )
    def json_get(
        self, key: str | int | ValueExpr[str] | ValueExpr[int] | UntypedParamRef
    ) -> Expr[JsonValue]:
        return _binary_expr("->", self, self._lhs_rust(), key, _json_key_rust(key), pg_type="jsonb")
    def json_text(
        self, key: str | int | ValueExpr[str] | ValueExpr[int] | UntypedParamRef
    ) -> Expr[str | None]:
        return _binary_expr("->>", self, self._lhs_rust(), key, _json_key_rust(key), pg_type="text")
    def json_contains(self, value: object) -> Expr[bool]:
        return _binary_expr(
            "@>", self, self._lhs_rust(), value, _json_contains_rust(value), pg_type="bool"
        )
    def json_has_key(self, key: str | ValueExpr[str] | UntypedParamRef) -> Expr[bool]:
        return _binary_expr(
            "?", self, self._lhs_rust(), key, _json_str_key_rust(key), pg_type="bool"
        )
    def json_has_any_key(
        self,
        keys: Sequence[str]
        | ValueExpr[list[str]]
        | ParamRef[Sequence[str]]
        | ParamRef[list[str]]
        | UntypedParamRef,
    ) -> Expr[bool]:
        return _binary_expr(
            "?|",
            self,
            self._lhs_rust(),
            keys,
            _json_keys_rust(keys, method="json_has_any_key"),
            pg_type="bool",
        )
    def json_has_all_keys(
        self,
        keys: Sequence[str]
        | ValueExpr[list[str]]
        | ParamRef[Sequence[str]]
        | ParamRef[list[str]]
        | UntypedParamRef,
    ) -> Expr[bool]:
        return _binary_expr(
            "?&",
            self,
            self._lhs_rust(),
            keys,
            _json_keys_rust(keys, method="json_has_all_keys"),
            pg_type="bool",
        )
    def op[R = PgValue](self, operator: InfixOp[R], rhs: ExprArg) -> Expr[R]:
        if not isinstance(operator, InfixOp):
            raise TypeError(
                f".op(...) requires a typed pg.InfixOp descriptor, got {type(operator).__name__}"
            )
        reject_setting_in_expr(rhs)
        lhs_r = self._lhs_rust()
        # typing-boundary: InfixOp operand validated by PostgreSQL operator type rules
        rhs_r = self._rhs_rust(rhs)  # ty: ignore[invalid-argument-type]
        return _make_expr(
            RustExpr.custom_op(lhs_r, operator.symbol, rhs_r),
            self,
            rhs,
            pg_type=SCALAR_PG_TYPES.get(operator.returns),
            recompile=lambda sp: RustExpr.custom_op(
                _resolve_rust_sp(self, sp, lhs_r),
                operator.symbol,
                _resolve_rust_sp(rhs, sp, rhs_r),
            ),
        )
    def collate(self, collation: str) -> Expr[T]:
        return _unary_expr(
            lambda r: RustExpr.collate(r, collation),
            self,
            self._lhs_rust(),
            pg_type=self._expr_pg_type(),
        )
    def at_time_zone(self, tz: str | Expr[str]) -> Expr[datetime]:
        lhs_r = self._lhs_rust()
        rhs_r = tz._rust if isinstance(tz, ExprBase) else RustExpr.param(tz, "text")
        return _make_expr(
            RustExpr.at_time_zone(lhs_r, rhs_r),
            self,
            tz,
            recompile=lambda sp: RustExpr.at_time_zone(
                _resolve_rust_sp(self, sp, lhs_r),
                _resolve_rust_sp(tz, sp, rhs_r),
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
        sql_ty = _resolve_cast_pg_type(pg_type, has_returns=returns is not None)
        return _unary_expr(
            lambda r: RustExpr.cast(r, sql_ty), self, self._lhs_rust(), pg_type=sql_ty
        )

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


def _validate_expr_alias(name: str) -> str:
    if not isinstance(name, str) or not name.strip():
        raise QueryBuildError("Expression .alias(...) requires a non-empty alias name")
    return name


class Expr[T = PgValue](ExprBase, _ExprOpsMixin[T], ValueExpr[T]):
    __slots__ = ()

    def _rhs_rust(self, other: TypedOperand[T]) -> RustExpr:
        return self._coerce_rhs(other)

    # fmt: off
    def alias(self, name: str) -> AliasedExpr[T]:
        _validate_expr_alias(name)
        return AliasedExpr(self._rust, pg_type=self._pg_type, alias=name,
            col_ref=self._col_ref, tuple_types=self._tuple_types, func=self._func)
    def _with_func(self, spec: _eo._FuncCallSpec) -> Self:
        return type(self)(spec.to_rust(), pg_type=self._pg_type, alias=self._alias, func=spec)
    def filter(self, predicate: _M[bool]) -> Self:
        return self._with_func(_apply_filter_spec(self._func, predicate))
    def within_group(self, *order_by: OrderSpec | _eo.Orderable) -> Self:
        return self._with_func(_apply_within_group_spec(self._func, order_by))
    def over(self, *, partition_by: PartitionByArg = (), order_by: OrderByArg = (),
        frame: WindowFrame | None = None) -> Self:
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

    # fmt: on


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
        func: _FuncCallSpec | None = None,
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


def _collect_subqueries(*sources: object) -> tuple[object, ...]:
    return tuple(sub for src in sources for sub in getattr(src, "_subqueries", ()))


def _resolve_rust_sp(val: object, search_path: str | None, fallback: RustExpr) -> RustExpr:
    if isinstance(val, _SubqueryCarrierExpr):
        return val._rust_for_search_path(search_path)
    return fallback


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


type _BinaryExprOp = (
    CmpOp | _ArithOp | Literal["AND", "OR", "||", "&&", "@>", "@@", "->", "->>", "?", "?|", "?&"]
)


def _binary_expr[R](
    op: _BinaryExprOp,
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
        recompile=lambda sp: RustExpr.binary(
            _resolve_rust_sp(lhs, sp, lhs_rust),
            op,
            _resolve_rust_sp(rhs, sp, rhs_rust),
        ),
        pg_type=pg_type,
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
        recompile=lambda sp: fn(_resolve_rust_sp(src, sp, src_rust)),
        pg_type=pg_type,
    )


type BoolPredicate = _ExprOpsMixin[bool]


def coerce_bool_predicate(pred: BoolPredicate, *, context: str) -> Expr[bool]:
    """Coerce a typed boolean `Expr[bool]` or `Col[bool]` into an `Expr[bool]`."""
    if isinstance(pred, Expr):
        return pred
    if isinstance(pred, _ExprOpsMixin):
        pg_type = pred._expr_pg_type()
        if pg_type != "bool":
            raise TypeError(
                f"{context} expects a boolean pg.Expr[bool] or pg.Col[bool], "
                f"got {type(pred).__name__} with PG type {pg_type!r}."
            )
        return Expr(pred._to_rust_value(), pg_type="bool")
    raise TypeError(
        f"{context} expects a typed pg.Expr[bool] or pg.Col[bool], got {type(pred).__name__}."
    )


def _combine_bool(exprs: Sequence[_M[bool] | None], op: Literal["AND", "OR"]) -> Expr[bool] | None:
    present = [e for e in exprs if e is not None]
    if not present:
        return None
    first = present[0]
    acc: Expr[bool] = (
        first if isinstance(first, Expr) else Expr(first._to_rust_value(), pg_type="bool")
    )
    for e in present[1:]:
        acc = _binary_expr(op, acc, acc._rust, e, e._to_rust_value())
    return acc


@overload
def and_(first: _M[bool], /, *rest: _M[bool] | None) -> Expr[bool]: ...


@overload
def and_(*exprs: _M[bool] | None) -> Expr[bool] | None: ...


def and_(*exprs: _M[bool] | None) -> Expr[bool] | None:
    """Combine non-`None` boolean predicates with SQL `AND`, returning `None` if all are `None`."""
    return _combine_bool(exprs, "AND")


@overload
def or_(first: _M[bool], /, *rest: _M[bool] | None) -> Expr[bool]: ...


@overload
def or_(*exprs: _M[bool] | None) -> Expr[bool] | None: ...


def or_(*exprs: _M[bool] | None) -> Expr[bool] | None:
    """Combine non-`None` boolean predicates with SQL `OR`, returning `None` if all are `None`."""
    return _combine_bool(exprs, "OR")
