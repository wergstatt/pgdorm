"""Pure AST node builders for domain SQL operators (LIKE, regex, FTS, ltree, inet, op)."""

from collections.abc import Sequence
from dataclasses import replace
from string.templatelib import Template
from typing import Protocol

from pgdorm.model._expr._ast import (
    AtTimeZoneNode,
    BetweenNode,
    BinaryOpNode,
    BoolCombineNode,
    CastNode,
    CollateNode,
    ColNode,
    CompareNode,
    ExistsNode,
    ExprNode,
    FilterNode,
    FuncNode,
    IsBoolNode,
    IsDistinctNode,
    LikeNode,
    LitNode,
    OrderSpec,
    TupleNode,
    UnaryOpNode,
    WindowNode,
)
from pgdorm.model._expr._builtins import FORBIDDEN_JSON_OPERATORS, JSON_SQL_ALTERNATIVE_HINT
from pgdorm.model._expr._errors import QueryBuildError, SchemaLintError
from pgdorm.model._expr._expr_base import ExprBase, coerce_bool_predicate
from pgdorm.model._expr._expr_ops import (
    bind_expr_node,
    build_array_mut_node,
    build_array_slice_node,
    build_array_subscript_node,
    build_contained_by_node,
    build_contains_node,
    build_floordiv_node,
    build_in_any_node,
    build_like_template_node,
    build_mod_node,
    build_tuple_compare,
    build_tuple_in_any_node,
    coerce_arith_rhs,
    coerce_compare_rhs,
    escape_like,
    infer_arith_pg_type,
    reject_null_operand,
    reject_setting,
    resolve_cast_target,
    to_expr_node,
    unwrap_array_elem_binder,
)
from pgdorm.model._expr._idents import validate_collation
from pgdorm.model._expr._op_specs import OP_SPECS, check_op_receiver, check_receiver
from pgdorm.model._expr._pg_markers import CustomType, InfixOp
from pgdorm.model._expr._pg_values import is_forbidden_json_pg_type
from pgdorm.model._expr._setting import SlotBinder, WindowFrame
from pgdorm.model._expr._types import range_element_pg_type, resolve_pg_type

_INT_PG_TYPES = frozenset({"int2", "int4", "int8"})
type _Binders = tuple[tuple[str, SlotBinder], ...]
type _NodeBinders = tuple[ExprNode, _Binders]
type _NodeTyBinders = tuple[ExprNode, str | None, _Binders]


class _ExprLike(Protocol):
    @property
    def _pg_type(self) -> str | None: ...
    def _as_expr_node(self) -> ExprNode: ...
    def _col_slot_binder(self) -> SlotBinder | None: ...
    def _expr_ext_schema(self) -> str | None: ...


def _ext_schema_of(expr: _ExprLike, other: object = None) -> str | None:
    if (s := expr._expr_ext_schema()) is not None:
        return s
    return other._expr_ext_schema() if isinstance(other, ExprBase) else None


def cast_ext_schema(cast_target: object) -> str | None:
    if isinstance(cast_target, CustomType) and cast_target.extension is not None:
        sch = cast_target.extension.schema
        return None if sch in (None, "public") else sch
    return None


def _bind_pair(
    expr: _ExprLike, other: object, lhs: ExprNode | None = None
) -> tuple[ExprNode, SlotBinder | None, _Binders]:
    node = expr._as_expr_node() if lhs is None else lhs
    lb = expr._col_slot_binder()
    if lb is None and isinstance(other, ExprBase) and (rb := other._col_slot_binder()) is not None:
        node, lextra = bind_expr_node(node, rb)
        return node, None, lextra
    return node, lb, ()


def cmp(expr: _ExprLike, op: str, other: object) -> _NodeBinders:
    lhs = expr._as_expr_node()
    if isinstance(lhs, TupleNode):
        return build_tuple_compare(lhs.items, op, other)
    if op not in ("=", "<>"):
        reject_null_operand(other, ctx=f"operator {op!r}")
    lhs, lb, lextra = _bind_pair(expr, other, lhs)
    rhs, rextra = coerce_compare_rhs(expr._pg_type, other, lb, op=op)
    op_schema = _ext_schema_of(expr, other)
    return CompareNode(op=op, left=lhs, right=rhs, op_schema=op_schema), (
        (*lextra, *rextra) if lextra else rextra
    )


def _reject_json_binop(expr: _ExprLike, other: object, *, ctx: str) -> None:
    lhs_ty = expr._pg_type
    rhs_ty = other._pg_type if isinstance(other, ExprBase) else None
    if (lhs_ty is not None and is_forbidden_json_pg_type(lhs_ty)) or (
        rhs_ty is not None and is_forbidden_json_pg_type(rhs_ty)
    ):
        raise QueryBuildError(
            f"{ctx} is forbidden on JSON/JSONB columns. {JSON_SQL_ALTERNATIVE_HINT}"
        )


def arith(expr: _ExprLike, op: str, other: object, *, reverse: bool = False) -> _NodeTyBinders:
    _reject_json_binop(expr, other, ctx=f"Operator {op!r}")
    lhs, lty = expr._as_expr_node(), expr._pg_type
    rnode, rty, extra = coerce_arith_rhs(lty, other)
    left_n, right_n = (rnode, lhs) if reverse else (lhs, rnode)
    left_t, right_t = (rty, lty) if reverse else (lty, rty)
    if op == "/" and left_t in _INT_PG_TYPES and right_t in _INT_PG_TYPES:
        left_n = CastNode(expr=left_n, pg_type="numeric")
    node: ExprNode = BinaryOpNode(op=op, left=left_n, right=right_n)
    res_ty = infer_arith_pg_type(op, left_t, right_t)
    return node, res_ty, extra


def floordiv(expr: _ExprLike, other: object, *, reverse: bool = False) -> _NodeTyBinders:
    lhs, lty = expr._as_expr_node(), expr._pg_type
    rnode, rty, extra = coerce_arith_rhs(lty, other)
    node, res_ty = (
        build_floordiv_node(rnode, lhs, rty, lty)
        if reverse
        else build_floordiv_node(lhs, rnode, lty, rty)
    )
    return node, res_ty, extra


def mod(expr: _ExprLike, other: object, *, reverse: bool = False) -> _NodeTyBinders:
    lhs, lty = expr._as_expr_node(), expr._pg_type
    rnode, rty, extra = coerce_arith_rhs(lty, other)
    node, res_ty = (
        build_mod_node(rnode, lhs, rty, lty) if reverse else build_mod_node(lhs, rnode, lty, rty)
    )
    return node, res_ty, extra


def bool_bin(op: str, l_node: ExprNode, r_node: ExprNode) -> BoolCombineNode:
    l_i = l_node.items if isinstance(l_node, BoolCombineNode) and l_node.op == op else (l_node,)
    r_i = r_node.items if isinstance(r_node, BoolCombineNode) and r_node.op == op else (r_node,)
    return BoolCombineNode(op=op, items=(*l_i, *r_i))


def is_distinct(expr: _ExprLike, other: object, *, negated: bool) -> _NodeBinders:
    lhs, lb, lextra = _bind_pair(expr, other)
    rhs, rextra = to_expr_node(other, expected_pg_type=expr._pg_type, col_binder=lb)
    return IsDistinctNode(left=lhs, right=rhs, negated=negated), (*lextra, *rextra)


def between(expr: _ExprLike, low: object, high: object, *, negated: bool) -> _NodeBinders:
    ctx = "not_between()" if negated else "between()"
    reject_null_operand(low, ctx=ctx)
    reject_null_operand(high, ctx=ctx)
    ln, b1 = to_expr_node(low, expected_pg_type=expr._pg_type, col_binder=expr._col_slot_binder())
    hn, b2 = to_expr_node(high, expected_pg_type=expr._pg_type, col_binder=expr._col_slot_binder())
    return BetweenNode(
        expr=expr._as_expr_node(),
        low=ln,
        high=hn,
        negated=negated,
        op_schema=expr._expr_ext_schema(),
    ), (*b1, *b2)


def in_any(expr: _ExprLike, values: object, *, negated: bool) -> _NodeBinders:
    lhs = expr._as_expr_node()
    if isinstance(lhs, TupleNode):
        t_binders = expr._tuple_binders if isinstance(expr, ExprBase) else ()
        t_schemas = expr._tuple_ext_schemas if isinstance(expr, ExprBase) else ()
        return build_tuple_in_any_node(
            lhs,
            values,
            negated=negated,
            item_binders=t_binders,
            item_op_schemas=t_schemas,
        )
    return build_in_any_node(
        lhs,
        values,
        lhs_pg_type=expr._pg_type,
        col_binder=expr._col_slot_binder(),
        negated=negated,
        op_schema=expr._expr_ext_schema(),
    )


def like(expr: _ExprLike, pattern: object, *, ilike: bool, negated: bool) -> _NodeBinders:
    op_name = ("not_" if negated else "") + ("ilike" if ilike else "like")
    check_receiver(expr, OP_SPECS[op_name])
    reject_null_operand(pattern, ctx="LIKE/ILIKE")
    pnode, extra = to_expr_node(pattern, expected_pg_type="text")
    return LikeNode(
        expr=expr._as_expr_node(),
        pattern=pnode,
        ilike=ilike,
        negated=negated,
        op_schema=expr._expr_ext_schema(),
    ), extra


def substr_like(
    expr: _ExprLike, needle: str, *, fmt: str, ctx: str, case_sensitive: bool
) -> ExprNode:
    check_receiver(expr, OP_SPECS[ctx.removesuffix("()")])
    reject_null_operand(needle, ctx=ctx)
    if not isinstance(needle, str):
        raise TypeError(f"{ctx} expects a str substring, got {type(needle).__name__}")
    if not isinstance(case_sensitive, bool):
        raise TypeError("case_sensitive must be a bool")
    return LikeNode(
        expr=expr._as_expr_node(),
        pattern=LitNode(value=fmt.format(escape_like(needle)), pg_type="text"),
        ilike=not case_sensitive,
        escape=LitNode(value="\\", pg_type="text"),
        op_schema=expr._expr_ext_schema(),
    )


def startswith(expr: _ExprLike, prefix: str, case_sensitive: bool) -> ExprNode:
    return substr_like(expr, prefix, fmt="{}%", ctx="startswith()", case_sensitive=case_sensitive)


def endswith(expr: _ExprLike, suffix: str, case_sensitive: bool) -> ExprNode:
    return substr_like(expr, suffix, fmt="%{}", ctx="endswith()", case_sensitive=case_sensitive)


def is_bool(expr: _ExprLike, value: bool, negated: bool) -> ExprNode:
    op_name = ("is_not_" if negated else "is_") + ("true" if value else "false")
    check_receiver(expr, OP_SPECS[op_name])
    return IsBoolNode(expr=expr._as_expr_node(), value=value, negated=negated)


def resolve_named_name(node: ExprNode, name: str | None, col_ref: tuple[str, str] | None) -> str:
    if name is not None:
        return name
    if col_ref is not None:
        return col_ref[1]
    return node.name if isinstance(node, ColNode) else ""


def like_tmpl(expr: _ExprLike, template: Template, *, ilike: bool) -> ExprNode:
    check_receiver(expr, OP_SPECS["ilike_template" if ilike else "like_template"])
    return build_like_template_node(
        expr._as_expr_node(), template, ilike=ilike, op_schema=expr._expr_ext_schema()
    )


def domain_binop(expr: _ExprLike, op_name: str, other: object) -> _NodeTyBinders:
    spec = OP_SPECS[op_name]
    check_receiver(expr, spec)
    if spec.reject_null:
        reject_null_operand(other, ctx=f"{spec.label}()")
    else:
        reject_setting(other)
    _reject_json_binop(expr, other, ctx=f"{spec.label}()")
    col_binder = expr._col_slot_binder() if spec.operand is None else None
    op_schema = None if op_name == "concat" else _ext_schema_of(expr, other)
    expected = spec.operand or expr._pg_type
    if op_schema and expected and expected.startswith("custom:") and "." not in expected[7:]:
        expected = f"custom:{op_schema}.{expected[7:]}"
    rnode, extra = to_expr_node(other, expected_pg_type=expected, col_binder=col_binder)
    ret_ty = expr._pg_type if spec.returns is None else spec.returns
    if op_schema and ret_ty and ret_ty.startswith("custom:") and "." not in ret_ty[7:]:
        ret_ty = f"custom:{op_schema}.{ret_ty[7:]}"
    return (
        BinaryOpNode(op=spec.sql, left=expr._as_expr_node(), right=rnode, op_schema=op_schema),
        ret_ty,
        extra,
    )


def collate(expr: _ExprLike, collation: str) -> ExprNode:
    check_op_receiver(expr, "collate")
    try:
        valid = validate_collation(collation)
    except SchemaLintError as exc:
        raise QueryBuildError(str(exc)) from exc
    return CollateNode(expr=expr._as_expr_node(), collation=valid)


def at_tz(expr: _ExprLike, tz: object) -> _NodeTyBinders:
    check_op_receiver(expr, "at_time_zone")
    rnode, extra = to_expr_node(tz, expected_pg_type="text")
    res_ty = "timestamp" if expr._pg_type == "timestamptz" else "timestamptz"
    return AtTimeZoneNode(expr=expr._as_expr_node(), tz=rnode), res_ty, extra


def contains(expr: _ExprLike, other: object, *, case_sensitive: bool | None = None) -> _NodeBinders:
    check_op_receiver(expr, "contains")
    return build_contains_node(
        expr._as_expr_node(),
        other,
        lhs_pg_type=expr._pg_type,
        case_sensitive=case_sensitive,
        col_binder=expr._col_slot_binder(),
        op_schema=expr._expr_ext_schema(),
    )


def contained_by(expr: _ExprLike, other: object) -> _NodeBinders:
    check_op_receiver(expr, "contained_by")
    return build_contained_by_node(
        expr._as_expr_node(),
        other,
        lhs_pg_type=expr._pg_type,
        col_binder=expr._col_slot_binder(),
        op_schema=expr._expr_ext_schema(),
    )


def arr_mut(expr: _ExprLike, fn: str, *args: object) -> _NodeTyBinders:
    return build_array_mut_node(
        fn, expr._as_expr_node(), expr._pg_type, *args, col_binder=expr._col_slot_binder()
    )


def arr_get(expr: _ExprLike, index: object) -> _NodeTyBinders:
    return build_array_subscript_node(expr._as_expr_node(), expr._pg_type, index)


def arr_slice(expr: _ExprLike, lower: object, upper: object) -> _NodeTyBinders:
    return build_array_slice_node(expr._as_expr_node(), expr._pg_type, lower, upper)


def arr_elem_binder(expr: _ExprLike) -> SlotBinder | None:
    return unwrap_array_elem_binder(expr._col_slot_binder())


def arr_getitem(
    expr: _ExprLike, key: object
) -> tuple[ExprNode, str | None, _Binders, SlotBinder | None]:
    if isinstance(key, slice):
        if key.step is not None:
            raise QueryBuildError("PostgreSQL array slices do not support a step value")
        n, ty, b = arr_slice(expr, key.start, key.stop)
        return n, ty, b, expr._col_slot_binder()
    n, ty, b = arr_get(expr, key)
    return n, ty, b, arr_elem_binder(expr)


def range_bound(expr: _ExprLike, fn_name: str) -> _NodeTyBinders:
    pg_t = expr._pg_type
    elem_pg = range_element_pg_type(pg_t) if pg_t is not None else None
    if elem_pg is None:
        raise TypeError(
            f".{fn_name}_bound() requires a PostgreSQL range or multirange expression, "
            f"got {pg_t!r}."
        )
    return FuncNode(name=fn_name, args=(expr._as_expr_node(),)), elem_pg, ()


def _resolve_infix_return_pg_type(returns: object) -> str | None:
    try:
        return resolve_pg_type(returns).pg_type
    except TypeError, SchemaLintError:
        return None


def infix_op[R](expr: _ExprLike, operator: InfixOp[R], other: object) -> _NodeTyBinders:
    if not isinstance(operator, InfixOp):
        raise TypeError(
            f".op() requires a typed pg.InfixOp instance, got {type(operator).__name__}"
        )
    if operator.symbol in FORBIDDEN_JSON_OPERATORS:
        raise QueryBuildError(
            f"JSON operator {operator.symbol!r} is forbidden in .op(). {JSON_SQL_ALTERNATIVE_HINT}"
        )
    _reject_json_binop(expr, other, ctx=f"Operator {operator.symbol!r} via .op()")
    lhs, lb, lextra = _bind_pair(expr, other)
    rnode, rextra = to_expr_node(other, expected_pg_type=expr._pg_type, col_binder=lb)
    ret_pg = _resolve_infix_return_pg_type(operator.returns)
    op_ext = (
        operator.extension.schema
        if operator.extension is not None and operator.extension.schema not in (None, "public")
        else None
    )
    op_schema = op_ext or _ext_schema_of(expr, other)
    return (
        BinaryOpNode(op=operator.symbol, left=lhs, right=rnode, op_schema=op_schema),
        ret_pg,
        (*lextra, *rextra),
    )


def cast_node(expr: _ExprLike, target: object, *, returns: object) -> tuple[ExprNode, str]:
    pg_t = resolve_cast_target(target, returns=returns)
    return CastNode(expr=expr._as_expr_node(), pg_type=pg_t), pg_t


def bool_op(lhs: object, op: str, rhs: object) -> _NodeBinders:
    left = coerce_bool_predicate(lhs, context=f"boolean {op}")
    right = coerce_bool_predicate(rhs, context=f"boolean {op}")
    return bool_bin(op, left._as_expr_node(), right._as_expr_node()), right._slot_binders


def bool_not(val: object) -> ExprNode:
    p = coerce_bool_predicate(val, context="boolean NOT")
    node = p._as_expr_node()
    if isinstance(node, ExistsNode):
        return replace(node, negated=not node.negated)
    return UnaryOpNode(op="NOT", operand=node)


def validate_alias(name: str) -> str:
    if not isinstance(name, str) or not name.strip():
        raise QueryBuildError("Expression alias must be a non-empty alias string")
    return name


def filter_node(expr: _ExprLike, predicate: object) -> _NodeBinders:
    node = expr._as_expr_node()
    if not (isinstance(node, FuncNode) and node.is_aggregate):
        raise TypeError(".filter(...) is only valid on aggregate expressions")
    p = coerce_bool_predicate(predicate, context="FILTER (WHERE ...)")
    return FilterNode(agg=node, predicate=p._as_expr_node()), p._slot_binders


def within_group_node(expr: _ExprLike, order_by: tuple[object, ...]) -> _NodeBinders:
    node = expr._as_expr_node()
    if not isinstance(node, FuncNode):
        raise TypeError(".within_group(...) is only valid on ordered-set aggregate expressions")
    if not order_by:
        raise QueryBuildError(".within_group(...) requires at least one ordering expression")
    specs = _normalize_order_by(order_by)
    binders: list[tuple[str, SlotBinder]] = []
    for sp in specs:
        assert isinstance(sp.expr, ExprBase)
        binders.extend(sp.expr._slot_binders)
    new_fn = FuncNode(
        name=node.name,
        args=node.args,
        distinct=node.distinct,
        order_by=node.order_by,
        within_group=specs,
        star=node.star,
        is_aggregate=True,
        is_window=node.is_window,
        niladic=node.niladic,
    )
    return new_fn, tuple(binders)


def window_for(
    expr: _ExprLike, partition_by: object, order_by: object, frame: WindowFrame | None
) -> _NodeBinders:
    return window_node(
        expr._as_expr_node(), partition_by=partition_by, order_by=order_by, frame=frame
    )


def window_node(
    node: ExprNode,
    *,
    partition_by: object,
    order_by: object,
    frame: WindowFrame | None,
) -> _NodeBinders:
    is_agg_or_win = isinstance(node, FilterNode) or (
        isinstance(node, FuncNode) and (node.is_aggregate or node.is_window)
    )
    if not is_agg_or_win:
        raise TypeError(".over(...) is only valid on aggregate or window expressions")
    if frame is not None and not isinstance(frame, WindowFrame):
        raise TypeError(
            f".over(frame=...) requires a typed pg.WindowFrame, got {type(frame).__name__}"
        )
    part_nodes, part_binders = _normalize_partition_by(partition_by)
    order_specs = _normalize_order_by(order_by)
    order_binders = _collect_order_binders(order_specs)
    return (
        WindowNode(expr=node, partition_by=part_nodes, order_by=order_specs, frame=frame),
        (*part_binders, *order_binders),
    )


def _as_node_item(item: object) -> _NodeBinders:
    if isinstance(item, str):
        return LitNode(value=item, pg_type="text"), ()
    if isinstance(item, ExprBase):
        return item._as_expr_node(), item._slot_binders
    raise TypeError(f"Expected Expr or Col in PARTITION BY, got {type(item).__name__}")


def _normalize_partition_by(partition_by: object) -> tuple[tuple[ExprNode, ...], _Binders]:
    if partition_by is None:
        return (), ()
    items: Sequence[object] = (
        partition_by
        if isinstance(partition_by, Sequence)
        and not isinstance(partition_by, (str, bytes, bytearray))
        else (partition_by,)
    )
    nodes: list[ExprNode] = []
    binders: list[tuple[str, SlotBinder]] = []
    for it in items:
        n, b = _as_node_item(it)
        nodes.append(n)
        binders.extend(b)
    return tuple(nodes), tuple(binders)


def _collect_order_binders(specs: tuple[OrderSpec, ...]) -> _Binders:
    binders: list[tuple[str, SlotBinder]] = []
    for sp in specs:
        assert isinstance(sp.expr, ExprBase)
        binders.extend(sp.expr._slot_binders)
    return tuple(binders)


def _as_order_item(item: object) -> OrderSpec:
    if isinstance(item, OrderSpec):
        return item
    if isinstance(item, ExprBase):
        return item.asc()
    raise TypeError(f"Expected OrderSpec or Expr in ORDER BY, got {type(item).__name__}")


def _normalize_order_by(order_by: object) -> tuple[OrderSpec, ...]:
    if order_by is None:
        return ()
    if isinstance(order_by, (OrderSpec, ExprBase)):
        return (_as_order_item(order_by),)
    if isinstance(order_by, Sequence) and not isinstance(order_by, (str, bytes, bytearray)):
        return tuple(_as_order_item(it) for it in order_by)
    raise TypeError(f"Expected OrderSpec or Expr in ORDER BY, got {type(order_by).__name__}")
