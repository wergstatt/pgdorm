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
from pgdorm.query._compile._writer import SqlWriter, indent_sql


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
    if isinstance(stmt.left, Select):
        emit_select_probes(stmt.left, state, writer, ctx, parts, render_subq)
    if isinstance(stmt.right, Select):
        emit_select_probes(stmt.right, state, writer, ctx, parts, render_subq)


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
    if stmt.op is SetOpKind.UNION_ALL and stmt.limit_val is not None and not stmt.order_by_specs:
        sql = (
            f"  SELECT ARRAY[\n"  # noqa: S608
            f"    EXISTS (SELECT 1 FROM ({indent_sql(left_sql)}) AS _cov_l),\n"
            f"    (SELECT count(*) FROM ({indent_sql(left_sql)}) AS _cov_lc) < {stmt.limit_val} "
            f"AND EXISTS (SELECT 1 FROM ({indent_sql(right_sql)}) AS _cov_r)\n"
            f"  ] AS b"
        )
    else:
        sql = (
            f"  SELECT ARRAY[\n"  # noqa: S608
            f"    EXISTS (SELECT 1 FROM ({indent_sql(left_sql)}) AS _cov_l),\n"
            f"    EXISTS (SELECT 1 FROM ({indent_sql(right_sql)}) AS _cov_r)\n"
            f"  ] AS b"
        )
    parts.append(
        ProbeCtePart(name=f"_cov_p{len(parts)}", sql=sql, branch_indices=[bl.index, br.index])
    )
    if isinstance(stmt.left, Select):
        emit_select_probes(stmt.left, state, writer, ctx, parts, render_subq)
    if isinstance(stmt.right, Select) and not (
        stmt.op is SetOpKind.UNION_ALL and stmt.limit_val is not None and not stmt.order_by_specs
    ):
        emit_select_probes(stmt.right, state, writer, ctx, parts, render_subq)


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
    sql = (
        f"  SELECT ARRAY[\n"
        f"    EXISTS (({indent_sql(left_sql)}) INTERSECT ({indent_sql(right_sql)})),\n"
        f"    EXISTS (({indent_sql(left_sql)}) EXCEPT ({indent_sql(right_sql)})),\n"
        f"    EXISTS (({indent_sql(right_sql)}) EXCEPT ({indent_sql(left_sql)}))\n"
        f"  ] AS b"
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
    sql = (
        f"  SELECT ARRAY[\n"
        f"    EXISTS (({indent_sql(left_sql)}) {except_kw} ({indent_sql(right_sql)})),\n"
        f"    EXISTS (({indent_sql(left_sql)}) {inter_kw} ({indent_sql(right_sql)}))\n"
        f"  ] AS b"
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
        f"EXISTS (SELECT 1 FROM ({base_ind}) AS _cov_rb)",  # noqa: S608
        f"(SELECT count(*) FROM {cte_ident}) > (SELECT count(*) FROM ({base_ind}) AS _cov_rb2)",  # noqa: S608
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
        conds.append(
            f"EXISTS (SELECT 1 FROM {cte_ident} WHERE {quote_ident(cte.cycle.set_col)} IS TRUE)"  # noqa: S608
        )
        indices.append(bc.index)
    arr_items = ",\n    ".join(conds)
    parts.append(
        ProbeCtePart(
            name=f"_cov_p{len(parts)}",
            sql=f"  SELECT ARRAY[\n    {arr_items}\n  ] AS b",
            branch_indices=indices,
        )
    )
    if isinstance(cte.base, Select):
        emit_select_probes(cte.base, state, writer, ctx, parts, render_subq)
    # Probe recursive step over non-cycle rows only (matching PG's working table semantics!).
    if isinstance(cte.step, Select):
        rec_nn = infer_cte_not_null_cols(cte, ctx)
        step_ctx = ctx.with_overrides(extra_not_null={cte.name: rec_nn, f"cte:{cte.name}": rec_nn})
        if cte.cycle is not None:
            cycle_col = quote_ident(cte.cycle.set_col)
            non_cycle_name = f"_cov_nc_{cte.name}"
            parts.append(
                ProbeCtePart(
                    name=non_cycle_name,
                    sql=f"  SELECT * FROM {cte_ident} WHERE NOT ({cycle_col} IS TRUE)",  # noqa: S608
                    branch_indices=[],
                )
            )
            step_writer = share_writer(
                writer,
                qualify=True,
                alias_remap={**writer.alias_remap, cte.name: non_cycle_name},
            )
            emit_select_probes(cte.step, state, step_writer, step_ctx, parts, render_subq)
        else:
            emit_select_probes(cte.step, state, writer, step_ctx, parts, render_subq)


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
        for c in stmt.ctes:
            if isinstance(c, (Cte, RecursiveCte)):
                explicit_ctes.append(c)
        body = stmt.query
    bound = {c.name for c in explicit_ctes}
    hoisted: list[Cte | RecursiveCte] = []
    collect_unbound_ctes(body, bound, hoisted)
    all_ctes = [*hoisted, *explicit_ctes]

    cur_ctx = ctx
    parts: list[ProbeCtePart] = []
    for c in all_ctes:
        cte_nn = infer_cte_not_null_cols(c, cur_ctx)
        if isinstance(c, Cte) and isinstance(c.query, Select):
            emit_select_probes(c.query, state, writer, cur_ctx, parts, render_subq)
        elif isinstance(c, RecursiveCte):
            emit_recursive_cte_probes(c, state, writer, cur_ctx, parts, render_subq)
        # Store CTE nullability under `cte:<name>` so shadowing CTEs never poison physical tables.
        cur_ctx = cur_ctx.with_overrides(extra_not_null={f"cte:{c.name}": cte_nn})

    if isinstance(body, Select):
        emit_select_probes(body, state, writer, cur_ctx, parts, render_subq)
    elif isinstance(body, SetOp):
        emit_setop_probes(body, state, writer, cur_ctx, parts, render_subq)

    user_cte_sql: str | None = None
    if all_ctes:
        user_cte_sql = render_cte_list(writer, all_ctes, render_subq)
    return user_cte_sql, parts


__all__ = [
    "emit_recursive_cte_probes",
    "emit_setop_probes",
    "emit_with_and_body_probes",
]
