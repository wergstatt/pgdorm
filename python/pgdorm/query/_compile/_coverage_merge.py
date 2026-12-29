"""`MERGE` SQL AST branch coverage probe emitter (with fallthrough & post-update RETURNING)."""

from collections.abc import Sequence
from dataclasses import dataclass

from pgdorm.enums import SqlBranchKind
from pgdorm.model import ExprBase, ExprNode, TableInfo
from pgdorm.query._ast import Merge, MergeWhenClause, ReadQuery, source_alias_name
from pgdorm.query._clauses import quote_ident
from pgdorm.query._compile._compile_merge import merge_target_scope_preds, render_merge_using_rows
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
    render_from_source,
    wrap_array_cte,
)
from pgdorm.query._compile._coverage_nullability import NullContext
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
) -> tuple[str, str]:
    if stmt.source_rows:
        row_cls = stmt.source_row_type or type(stmt.source_rows[0])
        meta = TableInfo.try_of(row_cls)
        src_alias = meta.table if meta is not None and meta.table else "s"
        using_sql, _ = render_merge_using_rows(writer, stmt)
        return render_sql_template(t"  SELECT * FROM {Sql(using_sql)}"), src_alias
    if isinstance(stmt.source, ReadQuery):
        return f"  {render_subq(writer, stmt.source, False)}", "s"
    assert stmt.source is not None
    src_sql = render_from_source(writer, stmt.source)
    return render_sql_template(t"  SELECT * FROM {Sql(src_sql)} AS _ms"), source_alias_name(
        stmt.source
    )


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
    key_col = default_key if stmt.on_pred is not None else stmt.on_pairs[0][0]
    return w.render_conjunction(on_parts), key_col


def _match_base_cond(mk: str, mctx: _MergeLoopCtx) -> str:
    if mk == "matched":
        return f"({mctx.s_marker} AND {mctx.t_marker})"
    if mk == "not_matched":
        return f"({mctx.s_marker} AND NOT ({mctx.t_marker}))"
    return f"(NOT ({mctx.s_marker}) AND {mctx.t_by_source_marker})"


def _emit_merge_clause(
    stmt: Merge[object, object],
    idx: int,
    clause: MergeWhenClause,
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
    subs = assignment_subs(clause.assignments, stmt.table) if clause.action == "update" else {}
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


def emit_merge_probes(
    stmt: Merge[object, object],
    returning_items: tuple[object, ...],
    state: ProbeBuilderState,
    writer: SqlWriter,
    ctx: NullContext,
    parts: list[ProbeCtePart],
    render_subq: SubqRenderer,
) -> None:
    """Emit MERGE arm, fallthrough, SET expression, and post-update RETURNING probes."""
    if not stmt.when_clauses:
        return
    src_cte_sql, src_alias = _merge_source_cte(stmt, writer, render_subq)
    parts.append(ProbeCtePart(name="_cov_mgsrc_0", sql=src_cte_sql, branch_indices=[]))

    tbl_name = str(stmt.table.__pg_table__)
    t_ref = writer.format_table_ref(stmt.table)
    has_by_source = any(c.match_kind == "not_matched_by_source" for c in stmt.when_clauses)
    join_kw = "FULL JOIN" if has_by_source else "LEFT JOIN"
    unfiltered = bool(stmt.unfiltered_reason)
    scope_preds = merge_target_scope_preds(stmt.table, unfiltered=unfiltered)
    remap = {tbl_name: "t"}
    if src_alias != tbl_name:
        remap[src_alias] = "s"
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
            "(SELECT true AS _cov_s, * FROM _cov_mgsrc_0) AS s"
            if has_by_source
            else "_cov_mgsrc_0 AS s"
        )
        from_sql = f"{mg_src_from}\n  {join_kw} {t_ref} AS t ON {on_sql}"

        items: list[ProbeItem] = []
        env = ExprExtractEnv(
            state=state, writer=w, ctx=ctx.with_overrides(default_table="t"), items=items
        )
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
            if (res := _emit_merge_clause(stmt, idx, clause, mctx)) is not None:
                action_guards.append(res)
        _emit_merge_fallthroughs(mctx)
        _emit_merge_returning(returning_items, action_guards, env)
    parts.append(wrap_array_cte(len(parts), items, from_sql))
