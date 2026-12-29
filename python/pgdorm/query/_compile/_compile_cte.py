"""CTE hoisting, CTE SQL rendering, and `SetOp` compiler helpers."""

from collections.abc import Sequence

from pgdorm.enums import SetOpKind
from pgdorm.model import (
    AliasedExpr,
    ColBase,
    ColNode,
    CurrvalNode,
    ExcludedNode,
    ExistsNode,
    ExprBase,
    ExprNode,
    InSubqueryNode,
    LitNode,
    NamedExpr,
    OldNewNode,
    OrderSpec,
    ParamNode,
    ParamRef,
    QueryBuildError,
    SubqueryNode,
    TableAlias,
    TypeTableAlias,
    UntypedParamRef,
    collect_subquery_nodes,
)
from pgdorm.query._ast import (
    Cte,
    CteRef,
    Executable,
    FuncSource,
    ReadQuery,
    RecursiveCte,
    Select,
    SetOp,
    StmtChildren,
    Truncate,
    UnnestSource,
    UpdateMany,
    WithQuery,
    WriteCte,
    iter_expr_nodes,
)
from pgdorm.query._clauses import GroupByItem
from pgdorm.query._compile._ddl_validate import quote_ident
from pgdorm.query._compile._sql_fmt import format_cte_block
from pgdorm.query._compile._writer import SqlWriter, StmtRenderer, format_inline_lit

_SETOP_KW: dict[SetOpKind, str] = {
    SetOpKind.UNION: "UNION",
    SetOpKind.UNION_ALL: "UNION ALL",
    SetOpKind.INTERSECT: "INTERSECT",
    SetOpKind.INTERSECT_ALL: "INTERSECT ALL",
    SetOpKind.EXCEPT: "EXCEPT",
    SetOpKind.EXCEPT_ALL: "EXCEPT ALL",
}


def _contains_row_lock(q: ReadQuery[object]) -> bool:
    if isinstance(q, Select):
        return q.row_lock is not None
    if isinstance(q, SetOp):
        return _contains_row_lock(q.left) or _contains_row_lock(q.right)
    assert isinstance(q, WithQuery)
    return _contains_row_lock(q.query)


_CTE_TYPES_SET: frozenset[type[object]] = frozenset({Cte, WriteCte, RecursiveCte})

_LEAF_TYPES: frozenset[type[object]] = frozenset(
    {
        type(None),
        str,
        bytes,
        int,
        float,
        bool,
        ColNode,
        LitNode,
        ParamNode,
        ParamRef,
        UntypedParamRef,
        ExcludedNode,
        OldNewNode,
        CurrvalNode,
        TableAlias,
        TypeTableAlias,
        UnnestSource,
        CteRef,
        UpdateMany,
        Truncate,
    }
)


def _push_stmt_children(
    ch: StmtChildren, cte_types: frozenset[type[object]], stack: list[object]
) -> bool:
    for src in ch.sources:
        if type(src) in cte_types:
            return True
        if isinstance(src, FuncSource):
            stack.append(src.func_expr.node)
    if ch.stmts:
        stack.extend(ch.stmts)
    if ch.exprs:
        stack.extend(ch.exprs)
    return False


def _push_expr_node(node: ExprNode, stack: list[object]) -> None:
    if isinstance(node, (ExistsNode, SubqueryNode)):
        stack.append(node.payload)
    elif isinstance(node, InSubqueryNode):
        stack.append(node.left)
        stack.append(node.payload)
    else:
        stack.extend(node.children())


def _push_non_expr_item(cur: object, stack: list[object]) -> None:
    if isinstance(cur, OrderSpec):
        stack.append(cur.expr)
    elif isinstance(cur, GroupByItem):
        stack.extend(cur.exprs)
        for grp in cur.sets:
            stack.extend(grp)
    elif isinstance(cur, (tuple, list)):
        stack.extend(cur)
    elif isinstance(cur, dict):
        stack.extend(cur.values())


def has_any_cte(root: object) -> bool:
    """Fast iterative pre-check returning True iff `root` references any CTE."""
    stack: list[object] = [root]
    leaf_types = _LEAF_TYPES
    cte_types = _CTE_TYPES_SET
    while stack:
        cur = stack.pop()
        t = type(cur)
        if t in leaf_types or isinstance(cur, (type, ColBase)):
            continue
        if t in cte_types:
            return True
        if isinstance(cur, ExprBase):
            stack.append(cur.node)
        elif isinstance(cur, ExprNode):
            _push_expr_node(cur, stack)
        elif isinstance(cur, Executable):
            if _push_stmt_children(cur.children(), cte_types, stack):
                return True
        else:
            _push_non_expr_item(cur, stack)
    return False


def collect_unbound_ctes(
    stmt: Executable[object],
    bound_names: set[str],
    out: list[Cte | RecursiveCte],
    *,
    seen_by_name: dict[str, Cte | WriteCte | RecursiveCte] | None = None,
) -> None:
    """Recursively discover unbound read/recursive CTEs referenced inside a statement."""
    if not has_any_cte(stmt):
        return
    by_name: dict[str, Cte | WriteCte | RecursiveCte] = (
        seen_by_name if seen_by_name is not None else {c.name: c for c in out}
    )
    _walk_stmt_for_ctes(stmt, bound_names, out, set(), by_name)


def _walk_source_for_ctes(
    src: object,
    bound_names: set[str],
    out: list[Cte | RecursiveCte],
    seen_ids: set[int],
    seen_by_name: dict[str, Cte | WriteCte | RecursiveCte],
) -> None:
    if isinstance(src, WriteCte):
        if src.name not in bound_names:
            raise QueryBuildError(
                f"Writable CTE '{src.name}' must be explicitly bound with "
                f"pg.with_({src.name}, query=...)"
            )
    elif isinstance(src, (Cte, RecursiveCte)):
        _record_unbound_cte(src, bound_names, out, seen_ids, seen_by_name)
    elif isinstance(src, FuncSource):
        _walk_expr_for_ctes(src.func_expr, bound_names, out, seen_ids, seen_by_name)


def _walk_expr_for_ctes(
    item: object,
    bound_names: set[str],
    out: list[Cte | RecursiveCte],
    seen_ids: set[int],
    seen_by_name: dict[str, Cte | WriteCte | RecursiveCte],
) -> None:
    for node in iter_expr_nodes(item):
        for sub in collect_subquery_nodes(node):
            assert isinstance(sub.payload, Executable)
            _walk_stmt_for_ctes(sub.payload, bound_names, out, seen_ids, seen_by_name)


def _walk_stmt_for_ctes(
    stmt: Executable[object],
    bound_names: set[str],
    out: list[Cte | RecursiveCte],
    seen_ids: set[int],
    seen_by_name: dict[str, Cte | WriteCte | RecursiveCte],
) -> None:
    sid = id(stmt)
    if sid in seen_ids:
        return
    seen_ids.add(sid)
    ch = stmt.children()
    for src in ch.sources:
        _walk_source_for_ctes(src, bound_names, out, seen_ids, seen_by_name)
    for sub in ch.stmts:
        _walk_stmt_for_ctes(sub, bound_names, out, seen_ids, seen_by_name)
    for item in ch.exprs:
        _walk_expr_for_ctes(item, bound_names, out, seen_ids, seen_by_name)


def _record_unbound_cte(
    obj: Cte | RecursiveCte,
    bound_names: set[str],
    out: list[Cte | RecursiveCte],
    seen_ids: set[int],
    seen_by_name: dict[str, Cte | WriteCte | RecursiveCte],
) -> None:
    oid = id(obj)
    if oid in seen_ids:
        return
    seen_ids.add(oid)
    existing = seen_by_name.get(obj.name)
    if existing is not None and existing is not obj:
        raise QueryBuildError(f"Duplicate CTE name '{obj.name}'")
    if obj.name in bound_names:
        return
    if isinstance(obj, Cte):
        _walk_stmt_for_ctes(obj.query, bound_names, out, seen_ids, seen_by_name)
    else:
        _walk_stmt_for_ctes(obj.base, bound_names, out, seen_ids, seen_by_name)
        _walk_stmt_for_ctes(obj.step, bound_names, out, seen_ids, seen_by_name)
    bound_names.add(obj.name)
    seen_by_name[obj.name] = obj
    out.append(obj)


def render_cte_list(
    writer: SqlWriter,
    ctes: Sequence[Cte | WriteCte | RecursiveCte],
    render_any_stmt: StmtRenderer,
) -> str:
    """Render `WITH [RECURSIVE] cte1 AS (...), cte2 AS (...)`."""
    prefix = "WITH RECURSIVE " if any(isinstance(c, RecursiveCte) for c in ctes) else "WITH "
    blocks = [_render_single_cte(writer, c, render_any_stmt) for c in ctes]
    return prefix + ",\n".join(blocks)


def _render_single_cte(
    writer: SqlWriter,
    c: Cte | WriteCte | RecursiveCte,
    render_any_stmt: StmtRenderer,
) -> str:
    if isinstance(c, RecursiveCte):
        base_sql = render_any_stmt(writer, c.base, False)
        step_sql = render_any_stmt(writer, c.step, False)
        comb = "UNION ALL" if c.union_all else "UNION"
        body = f"{base_sql}\n{comb}\n{step_sql}"
        tail = _render_search_cycle(c)
        return f"{format_cte_block(c.name, body, columns=c.columns)}{tail}"
    mat = c.materialized if isinstance(c, Cte) else None
    body = render_any_stmt(writer, c.query, False)
    return format_cte_block(c.name, body, columns=c.columns, materialized=mat)


def _render_search_cycle(c: RecursiveCte) -> str:
    parts: list[str] = []
    if c.search is not None:
        order_kw = "DEPTH" if c.search.order.value == "depth" else "BREADTH"
        raw_by = c.search.by if isinstance(c.search.by, tuple) else (c.search.by,)
        by_cols = ", ".join(quote_ident(_col_or_str(col)) for col in raw_by)
        parts.append(
            f"\n  SEARCH {order_kw} FIRST BY {by_cols} SET {quote_ident(c.search.set_col)}"
        )
    if c.cycle is not None:
        raw_cyc = c.cycle.columns if isinstance(c.cycle.columns, tuple) else (c.cycle.columns,)
        cyc_cols = ", ".join(quote_ident(_col_or_str(col)) for col in raw_cyc)
        mark_default = ""
        if c.cycle.mark_value is not True or c.cycle.default_value is not False:
            mark_sql = format_inline_lit(c.cycle.mark_value)
            def_sql = format_inline_lit(c.cycle.default_value)
            mark_default = f" TO {mark_sql} DEFAULT {def_sql}"
        parts.append(
            f"\n  CYCLE {cyc_cols} SET {quote_ident(c.cycle.set_col)}{mark_default} "
            f"USING {quote_ident(c.cycle.using_col)}"
        )
    return "".join(parts)


def _col_or_str(item: object) -> str:
    return item.name if isinstance(item, (ColBase, AliasedExpr, NamedExpr)) else str(item)


def compile_set_op_body(
    writer: SqlWriter,
    set_op: SetOp[object],
    render_any_stmt: StmtRenderer,
) -> str:
    """Render `SetOp` (`UNION [ALL]` / `INTERSECT [ALL]` / `EXCEPT [ALL]`)."""
    if _contains_row_lock(set_op.left) or _contains_row_lock(set_op.right):
        raise QueryBuildError("Row-level locking is not allowed inside UNION/INTERSECT/EXCEPT arms")
    left_sql = render_any_stmt(writer, set_op.left, False)
    right_sql = render_any_stmt(writer, set_op.right, False)
    lines = [left_sql, _SETOP_KW[set_op.op], right_sql]
    if set_op.order_by_specs:
        ob = ", ".join(writer.write_order_spec(o) for o in set_op.order_by_specs)
        lines.append(f"ORDER BY {ob}")
    if set_op.limit_val is not None:
        if (
            set_op.limit_val > 0
            and not set_op.order_by_specs
            and set_op.limit_unordered_reason is None
        ):
            raise QueryBuildError(
                "LIMIT without ORDER BY produces non-deterministic row order in PostgreSQL; "
                "add .order_by(...) or pass .limit(n, allow_unordered=True, reason='...')"
            )
        lines.append(f"LIMIT {writer.bind_value(set_op.limit_val, 'int8')}")
    if set_op.offset_val is not None:
        lines.append(f"OFFSET {writer.bind_value(set_op.offset_val, 'int8')}")
    return "\n".join(lines)
