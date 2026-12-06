from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import Literal, disjoint_base

from pgdorm._pgdorm import RustExpr
from pgdorm.model._arith import resolve_arith_pg_types, resolve_cmp_param_pg_type
from pgdorm.model._expr_ops import (
    OrderSpec,
    ParamRefBase,
    _FuncCallSpec,
    _infer_scalar_pg_type,
    _Orderable,
    _to_rust_arg,
    _ToRustValue,
)
from pgdorm.model._types import PgValue
from pgdorm.model._window import WindowFrame

type ExprArg = ExprBase | _ToRustValue | ParamRefBase | PgValue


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

    def asc(self, *, nulls_first: bool = False, nulls_last: bool = False) -> OrderSpec:
        return self._order_spec(descending=False, nulls_first=nulls_first, nulls_last=nulls_last)

    def desc(self, *, nulls_first: bool = False, nulls_last: bool = False) -> OrderSpec:
        return self._order_spec(descending=True, nulls_first=nulls_first, nulls_last=nulls_last)


def _resolve_cmp_rhs_override(expr_pg_type: str | None, other: object) -> RustExpr | None:
    if not isinstance(other, _ToRustValue):
        override = resolve_cmp_param_pg_type(expr_pg_type, other)
        if override is not None:
            # typing-boundary: mixed numeric scalar override verified by _arith
            return RustExpr.param(other, override)  # ty: ignore[invalid-argument-type]
    return None


type _ArithOp = Literal["+", "-", "*", "/", "%"]
type _CmpOp = Literal[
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
]
type _JsonOp = Literal[
    "->", "->>", "#>", "#>>", "?", "?|", "?&", "json_minus", "#-", "@?", "LIKE", "NOT LIKE", "ILIKE"
]


def _build_arith_rust(
    lhs_rust: RustExpr,
    expr_pg_type: str | None,
    op: _ArithOp,
    other: object,
    fallback_rhs: Callable[[], RustExpr],
    *,
    rev: bool,
) -> tuple[RustExpr, str | None]:
    res_pg, other_pg = resolve_arith_pg_types(expr_pg_type, op, other, rev=rev)
    if isinstance(other, _ToRustValue):
        other_rust = other._to_rust_value()
    elif other_pg is not None and not isinstance(other, (str, bytes)):
        # typing-boundary: numeric/temporal scalar bound with promoted PG type
        other_rust = RustExpr.param(other, other_pg)  # ty: ignore[invalid-argument-type]
    else:
        other_rust = fallback_rhs()
    lhs, rhs = (other_rust, lhs_rust) if rev else (lhs_rust, other_rust)
    return RustExpr.binary(lhs, op, rhs), res_pg


def _apply_filter_spec(func: _FuncCallSpec | None, predicate: ExprBase) -> _FuncCallSpec:
    if func is None:
        raise TypeError("`.filter(...)` can only be applied to aggregate expressions")
    return replace(func, filter_expr=predicate._rust)


def _apply_within_group_spec(
    func: _FuncCallSpec | None, order_by: tuple[OrderSpec | _Orderable, ...]
) -> _FuncCallSpec:
    if func is None:
        raise TypeError("`.within_group(...)` can only be applied to aggregate expressions")
    if not order_by:
        raise ValueError("`.within_group(...)` requires at least one OrderSpec")
    specs = tuple(o if isinstance(o, OrderSpec) else o.asc() for o in order_by)
    return replace(func, within_group=specs)


def _apply_over_spec(
    func: _FuncCallSpec | None,
    partition_by: Sequence[ExprArg],
    order_by: Sequence[OrderSpec],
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
        partition_by=tuple(_to_rust_arg(p) for p in partition_by),
        order_by=tuple(order_by),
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


def _ts_match_rhs(query: object) -> RustExpr:
    if isinstance(query, _ToRustValue):
        return query._to_rust_value()
    # typing-boundary: non-_ToRustValue query is str tsquery literal
    return RustExpr.param(query, "tsquery")  # ty: ignore[invalid-argument-type]
