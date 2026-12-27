"""`WITH`, `CTE`, `RecursiveCte`, and `SetOp` SQL AST branch coverage probe emitters."""

from collections.abc import Callable

from pgdorm.enums import SetOpKind, SqlBranchKind
from pgdorm.query._ast import (
    Cte,
    RecursiveCte,
    Select,
    SetOp,
    WithQuery,
)
from pgdorm.query._compile._compile_select import collect_unbound_ctes, render_cte_list
from pgdorm.query._compile._coverage_expr_walk import SubqRenderer, share_writer
from pgdorm.query._compile._coverage_nullability import NullContext, infer_cte_not_null_cols
from pgdorm.query._compile._coverage_select import ProbeCtePart, emit_select_probes
from pgdorm.query._compile._coverage_types import ProbeBuilderState
from pgdorm.query._compile._ddl_validate import quote_ident
from pgdorm.query._compile._sql_fmt import (
    Ident,
    Sql,
    format_exists_probe,
    format_probe_array_cte,
    render_sql_template,
)
from pgdorm.query._compile._writer import SqlWriter, indent_sql


def _emit_query_probes(
    query: object,
    state: ProbeBuilderState,
    writer: SqlWriter,
    ctx: NullContext,
    parts: list[ProbeCtePart],
    render_subq: SubqRenderer,
) -> None:
    if isinstance(query, Select):
        emit_select_probes(query, state, writer, ctx, parts, render_subq)
    elif isinstance(query, SetOp):
        emit_setop_probes(query, state, writer, ctx, parts, render_subq)


def emit_setop_probes(
    stmt: SetOp[object],
    state: ProbeBuilderState,
    writer: SqlWriter,
    ctx: NullContext,
    parts: list[ProbeCtePart],
    render_subq: SubqRenderer,
) -> None:
    """Emit SetOp arm & combinator branches (respecting UNION ALL + LIMIT and bag semantics)."""
    left_sql = render_subq(writer, stmt.left, False)
    right_sql = render_subq(writer, stmt.right, False)
    if stmt.op in (SetOpKind.UNION, SetOpKind.UNION_ALL):
        _emit_union_probes(stmt, left_sql, right_sql, state, writer, ctx, parts, render_subq)
        return
    if stmt.op in (SetOpKind.INTERSECT, SetOpKind.INTERSECT_ALL):
        _emit_intersect_probes(stmt, left_sql, right_sql, state, parts)
    else:
        _emit_except_probes(stmt, left_sql, right_sql, state, parts)
    _emit_query_probes(stmt.left, state, writer, ctx, parts, render_subq)
    _emit_query_probes(stmt.right, state, writer, ctx, parts, render_subq)


def _emit_union_probes(
    stmt: SetOp[object],
    left_sql: str,
    right_sql: str,
    state: ProbeBuilderState,
    writer: SqlWriter,
    ctx: NullContext,
    parts: list[ProbeCtePart],
    render_subq: SubqRenderer,
) -> None:
    did = state.next_decision_id()
    op_label = "UNION ALL" if stmt.op is SetOpKind.UNION_ALL else "UNION"
    bl = state.add_branch(
        kind=SqlBranchKind.SET_OP_BRANCH.value,
        outcome="left_non_empty",
        sql_fragment=op_label,
        description=f"{op_label} left branch non-empty",
        decision_id=did,
    )
    br = state.add_branch(
        kind=SqlBranchKind.SET_OP_BRANCH.value,
        outcome="right_non_empty",
        sql_fragment=op_label,
        description=f"{op_label} right branch non-empty",
        decision_id=did,
    )
    left_ind, right_ind = indent_sql(left_sql), indent_sql(right_sql)
    left_exists = format_exists_probe(f"({left_ind}) AS _cov_l")
    right_exists = format_exists_probe(f"({right_ind}) AS _cov_r")
    if stmt.op is SetOpKind.UNION_ALL and stmt.limit_val is not None and not stmt.order_by_specs:
        right_cond = render_sql_template(
            t"(SELECT count(*) FROM ({Sql(left_ind)}) AS _cov_lc) < {Sql(str(stmt.limit_val))} "
            t"AND {Sql(right_exists)}"
        )
        sql = format_probe_array_cte([left_exists, right_cond])
    else:
        sql = format_probe_array_cte([left_exists, right_exists])
    parts.append(
        ProbeCtePart(name=f"_cov_p{len(parts)}", sql=sql, branch_indices=[bl.index, br.index])
    )
    _emit_query_probes(stmt.left, state, writer, ctx, parts, render_subq)
    if not (
        stmt.op is SetOpKind.UNION_ALL and stmt.limit_val is not None and not stmt.order_by_specs
    ):
        _emit_query_probes(stmt.right, state, writer, ctx, parts, render_subq)


def _emit_intersect_probes(
    stmt: SetOp[object],
    left_sql: str,
    right_sql: str,
    state: ProbeBuilderState,
    parts: list[ProbeCtePart],
) -> None:
    did = state.next_decision_id()
    op_label = "INTERSECT ALL" if stmt.op is SetOpKind.INTERSECT_ALL else "INTERSECT"
    bm = state.add_branch(
        kind=SqlBranchKind.SET_OP_BRANCH.value,
        outcome="matched",
        sql_fragment=op_label,
        description=f"{op_label} matched",
        decision_id=did,
    )
    bl = state.add_branch(
        kind=SqlBranchKind.SET_OP_BRANCH.value,
        outcome="left_only",
        sql_fragment=op_label,
        description=f"{op_label} left only",
        decision_id=did,
    )
    br = state.add_branch(
        kind=SqlBranchKind.SET_OP_BRANCH.value,
        outcome="right_only",
        sql_fragment=op_label,
        description=f"{op_label} right only",
        decision_id=did,
    )
    left_ind, right_ind = indent_sql(left_sql), indent_sql(right_sql)
    sql = format_probe_array_cte(
        [
            f"EXISTS (({left_ind}) INTERSECT ({right_ind}))",
            f"EXISTS (({left_ind}) EXCEPT ({right_ind}))",
            f"EXISTS (({right_ind}) EXCEPT ({left_ind}))",
        ]
    )
    parts.append(
        ProbeCtePart(
            name=f"_cov_p{len(parts)}", sql=sql, branch_indices=[bm.index, bl.index, br.index]
        )
    )


def _emit_except_probes(
    stmt: SetOp[object],
    left_sql: str,
    right_sql: str,
    state: ProbeBuilderState,
    parts: list[ProbeCtePart],
) -> None:
    did = state.next_decision_id()
    is_all = stmt.op is SetOpKind.EXCEPT_ALL
    op_label = "EXCEPT ALL" if is_all else "EXCEPT"
    bk = state.add_branch(
        kind=SqlBranchKind.SET_OP_BRANCH.value,
        outcome="kept",
        sql_fragment=op_label,
        description=f"{op_label} kept",
        decision_id=did,
    )
    be = state.add_branch(
        kind=SqlBranchKind.SET_OP_BRANCH.value,
        outcome="excluded",
        sql_fragment=op_label,
        description=f"{op_label} excluded",
        decision_id=did,
    )
    except_kw = "EXCEPT ALL" if is_all else "EXCEPT"
    inter_kw = "INTERSECT ALL" if is_all else "INTERSECT"
    left_ind, right_ind = indent_sql(left_sql), indent_sql(right_sql)
    sql = format_probe_array_cte(
        [
            f"EXISTS (({left_ind}) {except_kw} ({right_ind}))",
            f"EXISTS (({left_ind}) {inter_kw} ({right_ind}))",
        ]
    )
    parts.append(
        ProbeCtePart(name=f"_cov_p{len(parts)}", sql=sql, branch_indices=[bk.index, be.index])
    )


def emit_recursive_cte_probes(
    cte: RecursiveCte,
    state: ProbeBuilderState,
    writer: SqlWriter,
    ctx: NullContext,
    parts: list[ProbeCtePart],
    render_subq: SubqRenderer,
) -> None:
    """Emit base_step / recursive_step / cycle_detected branches for a RecursiveCte."""
    did = state.next_decision_id()
    frag = f"WITH RECURSIVE {cte.name}"
    bb = state.add_branch(
        kind=SqlBranchKind.RECURSIVE_CTE.value,
        outcome="base_step",
        sql_fragment=frag,
        description=f"{frag} base step non-empty",
        decision_id=did,
    )
    br = state.add_branch(
        kind=SqlBranchKind.RECURSIVE_CTE.value,
        outcome="recursive_step",
        sql_fragment=frag,
        description=f"{frag} recursive step produced rows",
        decision_id=did,
    )
    base_sql = render_subq(writer, cte.base, False)
    cte_ident = quote_ident(cte.name)
    base_ind = indent_sql(base_sql)
    conds = [
        format_exists_probe(f"({base_ind}) AS _cov_rb"),
        render_sql_template(
            t"(SELECT count(*) FROM {Ident(cte.name)}) > "
            t"(SELECT count(*) FROM ({Sql(base_ind)}) AS _cov_rb2)"
        ),
    ]
    indices = [bb.index, br.index]
    if cte.cycle is not None:
        bc = state.add_branch(
            kind=SqlBranchKind.RECURSIVE_CTE.value,
            outcome="cycle_detected",
            sql_fragment=frag,
            description=f"{frag} cycle detected",
            decision_id=did,
        )
        conds.append(format_exists_probe(cte_ident, f"{quote_ident(cte.cycle.set_col)} IS TRUE"))
        indices.append(bc.index)
    parts.append(
        ProbeCtePart(
            name=f"_cov_p{len(parts)}",
            sql=format_probe_array_cte(conds),
            branch_indices=indices,
        )
    )
    _emit_query_probes(cte.base, state, writer, ctx, parts, render_subq)
    # Probe recursive step over non-cycle rows only (matching PG's working table semantics!).
    rec_nn = infer_cte_not_null_cols(cte, ctx)
    step_ctx = ctx.with_overrides(extra_not_null={cte.name: rec_nn, f"cte:{cte.name}": rec_nn})
    if cte.cycle is not None:
        non_cycle_name = f"_cov_nc_{cte.name}"
        parts.append(
            ProbeCtePart(
                name=non_cycle_name,
                sql=render_sql_template(
                    t"  SELECT * FROM {Ident(cte.name)} "
                    t"WHERE NOT ({Ident(cte.cycle.set_col)} IS TRUE)"
                ),
                branch_indices=[],
            )
        )
        step_writer = share_writer(
            writer,
            qualify=True,
            alias_remap={**writer.alias_remap, cte.name: non_cycle_name},
        )
        _emit_query_probes(cte.step, state, step_writer, step_ctx, parts, render_subq)
    else:
        _emit_query_probes(cte.step, state, writer, step_ctx, parts, render_subq)


def emit_with_and_body_probes(
    stmt: object,
    state: ProbeBuilderState,
    writer: SqlWriter,
    ctx: NullContext,
    render_subq: Callable[[SqlWriter, object, bool], str],
) -> tuple[str | None, list[ProbeCtePart]]:
    """Collect user CTEs, update CTE nullability/shadowing, and emit all probe CTE parts."""
    explicit_ctes: list[Cte | RecursiveCte] = []
    body = stmt
    if isinstance(stmt, WithQuery):
        explicit_ctes.extend(c for c in stmt.ctes if isinstance(c, (Cte, RecursiveCte)))
        body = stmt.query
    bound = {c.name for c in explicit_ctes}
    hoisted: list[Cte | RecursiveCte] = []
    collect_unbound_ctes(body, bound, hoisted)
    all_ctes = [*hoisted, *explicit_ctes]

    cur_ctx = ctx
    parts: list[ProbeCtePart] = []
    for c in all_ctes:
        cte_nn = infer_cte_not_null_cols(c, cur_ctx)
        if isinstance(c, Cte):
            _emit_query_probes(c.query, state, writer, cur_ctx, parts, render_subq)
        else:
            emit_recursive_cte_probes(c, state, writer, cur_ctx, parts, render_subq)
        # Store CTE nullability under `cte:<name>` so shadowing CTEs never poison physical tables.
        cur_ctx = cur_ctx.with_overrides(extra_not_null={f"cte:{c.name}": cte_nn})

    _emit_query_probes(body, state, writer, cur_ctx, parts, render_subq)

    user_cte_sql: str | None = None
    if all_ctes:
        user_cte_sql = render_cte_list(writer, all_ctes, render_subq)
    return user_cte_sql, parts


__all__ = [
    "emit_recursive_cte_probes",
    "emit_setop_probes",
    "emit_with_and_body_probes",
]
