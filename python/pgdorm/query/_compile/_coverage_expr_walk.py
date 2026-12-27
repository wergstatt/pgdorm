"""AST expression walkers and guard helpers shared by SQL coverage extractors."""

from collections.abc import Callable, Sequence
from typing import NamedTuple

from pgdorm.model import (
    AtTimeZoneNode,
    BetweenNode,
    BinaryOpNode,
    BoolCombineNode,
    CaseNode,
    CastNode,
    CollateNode,
    ColNode,
    CompareNode,
    ExistsNode,
    ExprBase,
    ExprNode,
    ExtractNode,
    FilterNode,
    FuncNode,
    InAnyNode,
    InSubqueryNode,
    IsBoolNode,
    IsDistinctNode,
    IsNullNode,
    LikeNode,
    LitNode,
    SubqueryNode,
    Table,
    TupleNode,
    UnaryOpNode,
    WindowNode,
)
from pgdorm.query._compile._writer import SqlWriter


class ProbeItem(NamedTuple):
    """One boolean probe expression paired with its branch index."""

    branch_index: int
    bool_sql: str


def _as_node(expr: object) -> ExprNode | None:
    if isinstance(expr, ExprNode):
        return expr
    if isinstance(expr, ExprBase):
        return expr.node
    return None


def expr_nodes(items: Sequence[object]) -> list[ExprNode]:
    return [n for item in items if (n := _as_node(item)) is not None]


type SubqRenderer = Callable[[SqlWriter, object, bool], str]


def _frag_sql(
    node: ExprNode, *, qualify: bool = False, subquery_renderer: SubqRenderer | None = None
) -> str:
    """Render a normalized `$1`-reindexed SQL fragment for branch diagnostics."""
    w = SqlWriter(
        qualify_cols=qualify,
        is_template=True,
        subquery_renderer=subquery_renderer,
    )
    return w.render_expr(node)


def wrap_guard(guard_sql: str | None, cond_sql: str) -> str:
    """Guard `cond_sql` with a short-circuiting `CASE WHEN <guard> THEN <cond> ELSE false END`."""
    if not guard_sql:
        return cond_sql
    return f"CASE WHEN {guard_sql} THEN {cond_sql} ELSE false END"


def combine_guard(outer: str | None, extra: str) -> str:
    if not outer:
        return extra
    return f"({outer}) AND ({extra})"


def flatten_bool_chain(node: ExprNode, op: str) -> list[ExprNode]:
    if isinstance(node, BoolCombineNode) and node.op == op:
        out: list[ExprNode] = []
        for item in node.items:
            out.extend(flatten_bool_chain(item, op))
        return out
    return [node]


def _basic_children(node: ExprNode) -> list[ExprNode] | None:
    res: list[ExprNode] | None = None
    if isinstance(node, UnaryOpNode):
        res = [node.operand]
    elif isinstance(node, (IsNullNode, IsBoolNode, CastNode, ExtractNode, CollateNode)):
        res = [node.expr]
    elif isinstance(node, (BinaryOpNode, CompareNode, InAnyNode, IsDistinctNode)):
        res = [node.left, node.right]
    elif isinstance(node, BoolCombineNode):
        res = list(node.items)
    elif isinstance(node, BetweenNode):
        res = [node.expr, node.low, node.high]
    elif isinstance(node, LikeNode):
        res = [node.expr, node.pattern] + ([node.escape] if node.escape else [])
    elif isinstance(node, AtTimeZoneNode):
        res = [node.expr, node.tz]
    elif isinstance(node, TupleNode):
        res = list(node.items)
    return res


def direct_children(node: ExprNode) -> list[ExprNode]:
    basic = _basic_children(node)
    if basic is not None:
        return basic
    res: list[ExprNode] = []
    if isinstance(node, CaseNode):
        res = [x for c, r in node.whens for x in (c, r)]
        if node.else_expr is not None:
            res.append(node.else_expr)
    elif isinstance(node, FilterNode):
        res = [node.agg, node.predicate]
    elif isinstance(node, WindowNode):
        res = [node.expr, *node.partition_by]
    elif isinstance(node, FuncNode):
        res = list(node.args)
    elif isinstance(node, InSubqueryNode):
        res = [node.left]
    return res


def contains_aggregate_or_window(node: ExprNode) -> tuple[bool, bool]:
    """Return `(has_aggregate, has_window)` anywhere inside `node`."""
    has_agg = False
    has_win = False
    stack = [node]
    while stack:
        cur = stack.pop()
        if isinstance(cur, WindowNode):
            has_win = True
        elif isinstance(cur, FilterNode):
            has_agg = True
        elif isinstance(cur, FuncNode):
            has_agg = has_agg or cur.is_aggregate
            has_win = has_win or cur.is_window
        stack.extend(direct_children(cur))
    return has_agg, has_win


def collect_subquery_nodes(node: ExprNode, out: list[ExprNode]) -> None:
    """Collect distinct `ExistsNode`/`InSubqueryNode`/`SubqueryNode` nodes inside `node`."""
    if isinstance(node, (ExistsNode, InSubqueryNode, SubqueryNode)):
        if node not in out:
            out.append(node)
        return
    for child in direct_children(node):
        collect_subquery_nodes(child, out)


def substitute_col_exprs(node: ExprNode, subs: dict[str, ExprNode]) -> ExprNode:
    """Substitute `SET col = expr` into post-update `RETURNING` expressions for 1-RTT probing."""
    result: ExprNode = node
    if isinstance(node, ColNode) and node.name in subs:
        result = subs[node.name]
    elif isinstance(node, CompareNode):
        result = CompareNode(
            op=node.op,
            left=substitute_col_exprs(node.left, subs),
            right=substitute_col_exprs(node.right, subs),
        )
    elif isinstance(node, UnaryOpNode):
        result = UnaryOpNode(op=node.op, operand=substitute_col_exprs(node.operand, subs))
    elif isinstance(node, BoolCombineNode):
        result = BoolCombineNode(
            op=node.op, items=tuple(substitute_col_exprs(i, subs) for i in node.items)
        )
    elif isinstance(node, CaseNode):
        result = CaseNode(
            whens=tuple(
                (substitute_col_exprs(c, subs), substitute_col_exprs(r, subs))
                for c, r in node.whens
            ),
            else_expr=substitute_col_exprs(node.else_expr, subs) if node.else_expr else None,
        )
    elif isinstance(node, FuncNode):
        result = FuncNode(
            name=node.name,
            args=tuple(substitute_col_exprs(a, subs) for a in node.args),
            distinct=node.distinct,
            order_by=node.order_by,
            within_group=node.within_group,
            star=node.star,
            is_aggregate=node.is_aggregate,
            is_window=node.is_window,
            niladic=node.niladic,
        )
    return result


def assignment_subs(
    assignments: Sequence[tuple[str, object]], table: type[Table]
) -> dict[str, ExprNode]:
    cols = getattr(table, "__pg_columns__", {})
    subs: dict[str, ExprNode] = {}
    for col_name, val in assignments:
        if isinstance(val, ExprBase):
            subs[col_name] = val.node
        elif isinstance(val, ExprNode):
            subs[col_name] = val
        else:
            col_obj = cols.get(col_name)
            subs[col_name] = LitNode(
                value=val, pg_type=col_obj.pg_type if col_obj is not None else None
            )
    return subs


def share_writer(
    base: SqlWriter, *, qualify: bool, alias_remap: dict[str, str] | None = None
) -> SqlWriter:
    w = SqlWriter(
        search_path=base.search_path,
        qualify_cols=qualify,
        is_template=base.is_template,
        bound_values=base.bound_values,
        subquery_renderer=base.subquery_renderer,
    )
    w.alias_remap = dict(alias_remap) if alias_remap is not None else dict(base.alias_remap)
    w.params, w.param_types, w.param_oids = base.params, base.param_types, base.param_oids
    return w


def replace_nodes_by_id(node: ExprNode, mapping: dict[int, ColNode]) -> ExprNode:
    if id(node) in mapping:
        return mapping[id(node)]
    if isinstance(node, BoolCombineNode):
        return BoolCombineNode(
            op=node.op, items=tuple(replace_nodes_by_id(it, mapping) for it in node.items)
        )
    if isinstance(node, UnaryOpNode):
        return UnaryOpNode(op=node.op, operand=replace_nodes_by_id(node.operand, mapping))
    if isinstance(node, CompareNode):
        return CompareNode(
            op=node.op,
            left=replace_nodes_by_id(node.left, mapping),
            right=replace_nodes_by_id(node.right, mapping),
        )
    return node


def replace_nodes_by_eq(node: ExprNode, pairs: Sequence[tuple[ExprNode, ColNode]]) -> ExprNode:
    for target, replacement in pairs:
        if node == target:
            return replacement
    result: ExprNode = node
    if isinstance(node, CompareNode):
        result = CompareNode(
            op=node.op,
            left=replace_nodes_by_eq(node.left, pairs),
            right=replace_nodes_by_eq(node.right, pairs),
        )
    elif isinstance(node, BoolCombineNode):
        result = BoolCombineNode(
            op=node.op, items=tuple(replace_nodes_by_eq(i, pairs) for i in node.items)
        )
    elif isinstance(node, UnaryOpNode):
        result = UnaryOpNode(op=node.op, operand=replace_nodes_by_eq(node.operand, pairs))
    elif isinstance(node, CaseNode):
        result = CaseNode(
            whens=tuple(
                (replace_nodes_by_eq(c, pairs), replace_nodes_by_eq(r, pairs))
                for c, r in node.whens
            ),
            else_expr=replace_nodes_by_eq(node.else_expr, pairs) if node.else_expr else None,
        )
    elif isinstance(node, FuncNode):
        result = FuncNode(
            name=node.name,
            args=tuple(replace_nodes_by_eq(a, pairs) for a in node.args),
            distinct=node.distinct,
            order_by=node.order_by,
            within_group=node.within_group,
            star=node.star,
            is_aggregate=node.is_aggregate,
            is_window=node.is_window,
            niladic=node.niladic,
        )
    return result


__all__ = [
    "ProbeItem",
    "SubqRenderer",
    "_as_node",
    "_frag_sql",
    "assignment_subs",
    "collect_subquery_nodes",
    "combine_guard",
    "contains_aggregate_or_window",
    "direct_children",
    "expr_nodes",
    "flatten_bool_chain",
    "replace_nodes_by_eq",
    "replace_nodes_by_id",
    "share_writer",
    "substitute_col_exprs",
    "wrap_guard",
]
