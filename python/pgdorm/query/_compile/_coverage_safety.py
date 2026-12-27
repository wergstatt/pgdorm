"""Static safety and probeability analysis over typed Python query & expression ASTs."""

from collections.abc import Mapping, Sequence

from pgdorm.enums import RowLockWait
from pgdorm.model import (
    AtTimeZoneNode,
    BetweenNode,
    BinaryOpNode,
    BoolCombineNode,
    CaseNode,
    CastNode,
    CollateNode,
    CompareNode,
    Create,
    CurrvalNode,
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
    OrderSpec,
    SubqueryNode,
    TupleNode,
    UnaryOpNode,
    WindowNode,
    deceptive_stable_builtins,
    is_session_mutating_builtin,
    lookup_builtin_func,
)
from pgdorm.query._ast import (
    Cte,
    Delete,
    Insert,
    InsertFromSelect,
    InsertMany,
    Merge,
    RecursiveCte,
    Returning,
    Select,
    SetOp,
    Update,
    UpdateMany,
    WithQuery,
    WriteCte,
    WriteWithQuery,
)
from pgdorm.query._clauses import GroupByItem

_EXTRA_SRF_NAMES: frozenset[str] = frozenset(
    {
        "generate_series",
        "generate_subscripts",
        "json_array_elements",
        "json_array_elements_text",
        "json_each",
        "json_each_text",
        "json_object_keys",
        "jsonb_array_elements",
        "jsonb_array_elements_text",
        "jsonb_each",
        "jsonb_each_text",
        "jsonb_object_keys",
        "jsonb_path_query",
        "jsonb_path_query_tz",
        "pg_stat_statements",
        "regexp_matches",
        "regexp_split_to_table",
        "string_to_table",
        "unnest",
    }
)


def _strip_pg_catalog(name: str) -> tuple[str, bool]:
    low = name.lower()
    if low.startswith("pg_catalog."):
        return low.split(".", 1)[1], True
    return low, "." not in low


_SAFE_NILADIC_KEYWORDS: frozenset[str] = frozenset(
    {
        "current_catalog",
        "current_date",
        "current_role",
        "current_schema",
        "current_time",
        "current_timestamp",
        "current_user",
        "localtime",
        "localtimestamp",
        "session_user",
        "user",
    }
)


def _check_func_node(node: FuncNode, safe_functions: frozenset[str]) -> str | None:
    bare, is_pg_or_bare = _strip_pg_catalog(node.name)
    full = node.name.lower()
    if node.niladic or bare in _SAFE_NILADIC_KEYWORDS:
        return None
    reason: str | None = None
    if bare in deceptive_stable_builtins() or is_session_mutating_builtin(bare):
        reason = f"volatile_function:{bare}"
    elif bare in _EXTRA_SRF_NAMES:
        reason = f"set_returning_expr:{bare}"
    else:
        builtin = lookup_builtin_func(bare) if is_pg_or_bare else None
        if builtin is not None:
            if builtin.kind == "set_returning":
                reason = f"set_returning_expr:{bare}"
        elif bare not in safe_functions and full not in safe_functions:
            reason = f"volatile_function:{bare}"
    return reason


def _unary_or_binary_children(node: ExprNode) -> Sequence[ExprNode] | None:
    res: Sequence[ExprNode] | None = None
    if isinstance(node, UnaryOpNode):
        res = (node.operand,)
    elif isinstance(node, (IsNullNode, IsBoolNode, CastNode, ExtractNode, CollateNode)):
        res = (node.expr,)
    elif isinstance(node, (BinaryOpNode, CompareNode, InAnyNode, IsDistinctNode)):
        res = (node.left, node.right)
    elif isinstance(node, BoolCombineNode):
        res = node.items
    elif isinstance(node, BetweenNode):
        res = (node.expr, node.low, node.high)
    elif isinstance(node, LikeNode):
        res = (node.expr, node.pattern) + ((node.escape,) if node.escape is not None else ())
    elif isinstance(node, AtTimeZoneNode):
        res = (node.expr, node.tz)
    elif isinstance(node, TupleNode):
        res = node.items
    return res


def _expr_children(node: ExprNode) -> Sequence[ExprNode]:
    basic = _unary_or_binary_children(node)
    if basic is not None:
        return basic
    res: Sequence[ExprNode] = ()
    if isinstance(node, CaseNode):
        items: list[ExprNode] = [x for cond, r in node.whens for x in (cond, r)]
        if node.else_expr is not None:
            items.append(node.else_expr)
        res = items
    elif isinstance(node, FilterNode):
        res = (node.agg, node.predicate)
    elif isinstance(node, WindowNode):
        out = [
            node.expr,
            *node.partition_by,
            *(_as_node(o.expr if isinstance(o, OrderSpec) else None) for o in node.order_by),
        ]
        res = [n for n in out if n is not None]
    elif isinstance(node, FuncNode):
        extra = (*node.order_by, *node.within_group)
        out = [
            *node.args,
            *(_as_node(o.expr if isinstance(o, OrderSpec) else None) for o in extra),
        ]
        res = [n for n in out if n is not None]
    elif isinstance(node, InSubqueryNode):
        res = (node.left,)
    return res


def _as_node(obj: object) -> ExprNode | None:
    if isinstance(obj, ExprNode):
        return obj
    if isinstance(obj, ExprBase):
        return obj.node
    return None


def _check_expr(obj: object, safe_functions: frozenset[str], seen_ctes: set[int]) -> str | None:
    node = _as_node(obj)
    if node is None:
        return None
    if isinstance(node, CurrvalNode):
        return "volatile_function:currval"
    if isinstance(node, FuncNode):
        reason = _check_func_node(node, safe_functions)
        if reason is not None:
            return reason
    if isinstance(node, (SubqueryNode, ExistsNode, InSubqueryNode)):
        sub_reason = _check_stmt(node.payload, safe_functions, seen_ctes)
        if sub_reason is not None:
            return sub_reason
    for child in _expr_children(node):
        reason = _check_expr(child, safe_functions, seen_ctes)
        if reason is not None:
            return reason
    return None


def _check_expr_seq(
    items: Sequence[object], safe_functions: frozenset[str], seen_ctes: set[int]
) -> str | None:
    for item in items:
        target = item.expr if hasattr(item, "expr") and not isinstance(item, ExprBase) else item
        reason = _check_expr(target, safe_functions, seen_ctes)
        if reason is not None:
            return reason
    return None


def _check_cte_source(
    src: object, safe_functions: frozenset[str], seen_ctes: set[int]
) -> str | None:
    reason: str | None = None
    if isinstance(src, WriteCte):
        reason = "writable_cte"
    elif isinstance(src, Cte) and id(src) not in seen_ctes:
        seen_ctes.add(id(src))
        reason = _check_stmt(src.query, safe_functions, seen_ctes)
    elif isinstance(src, RecursiveCte) and id(src) not in seen_ctes:
        seen_ctes.add(id(src))
        reason = _check_stmt(src.base, safe_functions, seen_ctes) or _check_stmt(
            src.step, safe_functions, seen_ctes
        )
    return reason


def _first_reason(*reasons: str | None) -> str | None:
    return next((r for r in reasons if r is not None), None)


def _check_select_joins(
    stmt: Select[object], safe_functions: frozenset[str], seen_ctes: set[int]
) -> str | None:
    for j in stmt.joins:
        r = _first_reason(
            _check_cte_source(j.target, safe_functions, seen_ctes),
            _check_expr(j.on_expr, safe_functions, seen_ctes),
            _check_expr_seq(j.extra_on, safe_functions, seen_ctes),
        )
        if r is not None:
            return r
    for lat in stmt.laterals:
        r = _first_reason(
            _check_stmt(lat.source.query, safe_functions, seen_ctes),
            _check_expr(lat.on_expr, safe_functions, seen_ctes),
        )
        if r is not None:
            return r
    for sa in stmt.semi_anti_joins:
        r = _first_reason(
            _check_expr(sa.where_expr, safe_functions, seen_ctes),
            _check_expr(sa.on_expr, safe_functions, seen_ctes),
        )
        if r is not None:
            return r
    return None


def _check_select(
    stmt: Select[object], safe_functions: frozenset[str], seen_ctes: set[int]
) -> str | None:
    if stmt.row_lock is not None and stmt.row_lock.wait is RowLockWait.SKIP_LOCKED:
        return "skip_locked"
    early = _first_reason(
        _check_cte_source(stmt.source, safe_functions, seen_ctes),
        _check_select_joins(stmt, safe_functions, seen_ctes),
    )
    if early is not None:
        return early
    for group in (
        stmt.explicit_columns,
        stmt.distinct_on,
        stmt.where_preds,
        stmt.having_preds,
        stmt.order_by_specs,
    ):
        if (r := _check_expr_seq(group, safe_functions, seen_ctes)) is not None:
            return r
    for gb in stmt.group_by_items:
        gb_exprs = gb.exprs if isinstance(gb, GroupByItem) else (gb,)
        if (r := _check_expr_seq(gb_exprs, safe_functions, seen_ctes)) is not None:
            return r
    return None


def _check_merge(
    stmt: Merge[object, object], safe_functions: frozenset[str], seen_ctes: set[int]
) -> str | None:
    r = _first_reason(
        _check_cte_source(stmt.source, safe_functions, seen_ctes),
        _check_stmt(stmt.source, safe_functions, seen_ctes),
        _check_expr(stmt.on_pred, safe_functions, seen_ctes),
    )
    if r is not None:
        return r
    for clause in stmt.when_clauses:
        cr = _first_reason(
            _check_expr(clause.condition, safe_functions, seen_ctes),
            _check_expr_seq([v for _, v in clause.assignments], safe_functions, seen_ctes),
        )
        if cr is not None:
            return cr
    return None


def _row_field_values(row: object, col_names: tuple[str, ...]) -> Sequence[object]:
    if isinstance(row, Mapping):
        return tuple(row.values())
    if isinstance(row, Create):
        return tuple(row._values.values())
    return tuple(getattr(row, cname, None) for cname in col_names)


def _check_insert_rows(
    stmt: Insert[object] | InsertMany[object] | InsertFromSelect[object],
    safe_functions: frozenset[str],
    seen_ctes: set[int],
) -> str | None:
    if isinstance(stmt, InsertFromSelect):
        return None
    if (
        r := _check_expr_seq([v for _, v in stmt.overrides], safe_functions, seen_ctes)
    ) is not None:
        return r
    rows = (
        stmt.rows
        if isinstance(stmt, InsertMany)
        else ((stmt.row_value,) if stmt.row_value is not None else ())
    )
    col_names = tuple(stmt.table.__pg_meta__.columns)
    for row in rows:
        if (
            r := _check_expr_seq(_row_field_values(row, col_names), safe_functions, seen_ctes)
        ) is not None:
            return r
    return None


def _check_insert(
    stmt: Insert[object] | InsertMany[object] | InsertFromSelect[object],
    safe_functions: frozenset[str],
    seen_ctes: set[int],
) -> str | None:
    if (
        isinstance(stmt, InsertFromSelect)
        and stmt.from_select_query is not None
        and (r := _check_stmt(stmt.from_select_query, safe_functions, seen_ctes)) is not None
    ):
        return r
    if (r := _check_insert_rows(stmt, safe_functions, seen_ctes)) is not None:
        return r
    oc = stmt.on_conflict
    if oc is None:
        return None
    return _first_reason(
        _check_expr(oc.target_where, safe_functions, seen_ctes),
        _check_expr(oc.update_where, safe_functions, seen_ctes),
        _check_expr_seq([v for _, v in oc.update_assignments], safe_functions, seen_ctes),
    )


def _check_cte_sources(
    sources: Sequence[object], safe_functions: frozenset[str], seen_ctes: set[int]
) -> str | None:
    for src in sources:
        if (r := _check_cte_source(src, safe_functions, seen_ctes)) is not None:
            return r
    return None


def _check_dml(stmt: object, safe_functions: frozenset[str], seen_ctes: set[int]) -> str | None:
    if isinstance(stmt, Returning):
        return _first_reason(
            _check_stmt(stmt.stmt, safe_functions, seen_ctes),
            _check_expr_seq(stmt.returning_items, safe_functions, seen_ctes),
        )
    if isinstance(stmt, Update):
        return _first_reason(
            _check_cte_sources(stmt.from_sources, safe_functions, seen_ctes),
            _check_expr_seq([v for _, v in stmt.assignments], safe_functions, seen_ctes),
            _check_expr_seq(stmt.where_preds, safe_functions, seen_ctes),
        )
    if isinstance(stmt, Delete):
        return _first_reason(
            _check_cte_sources(stmt.using_sources, safe_functions, seen_ctes),
            _check_expr_seq(stmt.where_preds, safe_functions, seen_ctes),
        )
    if isinstance(stmt, (Insert, InsertMany, InsertFromSelect)):
        return _check_insert(stmt, safe_functions, seen_ctes)
    if isinstance(stmt, Merge):
        return _check_merge(stmt, safe_functions, seen_ctes)
    return None


def _check_stmt(stmt: object, safe_functions: frozenset[str], seen_ctes: set[int]) -> str | None:
    if isinstance(stmt, Select):
        return _check_select(stmt, safe_functions, seen_ctes)
    if isinstance(stmt, SetOp):
        return (
            _check_stmt(stmt.left, safe_functions, seen_ctes)
            or _check_stmt(stmt.right, safe_functions, seen_ctes)
            or _check_expr_seq(stmt.order_by_specs, safe_functions, seen_ctes)
        )
    if isinstance(stmt, (WithQuery, WriteWithQuery)):
        for c in stmt.ctes:
            reason = _check_cte_source(c, safe_functions, seen_ctes)
            if reason is not None:
                return reason
        return _check_stmt(stmt.query, safe_functions, seen_ctes)
    if isinstance(stmt, UpdateMany):
        return None
    return _check_dml(stmt, safe_functions, seen_ctes)


def check_probe_safety(stmt: object, *, safe_functions: frozenset[str] = frozenset()) -> str | None:
    """Return a `ProbeSkipReason` string if `stmt` cannot be safely shadow-probed, else `None`."""
    if stmt is None:
        return "no_ast"
    return _check_stmt(stmt, safe_functions, set())


def has_unknown_functions(stmt: object) -> bool:
    """Return True if `stmt` calls any function not in the built-in catalog."""
    reason = check_probe_safety(stmt, safe_functions=frozenset())
    return reason is not None and reason.startswith("volatile_function:")


__all__ = [
    "check_probe_safety",
    "has_unknown_functions",
]
