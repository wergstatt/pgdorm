"""Static safety and probeability analysis over typed Python query & expression ASTs."""

from pgdorm.enums import RowLockWait
from pgdorm.model import (
    BetweenNode,
    BoolCombineNode,
    CaseNode,
    ColNode,
    CompareNode,
    CurrvalNode,
    ExistsNode,
    ExprNode,
    FilterNode,
    FuncNode,
    InAnyNode,
    InSubqueryNode,
    IsBoolNode,
    IsDistinctNode,
    IsNullNode,
    LikeNode,
    SubqueryNode,
    UnaryOpNode,
    deceptive_stable_builtins,
    is_session_mutating_builtin,
    lookup_builtin_func,
)
from pgdorm.query._ast import (
    Cte,
    Delete,
    Executable,
    Insert,
    InsertFromSelect,
    InsertMany,
    Merge,
    OnConflictSpec,
    RecursiveCte,
    Returning,
    Select,
    SetOp,
    Update,
    WithQuery,
    WriteCte,
    WriteWithQuery,
    iter_expr_nodes,
)
from pgdorm.query._compile._coverage_wcte import analyze_write_with, normalize_write_with

_EXTRA_SRF_NAMES: frozenset[str] = frozenset(
    {
        "generate_series",
        "generate_subscripts",
        "pg_stat_statements",
        "regexp_matches",
        "regexp_split_to_table",
        "string_to_table",
        "unnest",
    }
)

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

_BRANCHING_EXPR_NODES = (
    CaseNode,
    FilterNode,
    ExistsNode,
    InSubqueryNode,
    SubqueryNode,
    BoolCombineNode,
    CompareNode,
    IsNullNode,
    IsBoolNode,
    IsDistinctNode,
    InAnyNode,
    BetweenNode,
    LikeNode,
)

_BRANCHING_FUNC_NAMES: frozenset[str] = frozenset({"coalesce", "nullif", "greatest", "least"})


def _is_branching_node(node: ExprNode) -> bool:
    if isinstance(node, _BRANCHING_EXPR_NODES):
        return True
    if isinstance(node, UnaryOpNode) and node.op.upper() == "NOT":
        return True
    if isinstance(node, FuncNode):
        bare = node.name.rsplit(".", 1)[-1].lower()
        return bare in _BRANCHING_FUNC_NAMES
    return False


SKIP_LOCKED_PROBE_NOTE = (
    "skip_locked: row lock contention not simulated; predicates measured over visible rows"
)


def _strip_pg_catalog(name: str) -> tuple[str, bool]:
    low = name.lower()
    if low.startswith("pg_catalog."):
        return low.split(".", 1)[1], True
    return low, "." not in low


def _check_func_node(node: FuncNode, safe_functions: frozenset[str]) -> str | None:
    bare, is_pg_or_bare = _strip_pg_catalog(node.name)
    full = node.name.lower()
    if node.niladic or bare in _SAFE_NILADIC_KEYWORDS:
        return None
    if bare in deceptive_stable_builtins() or is_session_mutating_builtin(bare):
        return f"volatile_function:{bare}"
    if bare in _EXTRA_SRF_NAMES:
        return f"set_returning_expr:{bare}"
    builtin = lookup_builtin_func(bare) if is_pg_or_bare else None
    if builtin is not None:
        return f"set_returning_expr:{bare}" if builtin.kind == "set_returning" else None
    if bare not in safe_functions and full not in safe_functions:
        return f"volatile_function:{bare}"
    return None


def _check_expr_node(
    node: ExprNode, safe_functions: frozenset[str], seen_ctes: set[int]
) -> str | None:
    if isinstance(node, CurrvalNode):
        return "volatile_function:currval"
    if (
        isinstance(node, FuncNode)
        and (reason := _check_func_node(node, safe_functions)) is not None
    ):
        return reason
    if isinstance(node, (SubqueryNode, ExistsNode, InSubqueryNode)):
        assert isinstance(node.payload, Executable)
        if (
            sub_reason := _check_stmt(
                node.payload, safe_functions, seen_ctes, check_projections=True
            )
        ) is not None:
            return sub_reason
    for child in node.children():
        if (reason := _check_expr_node(child, safe_functions, seen_ctes)) is not None:
            return reason
    return None


def _check_expr(obj: object, safe_functions: frozenset[str], seen_ctes: set[int]) -> str | None:
    for node in iter_expr_nodes(obj):
        if (reason := _check_expr_node(node, safe_functions, seen_ctes)) is not None:
            return reason
    return None


def _check_branching_node(
    node: ExprNode,
    safe_functions: frozenset[str],
    seen_ctes: set[int],
    *,
    check_srf: bool = False,
) -> str | None:
    """Check volatile functions only inside sub-expressions actually evaluated by shadow probes."""
    if _is_branching_node(node):
        return _check_expr_node(node, safe_functions, seen_ctes)
    if (
        check_srf
        and isinstance(node, FuncNode)
        and (reason := _check_func_node(node, safe_functions)) is not None
        and reason.startswith("set_returning_expr:")
    ):
        return reason
    for child in node.children():
        if (
            reason := _check_branching_node(child, safe_functions, seen_ctes, check_srf=check_srf)
        ) is not None:
            return reason
    return None


def _check_branching_expr(
    obj: object,
    safe_functions: frozenset[str],
    seen_ctes: set[int],
    *,
    check_srf: bool = False,
) -> str | None:
    for node in iter_expr_nodes(obj):
        if (
            reason := _check_branching_node(node, safe_functions, seen_ctes, check_srf=check_srf)
        ) is not None:
            return reason
    return None


def _collect_col_names(node: ExprNode, out: set[str]) -> None:
    if isinstance(node, ColNode):
        out.add(node.name)
        return
    for child in node.children():
        _collect_col_names(child, out)


def _check_cte_source(
    src: object, safe_functions: frozenset[str], seen_ctes: set[int]
) -> str | None:
    if isinstance(src, Cte) and id(src) not in seen_ctes:
        seen_ctes.add(id(src))
        return _check_stmt(src.query, safe_functions, seen_ctes, check_projections=True)
    if isinstance(src, RecursiveCte) and id(src) not in seen_ctes:
        seen_ctes.add(id(src))
        return _check_stmt(src.base, safe_functions, seen_ctes, check_projections=True) or (
            _check_stmt(src.step, safe_functions, seen_ctes, check_projections=True)
        )
    return None


def _check_select_stmt(
    stmt: Select[object],
    safe_functions: frozenset[str],
    seen_ctes: set[int],
    *,
    check_projections: bool,
) -> str | None:
    ch = stmt.children()
    for src in ch.sources:
        if (r := _check_cte_source(src, safe_functions, seen_ctes)) is not None:
            return r
    for sub in ch.stmts:
        if (r := _check_stmt(sub, safe_functions, seen_ctes, check_projections=True)) is not None:
            return r
    ec_ids = {id(c) for c in stmt.explicit_columns}
    for expr in ch.exprs:
        if id(expr) in ec_ids and not check_projections:
            r = _check_branching_expr(expr, safe_functions, seen_ctes, check_srf=True)
        else:
            r = _check_expr(expr, safe_functions, seen_ctes)
        if r is not None:
            return r
    return None


def _check_assignments(
    assignments: object,
    safe_functions: frozenset[str],
    seen_ctes: set[int],
    ret_cols: set[str],
) -> str | None:
    assert isinstance(assignments, tuple)
    for col_name, val in assignments:
        checker = _check_expr if col_name in ret_cols else _check_branching_expr
        if (r := checker(val, safe_functions, seen_ctes)) is not None:
            return r
    return None


def _check_update_delete_stmt(
    stmt: Update[object] | Delete[object],
    safe_functions: frozenset[str],
    seen_ctes: set[int],
    *,
    ret_cols: set[str],
) -> str | None:
    extra = stmt.from_sources if isinstance(stmt, Update) else stmt.using_sources
    for src in extra:
        if (r := _check_cte_source(src, safe_functions, seen_ctes)) is not None:
            return r
    for pred in stmt.where_preds:
        if (r := _check_expr(pred, safe_functions, seen_ctes)) is not None:
            return r
    if isinstance(stmt, Update):
        return _check_assignments(stmt.assignments, safe_functions, seen_ctes, ret_cols)
    return None


def _check_on_conflict(
    oc: OnConflictSpec | None, safe_functions: frozenset[str], seen_ctes: set[int]
) -> str | None:
    if oc is None:
        return None
    for expr in (*oc.target_items, oc.target_where, oc.update_where):
        if expr is not None and (r := _check_expr(expr, safe_functions, seen_ctes)) is not None:
            return r
    for _, val in oc.update_assignments:
        if (r := _check_branching_expr(val, safe_functions, seen_ctes)) is not None:
            return r
    return None


def _check_insert_row_exprs(
    stmt: Insert[object] | InsertMany[object],
    safe_functions: frozenset[str],
    seen_ctes: set[int],
) -> str | None:
    oc = stmt.on_conflict
    oc_ids: set[int] = set()
    if oc is not None:
        oc_ids.update(id(x) for x in oc.target_items)
        if oc.target_where is not None:
            oc_ids.add(id(oc.target_where))
        if oc.update_where is not None:
            oc_ids.add(id(oc.update_where))
        oc_ids.update(id(v) for _, v in oc.update_assignments)
    for expr in stmt.children().exprs:
        if id(expr) in oc_ids:
            continue
        if (r := _check_expr(expr, safe_functions, seen_ctes)) is not None:
            return r
    return None


def _check_insert_stmt(
    stmt: Insert[object] | InsertMany[object] | InsertFromSelect[object],
    safe_functions: frozenset[str],
    seen_ctes: set[int],
    *,
    ret_cols: set[str],
) -> str | None:
    needs_src_cte = stmt.on_conflict is not None or bool(ret_cols)
    if (
        isinstance(stmt, InsertFromSelect)
        and stmt.from_select_query is not None
        and (
            r := _check_stmt(
                stmt.from_select_query,
                safe_functions,
                seen_ctes,
                check_projections=needs_src_cte,
            )
        )
        is not None
    ):
        return r
    if (
        needs_src_cte
        and not isinstance(stmt, InsertFromSelect)
        and (r := _check_insert_row_exprs(stmt, safe_functions, seen_ctes)) is not None
    ):
        return r
    return _check_on_conflict(stmt.on_conflict, safe_functions, seen_ctes)


def _check_merge_source(
    src: object, safe_functions: frozenset[str], seen_ctes: set[int]
) -> str | None:
    if isinstance(src, Executable):
        return _check_stmt(src, safe_functions, seen_ctes, check_projections=True)
    if src is not None:
        return _check_cte_source(src, safe_functions, seen_ctes)
    return None


def _check_merge_stmt(
    stmt: Merge[object, object],
    safe_functions: frozenset[str],
    seen_ctes: set[int],
    *,
    ret_cols: set[str],
) -> str | None:
    if (r := _check_merge_source(stmt.source, safe_functions, seen_ctes)) is not None:
        return r
    if stmt.on_pred is not None and (r := _check_expr(stmt.on_pred, safe_functions, seen_ctes)):
        return r
    for clause in stmt.when_clauses:
        if clause.condition is not None and (
            r := _check_expr(clause.condition, safe_functions, seen_ctes)
        ):
            return r
        if (
            r := _check_assignments(clause.assignments, safe_functions, seen_ctes, ret_cols)
        ) is not None:
            return r
    return None


def _check_returning_stmt(
    stmt: Returning[object], safe_functions: frozenset[str], seen_ctes: set[int]
) -> str | None:
    ret_cols: set[str] = set()
    for item in stmt.returning_items:
        if (r := _check_branching_expr(item, safe_functions, seen_ctes)) is not None:
            return r
        for node in iter_expr_nodes(item):
            if _is_branching_node(node):
                _collect_col_names(node, ret_cols)
    return _check_stmt(
        stmt.stmt,
        safe_functions,
        seen_ctes,
        check_projections=False,
        ret_cols=ret_cols,
    )


def _check_write_with_stmt(
    stmt: WriteWithQuery[object], safe_functions: frozenset[str], seen_ctes: set[int]
) -> str | None:
    plan = analyze_write_with(stmt)
    for rc in plan.probeable_read_ctes:
        if (r := _check_cte_source(rc, safe_functions, seen_ctes)) is not None:
            return r
    for wc in plan.probeable_write_ctes:
        if (r := _check_stmt(wc.query, safe_functions, seen_ctes)) is not None:
            return r
    if plan.body_probeable:
        return _check_stmt(stmt.query, safe_functions, seen_ctes)
    return None


def _check_with_or_generic_stmt(
    stmt: Executable[object],
    safe_functions: frozenset[str],
    seen_ctes: set[int],
    *,
    check_projections: bool,
) -> str | None:
    if isinstance(stmt, SetOp):
        return _check_stmt(
            stmt.left, safe_functions, seen_ctes, check_projections=True
        ) or _check_stmt(stmt.right, safe_functions, seen_ctes, check_projections=True)
    if isinstance(stmt, WithQuery):
        for c in stmt.ctes:
            if (r := _check_cte_source(c, safe_functions, seen_ctes)) is not None:
                return r
        return _check_stmt(
            stmt.query, safe_functions, seen_ctes, check_projections=check_projections
        )
    ch = stmt.children()
    for sub in ch.stmts:
        if (r := _check_stmt(sub, safe_functions, seen_ctes, check_projections=True)) is not None:
            return r
    for expr in ch.exprs:
        if (r := _check_expr(expr, safe_functions, seen_ctes)) is not None:
            return r
    return None


def _check_stmt(
    stmt: Executable[object],
    safe_functions: frozenset[str],
    seen_ctes: set[int],
    *,
    check_projections: bool = False,
    ret_cols: set[str] | None = None,
) -> str | None:
    if isinstance(stmt, WriteWithQuery):
        res = _check_write_with_stmt(stmt, safe_functions, seen_ctes)
    elif isinstance(stmt, Returning):
        res = _check_returning_stmt(stmt, safe_functions, seen_ctes)
    elif isinstance(stmt, Select):
        res = _check_select_stmt(
            stmt, safe_functions, seen_ctes, check_projections=check_projections
        )
    elif isinstance(stmt, (Update, Delete)):
        res = _check_update_delete_stmt(stmt, safe_functions, seen_ctes, ret_cols=ret_cols or set())
    elif isinstance(stmt, (Insert, InsertMany, InsertFromSelect)):
        res = _check_insert_stmt(stmt, safe_functions, seen_ctes, ret_cols=ret_cols or set())
    elif isinstance(stmt, Merge):
        res = _check_merge_stmt(stmt, safe_functions, seen_ctes, ret_cols=ret_cols or set())
    else:
        res = _check_with_or_generic_stmt(
            stmt, safe_functions, seen_ctes, check_projections=check_projections
        )
    return res


def _push_skip_locked_children(cur: Executable[object], stack: list[Executable[object]]) -> None:
    ch = cur.children()
    for src in ch.sources:
        if isinstance(src, Cte):
            stack.append(src.query)
        elif isinstance(src, RecursiveCte):
            stack.extend((src.base, src.step))
        elif isinstance(src, WriteCte):
            stack.append(src.query)
    stack.extend(ch.stmts)
    for expr in ch.exprs:
        for node in iter_expr_nodes(expr):
            if isinstance(node, (ExistsNode, InSubqueryNode, SubqueryNode)) and isinstance(
                node.payload, Executable
            ):
                stack.append(node.payload)


def has_skip_locked(stmt: Executable[object] | None) -> bool:
    """Return True if any `Select` in `stmt` uses `FOR ... SKIP LOCKED`."""
    if stmt is None:
        return False
    visited: set[int] = set()
    stack: list[Executable[object]] = [stmt]
    while stack:
        cur = stack.pop()
        if id(cur) in visited:
            continue
        visited.add(id(cur))
        if (
            isinstance(cur, Select)
            and cur.row_lock is not None
            and cur.row_lock.wait is RowLockWait.SKIP_LOCKED
        ):
            return True
        _push_skip_locked_children(cur, stack)
    return False


def check_probe_safety(
    stmt: Executable[object] | None, *, safe_functions: frozenset[str] = frozenset()
) -> str | None:
    """Return a `ProbeSkipReason` string if `stmt` cannot be safely shadow-probed, else `None`."""
    if stmt is None:
        return "no_ast"
    w_norm = normalize_write_with(stmt)
    if w_norm is not None:
        return _check_write_with_stmt(w_norm, safe_functions, set())
    return _check_stmt(stmt, safe_functions, set())


def has_unknown_functions(stmt: Executable[object] | None) -> bool:
    """Return True if `stmt` calls any function not in the built-in catalog."""
    reason = check_probe_safety(stmt, safe_functions=frozenset())
    return reason is not None and reason.startswith("volatile_function:")
