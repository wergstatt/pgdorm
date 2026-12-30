"""6-stage `SELECT` SQL AST branch coverage probe emitter with correlated subquery dedup."""

from pgdorm.enums import GroupByKind, SqlBranchKind
from pgdorm.model import (
    BoolCombineNode,
    ColNode,
    ExistsNode,
    ExprNode,
    InSubqueryNode,
    collect_subquery_nodes,
)
from pgdorm.query._ast import (
    Cte,
    CteRef,
    Executable,
    RecursiveCte,
    Select,
    is_concrete_table,
    lower_semi_anti_spec,
    source_alias_name,
    unwrap_table_cls,
)
from pgdorm.query._clauses import GroupByItem
from pgdorm.query._compile._compile_includes import render_asof_join, render_knn_join
from pgdorm.query._compile._compile_joins import (
    render_lateral_clause,
    sti_discriminator_predicate,
)
from pgdorm.query._compile._coverage_expr import (
    ExprExtractEnv,
    ProbeItem,
    SubqRenderer,
    _emit_clause_pair,
    as_expr_node,
    contains_aggregate_or_window,
    expr_nodes,
    extract_predicate_branches,
    extract_value_expr_branches,
    replace_nodes_by_eq,
    replace_nodes_by_id,
)
from pgdorm.query._compile._coverage_joins import (
    ProbeCtePart,
    emit_decision_cte,
    emit_join_on_stage,
    emit_outer_join_matches,
    render_cov_join_clause,
    render_from_source,
    wrap_array_cte,
)
from pgdorm.query._compile._coverage_nullability import (
    NullContext,
    compute_grouping_nullified_cols,
    compute_join_nullified_tables,
)
from pgdorm.query._compile._coverage_subquery import (
    emit_collected_subquery_probes,
    emit_correlated_select_probe,
)
from pgdorm.query._compile._coverage_sugar import emit_sugar_probes
from pgdorm.query._compile._coverage_types import Outcome, ProbeBuilderState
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
            else:
                sets_sql = ", ".join(
                    "(" + ", ".join(writer.render_expr(e) for e in gs) + ")" for gs in item.sets
                )
                gb_parts.append(f"GROUPING SETS ({sets_sql})")
        else:
            node = as_expr_node(item)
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


def _append_subquery_probe_part(
    parts: list[ProbeCtePart],
    items: list[ProbeItem],
    sub_sql: str,
    alias: str,
) -> None:
    outer_aggs = [f"count(*) FILTER (WHERE _c{i}) > 0" for i in range(len(items))]
    sub_from = f"(\n{sub_sql}\n  ) AS {alias}"
    sql = format_probe_array_cte(outer_aggs, from_sql=sub_from, multiline=False)
    parts.append(
        ProbeCtePart(
            name=f"_cov_p{len(parts)}", sql=sql, branch_indices=[it.branch_index for it in items]
        )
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
        node = as_expr_node(col)
        if node is not None and node not in compound_gbs:
            eff_c = replace_nodes_by_eq(node, gb_pairs) if gb_pairs else node
            extract_value_expr_branches(eff_c, env=env, guard_sql=having_guard)
    if not items:
        return
    inner_cols = ", ".join(f"({it.bool_sql}) AS _c{i}" for i, it in enumerate(items))
    w_sql = f"\n    WHERE {writer.render_expr(where_node)}" if where_node is not None else ""
    active_gb_pairs = (
        gb_pairs if any(f"_cov_gb{i}" in inner_cols for i in range(len(gb_pairs))) else []
    )
    gb_sql = _render_group_by(stmt, writer, active_gb_pairs)
    src_sql = _group_having_from_sql(base_from, w_sql, active_gb_pairs, writer)
    sub_sql = render_sql_template(
        t"    SELECT {Sql(inner_cols)}\n    FROM {Sql(src_sql)}{Sql(gb_sql)}"
    )
    _append_subquery_probe_part(parts, items, sub_sql, "_cov_g")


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
    w_sql = f"\n    WHERE {writer.render_expr(where_node)}" if where_node is not None else ""
    lim_sql = (
        f"\n    LIMIT {writer.bind_limit_or_offset(stmt.limit_val, label='limit()')}"
        if stmt.limit_val is not None
        else ""
    )
    off_sql = (
        f"\n    OFFSET {writer.bind_limit_or_offset(stmt.offset_val, label='offset()')}"
        if stmt.offset_val is not None
        else ""
    )
    sub_sql = render_sql_template(
        t"    SELECT {Sql(dist_prefix)}{Sql(inner_cols)}\n"
        t"    FROM {Sql(base_from)}{Sql(w_sql)}{Sql(ob_sql)}{Sql(lim_sql)}{Sql(off_sql)}"
    )
    _append_subquery_probe_part(parts, items, sub_sql, "_cov_s6")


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
        lim_tok = writer.bind_limit_or_offset(stmt.limit_val, label="limit()")
        lim_lbl = (
            str(stmt.limit_val) if isinstance(stmt.limit_val, int) else f":{stmt.limit_val.name}"
        )
        frag = f"LIMIT {lim_lbl}"
        emit_decision_cte(
            state,
            parts,
            kind=SqlBranchKind.LIMIT_OFFSET,
            fragment=frag,
            outcomes=(
                Outcome(
                    name="truncated",
                    sql=f"count(*) > {lim_tok}",
                    description=f"{frag} truncated results",
                ),
                Outcome(
                    name="not_truncated",
                    sql=f"count(*) <= {lim_tok}",
                    description=f"{frag} returned all rows",
                ),
            ),
            from_sql=base_from,
            where_sql=where_expr,
            multiline=False,
        )
    if stmt.distinct_flag and not stmt.distinct_on and stmt.explicit_columns:
        cols = ", ".join(writer.render_expr(c) for c in stmt.explicit_columns)
        emit_decision_cte(
            state,
            parts,
            kind=SqlBranchKind.DISTINCT_OUTCOME,
            fragment="DISTINCT",
            outcomes=(
                Outcome(
                    name="deduplicated",
                    sql=f"count(*) > count(DISTINCT ({cols}))",
                    description="DISTINCT removed duplicate rows",
                ),
                Outcome(
                    name="unique",
                    sql=f"count(*) = count(DISTINCT ({cols}))",
                    description="DISTINCT saw only unique rows",
                ),
            ),
            from_sql=base_from,
            where_sql=where_expr,
            multiline=False,
        )


def _full_from_clause(stmt: Select[object], writer: SqlWriter, render_subq: SubqRenderer) -> str:
    if stmt.source is None:
        return "(SELECT 1) AS _cov_dual"
    parts = [render_from_source(writer, stmt.source)]
    parts.extend(render_cov_join_clause(writer, j) for j in stmt.joins)
    parts.extend(render_lateral_clause(writer, lat, render_subq) for lat in stmt.laterals)
    parts.extend(
        render_asof_join(writer, af, allow_seq_scan=True, unfiltered=True) for af in stmt.asof_joins
    )
    parts.extend(
        render_knn_join(writer, kn, allow_seq_scan=True, unfiltered=True) for kn in stmt.knn_joins
    )
    return "\n  ".join(parts)


def _dedup_subqueries_in_node(
    node: ExprNode, state: ProbeBuilderState, writer: SqlWriter
) -> tuple[dict[int, ColNode], list[tuple[str, str]]]:
    found = collect_subquery_nodes(node)
    if not found:
        return {}, []
    mapping: dict[int, ColNode] = {}
    laterals: list[tuple[str, str]] = []
    for sq in found:
        alias = state.next_subq_alias()
        laterals.append((alias, writer.render_expr(sq)))
        pg_t = "bool" if isinstance(sq, (ExistsNode, InSubqueryNode)) else None
        mapping[id(sq)] = ColNode(name=alias, pg_type=pg_t)
    return mapping, laterals


def _build_where_parts(
    stmt: Select[object],
) -> tuple[ExprNode | None, str | None, ExprNode | None]:
    sti_node: ExprNode | None = None
    sti_rollup: str | None = None
    if stmt.source is not None and is_concrete_table(stmt.source):
        sti_pred = sti_discriminator_predicate(stmt.source)
        if sti_pred is not None:
            sti_node = sti_pred.node
            meta = unwrap_table_cls(stmt.source).__pg_meta__
            tbl_key = f"{meta.schema}.{meta.table}" if meta.schema else meta.table
            sti_rollup = f"table_filter:{tbl_key}:sti_discriminator"
    user_preds = [
        *(p.node for p in stmt.where_preds),
        *(ex.node for sa in stmt.semi_anti_joins for ex in lower_semi_anti_spec(sa)),
    ]
    user_node = (
        None
        if not user_preds
        else (
            user_preds[0]
            if len(user_preds) == 1
            else BoolCombineNode(op="AND", items=tuple(user_preds))
        )
    )
    return sti_node, sti_rollup, user_node


def _combine_where_parts(sti_node: ExprNode | None, user_node: ExprNode | None) -> ExprNode | None:
    if sti_node is not None and user_node is not None:
        return BoolCombineNode(op="AND", items=(sti_node, user_node))
    return sti_node if sti_node is not None else user_node


def _has_agg_or_win_select(stmt: Select[object]) -> tuple[bool, bool]:
    has_agg = bool(stmt.group_by_items or stmt.having_preds)
    has_win = False
    for node in expr_nodes(stmt.explicit_columns):
        a, w = contains_aggregate_or_window(node)
        has_agg = has_agg or a
        has_win = has_win or w
    return has_agg, has_win


def _emit_agg_and_proj_exprs(
    stmt: Select[object],
    base_env: ExprExtractEnv,
    agg_env: ExprExtractEnv,
    where_guard: str | None,
    *,
    has_group: bool,
    has_stage6_bound: bool,
) -> None:
    for node in expr_nodes(stmt.explicit_columns):
        if contains_aggregate_or_window(node)[0]:
            extract_value_expr_branches(node, env=agg_env, guard_sql=where_guard)
    for hp in stmt.having_preds:
        extract_value_expr_branches(hp.node, env=agg_env, guard_sql=where_guard)
    for gb_node in compound_group_by_nodes(stmt):
        extract_value_expr_branches(gb_node, env=base_env, guard_sql=where_guard)
    if not has_group and not has_stage6_bound:
        for node in expr_nodes(stmt.explicit_columns):
            extract_value_expr_branches(node, env=base_env, guard_sql=where_guard)


def _emit_stage2_where_and_preagg(
    stmt: Select[object],
    state: ProbeBuilderState,
    writer: SqlWriter,
    sel_ctx: NullContext,
    base_from: str,
    *,
    flags: tuple[bool, bool],
    parts: list[ProbeCtePart],
    collected_subqs: list[tuple[ExprNode, str | None]],
) -> tuple[ExprNode | None, str]:
    has_group, has_stage6_bound = flags
    sti_node, sti_rollup, user_where = _build_where_parts(stmt)
    where_node = _combine_where_parts(sti_node, user_where)
    items: list[ProbeItem] = []
    subq_laterals: list[tuple[str, str]] = []
    where_guard: str | None = None

    subq_aliases: dict[int, ColNode] = {}
    if where_node is not None:
        subq_aliases, subq_laterals = _dedup_subqueries_in_node(where_node, state, writer)

    def _hook(sq: ExprNode, g: str | None) -> None:
        collected_subqs.append((sq, g))

    base_env = ExprExtractEnv(
        state=state,
        writer=writer,
        ctx=sel_ctx,
        items=items,
        subq_hook=_hook,
        subq_aliases=subq_aliases or None,
    )
    if sti_node is not None and user_where is not None and where_node is not None:
        extract_predicate_branches(
            sti_node,
            clause_kind=None,
            pred_kind=SqlBranchKind.WHERE_PREDICATE,
            env=base_env,
            rollup_key=sti_rollup,
        )
        sti_guard = f"({writer.render_expr(sti_node)}) IS NOT FALSE"
        _emit_clause_pair(where_node, SqlBranchKind.WHERE_CLAUSE, base_env, None, None)
        extract_predicate_branches(
            user_where,
            clause_kind=None,
            pred_kind=SqlBranchKind.WHERE_PREDICATE,
            env=base_env,
            guard_sql=sti_guard,
        )
        eff_where = replace_nodes_by_id(where_node, subq_aliases) if subq_aliases else where_node
        where_guard = f"({writer.render_expr(eff_where)}) IS TRUE"
    elif where_node is not None:
        extract_predicate_branches(
            where_node,
            clause_kind=SqlBranchKind.WHERE_CLAUSE,
            pred_kind=SqlBranchKind.WHERE_PREDICATE,
            env=base_env,
            rollup_key=sti_rollup,
        )
        eff_where = replace_nodes_by_id(where_node, subq_aliases) if subq_aliases else where_node
        where_guard = f"({writer.render_expr(eff_where)}) IS TRUE"

    agg_env = ExprExtractEnv(
        state=state, writer=writer, ctx=sel_ctx, items=items, subq_hook=_hook, only_agg_args=True
    )
    _emit_agg_and_proj_exprs(
        stmt,
        base_env,
        agg_env,
        where_guard,
        has_group=has_group,
        has_stage6_bound=has_stage6_bound,
    )
    s2_from = base_from
    if subq_laterals:
        lat_cols = ", ".join(f"({sq}) AS {al}" for al, sq in subq_laterals)
        s2_from = f"{base_from}\n  CROSS JOIN LATERAL (SELECT {lat_cols}) AS _cov_sq_t"
    if items:
        parts.append(wrap_array_cte(len(parts), items, s2_from))
    return where_node, s2_from


def _emit_lateral_inner_probes(
    stmt: Select[object],
    state: ProbeBuilderState,
    writer: SqlWriter,
    sel_ctx: NullContext,
    parts: list[ProbeCtePart],
    render_subq: SubqRenderer,
) -> None:
    if not stmt.laterals or stmt.source is None:
        return
    outer_from = render_from_source(writer, stmt.source)
    for lat in stmt.laterals:
        if isinstance(lat.source.query, Select):
            emit_correlated_select_probe(
                lat.source.query,
                outer_from,
                None,
                state=state,
                writer=writer,
                ctx=sel_ctx,
                parts=parts,
                from_builder=lambda s, w: _full_from_clause(s, w, render_subq),
            )
        else:
            state.note_unprobeable(f"lateral_subquery:{type(lat.source.query).__name__}")


def emit_nested_subquery_probes(
    collected_subqs: list[tuple[ExprNode, str | None]],
    outer_from: str,
    *,
    state: ProbeBuilderState,
    writer: SqlWriter,
    ctx: NullContext,
    parts: list[ProbeCtePart],
    render_subq: SubqRenderer,
) -> None:
    """Emit probes for subqueries collected inside a SELECT, DML, or MERGE statement."""
    if not collected_subqs:
        return

    def _emit_sub(sub: Executable[object], sp: list[ProbeCtePart]) -> None:
        if state.query_emitter is not None:
            state.query_emitter(sub, state, writer, ctx, sp, render_subq)
        else:
            assert isinstance(sub, Select)
            emit_select_probes(sub, state, writer, ctx, sp, render_subq)

    emit_collected_subquery_probes(
        collected_subqs,
        outer_from,
        state=state,
        writer=writer,
        ctx=ctx,
        parts=parts,
        emit_select_fn=_emit_sub,
        from_builder=lambda s, w: _full_from_clause(s, w, render_subq),
    )


def _emit_select_subqueries(
    collected_subqs: list[tuple[ExprNode, str | None]],
    outer_from: str,
    *,
    state: ProbeBuilderState,
    writer: SqlWriter,
    sel_ctx: NullContext,
    parts: list[ProbeCtePart],
    render_subq: SubqRenderer,
) -> None:
    emit_nested_subquery_probes(
        collected_subqs,
        outer_from,
        state=state,
        writer=writer,
        ctx=sel_ctx,
        parts=parts,
        render_subq=render_subq,
    )


def emit_select_probes(
    stmt: Select[object],
    state: ProbeBuilderState,
    writer: SqlWriter,
    ctx: NullContext,
    parts: list[ProbeCtePart],
    render_subq: SubqRenderer,
) -> None:
    """Emit all 6 stages of shadow-probe CTEs for a `Select` statement."""
    src_alias = source_alias_name(stmt.source) if stmt.source is not None else None
    join_nulls = compute_join_nullified_tables(stmt)
    cte_srcs = [
        s
        for s in (stmt.source, *(j.target for j in stmt.joins))
        if isinstance(s, (Cte, RecursiveCte, CteRef))
    ]
    cte_nn = {s.name: ctx.not_null_cols.get(f"cte:{s.name}", frozenset()) for s in cte_srcs}
    base_ctx = ctx.with_overrides(default_table=src_alias, extra_not_null=cte_nn or None)
    sel_ctx = base_ctx.with_nullified_tables(join_nulls)
    has_multi = bool(stmt.joins or stmt.laterals or stmt.asof_joins or stmt.knn_joins)
    allow_seq = stmt.allow_seq_scan_reason is not None or writer.allow_seq_scan
    unf = stmt.unfiltered_reason is not None or writer.unfiltered
    with writer.scope(qualify_cols=has_multi, allow_seq_scan=allow_seq, unfiltered=unf) as local_w:
        emit_join_on_stage(stmt, state, local_w, base_ctx, parts, render_subq)
        emit_outer_join_matches(stmt, state, local_w, sel_ctx, parts, render_subq)
        base_from = _full_from_clause(stmt, local_w, render_subq)
        emit_sugar_probes(stmt, state, local_w, base_from, parts)
        _emit_lateral_inner_probes(stmt, state, local_w, sel_ctx, parts, render_subq)

        has_group, has_win = _has_agg_or_win_select(stmt)
        has_stage6_bound = (
            stmt.limit_val is not None
            or stmt.offset_val is not None
            or bool(stmt.distinct_on)
            or has_win
        )
        collected_subqs: list[tuple[ExprNode, str | None]] = []
        where_node, s2_from = _emit_stage2_where_and_preagg(
            stmt,
            state,
            local_w,
            sel_ctx,
            base_from,
            flags=(has_group, has_stage6_bound),
            parts=parts,
            collected_subqs=collected_subqs,
        )
        if collected_subqs:
            needs_lat = any(g is not None and "_cov_sq" in g for _, g in collected_subqs)
            _emit_select_subqueries(
                collected_subqs,
                s2_from if needs_lat else base_from,
                state=state,
                writer=local_w,
                sel_ctx=sel_ctx,
                parts=parts,
                render_subq=render_subq,
            )
        if has_group:
            emit_group_having_stage(stmt, state, local_w, sel_ctx, base_from, where_node, parts)
        emit_order_by_stage(stmt, state, local_w, sel_ctx, base_from, where_node, has_group, parts)
        if not has_group and has_stage6_bound:
            emit_bounded_stage6(stmt, state, local_w, sel_ctx, base_from, where_node, parts)
        if state.strict:
            emit_strict_select_outcomes(stmt, state, local_w, base_from, where_node, parts)
