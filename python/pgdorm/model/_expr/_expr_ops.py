"""Range, geometry, array, JSONB, LIKE/template, and cast helpers for `ExprBase`."""

from collections.abc import Sequence
from string.templatelib import Template

from pgdorm.model._expr._ast import (
    BinaryOpNode,
    CastNode,
    ExprNode,
    FuncNode,
    InAnyNode,
    LikeNode,
    LitNode,
)
from pgdorm.model._expr._errors import QueryBuildError
from pgdorm.model._expr._expr_arith import reject_null_operand, reject_setting, to_expr_node
from pgdorm.model._expr._expr_base import ExprBase
from pgdorm.model._expr._geom import Box, Point
from pgdorm.model._expr._pg_markers import CustomType, Range
from pgdorm.model._expr._setting import ParamRef, SlotBinder, UntypedParamRef
from pgdorm.model._expr._types import (
    infer_scalar_pg_type,
    is_range_pg_type,
    range_element_pg_type,
    resolve_pg_type,
)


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
    return LitNode(value=items, pg_type=f"{elem_ty}[]" if elem_ty else "text[]")


def build_in_any_node(
    lhs: ExprNode,
    values: object,
    *,
    lhs_pg_type: str | None,
    col_binder: SlotBinder | None,
    negated: bool,
) -> tuple[ExprNode, tuple[tuple[str, SlotBinder], ...]]:
    reject_setting(values)
    arr_pg_type = f"{lhs_pg_type}[]" if lhs_pg_type else None
    if isinstance(values, (ParamRef, UntypedParamRef)):
        elem_binder = SlotBinder(fn=col_binder.fn, elementwise=True) if col_binder else None
        rnode, binders = to_expr_node(values, expected_pg_type=arr_pg_type, col_binder=elem_binder)
        return InAnyNode(left=lhs, right=rnode, negated=negated), binders
    if isinstance(values, ExprBase):
        rnode, binders = to_expr_node(values, expected_pg_type=arr_pg_type)
        return InAnyNode(left=lhs, right=rnode, negated=negated), binders
    if isinstance(values, (str, bytes, bytearray, memoryview)):
        raise TypeError(
            f"in_any()/ne_all() expects a sequence of values, not a bare {type(values).__name__}."
        )
    if not isinstance(values, Sequence):
        raise TypeError(
            f"in_any()/ne_all() expects a sequence or ParamRef, got {type(values).__name__}."
        )
    lit_arr = _coerce_in_any_literal_seq(values, lhs_pg_type, col_binder)
    return InAnyNode(left=lhs, right=lit_arr, negated=negated), ()


def _build_geom_op_node(
    lhs: ExprNode,
    op: str,
    val: object,
    *,
    target_cast: str,
    match_type: type[Point | Box],
) -> tuple[ExprNode, tuple[tuple[str, SlotBinder], ...]]:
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


def build_contains_node(
    lhs: ExprNode,
    val: object,
    *,
    lhs_pg_type: str | None,
    case_sensitive: bool = True,
) -> tuple[ExprNode, tuple[tuple[str, SlotBinder], ...]]:
    reject_null_operand(val, ctx="contains()")
    if not isinstance(case_sensitive, bool):
        raise TypeError("case_sensitive must be a bool")
    if lhs_pg_type and is_range_pg_type(lhs_pg_type):
        expected = lhs_pg_type if isinstance(val, Range) else range_element_pg_type(lhs_pg_type)
        rnode, binders = to_expr_node(val, expected_pg_type=expected)
        return BinaryOpNode(op="@>", left=lhs, right=rnode), binders
    if lhs_pg_type in ("box", "custom:box"):
        return _build_geom_op_node(lhs, "@>", val, target_cast="point", match_type=Point)
    if (lhs_pg_type and lhs_pg_type.endswith("[]")) or isinstance(val, (list, tuple)):
        rnode, binders = to_expr_node(val, expected_pg_type=lhs_pg_type)
        return BinaryOpNode(op="@>", left=lhs, right=rnode), binders
    if isinstance(val, str):
        like_n = LikeNode(
            expr=lhs,
            pattern=LitNode(value=f"%{escape_like(val)}%", pg_type="text"),
            ilike=not case_sensitive,
            escape=LitNode(value="\\", pg_type="text"),
        )
        return like_n, ()
    rnode, binders = to_expr_node(val, expected_pg_type=lhs_pg_type)
    return BinaryOpNode(op="@>", left=lhs, right=rnode), binders


def build_contained_by_node(
    lhs: ExprNode,
    val: object,
    *,
    lhs_pg_type: str | None,
) -> tuple[ExprNode, tuple[tuple[str, SlotBinder], ...]]:
    reject_null_operand(val, ctx="contained_by()")
    if lhs_pg_type in ("point", "custom:point"):
        return _build_geom_op_node(lhs, "<@", val, target_cast="box", match_type=Box)
    rnode, binders = to_expr_node(val, expected_pg_type=lhs_pg_type)
    return BinaryOpNode(op="<@", left=lhs, right=rnode), binders


def _coerce_array_cat_rhs(
    rhs_val: object, lhs_pg_type: str | None
) -> tuple[ExprNode, tuple[tuple[str, SlotBinder], ...]]:
    reject_null_operand(rhs_val, ctx="array_cat()")
    if hasattr(rhs_val, "_as_expr_node") or isinstance(rhs_val, (ParamRef, UntypedParamRef)):
        return to_expr_node(rhs_val, expected_pg_type=lhs_pg_type)
    if isinstance(rhs_val, (str, bytes, bytearray, memoryview)) or not isinstance(
        rhs_val, Sequence
    ):
        raise TypeError(
            f"array_cat() expects a sequence or array expression, got {type(rhs_val).__name__}"
        )
    for item in rhs_val:
        reject_null_operand(item, ctx="array_cat()")
    elem_inferred = infer_scalar_pg_type(rhs_val[0]) if rhs_val else None
    arr_ty = lhs_pg_type or (f"{elem_inferred}[]" if elem_inferred else "text[]")
    return LitNode(value=list(rhs_val), pg_type=arr_ty), ()


def build_array_mut_node(
    fn_name: str,
    lhs: ExprNode,
    lhs_pg_type: str | None,
    *args: object,
) -> tuple[ExprNode, str | None, tuple[tuple[str, SlotBinder], ...]]:
    if lhs_pg_type is not None and not lhs_pg_type.endswith("[]"):
        raise TypeError(f"{fn_name}() requires an array expression, got {lhs_pg_type!r}")
    if fn_name == "array_cat":
        rnode, b = _coerce_array_cat_rhs(args[0], lhs_pg_type)
        return FuncNode(name="array_cat", args=(lhs, rnode)), lhs_pg_type, b
    elem_ty = lhs_pg_type[:-2] if lhs_pg_type else None
    coerced: list[ExprNode] = []
    binders: list[tuple[str, SlotBinder]] = []
    for arg in args:
        reject_null_operand(arg, ctx=f"{fn_name}()")
        anode, b = to_expr_node(arg, expected_pg_type=elem_ty)
        coerced.append(anode)
        binders.extend(b)
    fn_args = (coerced[0], lhs) if fn_name == "array_prepend" else (lhs, *coerced)
    return FuncNode(name=fn_name, args=fn_args), lhs_pg_type, tuple(binders)


def build_json_key_node(
    lhs: ExprNode, op: str, key: object
) -> tuple[ExprNode, tuple[tuple[str, SlotBinder], ...]]:
    reject_setting(key)
    if hasattr(key, "_as_expr_node") or isinstance(key, (ParamRef, UntypedParamRef)):
        rnode, binders = to_expr_node(key, expected_pg_type="text")
        return BinaryOpNode(op=op, left=lhs, right=rnode), binders
    if isinstance(key, bool) or not isinstance(key, (str, int)):
        raise TypeError(f"JSONB key must be str or int, got {type(key).__name__}")
    pg_t = "text" if isinstance(key, str) else "int4"
    return BinaryOpNode(op=op, left=lhs, right=LitNode(value=key, pg_type=pg_t)), ()


def build_json_keys_node(
    lhs: ExprNode, op: str, keys: object
) -> tuple[ExprNode, tuple[tuple[str, SlotBinder], ...]]:
    reject_setting(keys)
    if hasattr(keys, "_as_expr_node") or isinstance(keys, (ParamRef, UntypedParamRef)):
        rnode, binders = to_expr_node(keys, expected_pg_type="text[]")
        return BinaryOpNode(op=op, left=lhs, right=rnode), binders
    if isinstance(keys, (str, bytes, bytearray, memoryview)) or not isinstance(keys, Sequence):
        raise TypeError(
            f"JSONB key matcher expects a sequence of str keys, got {type(keys).__name__}"
        )
    if any(not isinstance(k, str) for k in keys):
        raise TypeError("JSONB key matcher keys must all be str")
    return BinaryOpNode(op=op, left=lhs, right=LitNode(value=list(keys), pg_type="text[]")), ()


def build_like_template_node(lhs: ExprNode, template: object, *, ilike: bool) -> LikeNode:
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


__all__ = [
    "build_array_mut_node",
    "build_contained_by_node",
    "build_contains_node",
    "build_in_any_node",
    "build_json_key_node",
    "build_json_keys_node",
    "build_like_template_node",
    "escape_like",
    "resolve_cast_target",
]
