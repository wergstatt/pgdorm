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
from pgdorm.query._ast import (
    Cte,
    Executable,
    RecursiveCte,
    Select,
    SetOp,
    WithQuery,
    is_concrete_table,
    iter_expr_nodes,
    source_alias_name,
)
from pgdorm.query._compile._compile_joins import (
    default_filter_predicate,
    sti_discriminator_predicate,
)
from pgdorm.query._compile._coverage_expr import (
    ExprExtractEnv,
    ProbeItem,
    expr_nodes,
    extract_predicate_branches,
    extract_value_expr_branches,
    share_writer,
)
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
    for child in node.children():
        _collect_col_tables(child, out)


def _collect_select_col_tables(sel: Select[object], out: set[str]) -> None:
    for item in sel.children().exprs:
        for node in iter_expr_nodes(item):
            _collect_col_tables(node, out)


def _collect_query_col_tables(q: Executable[object], out: set[str]) -> None:
    if isinstance(q, Select):
        _collect_select_col_tables(q, out)
    elif isinstance(q, SetOp):
        _collect_query_col_tables(q.left, out)
        _collect_query_col_tables(q.right, out)
    elif isinstance(q, WithQuery):
        cte_names = {c.name for c in q.ctes}
        inner_refs: set[str] = set()
        for c in q.ctes:
            if isinstance(c, Cte):
                _collect_query_col_tables(c.query, inner_refs)
            elif isinstance(c, RecursiveCte):
                _collect_query_col_tables(c.base, inner_refs)
                _collect_query_col_tables(c.step, inner_refs)
        _collect_query_col_tables(q.query, inner_refs)
        out.update(inner_refs - cte_names)


def _local_query_aliases(q: Executable[object]) -> set[str]:
    if isinstance(q, Select):
        return _local_select_aliases(q)
    if isinstance(q, SetOp):
        return _local_query_aliases(q.left) | _local_query_aliases(q.right)
    if isinstance(q, WithQuery):
        return {c.name for c in q.ctes} | _local_query_aliases(q.query)
    return set()


def is_correlated_select(sel: Select[object]) -> bool:
    """Return True if `sel` references any table alias outside its own FROM/JOIN scope."""
    local = _local_select_aliases(sel)
    refs: set[str] = set()
    _collect_select_col_tables(sel, refs)
    return bool(refs - local)


def is_correlated_query(q: Executable[object]) -> bool:
    """Return True if `q` (`Select`, `SetOp`, or `WithQuery`) references outer aliases."""
    if isinstance(q, Select):
        return is_correlated_select(q)
    if isinstance(q, SetOp):
        return is_correlated_query(q.left) or is_correlated_query(q.right)
    if isinstance(q, WithQuery):
        local = _local_query_aliases(q)
        refs: set[str] = set()
        _collect_query_col_tables(q, refs)
        return bool(refs - local)
    return False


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
    conds = [
        c
        for c in (
            f"({outer_guard}) IS TRUE" if outer_guard else None,
            f"({where_sql})" if outer_guard and where_sql else where_sql,
        )
        if c
    ]
    w_clause = f"\n        WHERE {writer.render_conjunction(conds)}" if conds else ""
    ob_clause = (
        "\n        ORDER BY "
        + ", ".join(
            f"{writer.render_expr(o.expr)} {'DESC' if o.descending else 'ASC'}"
            for o in sub_stmt.order_by_specs
        )
        if sub_stmt.order_by_specs
        else ""
    )
    lim_clause = (
        f"\n        LIMIT {writer.bind_limit_or_offset(sub_stmt.limit_val, label='limit()')}"
        if sub_stmt.limit_val is not None
        else ""
    )
    off_clause = (
        f"\n        OFFSET {writer.bind_limit_or_offset(sub_stmt.offset_val, label='offset()')}"
        if sub_stmt.offset_val is not None
        else ""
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
    writer: SqlWriter,
    parts: list[ProbeCtePart],
    *,
    corr_sql: str | None = None,
) -> None:
    if not items:
        return
    inner_aggs = [f"coalesce(bool_or({it.bool_sql}), false) AS _b{i}" for i, it in enumerate(items)]
    outer_aggs = [f"coalesce(bool_or(_cov_lat._b{i}), false)" for i in range(len(items))]
    conds = [c for c in (f"({outer_guard}) IS TRUE" if outer_guard else None, corr_sql) if c]
    lat_where = f"\n    WHERE {writer.render_conjunction(conds)}" if conds else ""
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
) -> tuple[str | None, str | None, str | None]:
    corr_sql = sub_w.render_conjunction(sub_stmt.corr_preds) if sub_stmt.corr_preds else None
    unfiltered = (sub_stmt.unfiltered_reason is not None) or (
        sub_stmt.inherit_outer_scope and sub_w.unfiltered
    )
    extra_preds: list[ExprNode] = []
    if sub_stmt.source is not None and is_concrete_table(sub_stmt.source):
        if (sti_p := sti_discriminator_predicate(sub_stmt.source)) is not None:
            extra_preds.append(sti_p.node)
        if (df_p := default_filter_predicate(sub_stmt.source, unfiltered=unfiltered)) is not None:
            extra_preds.append(df_p.node)
    extra_preds.extend(p.node for p in sub_stmt.where_preds)
    if not extra_preds:
        return corr_sql, corr_sql, None
    w_node = (
        extra_preds[0]
        if len(extra_preds) == 1
        else BoolCombineNode(op="AND", items=tuple(extra_preds))
    )
    extract_predicate_branches(
        w_node,
        clause_kind=SqlBranchKind.WHERE_CLAUSE,
        pred_kind=SqlBranchKind.WHERE_PREDICATE,
        env=env,
    )
    where_sql = sub_w.render_expr(w_node)
    full_where = f"({corr_sql}) AND ({where_sql})" if corr_sql else where_sql
    return corr_sql, full_where, f"({where_sql}) IS TRUE"


def _emit_nested_corr_subqs(
    nested_subqs: list[tuple[ExprNode, str | None]],
    combined_outer: str,
    corr_sql: str | None,
    *,
    state: ProbeBuilderState,
    writer: SqlWriter,
    ctx: NullContext,
    parts: list[ProbeCtePart],
    from_builder: Callable[[Select[object], SqlWriter], str],
) -> None:
    for nested_sq, nested_guard in nested_subqs:
        nested_payload = (
            nested_sq.payload
            if isinstance(nested_sq, (ExistsNode, InSubqueryNode, SubqueryNode))
            else None
        )
        if not isinstance(nested_payload, Select):
            if isinstance(nested_payload, (SetOp, WithQuery)):
                state.note_unprobeable(
                    f"nested_correlated_subquery:{type(nested_payload).__name__}"
                )
            continue
        eff_guard = (
            f"({corr_sql}) AND ({nested_guard})"
            if corr_sql and nested_guard
            else (corr_sql or nested_guard)
        )
        emit_correlated_select_probe(
            nested_payload,
            combined_outer,
            eff_guard,
            state=state,
            writer=writer,
            ctx=ctx,
            parts=parts,
            from_builder=from_builder,
        )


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
    corr_sql, where_sql, inner_guard = _extract_corr_where(sub_stmt, sub_w, env)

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

    _emit_lateral_agg_part(
        items, outer_from, outer_guard, inner_from, sub_w, parts, corr_sql=corr_sql
    )
    if is_bounded:
        _emit_bounded_corr_proj(
            sub_stmt, outer_from, outer_guard, inner_from, where_sql, proj_items, sub_w, parts
        )
    if nested_subqs:
        _emit_nested_corr_subqs(
            nested_subqs,
            f"{outer_from},\n  {inner_from}",
            corr_sql,
            state=state,
            writer=sub_w,
            ctx=sub_ctx,
            parts=parts,
            from_builder=from_builder,
        )


def _emit_uncorrelated_subq(
    payload: Executable[object],
    outer_from: str,
    guard_sql: str | None,
    parts: list[ProbeCtePart],
    emit_fn: Callable[[Executable[object], list[ProbeCtePart]], None],
) -> None:
    sub_parts: list[ProbeCtePart] = []
    emit_fn(payload, sub_parts)
    for sp in sub_parts:
        renamed = ProbeCtePart(
            name=f"_cov_p{len(parts)}", sql=sp.sql, branch_indices=sp.branch_indices
        )
        if guard_sql and renamed.branch_indices:
            renamed = _wrap_gated_part(renamed, outer_from, guard_sql)
        parts.append(renamed)


def _dispatch_subquery_payload(
    payload: object,
    outer: tuple[str, str | None],
    *,
    state: ProbeBuilderState,
    writer: SqlWriter,
    ctx: NullContext,
    parts: list[ProbeCtePart],
    cbs: tuple[
        Callable[[Executable[object], list[ProbeCtePart]], None],
        Callable[[Select[object], SqlWriter], str],
    ],
) -> None:
    outer_from, guard_sql = outer
    emit_select_fn, from_builder = cbs
    if isinstance(payload, Select):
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
    elif isinstance(payload, (SetOp, WithQuery)):
        if is_correlated_query(payload):
            state.note_unprobeable(f"correlated_subquery:{type(payload).__name__}")
        else:
            _emit_uncorrelated_subq(payload, outer_from, guard_sql, parts, emit_select_fn)


def emit_collected_subquery_probes(
    collected: list[tuple[ExprNode, str | None]],
    outer_from: str,
    *,
    state: ProbeBuilderState,
    writer: SqlWriter,
    ctx: NullContext,
    parts: list[ProbeCtePart],
    emit_select_fn: Callable[[Executable[object], list[ProbeCtePart]], None],
    from_builder: Callable[[Select[object], SqlWriter], str],
) -> None:
    """Emit inner-branch probes for subqueries encountered while scanning an outer query/DML."""
    seen: set[int] = set()
    cbs = (emit_select_fn, from_builder)
    for sq_node, guard_sql in collected:
        if id(sq_node) in seen:
            continue
        seen.add(id(sq_node))
        if not isinstance(sq_node, (ExistsNode, InSubqueryNode, SubqueryNode)):
            continue
        _dispatch_subquery_payload(
            sq_node.payload,
            (outer_from, guard_sql),
            state=state,
            writer=writer,
            ctx=ctx,
            parts=parts,
            cbs=cbs,
        )
