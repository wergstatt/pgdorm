"""CTE hoisting, CTE SQL rendering, and `SetOp` compiler helpers."""

from collections.abc import Sequence
from dataclasses import dataclass, replace

from pgdorm.enums import SetOpKind
from pgdorm.model import (
    AliasedExpr,
    ColBase,
    ColNode,
    ExistsNode,
    ExprBase,
    ExprNode,
    InSubqueryNode,
    LitNode,
    NamedExpr,
    OrderSpec,
    ParamNode,
    QueryBuildError,
    SubqueryNode,
    collect_subquery_nodes,
)
from pgdorm.query._ast import (
    Cte,
    Executable,
    FuncSource,
    ReadQuery,
    RecursiveCte,
    Select,
    SetOp,
    StmtChildren,
    WithQuery,
    WriteCte,
    WriteWithQuery,
    iter_expr_nodes,
)
from pgdorm.query._clauses import GroupByItem, quote_ident
from pgdorm.query._compile._compile_includes import order_spec_suffix
from pgdorm.query._compile._sql_fmt import format_cte_block
from pgdorm.query._compile._writer import SqlWriter, StmtRenderer, format_inline_lit

_INTERSECTS = (SetOpKind.INTERSECT, SetOpKind.INTERSECT_ALL)


def _contains_row_lock(q: ReadQuery[object]) -> bool:
    if isinstance(q, Select):
        return q.row_lock is not None
    if isinstance(q, SetOp):
        return _contains_row_lock(q.left) or _contains_row_lock(q.right)
    assert isinstance(q, WithQuery)
    return _contains_row_lock(q.query)


_CTE_TYPES_SET: frozenset[type[object]] = frozenset({Cte, WriteCte, RecursiveCte})

_LEAF_TYPES: frozenset[type[object]] = frozenset(
    (type(None), str, bytes, int, float, bool, ColNode, LitNode, ParamNode)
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


@dataclass(frozen=True, kw_only=True, slots=True)
class _CteWalk:
    bound: set[str]
    out: list[Cte | RecursiveCte]
    seen_ids: set[int]
    seen_by_name: dict[str, Cte | WriteCte | RecursiveCte]
    local_bound: frozenset[str] = frozenset()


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
    _walk_stmt_for_ctes(
        stmt, _CteWalk(bound=bound_names, out=out, seen_ids=set(), seen_by_name=by_name)
    )


def _walk_source_for_ctes(src: object, st: _CteWalk) -> None:
    if isinstance(src, WriteCte):
        if src.name not in st.bound and src.name not in st.local_bound:
            raise QueryBuildError(
                f"Writable CTE '{src.name}' must be explicitly bound with "
                f"pg.with_({src.name}, query=...)"
            )
    elif isinstance(src, (Cte, RecursiveCte)):
        if src.name not in st.local_bound:
            _record_unbound_cte(src, st)
    elif isinstance(src, FuncSource):
        _walk_expr_for_ctes(src.func_expr, st)


def _walk_expr_for_ctes(item: object, st: _CteWalk) -> None:
    for node in iter_expr_nodes(item):
        for sub in collect_subquery_nodes(node):
            assert isinstance(sub.payload, Executable)
            _walk_stmt_for_ctes(sub.payload, st)


def _walk_stmt_for_ctes(stmt: Executable[object], st: _CteWalk) -> None:
    sid = id(stmt)
    if sid in st.seen_ids:
        return
    st.seen_ids.add(sid)
    if isinstance(stmt, (WithQuery, WriteWithQuery)):
        inner_st = replace(st, local_bound=st.local_bound | {c.name for c in stmt.ctes})
        for c in stmt.ctes:
            if isinstance(c, (Cte, WriteCte)):
                _walk_stmt_for_ctes(c.query, inner_st)
            else:
                _walk_stmt_for_ctes(c.base, inner_st)
                _walk_stmt_for_ctes(c.step, inner_st)
        _walk_stmt_for_ctes(stmt.query, inner_st)
        return
    ch = stmt.children()
    for src in ch.sources:
        _walk_source_for_ctes(src, st)
    for sub in ch.stmts:
        _walk_stmt_for_ctes(sub, st)
    for item in ch.exprs:
        _walk_expr_for_ctes(item, st)


def _record_unbound_cte(obj: Cte | RecursiveCte, st: _CteWalk) -> None:
    oid = id(obj)
    if oid in st.seen_ids:
        return
    st.seen_ids.add(oid)
    existing = st.seen_by_name.get(obj.name)
    if existing is not None and existing is not obj:
        raise QueryBuildError(f"Duplicate CTE name '{obj.name}'")
    if obj.name in st.bound:
        return
    if isinstance(obj, Cte):
        _walk_stmt_for_ctes(obj.query, st)
    else:
        _walk_stmt_for_ctes(obj.base, st)
        _walk_stmt_for_ctes(obj.step, st)
    st.bound.add(obj.name)
    st.seen_by_name[obj.name] = obj
    st.out.append(obj)


def render_cte_blocks(
    writer: SqlWriter,
    ctes: Sequence[Cte | WriteCte | RecursiveCte],
    render_any_stmt: StmtRenderer,
) -> tuple[bool, list[str]]:
    """Render CTE blocks into structured `(is_recursive, blocks)` without `WITH` prefix."""
    is_rec = any(isinstance(c, RecursiveCte) for c in ctes)
    return is_rec, [_render_single_cte(writer, c, render_any_stmt) for c in ctes]


def format_with_clause(is_recursive: bool, blocks: Sequence[str]) -> str:
    """Format `WITH [RECURSIVE] <block1>,\\n<block2>` from structured CTE blocks."""
    prefix = "WITH RECURSIVE " if is_recursive else "WITH "
    return prefix + ",\n".join(blocks)


def render_cte_list(
    writer: SqlWriter,
    ctes: Sequence[Cte | WriteCte | RecursiveCte],
    render_any_stmt: StmtRenderer,
) -> str:
    """Render `WITH [RECURSIVE] cte1 AS (...), cte2 AS (...)`."""
    return format_with_clause(*render_cte_blocks(writer, ctes, render_any_stmt))


def _render_single_cte(
    writer: SqlWriter,
    c: Cte | WriteCte | RecursiveCte,
    render_any_stmt: StmtRenderer,
) -> str:
    with writer.scope(table_scope=None):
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


def _fmt_ident_list(raw: object) -> str:
    seq = raw if isinstance(raw, tuple) else (raw,)
    return ", ".join(quote_ident(_col_or_str(col)) for col in seq)


def _render_search_cycle(c: RecursiveCte) -> str:
    parts: list[str] = []
    if c.search is not None:
        order_kw = "DEPTH" if c.search.order.value == "depth" else "BREADTH"
        parts.append(
            f"\n  SEARCH {order_kw} FIRST BY {_fmt_ident_list(c.search.by)} "
            f"SET {quote_ident(c.search.set_col)}"
        )
    if c.cycle is not None:
        mark_default = ""
        if c.cycle.mark_value is not True or c.cycle.default_value is not False:
            mark_default = (
                f" TO {format_inline_lit(c.cycle.mark_value)} "
                f"DEFAULT {format_inline_lit(c.cycle.default_value)}"
            )
        parts.append(
            f"\n  CYCLE {_fmt_ident_list(c.cycle.columns)} "
            f"SET {quote_ident(c.cycle.set_col)}{mark_default} "
            f"USING {quote_ident(c.cycle.using_col)}"
        )
    return "".join(parts)


def _col_or_str(item: object) -> str:
    return item.name if isinstance(item, (ColBase, AliasedExpr, NamedExpr)) else str(item)


def _render_arm(
    writer: SqlWriter,
    arm: ReadQuery[object],
    parent_op: SetOpKind | None,
    render_any_stmt: StmtRenderer,
) -> str:
    sql = render_any_stmt(writer, arm, False)
    needs_parens = (
        isinstance(arm, WithQuery)
        or (
            isinstance(arm, (Select, SetOp))
            and (
                bool(arm.order_by_specs) or arm.limit_val is not None or arm.offset_val is not None
            )
        )
        or (
            isinstance(arm, SetOp)
            and (parent_op is None or (parent_op in _INTERSECTS and arm.op not in _INTERSECTS))
        )
    )
    return f"({sql})" if needs_parens else sql


def compile_set_op_body(
    writer: SqlWriter,
    set_op: SetOp[object],
    render_any_stmt: StmtRenderer,
) -> str:
    """Render `SetOp` (`UNION [ALL]` / `INTERSECT [ALL]` / `EXCEPT [ALL]`)."""
    if _contains_row_lock(set_op.left) or _contains_row_lock(set_op.right):
        raise QueryBuildError("Row-level locking is not allowed inside UNION/INTERSECT/EXCEPT arms")
    lines = [
        _render_arm(writer, set_op.left, set_op.op, render_any_stmt),
        set_op.op.value.replace("_", " ").upper(),
        _render_arm(writer, set_op.right, None, render_any_stmt),
    ]
    if set_op.order_by_specs:
        with writer.scope(qualify_cols=False, table_scope=None):
            ob_parts = [
                f"{quote_ident(o.expr.name)} {order_spec_suffix(o)}"
                if isinstance(o.expr, AliasedExpr)
                else writer.write_order_spec(o)
                for o in set_op.order_by_specs
            ]
            ob = ", ".join(ob_parts)
        lines.append(f"ORDER BY {ob}")
    if set_op.limit_val is not None:
        if (
            (not isinstance(set_op.limit_val, int) or set_op.limit_val > 0)
            and not set_op.order_by_specs
            and set_op.limit_unordered_reason is None
        ):
            raise QueryBuildError(
                "LIMIT without ORDER BY produces non-deterministic row order in PostgreSQL; "
                "add .order_by(...) or pass .limit(n, allow_unordered=True, reason='...')"
            )
        lines.append(f"LIMIT {writer.bind_limit_or_offset(set_op.limit_val, label='limit()')}")
    if set_op.offset_val is not None:
        lines.append(f"OFFSET {writer.bind_limit_or_offset(set_op.offset_val, label='offset()')}")
    return "\n".join(lines)
