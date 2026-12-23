"""Stateless AST builders for PostgreSQL array mutation helpers."""

from collections.abc import Callable, Sequence
from typing import Literal

from pgdorm._pgdorm import RustExpr
from pgdorm.model._expr._core import (
    ExprBase,
    _collect_subqueries,
    _reject_null_operand,
    _resolve_rust_sp,
)
from pgdorm.model._expr._expr_build import (
    SlotBinders,
    _ExprLhs,
    collect_pair_slot_binders,
    collect_slot_binders,
)
from pgdorm.model._expr._expr_ops import (
    ParamRefBase,
    _call_to_rust_value,
    _infer_scalar_pg_type,
)
from pgdorm.model._expr._types_custom import reject_setting_in_expr

type ArrayMutFunc = Literal[
    "array_append",
    "array_prepend",
    "array_cat",
    "array_remove",
    "array_replace",
]

type _ArrayMutParts = tuple[
    RustExpr,
    tuple[object, ...],
    Callable[[str | None], RustExpr],
    SlotBinders,
    str | None,
]


def strip_array_elem_pg_type(pg_type: str | None, *, method: str) -> str | None:
    if pg_type is None:
        return None
    if not pg_type.endswith("[]"):
        raise TypeError(
            f".{method}(...) requires an array expression (PG type ending with '[]'), "
            f"got {pg_type!r}"
        )
    return pg_type[:-2]


def _bind_array_elem(elem_pg: str | None, value: object, *, method: str) -> RustExpr:
    reject_setting_in_expr(value)
    _reject_null_operand(value, op=f".{method}()")
    if isinstance(value, ParamRefBase):
        pg_ty = value.pg_type or elem_pg
        if pg_ty is None:
            raise TypeError(f"pg.param({value.name!r}) requires an explicit Python or PG type")
        return RustExpr.param_slot(value.name, pg_ty)
    if isinstance(value, ExprBase):
        return value._cmp_lhs()
    if (rust_val := _call_to_rust_value(value)) is not None:
        return rust_val
    pg_ty = elem_pg or _infer_scalar_pg_type(value)
    # typing-boundary: non-expr scalar array element is a wire PgValue
    return RustExpr.param(value, pg_ty)  # ty: ignore[invalid-argument-type]


def _bind_array_operand(lhs_pg: str | None, other: object, *, method: str) -> RustExpr:
    reject_setting_in_expr(other)
    _reject_null_operand(other, op=f".{method}()")
    if isinstance(other, ParamRefBase):
        pg_ty = other.pg_type or lhs_pg
        if pg_ty is None:
            raise TypeError(f"pg.param({other.name!r}) requires an explicit Python or PG type")
        return RustExpr.param_slot(other.name, pg_ty)
    if isinstance(other, ExprBase):
        return other._cmp_lhs()
    if (rust_val := _call_to_rust_value(other)) is not None:
        return rust_val
    if isinstance(other, (str, bytes, bytearray, memoryview)) or not isinstance(other, Sequence):
        raise TypeError(
            f".{method}(...) expects a sequence or array expression, got {type(other).__name__}"
        )
    vals = list(other)
    if any(v is None or (isinstance(v, ExprBase) and v._is_null_lit) for v in vals):
        _reject_null_operand(None, op=f".{method}()")
    arr_pg = lhs_pg or (f"{_infer_scalar_pg_type(vals[0])}[]" if vals else "text[]")
    return RustExpr.param(vals, arr_pg)


def _order_args(func_name: ArrayMutFunc, lhs_r: RustExpr, op_rs: list[RustExpr]) -> list[RustExpr]:
    return [op_rs[0], lhs_r] if func_name == "array_prepend" else [lhs_r, *op_rs]


def build_array_mut_parts(
    func_name: ArrayMutFunc,
    lhs: _ExprLhs,
    *operands: object,
) -> _ArrayMutParts:
    lhs_rust, lhs_pg = lhs._lhs_rust(), lhs._expr_pg_type()
    elem_pg = strip_array_elem_pg_type(lhs_pg, method=func_name)
    if func_name == "array_cat":
        op = operands[0]
        op_r = _bind_array_operand(lhs_pg, op, method=func_name)
        rust = RustExpr.func(func_name, [lhs_rust, op_r])
        return (
            rust,
            _collect_subqueries(lhs, op),
            lambda sp: RustExpr.func(
                func_name,
                [_resolve_rust_sp(lhs, sp, lhs_rust), _resolve_rust_sp(op, sp, op_r)],
            ),
            collect_pair_slot_binders(lhs, op),
            lhs_pg,
        )
    op_rs = [_bind_array_elem(elem_pg, op, method=func_name) for op in operands]
    rust = RustExpr.func(func_name, _order_args(func_name, lhs_rust, op_rs))

    def _recompile(sp: str | None) -> RustExpr:
        lr = _resolve_rust_sp(lhs, sp, lhs_rust)
        ors = [_resolve_rust_sp(op, sp, r) for op, r in zip(operands, op_rs, strict=True)]
        return RustExpr.func(func_name, _order_args(func_name, lr, ors))

    return (
        rust,
        _collect_subqueries(lhs, *operands),
        _recompile,
        collect_slot_binders(lhs, *operands),
        lhs_pg,
    )
