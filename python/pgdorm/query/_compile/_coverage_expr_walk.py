"""AST expression walkers and guard helpers shared by SQL coverage extractors."""

from collections.abc import Callable, Sequence
from typing import NamedTuple

from pgdorm.model import (
    BoolCombineNode,
    ColNode,
    ExistsNode,
    ExprBase,
    ExprNode,
    FilterNode,
    FuncNode,
    InSubqueryNode,
    LitNode,
    SubqueryNode,
    Table,
    WindowNode,
)
from pgdorm.query._compile._writer import SqlWriter


class ProbeItem(NamedTuple):
    """One boolean probe expression paired with its branch index."""

    branch_index: int
    bool_sql: str


def _as_node(expr: object) -> ExprNode | None:
    if isinstance(expr, (ExprNode, ExprBase)):
        return expr.to_expr_node()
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


def direct_children(node: ExprNode) -> list[ExprNode]:
    return list(node.children())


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
        stack.extend(cur.children())
    return has_agg, has_win


def collect_subquery_nodes(node: ExprNode, out: list[ExprNode]) -> None:
    """Collect distinct `ExistsNode`/`InSubqueryNode`/`SubqueryNode` nodes inside `node`."""
    if isinstance(node, (ExistsNode, InSubqueryNode, SubqueryNode)):
        if node not in out:
            out.append(node)
        return
    for child in node.children():
        collect_subquery_nodes(child, out)


def substitute_col_exprs(node: ExprNode, subs: dict[str, ExprNode]) -> ExprNode:
    """Substitute `SET col = expr` into post-update `RETURNING` expressions for 1-RTT probing."""
    if isinstance(node, ColNode) and node.name in subs:
        return subs[node.name]
    return node.map_children(lambda c: substitute_col_exprs(c, subs))


def assignment_subs(
    assignments: Sequence[tuple[str, object]], table: type[Table]
) -> dict[str, ExprNode]:
    cols = table.__pg_meta__.columns
    subs: dict[str, ExprNode] = {}
    for col_name, val in assignments:
        node = _as_node(val)
        if node is not None:
            subs[col_name] = node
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
    return node.map_children(lambda c: replace_nodes_by_id(c, mapping))


def replace_nodes_by_eq(node: ExprNode, pairs: Sequence[tuple[ExprNode, ColNode]]) -> ExprNode:
    for target, replacement in pairs:
        if node == target:
            return replacement
    return node.map_children(lambda c: replace_nodes_by_eq(c, pairs))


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
