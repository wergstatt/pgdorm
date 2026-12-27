"""Arithmetic, comparison, and coercion helpers for SQL expressions."""

import dataclasses
from decimal import Decimal

from pgdorm.model._expr._ast import (
    BinaryOpNode,
    CastNode,
    ColNode,
    CompareNode,
    ExprNode,
    FuncNode,
    LitNode,
    ParamNode,
    TupleNode,
)
from pgdorm.model._expr._expr_base import ExprBase
from pgdorm.model._expr._setting import ParamRef, SettingBase, SlotBinder, UntypedParamRef
from pgdorm.model._expr._types import infer_scalar_pg_type

_INT_TYPES = frozenset({"int2", "int4", "int8"})
_FLOAT_TYPES = frozenset({"float4", "float8"})
_NUM_TYPES = _INT_TYPES | _FLOAT_TYPES | frozenset({"numeric"})
_DATE_TYPES = frozenset({"date"})
_TS_TYPES = frozenset({"timestamp", "timestamptz"})


def reject_setting(val: object) -> None:
    if isinstance(val, SettingBase):
        raise TypeError(
            "Use setting.current() inside SQL expressions instead of passing Setting directly."
        )


def reject_null_operand(val: object, *, ctx: str = "comparison") -> None:
    reject_setting(val)
    if val is None or (isinstance(val, ExprBase) and val._is_null_lit):
        raise TypeError(
            f"SQL NULL / None is forbidden in {ctx}; use .is_null() / .is_not_null() instead."
        )


def reject_bool_arith(val: object) -> None:
    if isinstance(val, bool):
        raise TypeError("Cannot use boolean in arithmetic expression.")


def to_expr_node(
    val: object,
    *,
    expected_pg_type: str | None = None,
    col_binder: SlotBinder | None = None,
) -> tuple[ExprNode, tuple[tuple[str, SlotBinder], ...]]:
    reject_setting(val)
    if isinstance(val, ExprNode):
        return val, ()
    if isinstance(val, ExprBase):
        return val._as_expr_node(), val._slot_binders
    if isinstance(val, ParamRef):
        b = val.binder or col_binder
        binders_out = ((val.name, b),) if b is not None else ()
        return ParamNode(name=val.name, pg_type=val.pg_type, binder=b), binders_out
    if isinstance(val, UntypedParamRef):
        if expected_pg_type is None:
            raise TypeError(
                f"ParamRef({val.name!r}) requires an explicit Python or PG type in this position."
            )
        binders_out = ((val.name, col_binder),) if col_binder is not None else ()
        return ParamNode(name=val.name, pg_type=expected_pg_type, binder=col_binder), binders_out
    return _literal_to_node(val, expected_pg_type=expected_pg_type, col_binder=col_binder), ()


def _literal_to_node(
    val: object,
    *,
    expected_pg_type: str | None,
    col_binder: SlotBinder | None,
) -> LitNode:
    if val is None:
        return LitNode(value=None, pg_type=expected_pg_type or "text", is_null_lit=True)
    bound = col_binder.bind(val) if col_binder is not None else val
    pg_t = expected_pg_type or infer_scalar_pg_type(bound)
    if pg_t is None and (
        (dataclasses.is_dataclass(val) and not isinstance(val, type)) or hasattr(val, "model_dump")
    ):
        pg_t = "jsonb"
    return LitNode(value=bound, pg_type=pg_t)


def _infer_temporal_arith(op: str, left_ty: str | None, right_ty: str | None) -> str | None:
    if left_ty in _DATE_TYPES:
        if op == "-" and right_ty in _DATE_TYPES:
            return "int4"
        return "date" if op in ("+", "-") else None
    if left_ty in _TS_TYPES:
        if op == "-" and right_ty in _TS_TYPES:
            return "interval"
        return left_ty if op in ("+", "-") else None
    if left_ty == "interval" or right_ty == "interval":
        return "interval"
    return None


def infer_arith_pg_type(op: str, left_ty: str | None, right_ty: str | None) -> str | None:
    temp = _infer_temporal_arith(op, left_ty, right_ty)
    if temp is not None:
        return temp
    if left_ty is None or right_ty is None:
        return None
    if "numeric" in (left_ty, right_ty):
        return "numeric"
    if left_ty in _FLOAT_TYPES or right_ty in _FLOAT_TYPES:
        return "float8"
    if left_ty in _INT_TYPES and right_ty in _INT_TYPES:
        return "int8" if "int8" in (left_ty, right_ty) else left_ty
    return left_ty


def build_floordiv_node(
    lhs: ExprNode,
    rhs: ExprNode,
    left_ty: str | None,
    right_ty: str | None,
) -> tuple[ExprNode, str | None]:
    if left_ty in _INT_TYPES and right_ty in _INT_TYPES:
        num_div = BinaryOpNode(op="/", left=CastNode(expr=lhs, pg_type="numeric"), right=rhs)
        return CastNode(expr=FuncNode(name="floor", args=(num_div,)), pg_type="int8"), "int8"
    div = BinaryOpNode(op="/", left=lhs, right=rhs)
    res_ty = "numeric" if "numeric" in (left_ty, right_ty) else "float8"
    return FuncNode(name="floor", args=(div,)), res_ty


def build_mod_node(
    lhs: ExprNode,
    rhs: ExprNode,
    left_ty: str | None,
    right_ty: str | None,
) -> tuple[ExprNode, str | None]:
    if left_ty in _FLOAT_TYPES or right_ty in _FLOAT_TYPES:
        div = FuncNode(name="floor", args=(BinaryOpNode(op="/", left=lhs, right=rhs),))
        node = BinaryOpNode(op="-", left=lhs, right=BinaryOpNode(op="*", left=rhs, right=div))
        return node, "float8"
    rem = BinaryOpNode(op="%", left=lhs, right=rhs)
    adj = BinaryOpNode(op="%", left=BinaryOpNode(op="+", left=rem, right=rhs), right=rhs)
    if left_ty in _INT_TYPES and right_ty in _INT_TYPES:
        return CastNode(expr=adj, pg_type="int8"), "int8"
    return adj, "numeric" if "numeric" in (left_ty, right_ty) else left_ty


def coerce_compare_rhs(
    lhs_ty: str | None,
    rhs: object,
    col_binder: SlotBinder | None,
    *,
    op: str = "=",
) -> tuple[ExprNode, tuple[tuple[str, SlotBinder], ...]]:
    reject_setting(rhs)
    if rhs is None or (isinstance(rhs, ExprBase) and rhs._is_null_lit):
        py_op = "==" if op == "=" else ("!=" if op == "<>" else op)
        raise TypeError(
            f"Comparing Expr {py_op} None is forbidden; use .is_null() / .is_not_null() instead."
        )
    expected = lhs_ty
    if isinstance(rhs, float) and lhs_ty in _INT_TYPES:
        expected = "float8"
    elif isinstance(rhs, Decimal) and lhs_ty in _INT_TYPES:
        expected = "numeric"
    return to_expr_node(rhs, expected_pg_type=expected, col_binder=col_binder)


def coerce_arith_rhs(
    lhs_ty: str | None,
    rhs: object,
) -> tuple[ExprNode, str | None, tuple[tuple[str, SlotBinder], ...]]:
    reject_setting(rhs)
    reject_bool_arith(rhs)
    if isinstance(rhs, ExprBase):
        rnode, binders = to_expr_node(rhs)
        return rnode, rhs._pg_type, binders
    if isinstance(rhs, ParamRef):
        rnode, binders = to_expr_node(rhs, expected_pg_type=lhs_ty)
        return rnode, rhs.pg_type, binders
    if isinstance(rhs, UntypedParamRef):
        rnode, binders = to_expr_node(rhs, expected_pg_type=lhs_ty)
        return rnode, lhs_ty, binders
    rty = infer_scalar_pg_type(rhs)
    is_small_int = isinstance(rhs, int) and -(2**31) <= rhs <= 2**31 - 1
    if is_small_int and lhs_ty in (_DATE_TYPES | {"numeric", "float8", "int4", "int2"}):
        rty = "int4"
    rnode, binders = to_expr_node(rhs, expected_pg_type=rty)
    return rnode, rty, binders


def build_tuple_compare(
    lhs_items: tuple[ExprNode, ...],
    op: str,
    rhs: object,
) -> tuple[CompareNode, tuple[tuple[str, SlotBinder], ...]]:
    reject_null_operand(rhs, ctx="tuple comparison")
    if isinstance(rhs, tuple):
        if len(rhs) != len(lhs_items):
            raise ValueError(
                f"Tuple comparison arity mismatch: left has {len(lhs_items)}, right has {len(rhs)}"
            )
        rhs_nodes: list[ExprNode] = []
        binders: list[tuple[str, SlotBinder]] = []
        for l_item, r_val in zip(lhs_items, rhs, strict=True):
            l_ty = l_item.pg_type if isinstance(l_item, ColNode) else None
            rn, b = to_expr_node(r_val, expected_pg_type=l_ty)
            rhs_nodes.append(rn)
            binders.extend(b)
        left_t = TupleNode(items=lhs_items)
        right_t = TupleNode(items=tuple(rhs_nodes))
        return CompareNode(op=op, left=left_t, right=right_t), tuple(binders)
    rnode, binders_t = to_expr_node(rhs)
    return CompareNode(op=op, left=TupleNode(items=lhs_items), right=rnode), binders_t


__all__ = [
    "build_floordiv_node",
    "build_mod_node",
    "build_tuple_compare",
    "coerce_arith_rhs",
    "coerce_compare_rhs",
    "infer_arith_pg_type",
    "reject_bool_arith",
    "reject_null_operand",
    "reject_setting",
    "to_expr_node",
]
