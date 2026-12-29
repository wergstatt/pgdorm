"""CTE hoisting, CTE SQL rendering, and `SetOp` compiler helpers."""

from collections.abc import Callable, Mapping, Sequence
from functools import lru_cache
from operator import attrgetter

from pgdorm.enums import SetOpKind
from pgdorm.model import (
    AliasedExpr,
    ColBase,
    ColNode,
    Create,
    CurrvalNode,
    ExcludedNode,
    ExistsNode,
    ExprBase,
    ExprNode,
    FuncNode,
    InSubqueryNode,
    LitNode,
    NamedExpr,
    OldNewNode,
    OrderSpec,
    ParamNode,
    ParamRef,
    QueryBuildError,
    SubqueryNode,
    Table,
    TableAlias,
    TypeTableAlias,
    UntypedParamRef,
    WindowNode,
)
from pgdorm.query._ast import (
    AsofJoinSpec,
    Cte,
    CteRef,
    Delete,
    FuncSelect,
    FuncSource,
    Insert,
    InsertFromSelect,
    InsertMany,
    KnnJoinSpec,
    Merge,
    OnConflictSpec,
    ReadQuery,
    RecursiveCte,
    Returning,
    Select,
    SetOp,
    Truncate,
    UnnestSource,
    Update,
    UpdateMany,
    WithQuery,
    WriteCte,
    WriteWithQuery,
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


@lru_cache(maxsize=256)
def _table_col_getters(cls: type[Table]) -> tuple[Callable[[object], object], ...]:
    return tuple(attrgetter(col) for col in cls.__pg_meta__.columns)


def _push_temporal_joins(specs: Sequence[AsofJoinSpec | KnnJoinSpec], stack: list[object]) -> None:
    for spec in specs:
        stack.append(spec.on_at_left.node)
        for left_e, _ in spec.by_pairs:
            stack.append(left_e.node)
        if spec.where_expr is not None:
            stack.append(spec.where_expr.node)


def _push_select_extras(sel: Select[object], stack: list[object]) -> None:
    for sa in sel.semi_anti_joins:
        if sa.on_expr is not None:
            stack.append(sa.on_expr.node)
        if sa.where_expr is not None:
            stack.append(sa.where_expr.node)
    if sel.asof_joins or sel.knn_joins:
        _push_temporal_joins((*sel.asof_joins, *sel.knn_joins), stack)
    for inc in sel.includes:
        if inc.on_expr is not None:
            stack.append(inc.on_expr.node)
        if inc.where_expr is not None:
            stack.append(inc.where_expr.node)
        if inc.order_by:
            stack.extend(inc.order_by)


def _push_select_joins(sel: Select[object], stack: list[object]) -> bool:
    cte_types = _CTE_TYPES_SET
    for j in sel.joins:
        if type(j.target) in cte_types:
            return True
        if j.on_expr is not None:
            stack.append(j.on_expr.node)
        stack.extend(j.extra_on)
    return False


def _push_select_laterals(sel: Select[object], stack: list[object]) -> None:
    for lat in sel.laterals:
        stack.append(lat.source.query)
        if lat.on_expr is not None:
            stack.append(lat.on_expr.node)


def _push_select(sel: Select[object], stack: list[object]) -> bool:
    src = sel.source
    if src is not None:
        if type(src) in _CTE_TYPES_SET:
            return True
        if isinstance(src, FuncSource):
            stack.append(src.func_expr.node)
    if sel.joins and _push_select_joins(sel, stack):
        return True
    if sel.laterals:
        _push_select_laterals(sel, stack)
    for seq in (
        sel.where_preds,
        sel.explicit_columns,
        sel.having_preds,
        sel.order_by_specs,
        sel.group_by_items,
        sel.distinct_on,
    ):
        if seq:
            stack.extend(seq)
    if sel.semi_anti_joins or sel.asof_joins or sel.knn_joins or sel.includes:
        _push_select_extras(sel, stack)
    return False


def _push_update(upd: Update[object], stack: list[object]) -> bool:
    if upd.from_sources:
        for src in upd.from_sources:
            if type(src) in _CTE_TYPES_SET:
                return True
    if upd.where_preds:
        stack.extend(upd.where_preds)
    for _, val in upd.assignments:
        if isinstance(val, ExprBase):
            stack.append(val.node)
    return False


def _push_delete(d: Delete[object], stack: list[object]) -> bool:
    if d.using_sources:
        for src in d.using_sources:
            if type(src) in _CTE_TYPES_SET:
                return True
    if d.where_preds:
        stack.extend(d.where_preds)
    return False


def _push_on_conflict(oc: OnConflictSpec, stack: list[object]) -> None:
    if oc.target_items:
        stack.extend(oc.target_items)
    if oc.target_where is not None:
        stack.append(oc.target_where.node)
    if oc.update_where is not None:
        stack.append(oc.update_where.node)
    for _, val in oc.update_assignments:
        if isinstance(val, ExprBase):
            stack.append(val.node)


def _push_row_exprs(row: object, stack: list[object]) -> None:
    if isinstance(row, Mapping):
        vals: Sequence[object] | object = tuple(row.values())
    elif isinstance(row, Create):
        vals = tuple(row._values.values())
    elif isinstance(row, Table):
        vals = tuple(g(row) for g in _table_col_getters(type(row)))
    else:
        return
    for val in vals:
        if isinstance(val, ExprBase):
            stack.append(val.node)


def _push_insert(
    ins: Insert[object] | InsertFromSelect[object] | InsertMany[object], stack: list[object]
) -> bool:
    if isinstance(ins, Insert):
        if ins.from_select_query is not None:
            stack.append(ins.from_select_query)
        if ins.row_value is not None:
            _push_row_exprs(ins.row_value, stack)
    if ins.on_conflict is not None:
        _push_on_conflict(ins.on_conflict, stack)
    for _, val in ins.overrides:
        if isinstance(val, ExprBase):
            stack.append(val.node)
    return False


def _push_merge(m: Merge[object, object], stack: list[object]) -> bool:
    src = m.source
    if src is not None:
        if type(src) in _CTE_TYPES_SET:
            return True
        if isinstance(src, ReadQuery):
            stack.append(src)
    if m.on_pred is not None:
        stack.append(m.on_pred.node)
    for wc in m.when_clauses:
        if wc.condition is not None:
            stack.append(wc.condition.node)
        for _, val in wc.assignments:
            if isinstance(val, ExprBase):
                stack.append(val.node)
    return False


def _push_returning(ret: Returning[object], stack: list[object]) -> bool:
    stack.append(ret.stmt)
    stack.extend(ret.returning_items)
    return False


def _push_setop(s: SetOp[object], stack: list[object]) -> bool:
    stack.append(s.left)
    stack.append(s.right)
    if s.order_by_specs:
        stack.extend(s.order_by_specs)
    return False


def _push_with(w: WithQuery[object] | WriteWithQuery[object], stack: list[object]) -> bool:
    if w.ctes:
        return True
    stack.append(w.query)
    return False


_CTE_SCAN_DISPATCH: dict[type[object], Callable[..., bool]] = {
    Select: _push_select,
    FuncSelect: _push_select,
    Update: _push_update,
    Delete: _push_delete,
    Insert: _push_insert,
    InsertFromSelect: _push_insert,
    InsertMany: _push_insert,
    Merge: _push_merge,
    Returning: _push_returning,
    SetOp: _push_setop,
    WithQuery: _push_with,
    WriteWithQuery: _push_with,
}


def _push_func_node(node: FuncNode, stack: list[object]) -> None:
    if node.args:
        stack.extend(node.args)
    for _, val in node.named_args:
        stack.append(val)
    if node.order_by:
        stack.extend(node.order_by)
    if node.within_group:
        stack.extend(node.within_group)


def _push_expr_node(node: ExprNode, stack: list[object]) -> None:
    if isinstance(node, (ExistsNode, SubqueryNode)):
        stack.append(node.payload)
    elif isinstance(node, InSubqueryNode):
        stack.append(node.left)
        stack.append(node.payload)
    elif isinstance(node, FuncNode):
        _push_func_node(node, stack)
    elif isinstance(node, WindowNode):
        stack.append(node.expr)
        if node.partition_by:
            stack.extend(node.partition_by)
        if node.order_by:
            stack.extend(node.order_by)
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
    dispatch = _CTE_SCAN_DISPATCH
    while stack:
        cur = stack.pop()
        t = type(cur)
        if t in leaf_types or isinstance(cur, (type, ColBase)):
            continue
        if t in cte_types:
            return True
        if isinstance(cur, ExprBase):
            stack.append(cur.node)
            continue
        if isinstance(cur, ExprNode):
            _push_expr_node(cur, stack)
            continue
        handler = dispatch.get(t)
        if handler is not None:
            if handler(cur, stack):
                return True
            continue
        _push_non_expr_item(cur, stack)
    return False


def collect_unbound_ctes(
    obj: object,
    bound_names: set[str],
    out: list[Cte | RecursiveCte],
    *,
    seen_by_name: dict[str, Cte | WriteCte | RecursiveCte] | None = None,
) -> None:
    """Recursively discover unbound read/recursive CTEs referenced inside a statement."""
    if not has_any_cte(obj):
        return
    by_name: dict[str, Cte | WriteCte | RecursiveCte] = (
        seen_by_name if seen_by_name is not None else {c.name: c for c in out}
    )
    _walk_for_ctes(obj, bound_names, out, set(), by_name)


def _walk_for_ctes(
    obj: object,
    bound_names: set[str],
    out: list[Cte | RecursiveCte],
    seen_ids: set[int],
    seen_by_name: dict[str, Cte | WriteCte | RecursiveCte],
) -> None:
    if obj is None or isinstance(obj, (str, bytes, int, float, bool)):
        return
    oid = id(obj)
    if oid in seen_ids:
        return
    seen_ids.add(oid)
    if isinstance(obj, WriteCte):
        if obj.name not in bound_names:
            raise QueryBuildError(
                f"Writable CTE '{obj.name}' must be explicitly bound with "
                f"pg.with_({obj.name}, query=...)"
            )
        return
    if isinstance(obj, (Cte, RecursiveCte)):
        _record_unbound_cte(obj, bound_names, out, seen_ids, seen_by_name)
        return
    _walk_children_for_ctes(obj, bound_names, out, seen_ids, seen_by_name)


def _record_unbound_cte(
    obj: Cte | RecursiveCte,
    bound_names: set[str],
    out: list[Cte | RecursiveCte],
    seen_ids: set[int],
    seen_by_name: dict[str, Cte | WriteCte | RecursiveCte],
) -> None:
    existing = seen_by_name.get(obj.name)
    if existing is not None and existing is not obj:
        raise QueryBuildError(f"Duplicate CTE name '{obj.name}'")
    if obj.name in bound_names:
        return
    if isinstance(obj, Cte):
        _walk_for_ctes(obj.query, bound_names, out, seen_ids, seen_by_name)
    else:
        _walk_for_ctes(obj.base, bound_names, out, seen_ids, seen_by_name)
        _walk_for_ctes(obj.step, bound_names, out, seen_ids, seen_by_name)
    bound_names.add(obj.name)
    seen_by_name[obj.name] = obj
    out.append(obj)


def _walk_children_for_ctes(
    obj: object,
    bound_names: set[str],
    out: list[Cte | RecursiveCte],
    seen_ids: set[int],
    seen_by_name: dict[str, Cte | WriteCte | RecursiveCte],
) -> None:
    if isinstance(obj, (AliasedExpr, ExprBase)):
        _walk_for_ctes(obj.node, bound_names, out, seen_ids, seen_by_name)
        return
    if isinstance(obj, (tuple, list)):
        for it in obj:
            _walk_for_ctes(it, bound_names, out, seen_ids, seen_by_name)
        return
    if isinstance(obj, dict):
        for v in obj.values():
            _walk_for_ctes(v, bound_names, out, seen_ids, seen_by_name)
        return
    _walk_slot_attrs_mro(obj, bound_names, out, seen_ids, seen_by_name)


_SKIP_SLOTS = frozenset(
    {
        "__weakref__",
        "__dict__",
        "table",
        "into_target",
        "include_slots",
        "rows",
        "source_rows",
        "col_arrays",
    }
)


@lru_cache(maxsize=256)
def _slot_attrs_for_type(cls: type[object]) -> tuple[str, ...]:
    attrs: list[str] = []
    seen: set[str] = set()
    for base in cls.__mro__:
        slots = getattr(base, "__slots__", ())
        names = (slots,) if isinstance(slots, str) else slots
        for attr in names:
            if attr not in _SKIP_SLOTS and attr not in seen:
                seen.add(attr)
                attrs.append(attr)
    return tuple(attrs)


def _walk_slot_attrs_mro(
    obj: object,
    bound_names: set[str],
    out: list[Cte | RecursiveCte],
    seen_ids: set[int],
    seen_by_name: dict[str, Cte | WriteCte | RecursiveCte],
) -> None:
    for attr in _slot_attrs_for_type(type(obj)):
        val = getattr(obj, attr, None)
        if val is not None:
            _walk_for_ctes(val, bound_names, out, seen_ids, seen_by_name)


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
