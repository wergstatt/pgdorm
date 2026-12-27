"""Post-WHERE `SELECT` stages (GROUP BY/HAVING, ORDER BY, Stage 6 bounded, strict outcomes)."""

from pgdorm.enums import GroupByKind, SqlBranchKind
from pgdorm.model import BoolCombineNode, ColNode, ExprNode
from pgdorm.query._ast import Select
from pgdorm.query._clauses import GroupByItem
from pgdorm.query._compile._coverage_expr import (
    ExprExtractEnv,
    ProbeItem,
    _as_node,
    extract_predicate_branches,
    extract_value_expr_branches,
)
from pgdorm.query._compile._coverage_expr_walk import expr_nodes, replace_nodes_by_eq
from pgdorm.query._compile._coverage_joins import ProbeCtePart, wrap_array_cte
from pgdorm.query._compile._coverage_nullability import (
    NullContext,
    compute_grouping_nullified_cols,
)
from pgdorm.query._compile._coverage_types import ProbeBuilderState
from pgdorm.query._compile._sql_fmt import Sql, format_probe_array_cte, render_sql_template
from pgdorm.query._compile._writer import SqlWriter


def compound_group_by_nodes(stmt: Select[object]) -> list[ExprNode]:
    """Return non-column `GROUP BY` expressions (probed pre-aggregation to avoid 42803)."""
    return [n for n in expr_nodes(stmt.group_by_items) if not isinstance(n, ColNode)]


def _render_group_by(
    stmt: Select[object],
    writer: SqlWriter,
    gb_pairs: list[tuple[ExprNode, ColNode]] | None = None,
) -> str:
    if not stmt.group_by_items:
        return ""
    gb_parts: list[str] = []
    for item in stmt.group_by_items:
        if isinstance(item, GroupByItem):
            if item.kind is GroupByKind.ROLLUP:
                inner = ", ".join(writer.render_expr(e) for e in item.exprs)
                gb_parts.append(f"ROLLUP ({inner})")
            elif item.kind is GroupByKind.CUBE:
                inner = ", ".join(writer.render_expr(e) for e in item.exprs)
                gb_parts.append(f"CUBE ({inner})")
            elif item.kind is GroupByKind.GROUPING_SETS:
                sets_sql = ", ".join(
                    "(" + ", ".join(writer.render_expr(e) for e in gs) + ")" for gs in item.sets
                )
                gb_parts.append(f"GROUPING SETS ({sets_sql})")
        else:
            node = _as_node(item)
            eff = replace_nodes_by_eq(node, gb_pairs) if (node is not None and gb_pairs) else item
            gb_parts.append(writer.render_expr(eff))
    return "\n    GROUP BY " + ", ".join(gb_parts)


def _group_having_from_sql(
    base_from: str,
    w_sql: str,
    gb_pairs: list[tuple[ExprNode, ColNode]],
    writer: SqlWriter,
) -> str:
    if not gb_pairs:
        return f"{base_from}{w_sql}"
    pre_exprs = ", ".join(
        f"({writer.render_expr(gb)}) AS _cov_gb{i}" for i, (gb, _) in enumerate(gb_pairs)
    )
    return render_sql_template(
        t"(\n      SELECT *, {Sql(pre_exprs)}\n      FROM {Sql(base_from)}{Sql(w_sql)}\n"
        t"    ) AS _cov_pre"
    )


def emit_group_having_stage(
    stmt: Select[object],
    state: ProbeBuilderState,
    writer: SqlWriter,
    ctx: NullContext,
    base_from: str,
    where_node: ExprNode | None,
    parts: list[ProbeCtePart],
) -> None:
    """Stage 3: probe HAVING and post-aggregation SELECT value expressions."""
    grp_ctx = ctx.with_nullified_cols(compute_grouping_nullified_cols(stmt))
    compound_gbs = compound_group_by_nodes(stmt)
    gb_pairs = [(gb, ColNode(name=f"_cov_gb{i}")) for i, gb in enumerate(compound_gbs)]

    items: list[ProbeItem] = []
    env = ExprExtractEnv(state=state, writer=writer, ctx=grp_ctx, items=items, skip_agg_args=True)
    having_guard: str | None = None
    if stmt.having_preds:
        h_node = (
            stmt.having_preds[0].node
            if len(stmt.having_preds) == 1
            else BoolCombineNode(op="AND", items=tuple(p.node for p in stmt.having_preds))
        )
        eff_h = replace_nodes_by_eq(h_node, gb_pairs) if gb_pairs else h_node
        extract_predicate_branches(
            eff_h,
            clause_kind=SqlBranchKind.HAVING_CLAUSE,
            pred_kind=SqlBranchKind.HAVING_PREDICATE,
            env=env,
        )
        having_guard = f"({writer.render_expr(eff_h)}) IS TRUE"
    for col in stmt.explicit_columns:
        node = _as_node(col)
        if node is not None and node not in compound_gbs:
            eff_c = replace_nodes_by_eq(node, gb_pairs) if gb_pairs else node
            extract_value_expr_branches(eff_c, env=env, guard_sql=having_guard)
    if not items:
        return
    inner_cols = ", ".join(f"({it.bool_sql}) AS _c{i}" for i, it in enumerate(items))
    outer_aggs = [f"count(*) FILTER (WHERE _c{i}) > 0" for i in range(len(items))]
    w_sql = f"\n    WHERE {writer.render_expr(where_node)}" if where_node is not None else ""
    active_gb_pairs = (
        gb_pairs if any(f"_cov_gb{i}" in inner_cols for i in range(len(gb_pairs))) else []
    )
    gb_sql = _render_group_by(stmt, writer, active_gb_pairs)
    src_sql = _group_having_from_sql(base_from, w_sql, active_gb_pairs, writer)
    sub_from = render_sql_template(
        t"(\n    SELECT {Sql(inner_cols)}\n    FROM {Sql(src_sql)}{Sql(gb_sql)}\n  ) AS _cov_g"
    )
    sql = format_probe_array_cte(outer_aggs, from_sql=sub_from, multiline=False)
    parts.append(
        ProbeCtePart(
            name=f"_cov_p{len(parts)}", sql=sql, branch_indices=[it.branch_index for it in items]
        )
    )


def emit_order_by_stage(
    stmt: Select[object],
    state: ProbeBuilderState,
    writer: SqlWriter,
    ctx: NullContext,
    base_from: str,
    where_node: ExprNode | None,
    has_group: bool,
    parts: list[ProbeCtePart],
) -> None:
    """Stage 5: probe CASE/COALESCE/NULLIF value expressions inside ORDER BY."""
    if not stmt.order_by_specs or has_group:
        return
    items: list[ProbeItem] = []
    env = ExprExtractEnv(state=state, writer=writer, ctx=ctx, items=items)
    where_guard = f"({writer.render_expr(where_node)}) IS TRUE" if where_node is not None else None
    for node in expr_nodes([spec.expr for spec in stmt.order_by_specs]):
        extract_value_expr_branches(node, env=env, guard_sql=where_guard)
    if items:
        parts.append(wrap_array_cte(len(parts), items, base_from))


def _stage6_clauses(
    stmt: Select[object], writer: SqlWriter, items: list[ProbeItem]
) -> tuple[str, str, str]:
    dist_prefix = (
        f"DISTINCT ON ({', '.join(writer.render_expr(e) for e in stmt.distinct_on)}) "
        if stmt.distinct_on
        else ("DISTINCT " if stmt.distinct_flag else "")
    )
    inner_list = [f"({it.bool_sql}) AS _c{i}" for i, it in enumerate(items)]
    if stmt.distinct_flag and not stmt.distinct_on and stmt.order_by_specs:
        for oi, ob in enumerate(stmt.order_by_specs):
            inner_list.append(f"({writer.render_expr(ob.expr)}) AS _cov_ob{oi}")
    ob_sql = (
        "\n    ORDER BY "
        + ", ".join(
            f"{writer.render_expr(o.expr)} {'DESC' if o.descending else 'ASC'}"
            for o in stmt.order_by_specs
        )
        if stmt.order_by_specs
        else ""
    )
    return dist_prefix, ", ".join(inner_list), ob_sql


def emit_bounded_stage6(
    stmt: Select[object],
    state: ProbeBuilderState,
    writer: SqlWriter,
    ctx: NullContext,
    base_from: str,
    where_node: ExprNode | None,
    parts: list[ProbeCtePart],
) -> None:
    """Stage 6: probe projected expressions after DISTINCT / ORDER BY / LIMIT / OFFSET."""
    items: list[ProbeItem] = []
    env = ExprExtractEnv(state=state, writer=writer, ctx=ctx, items=items)
    for node in expr_nodes(stmt.explicit_columns):
        extract_value_expr_branches(node, env=env)
    if not items:
        return
    dist_prefix, inner_cols, ob_sql = _stage6_clauses(stmt, writer, items)
    outer_aggs = [f"count(*) FILTER (WHERE _c{i}) > 0" for i in range(len(items))]
    w_sql = f"\n    WHERE {writer.render_expr(where_node)}" if where_node is not None else ""
    lim_sql = f"\n    LIMIT {stmt.limit_val}" if stmt.limit_val is not None else ""
    off_sql = f"\n    OFFSET {stmt.offset_val}" if stmt.offset_val is not None else ""
    sub_from = render_sql_template(
        t"(\n    SELECT {Sql(dist_prefix)}{Sql(inner_cols)}\n"
        t"    FROM {Sql(base_from)}{Sql(w_sql)}{Sql(ob_sql)}{Sql(lim_sql)}{Sql(off_sql)}\n"
        t"  ) AS _cov_s6"
    )
    sql = format_probe_array_cte(outer_aggs, from_sql=sub_from, multiline=False)
    parts.append(
        ProbeCtePart(
            name=f"_cov_p{len(parts)}", sql=sql, branch_indices=[it.branch_index for it in items]
        )
    )


def emit_strict_select_outcomes(
    stmt: Select[object],
    state: ProbeBuilderState,
    writer: SqlWriter,
    base_from: str,
    where_node: ExprNode | None,
    parts: list[ProbeCtePart],
) -> None:
    """Emit strict-profile LIMIT truncation and DISTINCT deduplication probes."""
    where_expr = writer.render_expr(where_node) if where_node is not None else None
    if stmt.limit_val is not None:
        did = state.next_decision_id()
        frag = f"LIMIT {stmt.limit_val}"
        bt = state.add_branch(
            kind=SqlBranchKind.LIMIT_OFFSET.value,
            outcome="truncated",
            sql_fragment=frag,
            description=f"{frag} truncated results",
            decision_id=did,
        )
        ba = state.add_branch(
            kind=SqlBranchKind.LIMIT_OFFSET.value,
            outcome="not_truncated",
            sql_fragment=frag,
            description=f"{frag} returned all rows",
            decision_id=did,
        )
        sql = format_probe_array_cte(
            [f"count(*) > {stmt.limit_val}", f"count(*) <= {stmt.limit_val}"],
            from_sql=base_from,
            where_sql=where_expr,
            multiline=False,
        )
        parts.append(
            ProbeCtePart(name=f"_cov_p{len(parts)}", sql=sql, branch_indices=[bt.index, ba.index])
        )
    if stmt.distinct_flag and not stmt.distinct_on and stmt.explicit_columns:
        did = state.next_decision_id()
        bd = state.add_branch(
            kind=SqlBranchKind.DISTINCT_OUTCOME.value,
            outcome="deduplicated",
            sql_fragment="DISTINCT",
            description="DISTINCT removed duplicate rows",
            decision_id=did,
        )
        bu = state.add_branch(
            kind=SqlBranchKind.DISTINCT_OUTCOME.value,
            outcome="unique",
            sql_fragment="DISTINCT",
            description="DISTINCT saw only unique rows",
            decision_id=did,
        )
        cols = ", ".join(writer.render_expr(c) for c in stmt.explicit_columns)
        sql = format_probe_array_cte(
            [
                f"count(*) > count(DISTINCT ({cols}))",
                f"count(*) = count(DISTINCT ({cols}))",
            ],
            from_sql=base_from,
            where_sql=where_expr,
            multiline=False,
        )
        parts.append(
            ProbeCtePart(name=f"_cov_p{len(parts)}", sql=sql, branch_indices=[bd.index, bu.index])
        )


__all__ = [
    "compound_group_by_nodes",
    "emit_bounded_stage6",
    "emit_group_having_stage",
    "emit_order_by_stage",
    "emit_strict_select_outcomes",
]
