"""Compile `Select` subqueries inside `pgd.Policy` into inline-literal policy SQL + metadata."""

from collections.abc import Sequence

from pgdorm.model import (
    ColBase,
    ColNode,
    ExprBase,
    ExprNode,
    PolicySubqueryCheck,
)
from pgdorm.query._ast import (
    Select,
    is_concrete_table,
    source_alias_name,
    unwrap_table_cls,
)
from pgdorm.query._compile._compile_core import render_stmt_recursive
from pgdorm.query._compile._writer import SqlWriter, indent_sql


def _walk_expr_node_cols(node: ExprNode, out: list[ColNode]) -> None:
    for attr in ("left", "right", "expr", "operand", "agg", "predicate", "low", "high"):
        sub = getattr(node, attr, None)
        if sub is not None:
            _collect_col_nodes(sub, out)
    for seq_attr in ("args", "items", "whens"):
        for item in getattr(node, seq_attr, ()):
            _collect_col_nodes(item, out)


def _collect_col_nodes(obj: object, out: list[ColNode]) -> None:
    if obj is None or isinstance(obj, (str, bytes, int, float, bool)):
        return
    if isinstance(obj, ColNode):
        out.append(obj)
    elif isinstance(obj, (ColBase, ExprBase)):
        _collect_col_nodes(obj.node, out)
    elif isinstance(obj, ExprNode):
        _walk_expr_node_cols(obj, out)
    elif isinstance(obj, (tuple, list)):
        for item in obj:
            _collect_col_nodes(item, out)


def _extract_policy_checks(sel: Select[object]) -> tuple[PolicySubqueryCheck, ...]:
    if sel.source is None or not is_concrete_table(sel.source):
        return ()
    tbl = unwrap_table_cls(sel.source)
    t_alias = source_alias_name(sel.source)
    schema = getattr(tbl, "__pg_schema__", None)
    tname = str(getattr(tbl, "__pg_table__", tbl.__name__.lower()))
    cols: list[ColNode] = []
    _collect_col_nodes(sel.where_preds, cols)
    filtered: list[str] = []
    seen: set[str] = set()
    inner_aliases = {t_alias, tname}
    for j in sel.joins:
        inner_aliases.add(source_alias_name(j.target))
    is_correlated = False
    for cnode in cols:
        if cnode.table is not None and cnode.table not in inner_aliases:
            is_correlated = True
        elif cnode.name not in seen:
            seen.add(cnode.name)
            filtered.append(cnode.name)
    check = PolicySubqueryCheck(
        schema=schema,
        table=tname,
        is_correlated=is_correlated,
        filtered_cols=tuple(filtered),
        allow_seq_scan_reason=sel.allow_seq_scan_reason,
    )
    return (check,)


def compile_policy_subquery(payload: object) -> tuple[str, tuple[PolicySubqueryCheck, ...]]:
    """Compile a `Select` inside a `pgd.Policy` into `(indented_sql, policy_checks)`."""
    if not isinstance(payload, Select):
        raise TypeError(f"Policy subquery expects a Select query, got {type(payload).__name__}")
    writer = SqlWriter(
        qualify_cols=True,
        inline_literals=True,
        forbid_params=True,
        subquery_renderer=render_stmt_recursive,
    )
    exists_mode = not bool(payload.explicit_columns)
    raw_sql = render_stmt_recursive(writer, payload, exists_mode)
    checks = _extract_policy_checks(payload)
    return f"\n{indent_sql(raw_sql)}\n", checks


def _collect_nested_policy_checks(preds: Sequence[object]) -> tuple[PolicySubqueryCheck, ...]:
    _ = preds
    return ()
