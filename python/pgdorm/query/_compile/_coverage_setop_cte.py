"""`WITH`, `CTE`, `RecursiveCte`, and `SetOp` SQL AST branch coverage probe emitters."""

from pgdorm.enums import SetOpKind, SqlBranchKind
from pgdorm.query._ast import (
    Cte,
    Executable,
    RecursiveCte,
    Select,
    SetOp,
    WithQuery,
)
from pgdorm.query._clauses import quote_ident
from pgdorm.query._compile._compile_cte import collect_unbound_ctes, render_cte_list
from pgdorm.query._compile._coverage_expr import SubqRenderer, share_writer
from pgdorm.query._compile._coverage_joins import ProbeCtePart, emit_decision_cte
from pgdorm.query._compile._coverage_nullability import NullContext, infer_cte_not_null_cols
from pgdorm.query._compile._coverage_select import emit_select_probes
from pgdorm.query._compile._coverage_types import Outcome, ProbeBuilderState
from pgdorm.query._compile._sql_fmt import (
    Ident,
    Sql,
    format_exists_probe,
    render_sql_template,
)
from pgdorm.query._compile._writer import SqlWriter, indent_sql


def _wrap_nested_with_parts(
    nested_cte_sql: str,
    nested_parts: list[ProbeCtePart],
    parts: list[ProbeCtePart],
) -> None:
    """Make nested `WithQuery` probe parts self-contained so inner CTEs never collide with outer."""
    val_parts = [p for p in nested_parts if p.branch_indices]
    if not val_parts:
        return
    helper_ctes = [p for p in nested_parts if not p.branch_indices]
    cte_blocks = [nested_cte_sql]
    for p in helper_ctes:
        cte_blocks.append(f"{quote_ident(p.name)} AS (\n{p.sql}\n)")
    for p in val_parts:
        inner_blocks = [*cte_blocks, f"{quote_ident(p.name)} AS (\n{p.sql}\n)"]
        wrapped_sql = "  " + indent_sql(
            ",\n".join(inner_blocks) + f"\nSELECT {p.name}.b FROM {p.name}"
        )
        parts.append(
            ProbeCtePart(
                name=f"_cov_p{len(parts)}",
                sql=wrapped_sql,
                branch_indices=p.branch_indices,
            )
        )


def _emit_query_probes(
    query: Executable[object],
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
    elif isinstance(query, WithQuery):
        nested_cte_sql, nested_parts = emit_with_and_body_probes(
            query, state, writer, ctx, render_subq
        )
        if nested_cte_sql is not None:
            _wrap_nested_with_parts(nested_cte_sql, nested_parts, parts)
        else:
            for sp in nested_parts:
                parts.append(
                    ProbeCtePart(
                        name=f"_cov_p{len(parts)}",
                        sql=sp.sql,
                        branch_indices=sp.branch_indices,
                    )
                )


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
    op_label = "UNION ALL" if stmt.op is SetOpKind.UNION_ALL else "UNION"
    left_ind, right_ind = indent_sql(left_sql), indent_sql(right_sql)
    left_exists = format_exists_probe(f"({left_ind}) AS _cov_l")
    right_exists = format_exists_probe(f"({right_ind}) AS _cov_r")
    short_circuit = (
        stmt.op is SetOpKind.UNION_ALL and stmt.limit_val is not None and not stmt.order_by_specs
    )
    right_cond = (
        render_sql_template(
            t"(SELECT count(*) FROM ({Sql(left_ind)}) AS _cov_lc) < "
            t"{Sql(writer.bind_limit_or_offset(stmt.limit_val, label='limit()'))} "
            t"AND {Sql(right_exists)}"
        )
        if short_circuit and stmt.limit_val is not None
        else right_exists
    )
    emit_decision_cte(
        state,
        parts,
        kind=SqlBranchKind.SET_OP_BRANCH,
        fragment=op_label,
        outcomes=(
            Outcome(
                name="left_non_empty",
                sql=left_exists,
                description=f"{op_label} left branch non-empty",
            ),
            Outcome(
                name="right_non_empty",
                sql=right_cond,
                description=f"{op_label} right branch non-empty",
            ),
        ),
    )
    _emit_query_probes(stmt.left, state, writer, ctx, parts, render_subq)
    if not short_circuit:
        _emit_query_probes(stmt.right, state, writer, ctx, parts, render_subq)


def _emit_intersect_probes(
    stmt: SetOp[object],
    left_sql: str,
    right_sql: str,
    state: ProbeBuilderState,
    parts: list[ProbeCtePart],
) -> None:
    op_label = "INTERSECT ALL" if stmt.op is SetOpKind.INTERSECT_ALL else "INTERSECT"
    left_ind, right_ind = indent_sql(left_sql), indent_sql(right_sql)
    emit_decision_cte(
        state,
        parts,
        kind=SqlBranchKind.SET_OP_BRANCH,
        fragment=op_label,
        outcomes=(
            Outcome(
                name="matched",
                sql=f"EXISTS (({left_ind}) INTERSECT ({right_ind}))",
                description=f"{op_label} matched",
            ),
            Outcome(
                name="left_only",
                sql=f"EXISTS (({left_ind}) EXCEPT ({right_ind}))",
                description=f"{op_label} left only",
            ),
            Outcome(
                name="right_only",
                sql=f"EXISTS (({right_ind}) EXCEPT ({left_ind}))",
                description=f"{op_label} right only",
            ),
        ),
    )


def _emit_except_probes(
    stmt: SetOp[object],
    left_sql: str,
    right_sql: str,
    state: ProbeBuilderState,
    parts: list[ProbeCtePart],
) -> None:
    is_all = stmt.op is SetOpKind.EXCEPT_ALL
    op_label = "EXCEPT ALL" if is_all else "EXCEPT"
    except_kw = "EXCEPT ALL" if is_all else "EXCEPT"
    inter_kw = "INTERSECT ALL" if is_all else "INTERSECT"
    left_ind, right_ind = indent_sql(left_sql), indent_sql(right_sql)
    emit_decision_cte(
        state,
        parts,
        kind=SqlBranchKind.SET_OP_BRANCH,
        fragment=op_label,
        outcomes=(
            Outcome(
                name="kept",
                sql=f"EXISTS (({left_ind}) {except_kw} ({right_ind}))",
                description=f"{op_label} kept",
            ),
            Outcome(
                name="excluded",
                sql=f"EXISTS (({left_ind}) {inter_kw} ({right_ind}))",
                description=f"{op_label} excluded",
            ),
        ),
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
    frag = f"WITH RECURSIVE {cte.name}"
    base_sql = render_subq(writer, cte.base, False)
    cte_ident = quote_ident(cte.name)
    base_ind = indent_sql(base_sql)
    outcomes: list[Outcome] = [
        Outcome(
            name="base_step",
            sql=format_exists_probe(f"({base_ind}) AS _cov_rb"),
            description=f"{frag} base step non-empty",
        ),
        Outcome(
            name="recursive_step",
            sql=render_sql_template(
                t"(SELECT count(*) FROM {Ident(cte.name)}) > "
                t"(SELECT count(*) FROM ({Sql(base_ind)}) AS _cov_rb2)"
            ),
            description=f"{frag} recursive step produced rows",
        ),
    ]
    if cte.cycle is not None:
        outcomes.append(
            Outcome(
                name="cycle_detected",
                sql=format_exists_probe(cte_ident, f"{quote_ident(cte.cycle.set_col)} IS TRUE"),
                description=f"{frag} cycle detected",
            )
        )
    emit_decision_cte(
        state,
        parts,
        kind=SqlBranchKind.RECURSIVE_CTE,
        fragment=frag,
        outcomes=outcomes,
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
    stmt: Executable[object],
    state: ProbeBuilderState,
    writer: SqlWriter,
    ctx: NullContext,
    render_subq: SubqRenderer,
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
