"""Range, geometry, array, LIKE/template, and cast helpers for `ExprBase`."""

import dataclasses
from collections.abc import Sequence
from decimal import Decimal
from string.templatelib import Template

from pgdorm.model._expr._ast import (
    BinaryOpNode,
    CastNode,
    CompareNode,
    ExprNode,
    FuncNode,
    InAnyNode,
    LikeNode,
    LitNode,
    ParamNode,
    SubscriptNode,
    TupleNode,
)
from pgdorm.model._expr._builtins import JSON_SQL_ALTERNATIVE_HINT
from pgdorm.model._expr._defaults import ServerDefault
from pgdorm.model._expr._errors import QueryBuildError
from pgdorm.model._expr._expr_base import ExprBase
from pgdorm.model._expr._geom import Box, Point
from pgdorm.model._expr._op_specs import is_string_pg_type
from pgdorm.model._expr._pg_markers import CustomType, Range
from pgdorm.model._expr._pg_values import is_forbidden_json_pg_type
from pgdorm.model._expr._setting import (
    ParamRef,
    SettingBase,
    SlotBinder,
    UntypedParamRef,
    _ArrayDecorator,
)
from pgdorm.model._expr._types import (
    infer_scalar_pg_type,
    is_range_pg_type,
    range_element_pg_type,
    resolve_pg_type,
)

_INT_TYPES = frozenset({"int2", "int4", "int8"})
_FLOAT_TYPES = frozenset({"float4", "float8"})
_NUM_TYPES = _INT_TYPES | _FLOAT_TYPES | frozenset({"numeric"})
_DATE_TYPES = frozenset({"date"})
_TS_TYPES = frozenset({"timestamp", "timestamptz"})
type _Binders = tuple[tuple[str, SlotBinder], ...]
type _NodeB = tuple[ExprNode, _Binders]
type _NodeTyB = tuple[ExprNode, str | None, _Binders]


def reject_setting(val: object) -> None:
    if isinstance(val, SettingBase):
        raise TypeError(
            "Use setting.current() inside SQL expressions instead of passing Setting directly."
        )
    if isinstance(val, ServerDefault):
        raise TypeError(
            "ServerDefault is only valid as a column DEFAULT (e.g. pgd.col(default=...)); "
            "use a SQL Expr (such as pgd.fn.now(), pgd.fn.current_date(), or pgd.func(...)) "
            "inside queries."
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


def bind_expr_node(node: ExprNode, col_binder: SlotBinder | None) -> _NodeB:
    """Apply `col_binder` to bare literal or unbound parameter AST nodes."""
    if col_binder is None:
        return node, ()
    if isinstance(node, LitNode) and not node.is_null_lit:
        return LitNode(value=col_binder.bind(node.value), pg_type=node.pg_type), ()
    if isinstance(node, ParamNode) and node.binder is None:
        return ParamNode(name=node.name, pg_type=node.pg_type, binder=col_binder), (
            (node.name, col_binder),
        )
    return node, ()


def to_expr_node(
    val: object, *, expected_pg_type: str | None = None, col_binder: SlotBinder | None = None
) -> _NodeB:
    reject_setting(val)
    if isinstance(val, ExprNode):
        return bind_expr_node(val, col_binder)
    if isinstance(val, ExprBase):
        node, extra = bind_expr_node(val._as_expr_node(), col_binder)
        return node, (*val._slot_binders, *extra)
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
    reject_setting(val)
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


def _is_numeric_pg_type(pg_type: str | None) -> bool:
    return pg_type is not None and (pg_type == "numeric" or pg_type.startswith("numeric("))


def infer_arith_pg_type(op: str, left_ty: str | None, right_ty: str | None) -> str | None:
    temp = _infer_temporal_arith(op, left_ty, right_ty)
    if temp is not None:
        return temp
    if left_ty is None or right_ty is None:
        return None
    if _is_numeric_pg_type(left_ty) or _is_numeric_pg_type(right_ty):
        return "numeric"
    if left_ty in _FLOAT_TYPES or right_ty in _FLOAT_TYPES:
        return "float8"
    if left_ty in _INT_TYPES and right_ty in _INT_TYPES:
        return "numeric" if op == "/" else ("int8" if "int8" in (left_ty, right_ty) else left_ty)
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
    res_ty = (
        "numeric" if (_is_numeric_pg_type(left_ty) or _is_numeric_pg_type(right_ty)) else "float8"
    )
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
    is_num = _is_numeric_pg_type(left_ty) or _is_numeric_pg_type(right_ty)
    return adj, "numeric" if is_num else left_ty


def coerce_compare_rhs(
    lhs_ty: str | None, rhs: object, col_binder: SlotBinder | None, *, op: str = "="
) -> _NodeB:
    reject_setting(rhs)
    if rhs is None or (isinstance(rhs, ExprBase) and rhs._is_null_lit):
        py_op = "==" if op == "=" else ("!=" if op == "<>" else op)
        raise TypeError(
            f"Comparing Expr {py_op} None is forbidden; use .is_null() / .is_not_null() instead."
        )
    expected = lhs_ty
    if isinstance(rhs, float) and lhs_ty in _INT_TYPES:
        expected = "float8"
    elif isinstance(rhs, Decimal) and lhs_ty is not None and not _is_numeric_pg_type(lhs_ty):
        expected = "numeric"
    return to_expr_node(rhs, expected_pg_type=expected, col_binder=col_binder)


def coerce_arith_rhs(lhs_ty: str | None, rhs: object) -> _NodeTyB:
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
    if is_small_int and (
        lhs_ty in (_DATE_TYPES | _FLOAT_TYPES | {"int4", "int2"}) or _is_numeric_pg_type(lhs_ty)
    ):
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
            rn, b = to_expr_node(r_val, expected_pg_type=l_item.node_pg_type())
            rhs_nodes.append(rn)
            binders.extend(b)
        left_t = TupleNode(items=lhs_items)
        right_t = TupleNode(items=tuple(rhs_nodes))
        return CompareNode(op=op, left=left_t, right=right_t), tuple(binders)
    rnode, binders_t = to_expr_node(rhs)
    return CompareNode(op=op, left=TupleNode(items=lhs_items), right=rnode), binders_t


def escape_like(text: str, *, escape: str = "\\") -> str:
    """Escape `%`, `_`, and the escape character itself for safe `LIKE`/`ILIKE` matching."""
    if not isinstance(text, str):
        raise TypeError(f"escape_like() expects str, got {type(text).__name__}")
    if not isinstance(escape, str) or len(escape) != 1:
        raise ValueError("escape_like() escape must be a single character")
    return (
        text.replace(escape, escape + escape).replace("%", escape + "%").replace("_", escape + "_")
    )


def _coerce_in_any_literal_seq(
    values: Sequence[object],
    lhs_pg_type: str | None,
    col_binder: SlotBinder | None,
) -> LitNode:
    items: list[object] = []
    for item in values:
        if item is None or (isinstance(item, ExprBase) and item._is_null_lit):
            raise TypeError(
                "in_any()/ne_all() forbids None in literal values; use .is_null() explicitly."
            )
        items.append(col_binder.bind(item) if col_binder is not None else item)
    elem_ty = lhs_pg_type or (infer_scalar_pg_type(items[0]) if items else "text")
    return LitNode(value=tuple(items), pg_type=f"{elem_ty}[]" if elem_ty else "text[]")


def _infer_tuple_col_pg_type(lhs_item: ExprNode, col_vals: list[object]) -> str:
    if (declared := lhs_item.node_pg_type()) is not None:
        return declared
    for v in col_vals:
        if v is not None and (inferred := infer_scalar_pg_type(v)) is not None:
            return inferred
    return "text"


def _bind_tuple_cell(cell: object, binder: SlotBinder | None) -> object:
    if cell is None or binder is None:
        return cell
    return binder.bind(cell)


def _transpose_tuple_rows(
    values: Sequence[object],
    arity: int,
    item_binders: tuple[SlotBinder | None, ...],
) -> list[list[object]]:
    cols: list[list[object]] = [[] for _ in range(arity)]
    padded = (*item_binders, *((None,) * max(0, arity - len(item_binders))))
    for row in values:
        if not isinstance(row, tuple):
            raise TypeError(
                f"tuple_(...).in_any()/ne_all() expects tuple elements, got {type(row).__name__}."
            )
        if len(row) != arity:
            raise ValueError(
                f"Tuple membership arity mismatch: left has {arity}, row has {len(row)}"
            )
        for col, cell, binder in zip(cols, row, padded, strict=True):
            col.append(_bind_tuple_cell(cell, binder))
    return cols


def build_tuple_in_any_node(
    lhs: TupleNode,
    values: object,
    *,
    negated: bool,
    item_binders: tuple[SlotBinder | None, ...] = (),
    item_op_schemas: tuple[str | None, ...] = (),
) -> _NodeB:
    reject_setting(values)
    if isinstance(values, (ParamRef, UntypedParamRef, ExprBase)):
        raise QueryBuildError(
            "tuple_(...).in_any()/ne_all() requires a Python sequence of tuples; "
            "for parameterized or expression-based multi-column matching, use pgd.unnest(...)."
        )
    if isinstance(values, (str, bytes, bytearray, memoryview)) or not isinstance(values, Sequence):
        raise TypeError(
            "tuple_(...).in_any()/ne_all() expects a sequence of tuples, "
            f"got {type(values).__name__}."
        )
    cols = _transpose_tuple_rows(values, len(lhs.items), item_binders)
    col_lits = tuple(
        LitNode(
            value=tuple(col_vals),
            pg_type=f"{_infer_tuple_col_pg_type(lhs_item, col_vals)}[]",
        )
        for lhs_item, col_vals in zip(lhs.items, cols, strict=True)
    )
    schemas = item_op_schemas if any(item_op_schemas) else ()
    return InAnyNode(
        left=lhs,
        right=TupleNode(items=col_lits),
        negated=negated,
        item_op_schemas=schemas,
    ), ()


def build_in_any_node(
    lhs: ExprNode,
    values: object,
    *,
    lhs_pg_type: str | None,
    col_binder: SlotBinder | None,
    negated: bool,
    op_schema: str | None = None,
) -> _NodeB:
    reject_setting(values)
    arr_pg_type = f"{lhs_pg_type}[]" if lhs_pg_type else None
    if isinstance(values, (ParamRef, UntypedParamRef)):
        elem_binder = SlotBinder(fn=col_binder.fn, elementwise=True) if col_binder else None
        rnode, binders = to_expr_node(values, expected_pg_type=arr_pg_type, col_binder=elem_binder)
        return InAnyNode(left=lhs, right=rnode, negated=negated, op_schema=op_schema), binders
    if isinstance(values, ExprBase):
        rnode, binders = to_expr_node(values, expected_pg_type=arr_pg_type)
        return InAnyNode(left=lhs, right=rnode, negated=negated, op_schema=op_schema), binders
    if isinstance(values, (str, bytes, bytearray, memoryview)):
        raise TypeError(
            f"in_any()/ne_all() expects a sequence of values, not a bare {type(values).__name__}."
        )
    if not isinstance(values, Sequence):
        raise TypeError(
            f"in_any()/ne_all() expects a sequence or ParamRef, got {type(values).__name__}."
        )
    lit_arr = _coerce_in_any_literal_seq(values, lhs_pg_type, col_binder)
    return InAnyNode(left=lhs, right=lit_arr, negated=negated, op_schema=op_schema), ()


def _build_geom_op_node(
    lhs: ExprNode, op: str, val: object, *, target_cast: str, match_type: type[Point | Box]
) -> _NodeB:
    if isinstance(val, match_type):
        node = CastNode(expr=LitNode(value=str(val), pg_type=target_cast), pg_type=target_cast)
        return BinaryOpNode(op=op, left=lhs, right=node), ()
    if isinstance(val, ParamRef) and val.pg_type in (target_cast, f"custom:{target_cast}"):
        pnode, binders = to_expr_node(val)
        return BinaryOpNode(
            op=op, left=lhs, right=CastNode(expr=pnode, pg_type=target_cast)
        ), binders
    rnode, binders = to_expr_node(val, expected_pg_type=f"custom:{target_cast}")
    return BinaryOpNode(op=op, left=lhs, right=rnode), binders


def _reject_json_rhs(other: object, *, ctx: str) -> None:
    rhs_pg_type = other._pg_type if isinstance(other, ExprBase) else None
    if rhs_pg_type is not None and is_forbidden_json_pg_type(rhs_pg_type):
        raise QueryBuildError(
            f"{ctx} is forbidden on JSON/JSONB columns. {JSON_SQL_ALTERNATIVE_HINT}"
        )


def build_contains_node(
    lhs: ExprNode,
    val: object,
    *,
    lhs_pg_type: str | None,
    case_sensitive: bool | None = None,
    col_binder: SlotBinder | None = None,
    op_schema: str | None = None,
) -> _NodeB:
    reject_null_operand(val, ctx="contains()")
    _reject_json_rhs(val, ctx="contains()")
    if (
        case_sensitive is not None
        or is_string_pg_type(lhs_pg_type)
        or (lhs_pg_type is None and isinstance(val, str))
    ):
        cs = True if case_sensitive is None else case_sensitive
        if not isinstance(val, str):
            raise TypeError(f"contains() expects a str substring, got {type(val).__name__}")
        if not isinstance(cs, bool):
            raise TypeError("case_sensitive must be a bool")
        like_n = LikeNode(
            expr=lhs,
            pattern=LitNode(value=f"%{escape_like(val)}%", pg_type="text"),
            ilike=not cs,
            escape=LitNode(value="\\", pg_type="text"),
            op_schema=op_schema,
        )
        return like_n, ()
    if lhs_pg_type and is_range_pg_type(lhs_pg_type):
        expected = lhs_pg_type if isinstance(val, Range) else range_element_pg_type(lhs_pg_type)
        rnode, binders = to_expr_node(val, expected_pg_type=expected)
        return BinaryOpNode(op="@>", left=lhs, right=rnode), binders
    if lhs_pg_type in ("box", "custom:box"):
        return _build_geom_op_node(lhs, "@>", val, target_cast="point", match_type=Point)
    rnode, binders = to_expr_node(val, expected_pg_type=lhs_pg_type, col_binder=col_binder)
    return BinaryOpNode(op="@>", left=lhs, right=rnode, op_schema=op_schema), binders


def build_contained_by_node(
    lhs: ExprNode,
    val: object,
    *,
    lhs_pg_type: str | None,
    col_binder: SlotBinder | None = None,
    op_schema: str | None = None,
) -> _NodeB:
    reject_null_operand(val, ctx="contained_by()")
    _reject_json_rhs(val, ctx="contained_by()")
    if lhs_pg_type in ("point", "custom:point"):
        return _build_geom_op_node(lhs, "<@", val, target_cast="box", match_type=Box)
    rnode, binders = to_expr_node(val, expected_pg_type=lhs_pg_type, col_binder=col_binder)
    return BinaryOpNode(op="<@", left=lhs, right=rnode, op_schema=op_schema), binders


def _coerce_array_cat_rhs(
    rhs_val: object, lhs_pg_type: str | None, col_binder: SlotBinder | None = None
) -> _NodeB:
    reject_null_operand(rhs_val, ctx="array_cat()")
    if isinstance(rhs_val, (ExprBase, ExprNode, ParamRef, UntypedParamRef)):
        return to_expr_node(rhs_val, expected_pg_type=lhs_pg_type, col_binder=col_binder)
    if isinstance(rhs_val, (str, bytes, bytearray, memoryview)) or not isinstance(
        rhs_val, Sequence
    ):
        raise TypeError(
            f"array_cat() expects a sequence or array expression, got {type(rhs_val).__name__}"
        )
    for item in rhs_val:
        reject_null_operand(item, ctx="array_cat()")
    bound = col_binder.bind(list(rhs_val)) if col_binder is not None else list(rhs_val)
    elem_inferred = infer_scalar_pg_type(rhs_val[0]) if rhs_val else None
    arr_ty = lhs_pg_type or (f"{elem_inferred}[]" if elem_inferred else "text[]")
    return LitNode(value=bound, pg_type=arr_ty), ()


def _coerce_array_idx(val: object, *, ctx: str) -> _NodeB:
    reject_null_operand(val, ctx=ctx)
    if isinstance(val, bool):
        raise TypeError(f"{ctx} expects an integer index, got bool")
    if isinstance(val, int):
        return LitNode(value=val, pg_type="int4"), ()
    if isinstance(val, (ExprBase, ExprNode, ParamRef, UntypedParamRef)):
        return to_expr_node(val, expected_pg_type="int4")
    raise TypeError(f"{ctx} expects an int or integer Expr, got {type(val).__name__}")


def build_array_subscript_node(lhs: ExprNode, lhs_pg_type: str | None, index: object) -> _NodeTyB:
    if lhs_pg_type is not None and not lhs_pg_type.endswith("[]"):
        raise TypeError(f"array_get() requires an array expression, got {lhs_pg_type!r}")
    idx_node, binders = _coerce_array_idx(index, ctx="array_get()")
    elem_ty = lhs_pg_type[:-2] if lhs_pg_type else None
    return SubscriptNode(expr=lhs, index=idx_node, pg_type=elem_ty), elem_ty, binders


def build_array_slice_node(
    lhs: ExprNode, lhs_pg_type: str | None, lower: object, upper: object
) -> _NodeTyB:
    if lhs_pg_type is not None and not lhs_pg_type.endswith("[]"):
        raise TypeError(f"array_slice() requires an array expression, got {lhs_pg_type!r}")
    binders: list[tuple[str, SlotBinder]] = []
    lo_node: ExprNode | None = None
    hi_node: ExprNode | None = None
    if lower is not None:
        lo_node, b1 = _coerce_array_idx(lower, ctx="array_slice()")
        binders.extend(b1)
    if upper is not None:
        hi_node, b2 = _coerce_array_idx(upper, ctx="array_slice()")
        binders.extend(b2)
    return (
        SubscriptNode(expr=lhs, index=lo_node, upper=hi_node, is_slice=True, pg_type=lhs_pg_type),
        lhs_pg_type,
        tuple(binders),
    )


def unwrap_array_elem_binder(col_binder: SlotBinder | None) -> SlotBinder | None:
    """Extract the element-level `SlotBinder` from an array column's `SlotBinder`."""
    if col_binder is None:
        return None
    dec = col_binder.type_decorator
    if isinstance(dec, _ArrayDecorator):
        return SlotBinder(type_decorator=dec._elem)
    if col_binder.elementwise:
        return SlotBinder(fn=col_binder.fn, type_decorator=dec, elementwise=False)
    return None


def build_array_mut_node(
    fn_name: str,
    lhs: ExprNode,
    lhs_pg_type: str | None,
    *args: object,
    col_binder: SlotBinder | None = None,
) -> _NodeTyB:
    if lhs_pg_type is not None and not lhs_pg_type.endswith("[]"):
        raise TypeError(f"{fn_name}() requires an array expression, got {lhs_pg_type!r}")
    if fn_name == "array_cat":
        rnode, b = _coerce_array_cat_rhs(args[0], lhs_pg_type, col_binder=col_binder)
        return FuncNode(name="array_cat", args=(lhs, rnode)), lhs_pg_type, b
    elem_ty = lhs_pg_type[:-2] if lhs_pg_type else None
    elem_binder = unwrap_array_elem_binder(col_binder)
    coerced: list[ExprNode] = []
    binders: list[tuple[str, SlotBinder]] = []
    for arg in args:
        reject_null_operand(arg, ctx=f"{fn_name}()")
        anode, b = to_expr_node(arg, expected_pg_type=elem_ty, col_binder=elem_binder)
        coerced.append(anode)
        binders.extend(b)
    fn_args = (coerced[0], lhs) if fn_name == "array_prepend" else (lhs, *coerced)
    return FuncNode(name=fn_name, args=fn_args), lhs_pg_type, tuple(binders)


def build_like_template_node(
    lhs: ExprNode, template: object, *, ilike: bool, op_schema: str | None = None
) -> LikeNode:
    if not isinstance(template, Template):
        raise TypeError(
            f"like_template()/ilike_template() requires a PEP 750 t-string Template, "
            f"got {type(template).__name__}"
        )
    parts: list[str] = []
    for item in template:
        if isinstance(item, str):
            parts.append(item)
        else:
            if item.conversion or item.format_spec:
                raise ValueError(
                    "Template interpolations do not support format specs or conversions."
                )
            reject_null_operand(item.value, ctx="like_template()")
            if not isinstance(item.value, str):
                raise TypeError(
                    f"like_template() interpolations must be str, got {type(item.value).__name__}"
                )
            parts.append(escape_like(item.value))
    return LikeNode(
        expr=lhs,
        pattern=LitNode(value="".join(parts), pg_type="text"),
        ilike=ilike,
        escape=LitNode(value="\\", pg_type="text"),
        op_schema=op_schema,
    )


def resolve_cast_target(target: object, *, returns: object = None) -> str:
    if isinstance(target, CustomType):
        if returns is None:
            raise QueryBuildError(
                f"cast(..., CustomType({target.pg_type!r})) requires returns=<PythonType>."
            )
        return f"custom:{target.pg_type}"
    if isinstance(target, str):
        if returns is None:
            raise QueryBuildError(f"cast(..., {target!r}) requires returns=<PythonType>.")
        return target
    if returns is not None:
        raise QueryBuildError(
            "When casting to a Python type annotation, do not pass returns= (type is inferred)."
        )
    return resolve_pg_type(target).pg_type
