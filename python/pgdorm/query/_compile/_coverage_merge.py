"""`MERGE` SQL AST branch coverage probe emitter (with fallthrough & post-update RETURNING)."""

from collections.abc import Sequence
from dataclasses import dataclass

from pgdorm.enums import SqlBranchKind
from pgdorm.model import ColNode, ExprBase, ExprNode, TableInfo
from pgdorm.query._ast import (
    Cte,
    CteRef,
    Merge,
    MergeWhenClause,
    ReadQuery,
    RecursiveCte,
    Select,
    WriteCte,
    infer_projected_cols,
    is_concrete_table,
    source_alias_name,
    unwrap_table_cls,
)
from pgdorm.query._clauses import quote_ident
from pgdorm.query._compile._compile_merge import (
    merge_alias_map,
    merge_target_scope_preds,
    render_merge_using_rows,
)
from pgdorm.query._compile._coverage_expr import (
    ExprExtractEnv,
    ProbeItem,
    SubqRenderer,
    assignment_subs,
    combine_guard,
    expr_nodes,
    extract_value_expr_branches,
    substitute_col_exprs,
)
from pgdorm.query._compile._coverage_joins import (
    ProbeCtePart,
    wrap_array_cte,
)
from pgdorm.query._compile._coverage_nullability import NullContext
from pgdorm.query._compile._coverage_select import _full_from_clause, emit_select_probes
from pgdorm.query._compile._coverage_subquery import emit_collected_subquery_probes
from pgdorm.query._compile._coverage_types import ProbeBuilderState
from pgdorm.query._compile._sql_fmt import (
    Sql,
    render_sql_template,
)
from pgdorm.query._compile._writer import SqlWriter


@dataclass(frozen=True, kw_only=True, slots=True)
class _MergeLoopCtx:
    did: int
    s_marker: str
    t_marker: str
    t_by_source_marker: str
    priors: dict[str, str | None]
    last_cond: dict[str, bool]
    env: ExprExtractEnv


def _merge_source_cte(
    stmt: Merge[object, object], writer: SqlWriter, render_subq: SubqRenderer
) -> tuple[str, tuple[str, ...]]:
    if stmt.source_rows:
        using_sql, src_cols = render_merge_using_rows(writer, stmt)
        return render_sql_template(t"  SELECT * FROM {Sql(using_sql)}"), src_cols
    if isinstance(stmt.source, ReadQuery):
        return (
            f"  {render_subq(writer, stmt.source, False)}",
            tuple(infer_projected_cols(stmt.source).keys()),
        )
    if isinstance(stmt.source, (Cte, WriteCte, RecursiveCte, CteRef)):
        mapped = writer.alias_remap.get(stmt.source.name) or stmt.source.name
        return (
            render_sql_template(t"  SELECT * FROM {Sql(quote_ident(mapped))} AS _ms"),
            tuple(stmt.source._projected_cols.keys()),
        )
    if stmt.source is None or not is_concrete_table(stmt.source):
        raise TypeError(
            f"Unsupported MERGE source for coverage probe: {type(stmt.source).__name__}"
        )
    src_tbl = unwrap_table_cls(stmt.source)
    src_cols = tuple(src_tbl.__pg_meta__.columns.keys())
    tbl_ref = writer.format_table_ref(src_tbl)
    src_preds = merge_target_scope_preds(src_tbl, unfiltered=False)
    if src_preds:
        with writer.scope(
            qualify_cols=False,
            alias_remap={source_alias_name(stmt.source): "_ms"},
            replace_remap=True,
        ) as w_src:
            where_sql = w_src.render_conjunction(src_preds)
        return (
            render_sql_template(t"  SELECT * FROM {Sql(tbl_ref)} AS _ms\n  WHERE {Sql(where_sql)}"),
            src_cols,
        )
    return render_sql_template(t"  SELECT * FROM {Sql(tbl_ref)} AS _ms"), src_cols


def _merge_on_and_key(
    stmt: Merge[object, object], w: SqlWriter, scope_preds: Sequence[ExprBase]
) -> tuple[str, str]:
    default_key = next(iter(stmt.table.__pg_meta__.pk_order or ("ctid",)))
    if stmt.on_never_flag:
        return "false", default_key
    on_parts: list[str | ExprBase] = (
        [stmt.on_pred]
        if stmt.on_pred is not None
        else [f"t.{quote_ident(tc)} = s.{quote_ident(sc)}" for tc, sc in stmt.on_pairs]
    )
    on_parts.extend(scope_preds)
    return w.render_conjunction(on_parts), default_key


def _match_base_cond(mk: str, mctx: _MergeLoopCtx) -> str:
    if mk == "matched":
        return f"({mctx.s_marker} AND {mctx.t_marker})"
    if mk == "not_matched":
        return f"({mctx.s_marker} AND NOT ({mctx.t_marker}))"
    return f"(NOT ({mctx.s_marker}) AND {mctx.t_by_source_marker})"


def _merge_update_subs(
    stmt: Merge[object, object],
    clause: MergeWhenClause,
    source_cols: tuple[str, ...],
) -> dict[str, ExprNode]:
    subs: dict[str, ExprNode] = {}
    if clause.by_name:
        t_cols = stmt.table.__pg_meta__.columns
        on_target_cols = {tc for tc, _ in stmt.on_pairs}
        excl = set(clause.exclude)
        for sc in source_cols:
            if sc in on_target_cols or sc in excl or sc not in t_cols:
                continue
            col = t_cols[sc]
            if (
                col.generated is not None
                or col.immutable
                or col.is_discriminator
                or col.is_created_at
                or col.is_updated_at
                or col.identity
            ):
                continue
            subs[sc] = ColNode(table="s", name=sc, pg_type=col.pg_type)
    subs.update(assignment_subs(clause.assignments, stmt.table))
    return subs


def _emit_merge_clause(
    stmt: Merge[object, object],
    idx: int,
    clause: MergeWhenClause,
    source_cols: tuple[str, ...],
    mctx: _MergeLoopCtx,
) -> tuple[str, dict[str, ExprNode]] | None:
    mk = clause.match_kind
    base_cond = _match_base_cond(mk, mctx)
    guard = combine_guard(mctx.priors[mk], base_cond)
    if clause.condition is not None:
        c_sql = mctx.env.writer.render_expr(clause.condition)
        taken = combine_guard(guard, f"({c_sql}) IS TRUE")
        mctx.priors[mk] = combine_guard(mctx.priors[mk], f"({c_sql}) IS NOT TRUE")
        mctx.last_cond[mk] = True
    else:
        taken = guard
        mctx.priors[mk] = "false"
        mctx.last_cond[mk] = False

    outcome_suffix = "unmatched" if mk == "not_matched" else mk
    b_arm = mctx.env.state.add_branch(
        kind=SqlBranchKind.MERGE_ARM.value,
        outcome=f"clause[{idx}]:{outcome_suffix}",
        sql_fragment=f"WHEN {mk.upper().replace('_', ' ')}",
        description=f"MERGE clause[{idx}] ({outcome_suffix}) taken",
        decision_id=mctx.did,
    )
    mctx.env.items.append(ProbeItem(b_arm.index, taken))
    for node in expr_nodes([val for _, val in clause.assignments]):
        extract_value_expr_branches(node, env=mctx.env, guard_sql=taken)
    if clause.action == "do_nothing":
        return None
    subs = _merge_update_subs(stmt, clause, source_cols) if clause.action == "update" else {}
    return taken, subs


def _emit_merge_fallthroughs(mctx: _MergeLoopCtx) -> None:
    for mk, label in (
        ("matched", "matched_fallthrough"),
        ("not_matched", "unmatched_fallthrough"),
        ("not_matched_by_source", "not_matched_by_source_fallthrough"),
    ):
        if mctx.last_cond[mk]:
            fall = combine_guard(mctx.priors[mk], _match_base_cond(mk, mctx))
            bf = mctx.env.state.add_branch(
                kind=SqlBranchKind.MERGE_ARM.value,
                outcome=label,
                sql_fragment=f"MERGE {label}",
                description=f"MERGE {label}",
                decision_id=mctx.did,
            )
            mctx.env.items.append(ProbeItem(bf.index, fall))


def _emit_merge_returning(
    returning_items: tuple[object, ...],
    action_guards: list[tuple[str, dict[str, ExprNode]]],
    env: ExprExtractEnv,
) -> None:
    if not returning_items or not action_guards:
        return
    active_guard = " OR ".join(f"({g})" for g, _ in action_guards)
    merged_subs: dict[str, ExprNode] = {}
    for _, subs in action_guards:
        merged_subs.update(subs)
    for node in expr_nodes(returning_items):
        eff = substitute_col_exprs(node, merged_subs) if merged_subs else node
        extract_value_expr_branches(eff, env=env, guard_sql=active_guard)


def _build_merge_probe_remap(stmt: Merge[object, object]) -> dict[str, str]:
    remap = merge_alias_map(stmt)
    if stmt.source_rows:
        row_cls = stmt.source_row_type or type(stmt.source_rows[0])
        meta = TableInfo.try_of(row_cls)
        if meta is not None and meta.table and meta.table not in remap:
            remap[meta.table] = "s"
    return remap


def _emit_merge_subqueries(
    collected_subqs: list[tuple[ExprNode, str | None]],
    from_sql: str,
    *,
    state: ProbeBuilderState,
    writer: SqlWriter,
    mrg_ctx: NullContext,
    parts: list[ProbeCtePart],
    render_subq: SubqRenderer,
) -> None:
    if not collected_subqs:
        return

    def _emit_sub(sub: object, sp: list[ProbeCtePart]) -> None:
        if isinstance(sub, Select):
            emit_select_probes(sub, state, writer, mrg_ctx, sp, render_subq)
        elif state.query_emitter is not None:
            state.query_emitter(sub, state, writer, mrg_ctx, sp, render_subq)

    emit_collected_subquery_probes(
        collected_subqs,
        from_sql,
        state=state,
        writer=writer,
        ctx=mrg_ctx,
        parts=parts,
        emit_select_fn=_emit_sub,
        from_builder=lambda s, sw: _full_from_clause(s, sw, render_subq),
    )


def emit_merge_probes(
    stmt: Merge[object, object],
    returning_items: tuple[object, ...],
    state: ProbeBuilderState,
    writer: SqlWriter,
    ctx: NullContext,
    parts: list[ProbeCtePart],
    render_subq: SubqRenderer,
) -> None:
    """Emit MERGE source, arm, fallthrough, SET expression, and post-update RETURNING probes."""
    if not stmt.when_clauses:
        return
    if isinstance(stmt.source, ReadQuery) and state.query_emitter is not None:
        state.query_emitter(stmt.source, state, writer, ctx, parts, render_subq)
    src_cte_name = f"_cov_mgsrc_{state.next_helper_id()}"
    src_cte_sql, source_cols = _merge_source_cte(stmt, writer, render_subq)
    parts.append(ProbeCtePart(name=src_cte_name, sql=src_cte_sql, branch_indices=[]))

    t_ref = writer.format_table_ref(stmt.table)
    has_by_source = any(c.match_kind == "not_matched_by_source" for c in stmt.when_clauses)
    join_kw = "FULL JOIN" if has_by_source else "LEFT JOIN"
    unfiltered = bool(stmt.unfiltered_reason)
    scope_preds = merge_target_scope_preds(stmt.table, unfiltered=unfiltered)
    remap = _build_merge_probe_remap(stmt)
    collected_subqs: list[tuple[ExprNode, str | None]] = []

    def _subq_hook(sq: ExprNode, g: str | None) -> None:
        collected_subqs.append((sq, g))

    with writer.scope(
        qualify_cols=True, alias_remap=remap, replace_remap=True, unfiltered=unfiltered
    ) as w:
        on_sql, t_key_col = _merge_on_and_key(stmt, w, scope_preds)
        s_marker = "s._cov_s IS NOT NULL" if has_by_source else "true"
        t_marker = f"t.{quote_ident(t_key_col)} IS NOT NULL"
        t_by_source_marker = (
            f"{t_marker} AND ({w.render_conjunction(scope_preds)})"
            if has_by_source and scope_preds
            else t_marker
        )
        mg_src_from = (
            render_sql_template(t"(SELECT true AS _cov_s, * FROM {Sql(src_cte_name)}) AS s")
            if has_by_source
            else f"{src_cte_name} AS s"
        )
        from_sql = f"{mg_src_from}\n  {join_kw} {t_ref} AS t ON {on_sql}"

        items: list[ProbeItem] = []
        mrg_ctx = ctx.with_overrides(default_table="t")
        env = ExprExtractEnv(state=state, writer=w, ctx=mrg_ctx, items=items, subq_hook=_subq_hook)
        mctx = _MergeLoopCtx(
            did=state.next_decision_id(),
            s_marker=s_marker,
            t_marker=t_marker,
            t_by_source_marker=t_by_source_marker,
            priors={"matched": None, "not_matched": None, "not_matched_by_source": None},
            last_cond={"matched": False, "not_matched": False, "not_matched_by_source": False},
            env=env,
        )
        action_guards: list[tuple[str, dict[str, ExprNode]]] = []
        for idx, clause in enumerate(stmt.when_clauses):
            if (res := _emit_merge_clause(stmt, idx, clause, source_cols, mctx)) is not None:
                action_guards.append(res)
        _emit_merge_fallthroughs(mctx)
        _emit_merge_returning(returning_items, action_guards, env)
        parts.append(wrap_array_cte(len(parts), items, from_sql))
        _emit_merge_subqueries(
            collected_subqs,
            from_sql,
            state=state,
            writer=w,
            mrg_ctx=mrg_ctx,
            parts=parts,
            render_subq=render_subq,
        )
