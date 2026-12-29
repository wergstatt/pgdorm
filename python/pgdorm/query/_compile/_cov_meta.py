"""Pure-AST SQL coverage metadata extractors (`not_null_cols`, `range_cols`, `unprobeable_ack`)."""

from collections.abc import Callable, Mapping, Sequence

from pgdorm.enums import GroupByKind, JoinKind
from pgdorm.model import (
    AliasedExpr,
    ColBase,
    ColNode,
    ExprBase,
    ExprNode,
    FuncNode,
    LitNode,
    NamedExpr,
    NamedExprBase,
    Table,
    TableInfo,
    TypeTable,
    collect_subquery_nodes,
)
from pgdorm.query._ast import (
    Cte,
    CteRef,
    Executable,
    FuncSource,
    RecursiveCte,
    Returning,
    Select,
    SetOp,
    WithQuery,
    WriteCte,
    WriteWithQuery,
    is_concrete_table,
    iter_expr_nodes,
    source_alias_name,
    unwrap_table_cls,
)
from pgdorm.query._clauses import GroupByItem
from pgdorm.query._compile._prepare import BoundQuery, PreparedQuery

_RANGE_PG_TYPES = frozenset(
    {"int4range", "int8range", "numrange", "tsrange", "tstzrange", "daterange"}
)


def table_not_null_cols(tbl: type[Table | TypeTable]) -> tuple[str, ...]:
    """Return all guaranteed-NOT-NULL column names for a Table or TypeTable."""
    meta = tbl.__pg_meta__
    out = [cname for cname, col in meta.columns.items() if not col.nullable]
    if meta.optimistic_lock and "xmin" not in out:
        out.append("xmin")
    return tuple(out)


def table_range_cols(tbl: type[Table | TypeTable]) -> tuple[str, ...]:
    """Return all PostgreSQL range-typed column names on a Table."""
    return tuple(
        cname for cname, col in tbl.__pg_meta__.columns.items() if col.pg_type in _RANGE_PG_TYPES
    )


def extract_unprobeable_ack_reason(
    stmt: Executable[object] | PreparedQuery[object] | None,
) -> str | None:
    """Return the trimmed `.allow_unprobeable(reason=...)` reason on a statement, if any."""
    if stmt is None:
        return None
    if isinstance(stmt, BoundQuery):
        return extract_unprobeable_ack_reason(stmt.prepared._stmt)
    if isinstance(stmt, PreparedQuery):
        return extract_unprobeable_ack_reason(stmt._stmt)
    if stmt.unprobeable_ack_reason is not None:
        return stmt.unprobeable_ack_reason
    inner = (
        stmt.stmt
        if isinstance(stmt, Returning)
        else (stmt.query if isinstance(stmt, (WithQuery, WriteWithQuery)) else None)
    )
    return extract_unprobeable_ack_reason(inner) if inner is not None else None


def extract_not_null_cols(
    stmt: Executable[object] | PreparedQuery[object],
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Extract `((table_or_cte_key, (not_null_col, ...)), ...)` for 3VL branch pruning."""
    nn_map: dict[str, tuple[str, ...]] = {}
    range_map: dict[str, tuple[str, ...]] = {}
    _walk_cov_stmt(stmt, nn_map, range_map)
    return tuple(nn_map.items())


def extract_coverage_cols(
    stmt: Executable[object] | PreparedQuery[object],
) -> tuple[tuple[tuple[str, tuple[str, ...]], ...], tuple[tuple[str, tuple[str, ...]], ...]]:
    """Return `(not_null_cols, range_cols)` pairs for a statement AST."""
    nn_map: dict[str, tuple[str, ...]] = {}
    range_map: dict[str, tuple[str, ...]] = {}
    _walk_cov_stmt(stmt, nn_map, range_map)
    return tuple(nn_map.items()), tuple(range_map.items())


def extract_coverage_meta(
    stmt: Executable[object] | PreparedQuery[object],
) -> tuple[
    tuple[tuple[str, tuple[str, ...]], ...],
    tuple[tuple[str, tuple[str, ...]], ...],
    dict[str, tuple[str, ...]],
]:
    """Return `(not_null_cols, range_cols, rollup_table_map)` for coverage inspection."""
    nn, rng = extract_coverage_cols(stmt)
    return nn, rng, {}


def _record_table(
    tbl_like: object, nn_map: dict[str, tuple[str, ...]], range_map: dict[str, tuple[str, ...]]
) -> None:
    if not is_concrete_table(tbl_like):
        return
    tbl = unwrap_table_cls(tbl_like)
    alias = source_alias_name(tbl_like)
    meta = tbl.__pg_meta__
    tname = meta.table or tbl.__name__.lower()
    schema = "pg_temp" if meta.temp_mode is not None else meta.schema
    keys = [alias]
    if tname not in keys:
        keys.append(tname)
    if schema and f"{schema}.{tname}" not in keys:
        keys.append(f"{schema}.{tname}")
    if nn := table_not_null_cols(tbl):
        for k in keys:
            nn_map.setdefault(k, nn)
    if rng := table_range_cols(tbl):
        for k in keys:
            range_map.setdefault(k, rng)


def _walk_expr_subqueries(
    obj: object, nn_map: dict[str, tuple[str, ...]], range_map: dict[str, tuple[str, ...]]
) -> None:
    for node in iter_expr_nodes(obj):
        for sub in collect_subquery_nodes(node):
            assert isinstance(sub.payload, Executable)
            _walk_cov_stmt(sub.payload, nn_map, range_map)


def _record_source_cov(
    src: object, nn_map: dict[str, tuple[str, ...]], range_map: dict[str, tuple[str, ...]]
) -> None:
    if isinstance(src, (Cte, WriteCte, RecursiveCte)):
        _record_cte_not_null(src, nn_map, range_map)
    elif isinstance(src, FuncSource):
        _walk_expr_subqueries(src.func_expr, nn_map, range_map)
    elif is_concrete_table(src):
        _record_table(src, nn_map, range_map)


def _walk_cov_stmt(
    stmt: Executable[object] | PreparedQuery[object],
    nn_map: dict[str, tuple[str, ...]],
    range_map: dict[str, tuple[str, ...]],
) -> None:
    if isinstance(stmt, BoundQuery):
        stmt = stmt.prepared._stmt
    elif isinstance(stmt, PreparedQuery):
        stmt = stmt._stmt
    ch = stmt.children()
    for src in ch.sources:
        _record_source_cov(src, nn_map, range_map)
    for sub in ch.stmts:
        _walk_cov_stmt(sub, nn_map, range_map)
    for item in ch.exprs:
        _walk_expr_subqueries(item, nn_map, range_map)


def _refine_recursive_cte_not_null(
    cte_obj: RecursiveCte,
    key: str,
    nn_map: dict[str, tuple[str, ...]],
    range_map: dict[str, tuple[str, ...]],
) -> None:
    _walk_cov_stmt(cte_obj.base, nn_map, range_map)
    cur = _infer_query_non_null_cols(cte_obj.base, nn_map, explicit_names=cte_obj.columns)
    if cur:
        nn_map[key] = cur
    _walk_cov_stmt(cte_obj.step, nn_map, range_map)
    while cur:
        step_nn = set(
            _infer_query_non_null_cols(cte_obj.step, nn_map, explicit_names=cte_obj.columns)
        )
        nxt = tuple(c for c in cur if c in step_nn)
        if nxt == cur:
            break
        cur = nxt
        if cur:
            nn_map[key] = cur
        else:
            nn_map.pop(key, None)


def _record_cte_not_null(
    cte_obj: Cte | WriteCte | RecursiveCte,
    nn_map: dict[str, tuple[str, ...]],
    range_map: dict[str, tuple[str, ...]],
) -> None:
    key = f"cte:{cte_obj.name}"
    if isinstance(cte_obj, (Cte, WriteCte)):
        _walk_cov_stmt(cte_obj.query, nn_map, range_map)
        cols = _infer_query_non_null_cols(cte_obj.query, nn_map, explicit_names=cte_obj.columns)
        if cols:
            nn_map[key] = cols
        return
    _refine_recursive_cte_not_null(cte_obj, key, nn_map, range_map)


def _infer_query_non_null_cols(
    query: Executable[object],
    nn_map: Mapping[str, tuple[str, ...]],
    *,
    explicit_names: Sequence[str] = (),
) -> tuple[str, ...]:
    if isinstance(query, SetOp):
        left = _infer_query_non_null_cols(query.left, nn_map)
        right = _infer_query_non_null_cols(query.right, nn_map)
        if not left or not right:
            return ()
        right_set = set(right)
        return tuple(c for c in left if c in right_set)
    if isinstance(query, Select):
        return _infer_select_non_null_cols(query, nn_map, explicit_names=explicit_names)
    if isinstance(query, Returning):
        if len(query.returning_items) == 1 and is_concrete_table(query.returning_items[0]):
            return table_not_null_cols(unwrap_table_cls(query.returning_items[0]))
        return _explicit_non_null_cols(
            query.returning_items,
            nn_map,
            set(),
            has_grouping_sets=False,
            explicit_names=explicit_names,
        )
    return ()


def _explicit_non_null_cols(
    items: Sequence[object],
    nn_map: Mapping[str, tuple[str, ...]],
    outer_aliases: set[str],
    *,
    has_grouping_sets: bool,
    explicit_names: Sequence[str],
) -> tuple[str, ...]:
    out: list[str] = []
    for idx, item in enumerate(items):
        name, non_null = _proj_item_non_null(
            item, nn_map, outer_aliases, has_grouping_sets=has_grouping_sets
        )
        if non_null:
            out_name = explicit_names[idx] if idx < len(explicit_names) else name
            if out_name:
                out.append(out_name)
    return tuple(out)


def _infer_select_non_null_cols(
    sel: Select[object],
    nn_map: Mapping[str, tuple[str, ...]],
    *,
    explicit_names: Sequence[str] = (),
) -> tuple[str, ...]:
    outer_aliases = _outer_nullable_aliases(sel)
    has_gs = any(
        isinstance(g, GroupByItem)
        and g.kind in (GroupByKind.ROLLUP, GroupByKind.CUBE, GroupByKind.GROUPING_SETS)
        for g in sel.group_by_items
    )
    if sel.explicit_columns:
        return _explicit_non_null_cols(
            sel.explicit_columns,
            nn_map,
            outer_aliases,
            has_grouping_sets=has_gs,
            explicit_names=explicit_names,
        )
    src = sel.source
    if src is None or has_gs:
        return ()
    if is_concrete_table(src):
        if source_alias_name(src) in outer_aliases:
            return ()
        return table_not_null_cols(unwrap_table_cls(src))
    if isinstance(src, (Cte, WriteCte, RecursiveCte, CteRef)) and src.name not in outer_aliases:
        return nn_map.get(f"cte:{src.name}", ())
    return ()


def _outer_nullable_aliases(sel: Select[object]) -> set[str]:
    outer: set[str] = set()
    prev: list[str] = []
    if sel.source is not None:
        prev.append(source_alias_name(sel.source))
    for j in sel.joins:
        t_alias = source_alias_name(j.target)
        if j.kind in (JoinKind.RIGHT, JoinKind.FULL):
            outer.update(prev)
        if j.kind in (JoinKind.LEFT, JoinKind.FULL):
            outer.add(t_alias)
        prev.append(t_alias)
    for lat in sel.laterals:
        outer.add(lat.source.alias_name)
    return outer


def _col_node_non_null(
    node: ColNode,
    nn_map: Mapping[str, tuple[str, ...]],
    outer_aliases: set[str],
    *,
    has_grouping_sets: bool,
) -> bool:
    if has_grouping_sets or node.table is None or node.table in outer_aliases:
        return False
    return node.name in nn_map.get(node.table, ()) or node.name in nn_map.get(
        f"cte:{node.table}", ()
    )


def _lit_node_non_null(
    node: LitNode,
    _nn_map: Mapping[str, tuple[str, ...]],
    _outer_aliases: set[str],
    *,
    has_grouping_sets: bool,
) -> bool:
    _ = has_grouping_sets
    return not node.is_null_lit and node.value is not None


def _func_node_non_null(
    node: FuncNode,
    nn_map: Mapping[str, tuple[str, ...]],
    outer_aliases: set[str],
    *,
    has_grouping_sets: bool,
) -> bool:
    fn = node.name.lower()
    if fn == "count":
        return True
    if fn == "coalesce":
        return any(
            _expr_node_non_null(a, nn_map, outer_aliases, has_grouping_sets=has_grouping_sets)
            for a in node.args
        )
    return False


_EXPR_NON_NULL_CHECKS: dict[type[ExprNode], Callable[..., bool]] = {
    ColNode: _col_node_non_null,
    LitNode: _lit_node_non_null,
    FuncNode: _func_node_non_null,
}


def _expr_node_non_null(
    node: ExprNode,
    nn_map: Mapping[str, tuple[str, ...]],
    outer_aliases: set[str],
    *,
    has_grouping_sets: bool,
) -> bool:
    check = _EXPR_NON_NULL_CHECKS.get(type(node))
    if check is None:
        return False
    return check(node, nn_map, outer_aliases, has_grouping_sets=has_grouping_sets)


def _col_item_non_null(col: ColBase, outer_aliases: set[str], *, has_grouping_sets: bool) -> bool:
    if has_grouping_sets:
        return False
    owner = col.table_alias
    if owner is None:
        meta = TableInfo.try_of(col.owner)
        owner = meta.table if meta is not None else ""
    return owner not in outer_aliases and not col.nullable


def _named_item_non_null(
    named: NamedExprBase,
    nn_map: Mapping[str, tuple[str, ...]],
    outer_aliases: set[str],
    *,
    has_grouping_sets: bool,
) -> bool:
    if has_grouping_sets:
        return False
    node = named.node
    if isinstance(node, ColNode) and node.table is not None and node.table not in outer_aliases:
        return node.name in nn_map.get(f"cte:{node.table}", ())
    return False


def _proj_item_non_null(
    item: object,
    nn_map: Mapping[str, tuple[str, ...]],
    outer_aliases: set[str],
    *,
    has_grouping_sets: bool,
) -> tuple[str | None, bool]:
    if isinstance(item, ColBase):
        return item.name, _col_item_non_null(
            item, outer_aliases, has_grouping_sets=has_grouping_sets
        )
    if isinstance(item, AliasedExpr):
        return item.name, _expr_node_non_null(
            item.node, nn_map, outer_aliases, has_grouping_sets=has_grouping_sets
        )
    if isinstance(item, NamedExpr):
        return item.name, _named_item_non_null(
            item, nn_map, outer_aliases, has_grouping_sets=has_grouping_sets
        )
    if isinstance(item, ExprBase):
        return None, _expr_node_non_null(
            item.node, nn_map, outer_aliases, has_grouping_sets=has_grouping_sets
        )
    return None, False  # pragma: no cover  # defensive: unknown projection item fallback
