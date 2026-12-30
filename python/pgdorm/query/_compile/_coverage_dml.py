"""`UPDATE`, `DELETE`, `INSERT`, and `ON CONFLICT` SQL coverage probe emitters."""

from pgdorm.enums import SqlBranchKind
from pgdorm.model import (
    BoolCombineNode,
    ColNode,
    CompareNode,
    ExcludedNode,
    ExprBase,
    ExprNode,
    Table,
)
from pgdorm.query._ast import (
    Cte,
    CteRef,
    Delete,
    Insert,
    InsertFromSelect,
    InsertMany,
    RecursiveCte,
    Select,
    Update,
)
from pgdorm.query._clauses import quote_ident, quote_sql_str
from pgdorm.query._compile._compile_unnest import render_cov_rows_source_sql
from pgdorm.query._compile._coverage_expr import (
    ExprExtractEnv,
    ProbeItem,
    SubqRenderer,
    as_expr_node,
    assignment_subs,
    extract_predicate_branches,
    extract_value_expr_branches,
    substitute_col_exprs,
)
from pgdorm.query._compile._coverage_joins import (
    ProbeCtePart,
    emit_decision_cte,
    emit_decision_items,
    render_from_source,
    wrap_array_cte,
)
from pgdorm.query._compile._coverage_nullability import NullContext
from pgdorm.query._compile._coverage_select import _full_from_clause, emit_select_probes
from pgdorm.query._compile._coverage_subquery import emit_collected_subquery_probes
from pgdorm.query._compile._coverage_types import Outcome, ProbeBuilderState
from pgdorm.query._compile._row_extract import extract_row_dict
from pgdorm.query._compile._sql_fmt import (
    Sql,
    SqlJoin,
    SqlLit,
    format_exists_probe,
    render_sql_template,
)
from pgdorm.query._compile._writer import SqlWriter, indent_sql


def _is_optimistic_lock_dml(stmt: Update[object] | Delete[object]) -> bool:
    for pred in stmt.where_preds:
        stack: list[ExprNode] = [pred.node]
        while stack:
            cur = stack.pop()
            if isinstance(cur, BoolCombineNode):
                stack.extend(cur.items)
            elif (
                isinstance(cur, CompareNode)
                and cur.op == "="
                and isinstance(cur.left, ColNode)
                and cur.left.name == "xmin"
            ):
                return True
    return False


def _add_dml_outcome_branches(
    state: ProbeBuilderState, verb: str, table: type[Table], *, optimistic: bool
) -> None:
    frag = f"{verb} {table.__pg_table__}"
    kind = SqlBranchKind.OPTIMISTIC_LOCK.value if optimistic else SqlBranchKind.DML_MATCH.value
    ok_out, zero_out = ("matched", "conflict") if optimistic else ("non_zero_rows", "zero_rows")
    state.add_decision(
        kind=kind,
        sql_fragment=frag,
        outcomes=(
            Outcome(name=ok_out, description=f"{frag} {ok_out}"),
            Outcome(name=zero_out, description=f"{frag} {zero_out}"),
        ),
        result_derived=True,
    )


def _emit_dml_set_and_returning(
    stmt: Update[object] | Delete[object],
    returning_items: tuple[object, ...],
    env: ExprExtractEnv,
    where_guard: str | None,
) -> None:
    subs = assignment_subs(stmt.assignments, stmt.table) if isinstance(stmt, Update) else {}
    if isinstance(stmt, Update):
        for _, val in stmt.assignments:
            if (node := as_expr_node(val)) is not None:
                extract_value_expr_branches(node, env=env, guard_sql=where_guard)
    for ret_item in returning_items:
        node = as_expr_node(ret_item)
        if node is not None and not isinstance(node, ColNode):
            eff = substitute_col_exprs(node, subs) if subs else node
            extract_value_expr_branches(eff, env=env, guard_sql=where_guard)


def _emit_dml_subqueries(
    collected: list[tuple[ExprNode, str | None]],
    outer_from: str,
    *,
    state: ProbeBuilderState,
    writer: SqlWriter,
    ctx: NullContext,
    parts: list[ProbeCtePart],
    render_subq: SubqRenderer,
) -> None:
    if not collected:
        return

    def _emit_sub(sub: object, sp: list[ProbeCtePart]) -> None:
        if isinstance(sub, Select):
            emit_select_probes(sub, state, writer, ctx, sp, render_subq)
        elif state.query_emitter is not None:
            state.query_emitter(sub, state, writer, ctx, sp, render_subq)

    emit_collected_subquery_probes(
        collected,
        outer_from,
        state=state,
        writer=writer,
        ctx=ctx,
        parts=parts,
        emit_select_fn=_emit_sub,
        from_builder=lambda s, sw: _full_from_clause(s, sw, render_subq),
    )


def _emit_dml_match_probe_cte(
    state: ProbeBuilderState,
    parts: list[ProbeCtePart],
    *,
    verb: str,
    table: type[Table],
    from_sql: str,
    where_sql: str | None,
) -> None:
    frag = f"{verb} {table.__pg_table__}"
    exists_sql = format_exists_probe(from_sql, where_sql)
    emit_decision_cte(
        state,
        parts,
        kind=SqlBranchKind.DML_MATCH,
        fragment=frag,
        outcomes=(
            Outcome(name="non_zero_rows", sql=exists_sql, description=f"{frag} non_zero_rows"),
            Outcome(name="zero_rows", sql=f"NOT ({exists_sql})", description=f"{frag} zero_rows"),
        ),
    )


def emit_update_delete_probes(
    stmt: Update[object] | Delete[object],
    returning_items: tuple[object, ...],
    state: ProbeBuilderState,
    writer: SqlWriter,
    ctx: NullContext,
    parts: list[ProbeCtePart],
    render_subq: SubqRenderer | None = None,
    *,
    probe_dml_match: bool = False,
) -> None:
    """Emit DML_MATCH/OPTIMISTIC_LOCK + WHERE + SET + post-mutation RETURNING probes."""
    verb = "UPDATE" if isinstance(stmt, Update) else "DELETE"
    optimistic = _is_optimistic_lock_dml(stmt)
    if not probe_dml_match or optimistic:
        _add_dml_outcome_branches(state, verb, stmt.table, optimistic=optimistic)
    if optimistic or state.shortcut_dml:
        return
    extra_sources = stmt.from_sources if isinstance(stmt, Update) else stmt.using_sources
    cte_nn = {
        s.name: ctx.not_null_cols.get(f"cte:{s.name}", frozenset())
        for s in extra_sources
        if isinstance(s, (Cte, RecursiveCte, CteRef))
    }
    dml_ctx = ctx.with_overrides(
        default_table=str(stmt.table.__pg_table__), extra_not_null=cte_nn or None
    )
    items: list[ProbeItem] = []
    collected_subqs: list[tuple[ExprNode, str | None]] = []

    def _hook(sq: ExprNode, g: str | None) -> None:
        collected_subqs.append((sq, g))

    with writer.scope(qualify_cols=bool(extra_sources)) as w:
        from_parts = [
            w.format_table_ref(stmt.table),
            *(render_from_source(w, s) for s in extra_sources),
        ]
        from_sql = "\n  CROSS JOIN ".join(from_parts)
        env = ExprExtractEnv(
            state=state,
            writer=w,
            ctx=dml_ctx,
            items=items,
            subq_hook=_hook if render_subq is not None else None,
        )
        where_guard: str | None = None
        where_raw_sql: str | None = None
        if stmt.where_preds:
            w_node = (
                stmt.where_preds[0].node
                if len(stmt.where_preds) == 1
                else BoolCombineNode(op="AND", items=tuple(p.node for p in stmt.where_preds))
            )
            extract_predicate_branches(
                w_node,
                clause_kind=SqlBranchKind.WHERE_CLAUSE,
                pred_kind=SqlBranchKind.WHERE_PREDICATE,
                env=env,
            )
            where_raw_sql = w.render_expr(w_node)
            where_guard = f"({where_raw_sql}) IS TRUE"
        if probe_dml_match:
            _emit_dml_match_probe_cte(
                state,
                parts,
                verb=verb,
                table=stmt.table,
                from_sql=from_sql,
                where_sql=where_raw_sql,
            )

        _emit_dml_set_and_returning(stmt, returning_items, env, where_guard)
        if items:
            parts.append(wrap_array_cte(len(parts), items, from_sql))
        if render_subq is not None:
            _emit_dml_subqueries(
                collected_subqs,
                from_sql,
                state=state,
                writer=w,
                ctx=dml_ctx,
                parts=parts,
                render_subq=render_subq,
            )


def _insert_source_cte_sql(
    stmt: Insert[object] | InsertMany[object] | InsertFromSelect[object],
    writer: SqlWriter,
    render_subq: SubqRenderer,
) -> tuple[str, tuple[str, ...]]:
    if isinstance(stmt, InsertFromSelect) and stmt.from_select_query is not None:
        sub_sql = render_subq(writer, stmt.from_select_query, False)
        col_names = stmt.from_select_cols
        cols_def = [quote_ident(c) for c in col_names]
        return (
            render_sql_template(
                t"  SELECT _ifs.*, row_number() OVER () AS _cov_ord\n"
                t"  FROM ({Sql(indent_sql(sub_sql))}) AS _ifs({SqlJoin(cols_def)})"
            ),
            col_names,
        )
    rows = (
        stmt.rows
        if isinstance(stmt, InsertMany)
        else ((stmt.row_value,) if stmt.row_value is not None else ())
    )
    if not rows:
        return "  SELECT 1 AS _cov_ord WHERE false", ()
    extracted = [
        extract_row_dict(
            stmt.table, r, by_name=stmt.by_name, exclude=stmt.exclude_cols, overrides=stmt.overrides
        )[0]
        for r in rows
    ]
    return render_cov_rows_source_sql(writer, stmt.table, extracted)


def _has_nulls_not_distinct(table: type[Table], target: tuple[str, ...]) -> bool:
    meta = table.__pg_meta__
    for uq in meta.resolved_uniques:
        if uq.columns == target and uq.nulls_not_distinct:
            return True
    for ix in meta.resolved_indexes:
        if ix.unique and ix.columns == target and ix.nulls_not_distinct:
            return True
    return False


def _target_conflict_cols(
    table: type[Table], explicit_targets: tuple[str, ...]
) -> list[tuple[tuple[str, ...], bool]]:
    if explicit_targets:
        return [(explicit_targets, _has_nulls_not_distinct(table, explicit_targets))]
    meta = table.__pg_meta__
    sets: list[tuple[tuple[str, ...], bool]] = []
    pk = meta.pk_order
    if pk:
        sets.append((pk, False))
    for name, col in meta.columns.items():
        if col.unique and (name,) != pk:
            sets.append(((name,), False))
    for uq in meta.resolved_uniques:
        if uq.columns:
            sets.append((uq.columns, uq.nulls_not_distinct))
    return sets


def _rewrite_excluded_to_s(node: ExprNode) -> ExprNode:
    if isinstance(node, ExcludedNode):
        return ColNode(table="s", name=node.name, pg_type=node.pg_type)
    return node.map_children(_rewrite_excluded_to_s)


def _catalog_nnd_expr(t_ref: str, cset: tuple[str, ...]) -> str:
    col_lits = [quote_sql_str(c) for c in cset]
    return render_sql_template(
        t"EXISTS (SELECT 1 FROM pg_catalog.pg_index _ci "
        t"WHERE _ci.indrelid = {SqlLit(t_ref)}::regclass "
        t"AND _ci.indisunique AND _ci.indnullsnotdistinct "
        t"AND ARRAY(SELECT _ca.attname::text "
        t"FROM unnest(_ci.indkey[0:_ci.indnkeyatts - 1]) WITH ORDINALITY AS _k(_attnum, _ord) "
        t"JOIN pg_catalog.pg_attribute _ca "
        t"ON _ca.attrelid = _ci.indrelid AND _ca.attnum = _k._attnum "
        t"ORDER BY _k._ord) = ARRAY[{SqlJoin(col_lits)}]::text[])"
    )


def _has_nullable_col(table: type[Table], cset: tuple[str, ...]) -> bool:
    cols_map = table.__pg_meta__.columns
    return any((col := cols_map.get(c)) is None or col.nullable for c in cset)


def _build_conflict_checks(
    table: type[Table],
    t_ref: str,
    valid_sets: list[tuple[tuple[str, ...], bool]],
) -> tuple[list[str], list[str]]:
    dup_exprs: list[str] = []
    exist_exprs: list[str] = []
    for idx, (cset, nnd) in enumerate(valid_sets):
        part_cols = ", ".join(f"s.{quote_ident(c)}" for c in cset)
        rn_expr = f"row_number() OVER (PARTITION BY {part_cols} ORDER BY s._cov_ord) > 1"
        eq_join = " AND ".join(f"_t{idx}.{quote_ident(c)} = s.{quote_ident(c)}" for c in cset)
        nnd_join = " AND ".join(
            f"_t{idx}.{quote_ident(c)} IS NOT DISTINCT FROM s.{quote_ident(c)}" for c in cset
        )
        if nnd:
            exist_exprs.append(format_exists_probe(f"{t_ref} AS _t{idx}", nnd_join))
            dup_exprs.append(f"({rn_expr})")
        elif _has_nullable_col(table, cset):
            cat_nnd = _catalog_nnd_expr(t_ref, cset)
            nn_guard = " AND ".join(f"s.{quote_ident(c)} IS NOT NULL" for c in cset)
            cond = f"(CASE WHEN {cat_nnd} THEN ({nnd_join}) ELSE ({eq_join}) END)"
            exist_exprs.append(format_exists_probe(f"{t_ref} AS _t{idx}", cond))
            dup_exprs.append(f"((({cat_nnd}) OR ({nn_guard})) AND {rn_expr})")
        else:
            exist_exprs.append(format_exists_probe(f"{t_ref} AS _t{idx}", eq_join))
            dup_exprs.append(f"({rn_expr})")
    return dup_exprs, exist_exprs


def _emit_on_conflict_part(
    stmt: Insert[object] | InsertMany[object] | InsertFromSelect[object],
    src_info: tuple[str, str, tuple[str, ...]],
    state: ProbeBuilderState,
    writer: SqlWriter,
    ins_ctx: NullContext,
    parts: list[ProbeCtePart],
    render_subq: SubqRenderer,
) -> None:
    src_cte_name, dup_cte_name, src_cols = src_info
    oc = stmt.on_conflict
    if oc is None:
        return
    if any(isinstance(it, ExprBase) for it in oc.target_items) or oc.target_where is not None:
        return
    valid_sets = [
        (cs, nnd)
        for cs, nnd in _target_conflict_cols(stmt.table, oc.target_cols)
        if all(c in src_cols for c in cs)
    ]
    if not valid_sets:
        return
    t_ref = writer.format_table_ref(stmt.table)
    t_ident = quote_ident(str(stmt.table.__pg_meta__.table))
    dup_exprs, exist_exprs = _build_conflict_checks(stmt.table, t_ref, valid_sets)
    parts.append(
        ProbeCtePart(
            name=dup_cte_name,
            sql=render_sql_template(
                t"  SELECT s.*, ({SqlJoin(dup_exprs, ' OR ')}) AS _cov_dup\n"
                t"  FROM {Sql(src_cte_name)} AS s"
            ),
            branch_indices=[],
        )
    )
    first_set, first_nnd = valid_sets[0]
    lj_op = "IS NOT DISTINCT FROM" if first_nnd else "="
    lj_on = " AND ".join(
        f"{t_ident}.{quote_ident(c)} {lj_op} s.{quote_ident(c)}" for c in first_set
    )
    conflict_cond = f"(({' OR '.join(exist_exprs)}) OR (s._cov_dup) IS TRUE)"
    from_sql = f"{dup_cte_name} AS s\n  LEFT JOIN {t_ref} AS {t_ident} ON {lj_on}"

    frag = f"ON CONFLICT ({', '.join(oc.target_cols)})" if oc.target_cols else "ON CONFLICT"
    ins_outcome = Outcome(
        name="inserted", sql=f"NOT ({conflict_cond})", description=f"{frag} inserted"
    )
    collected_subqs: list[tuple[ExprNode, str | None]] = []

    def _hook(sq: ExprNode, g: str | None) -> None:
        collected_subqs.append((sq, g))

    if oc.kind == "update" and oc.update_where is not None:
        with writer.scope(qualify_cols=True) as w:
            upd_w_sql = w.render_expr(_rewrite_excluded_to_s(oc.update_where.node))
            set_guard = f"({conflict_cond} AND ({upd_w_sql}) IS TRUE)"
            items = emit_decision_items(
                state,
                kind=SqlBranchKind.ON_CONFLICT_OUTCOME,
                fragment=frag,
                outcomes=(
                    ins_outcome,
                    Outcome(
                        name="conflict_updated",
                        sql=set_guard,
                        description=f"{frag} conflict updated",
                    ),
                    Outcome(
                        name="conflict_skipped",
                        sql=f"({conflict_cond} AND ({upd_w_sql}) IS NOT TRUE)",
                        description=f"{frag} conflict skipped",
                    ),
                ),
            )
            env = ExprExtractEnv(state=state, writer=w, ctx=ins_ctx, items=items, subq_hook=_hook)
            for _, val in oc.update_assignments:
                if (node := as_expr_node(val)) is not None:
                    extract_value_expr_branches(
                        _rewrite_excluded_to_s(node), env=env, guard_sql=set_guard
                    )
            parts.append(wrap_array_cte(len(parts), items, from_sql))
            _emit_dml_subqueries(
                collected_subqs,
                from_sql,
                state=state,
                writer=w,
                ctx=ins_ctx,
                parts=parts,
                render_subq=render_subq,
            )
            return
    items = emit_decision_items(
        state,
        kind=SqlBranchKind.ON_CONFLICT_OUTCOME,
        fragment=frag,
        outcomes=(
            ins_outcome,
            Outcome(name="conflicted", sql=conflict_cond, description=f"{frag} conflicted"),
        ),
    )
    parts.append(wrap_array_cte(len(parts), items, from_sql))


def emit_insert_probes(
    stmt: Insert[object] | InsertMany[object] | InsertFromSelect[object],
    returning_items: tuple[object, ...],
    state: ProbeBuilderState,
    writer: SqlWriter,
    ctx: NullContext,
    parts: list[ProbeCtePart],
    render_subq: SubqRenderer,
) -> None:
    """Emit FROM-SELECT, ON CONFLICT (with intra-batch dedup + DO UPDATE WHERE), and RETURNING."""
    if (
        isinstance(stmt, InsertFromSelect)
        and stmt.from_select_query is not None
        and state.query_emitter is not None
    ):
        state.query_emitter(stmt.from_select_query, state, writer, ctx, parts, render_subq)
    if stmt.on_conflict is None and not returning_items:
        return
    hid = state.next_helper_id()
    src_cte_name = f"_cov_msrc_{hid}"
    dup_cte_name = f"_cov_mdup_{hid}"
    src_sql, src_cols = _insert_source_cte_sql(stmt, writer, render_subq)
    parts.append(ProbeCtePart(name=src_cte_name, sql=src_sql, branch_indices=[]))
    tbl_name = str(stmt.table.__pg_meta__.table)
    ins_ctx = ctx.with_overrides(default_table=tbl_name, excluded_table=tbl_name)
    _emit_on_conflict_part(
        stmt, (src_cte_name, dup_cte_name, src_cols), state, writer, ins_ctx, parts, render_subq
    )

    if returning_items:
        ret_items: list[ProbeItem] = []
        ret_subqs: list[tuple[ExprNode, str | None]] = []

        def _ret_hook(sq: ExprNode, g: str | None) -> None:
            ret_subqs.append((sq, g))

        with writer.scope(
            qualify_cols=False, alias_remap={tbl_name: "s"}, replace_remap=True
        ) as w_ret:
            env = ExprExtractEnv(
                state=state, writer=w_ret, ctx=ins_ctx, items=ret_items, subq_hook=_ret_hook
            )
            for item in returning_items:
                if (node := as_expr_node(item)) is not None:
                    extract_value_expr_branches(node, env=env)
            if ret_items:
                parts.append(wrap_array_cte(len(parts), ret_items, f"{src_cte_name} AS s"))
            _emit_dml_subqueries(
                ret_subqs,
                f"{src_cte_name} AS s",
                state=state,
                writer=w_ret,
                ctx=ins_ctx,
                parts=parts,
                render_subq=render_subq,
            )
