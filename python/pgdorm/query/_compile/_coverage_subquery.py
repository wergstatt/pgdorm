"""Correlated & uncorrelated subquery + `JOIN LATERAL` inner-branch coverage emitters."""

from collections.abc import Callable

from pgdorm.enums import SqlBranchKind
from pgdorm.model import (
    BoolCombineNode,
    ColNode,
    ExistsNode,
    ExprNode,
    InSubqueryNode,
    SubqueryNode,
)
from pgdorm.query._ast import Select, source_alias_name
from pgdorm.query._compile._coverage_expr import (
    ExprExtractEnv,
    ProbeItem,
    extract_predicate_branches,
    extract_value_expr_branches,
)
from pgdorm.query._compile._coverage_expr_walk import direct_children, expr_nodes, share_writer
from pgdorm.query._compile._coverage_joins import ProbeCtePart
from pgdorm.query._compile._coverage_nullability import (
    NullContext,
    compute_join_nullified_tables,
)
from pgdorm.query._compile._coverage_types import ProbeBuilderState
from pgdorm.query._compile._sql_fmt import (
    Sql,
    SqlJoin,
    format_exists_probe,
    format_probe_array_cte,
    render_sql_template,
)
from pgdorm.query._compile._writer import SqlWriter


def _local_select_aliases(sel: Select[object]) -> set[str]:
    aliases: set[str] = set()
    if sel.source is not None:
        aliases.add(source_alias_name(sel.source))
    for j in sel.joins:
        aliases.add(source_alias_name(j.target))
    for lat in sel.laterals:
        aliases.add(lat.source.alias_name)
    return aliases


def _collect_col_tables(node: ExprNode, out: set[str]) -> None:
    if isinstance(node, ColNode):
        if node.table:
            out.add(node.table)
        return
    if isinstance(node, (ExistsNode, InSubqueryNode, SubqueryNode)):
        if isinstance(node, InSubqueryNode):
            _collect_col_tables(node.left, out)
        if isinstance(node.payload, Select):
            inner_local = _local_select_aliases(node.payload)
            inner_refs: set[str] = set()
            _collect_select_col_tables(node.payload, inner_refs)
            out.update(inner_refs - inner_local)
        return
    for child in direct_children(node):
        _collect_col_tables(child, out)


def _collect_select_col_tables(sel: Select[object], out: set[str]) -> None:
    for p in sel.where_preds:
        _collect_col_tables(p.node, out)
    for j in sel.joins:
        if j.on_expr is not None:
            _collect_col_tables(j.on_expr.node, out)
    for node in expr_nodes(sel.explicit_columns):
        _collect_col_tables(node, out)
    for hp in sel.having_preds:
        _collect_col_tables(hp.node, out)
    for node in expr_nodes([ob.expr for ob in sel.order_by_specs]):
        _collect_col_tables(node, out)
    for node in expr_nodes(sel.group_by_items):
        _collect_col_tables(node, out)


def is_correlated_select(sel: Select[object]) -> bool:
    """Return True if `sel` references any table alias outside its own FROM/JOIN scope."""
    local = _local_select_aliases(sel)
    refs: set[str] = set()
    _collect_select_col_tables(sel, refs)
    return bool(refs - local)


def _wrap_gated_part(part: ProbeCtePart, outer_from: str, outer_guard: str) -> ProbeCtePart:
    falses = ["false" for _ in part.branch_indices]
    exists_sql = format_exists_probe(outer_from, outer_guard)
    gated_sql = render_sql_template(
        t"  SELECT CASE\n"
        t"    WHEN {Sql(exists_sql)}\n"
        t"    THEN (\n{Sql(part.sql)}\n    )\n"
        t"    ELSE ARRAY[{SqlJoin(falses)}]\n"
        t"  END AS b"
    )
    return ProbeCtePart(name=part.name, sql=gated_sql, branch_indices=part.branch_indices)


def _emit_bounded_corr_proj(
    sub_stmt: Select[object],
    outer_from: str,
    outer_guard: str | None,
    inner_from: str,
    where_sql: str | None,
    proj_items: list[ProbeItem],
    writer: SqlWriter,
    parts: list[ProbeCtePart],
) -> None:
    if not proj_items:
        return
    conds = [c for c in (f"({outer_guard}) IS TRUE" if outer_guard else None, where_sql) if c]
    w_clause = f"\n        WHERE {' AND '.join(conds)}" if conds else ""
    ob_clause = (
        "\n        ORDER BY "
        + ", ".join(
            f"{writer.render_expr(o.expr)} {'DESC' if o.descending else 'ASC'}"
            for o in sub_stmt.order_by_specs
        )
        if sub_stmt.order_by_specs
        else ""
    )
    lim_clause = f"\n        LIMIT {sub_stmt.limit_val}" if sub_stmt.limit_val is not None else ""
    off_clause = (
        f"\n        OFFSET {sub_stmt.offset_val}" if sub_stmt.offset_val is not None else ""
    )
    inner_sel = [f"({it.bool_sql}) AS _b{i}" for i, it in enumerate(proj_items)]
    mid_aggs = [
        f"coalesce(bool_or(_cov_lim._b{i}), false) AS _b{i}" for i in range(len(proj_items))
    ]
    outer_aggs = [f"coalesce(bool_or(_cov_lat._b{i}), false)" for i in range(len(proj_items))]
    from_sql = render_sql_template(
        t"{Sql(outer_from)}\n"
        t"  CROSS JOIN LATERAL (\n"
        t"    SELECT {SqlJoin(mid_aggs)}\n"
        t"    FROM (\n"
        t"      SELECT {SqlJoin(inner_sel)}\n"
        t"      FROM {Sql(inner_from)}{Sql(w_clause)}{Sql(ob_clause)}"
        t"{Sql(lim_clause)}{Sql(off_clause)}\n"
        t"    ) AS _cov_lim\n"
        t"  ) AS _cov_lat"
    )
    sql = format_probe_array_cte(outer_aggs, from_sql=from_sql, multiline=False)
    parts.append(
        ProbeCtePart(
            name=f"_cov_p{len(parts)}",
            sql=sql,
            branch_indices=[it.branch_index for it in proj_items],
        )
    )


def _emit_lateral_agg_part(
    items: list[ProbeItem],
    outer_from: str,
    outer_guard: str | None,
    inner_from: str,
    parts: list[ProbeCtePart],
) -> None:
    if not items:
        return
    inner_aggs = [f"coalesce(bool_or({it.bool_sql}), false) AS _b{i}" for i, it in enumerate(items)]
    outer_aggs = [f"coalesce(bool_or(_cov_lat._b{i}), false)" for i in range(len(items))]
    lat_where = f"\n    WHERE ({outer_guard}) IS TRUE" if outer_guard else ""
    from_sql = render_sql_template(
        t"{Sql(outer_from)}\n"
        t"  CROSS JOIN LATERAL (\n"
        t"    SELECT\n      {SqlJoin(inner_aggs, ',\n      ')}\n"
        t"    FROM {Sql(inner_from)}{Sql(lat_where)}\n"
        t"  ) AS _cov_lat"
    )
    sql = format_probe_array_cte(outer_aggs, from_sql=from_sql, multiline=False)
    parts.append(
        ProbeCtePart(
            name=f"_cov_p{len(parts)}", sql=sql, branch_indices=[it.branch_index for it in items]
        )
    )


def _extract_corr_where(
    sub_stmt: Select[object], sub_w: SqlWriter, env: ExprExtractEnv
) -> tuple[str | None, str | None]:
    if not sub_stmt.where_preds:
        return None, None
    w_node = (
        sub_stmt.where_preds[0].node
        if len(sub_stmt.where_preds) == 1
        else BoolCombineNode(op="AND", items=tuple(p.node for p in sub_stmt.where_preds))
    )
    extract_predicate_branches(
        w_node,
        clause_kind=SqlBranchKind.WHERE_CLAUSE,
        pred_kind=SqlBranchKind.WHERE_PREDICATE,
        env=env,
    )
    where_sql = sub_w.render_expr(w_node)
    return where_sql, f"({where_sql}) IS TRUE"


def emit_correlated_select_probe(
    sub_stmt: Select[object],
    outer_from: str,
    outer_guard: str | None,
    *,
    state: ProbeBuilderState,
    writer: SqlWriter,
    ctx: NullContext,
    parts: list[ProbeCtePart],
    from_builder: Callable[[Select[object], SqlWriter], str],
) -> None:
    """Emit a lateral-aggregated probe CTE for a correlated subquery or `JOIN LATERAL`."""
    src_alias = source_alias_name(sub_stmt.source) if sub_stmt.source is not None else None
    sub_ctx = ctx.with_overrides(default_table=src_alias).with_nullified_tables(
        compute_join_nullified_tables(sub_stmt)
    )
    sub_w = share_writer(writer, qualify=True)
    inner_from = from_builder(sub_stmt, sub_w)

    items: list[ProbeItem] = []
    nested_subqs: list[tuple[ExprNode, str | None]] = []

    def _nested_hook(sq: ExprNode, g: str | None) -> None:
        nested_subqs.append((sq, g))

    env = ExprExtractEnv(
        state=state, writer=sub_w, ctx=sub_ctx, items=items, subq_hook=_nested_hook
    )
    where_sql, inner_guard = _extract_corr_where(sub_stmt, sub_w, env)

    is_bounded = sub_stmt.limit_val is not None or sub_stmt.offset_val is not None
    proj_items: list[ProbeItem] = []
    proj_env = (
        ExprExtractEnv(
            state=state, writer=sub_w, ctx=sub_ctx, items=proj_items, subq_hook=_nested_hook
        )
        if is_bounded
        else env
    )
    for node in expr_nodes(sub_stmt.explicit_columns):
        extract_value_expr_branches(
            node, env=proj_env, guard_sql=None if is_bounded else inner_guard
        )

    _emit_lateral_agg_part(items, outer_from, outer_guard, inner_from, parts)
    if is_bounded:
        _emit_bounded_corr_proj(
            sub_stmt, outer_from, outer_guard, inner_from, where_sql, proj_items, sub_w, parts
        )

    for nested_sq, nested_guard in nested_subqs:
        nested_payload = (
            nested_sq.payload
            if isinstance(nested_sq, (ExistsNode, InSubqueryNode, SubqueryNode))
            else None
        )
        if isinstance(nested_payload, Select):
            combined_outer = f"{outer_from},\n  {inner_from}"
            emit_correlated_select_probe(
                nested_payload,
                combined_outer,
                nested_guard,
                state=state,
                writer=sub_w,
                ctx=sub_ctx,
                parts=parts,
                from_builder=from_builder,
            )


def _emit_uncorrelated_subq(
    payload: Select[object],
    outer_from: str,
    guard_sql: str | None,
    parts: list[ProbeCtePart],
    emit_select_fn: Callable[[Select[object], list[ProbeCtePart]], None],
) -> None:
    sub_parts: list[ProbeCtePart] = []
    emit_select_fn(payload, sub_parts)
    for sp in sub_parts:
        renamed = ProbeCtePart(
            name=f"_cov_p{len(parts)}", sql=sp.sql, branch_indices=sp.branch_indices
        )
        if guard_sql and renamed.branch_indices:
            renamed = _wrap_gated_part(renamed, outer_from, guard_sql)
        parts.append(renamed)


def emit_collected_subquery_probes(
    collected: list[tuple[ExprNode, str | None]],
    outer_from: str,
    *,
    state: ProbeBuilderState,
    writer: SqlWriter,
    ctx: NullContext,
    parts: list[ProbeCtePart],
    emit_select_fn: Callable[[Select[object], list[ProbeCtePart]], None],
    from_builder: Callable[[Select[object], SqlWriter], str],
) -> None:
    """Emit inner-branch probes for subqueries encountered while scanning an outer SELECT."""
    seen: set[int] = set()
    for sq_node, guard_sql in collected:
        if id(sq_node) in seen:
            continue
        seen.add(id(sq_node))
        payload = (
            sq_node.payload
            if isinstance(sq_node, (ExistsNode, InSubqueryNode, SubqueryNode))
            else None
        )
        if not isinstance(payload, Select):
            continue
        if is_correlated_select(payload):
            emit_correlated_select_probe(
                payload,
                outer_from,
                guard_sql,
                state=state,
                writer=writer,
                ctx=ctx,
                parts=parts,
                from_builder=from_builder,
            )
        else:
            _emit_uncorrelated_subq(payload, outer_from, guard_sql, parts, emit_select_fn)


__all__ = [
    "emit_collected_subquery_probes",
    "emit_correlated_select_probe",
    "is_correlated_select",
]
