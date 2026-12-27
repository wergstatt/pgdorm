"""`UPDATE`, `DELETE`, `INSERT`, and `ON CONFLICT` SQL coverage probe emitters."""

from pgdorm.enums import SqlBranchKind
from pgdorm.model import (
    BoolCombineNode,
    CaseNode,
    ColNode,
    CompareNode,
    ExcludedNode,
    ExprBase,
    ExprNode,
    FuncNode,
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
    Update,
)
from pgdorm.query._compile._coverage_expr import (
    ExprExtractEnv,
    ProbeItem,
    _as_node,
    extract_predicate_branches,
    extract_value_expr_branches,
)
from pgdorm.query._compile._coverage_expr_walk import (
    SubqRenderer,
    assignment_subs,
    share_writer,
    substitute_col_exprs,
)
from pgdorm.query._compile._coverage_joins import (
    ProbeCtePart,
    render_from_source,
    wrap_array_cte,
)
from pgdorm.query._compile._coverage_nullability import NullContext
from pgdorm.query._compile._coverage_types import ProbeBuilderState
from pgdorm.query._compile._ddl_validate import quote_ident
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
    did = state.next_decision_id()
    frag = f"{verb} {table.__pg_table__}"
    kind = SqlBranchKind.OPTIMISTIC_LOCK.value if optimistic else SqlBranchKind.DML_MATCH.value
    ok_out, zero_out = ("matched", "conflict") if optimistic else ("non_zero_rows", "zero_rows")
    for outcome, desc in ((ok_out, f"{frag} {ok_out}"), (zero_out, f"{frag} {zero_out}")):
        state.add_branch(
            kind=kind,
            outcome=outcome,
            sql_fragment=frag,
            description=desc,
            decision_id=did,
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
            if (node := _as_node(val)) is not None:
                extract_value_expr_branches(node, env=env, guard_sql=where_guard)
    for ret_item in returning_items:
        node = _as_node(ret_item)
        if node is not None and not isinstance(node, ColNode):
            eff = substitute_col_exprs(node, subs) if subs else node
            extract_value_expr_branches(eff, env=env, guard_sql=where_guard)


def emit_update_delete_probes(
    stmt: Update[object] | Delete[object],
    returning_items: tuple[object, ...],
    state: ProbeBuilderState,
    writer: SqlWriter,
    ctx: NullContext,
    parts: list[ProbeCtePart],
) -> None:
    """Emit DML_MATCH/OPTIMISTIC_LOCK + WHERE + SET + post-mutation RETURNING probes."""
    verb = "UPDATE" if isinstance(stmt, Update) else "DELETE"
    optimistic = _is_optimistic_lock_dml(stmt)
    _add_dml_outcome_branches(state, verb, stmt.table, optimistic=optimistic)
    if optimistic or state.shortcut_dml:
        return
    extra_sources = stmt.from_sources if isinstance(stmt, Update) else stmt.using_sources
    w = share_writer(writer, qualify=bool(extra_sources))
    cte_nn = {
        s.name: ctx.not_null_cols.get(f"cte:{s.name}", frozenset())
        for s in extra_sources
        if isinstance(s, (Cte, RecursiveCte, CteRef))
    }
    dml_ctx = ctx.with_overrides(
        default_table=str(stmt.table.__pg_table__), extra_not_null=cte_nn or None
    )
    from_parts = [
        w.format_table_ref(stmt.table),
        *(render_from_source(w, s) for s in extra_sources),
    ]
    from_sql = "\n  CROSS JOIN ".join(from_parts)

    items: list[ProbeItem] = []
    env = ExprExtractEnv(state=state, writer=w, ctx=dml_ctx, items=items)
    where_guard: str | None = None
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
        where_guard = f"({w.render_expr(w_node)}) IS TRUE"

    _emit_dml_set_and_returning(stmt, returning_items, env, where_guard)
    if items:
        parts.append(wrap_array_cte(len(parts), items, from_sql))


def _values_source_cte_sql(
    rows: tuple[object, ...],
    col_names: tuple[str, ...],
    cols_map: dict[str, object],
    writer: SqlWriter,
) -> str:
    row_tuples: list[str] = []
    for ord_idx, row in enumerate(rows, start=1):
        cells: list[str] = []
        for n in col_names:
            val = getattr(row, n, None)
            if isinstance(val, (ExprBase, ExprNode)):
                cells.append(writer.render_expr(val))
            else:
                raw_t = str(getattr(cols_map[n], "pg_type", "text")).removeprefix("custom:")
                ph = writer.bind_value(val, raw_t)
                cells.append(f"{ph}::{raw_t}")
        cells.append(str(ord_idx))
        row_tuples.append("(" + ", ".join(cells) + ")")
    u_defs = ", ".join([*(quote_ident(c) for c in col_names), "_cov_ord"])
    vals_sql = ",\n    ".join(row_tuples)
    return f"  SELECT *\n  FROM (VALUES\n    {vals_sql}\n  ) AS u({u_defs})"  # noqa: S608


def _insert_source_cte_sql(
    stmt: Insert[object] | InsertMany[object] | InsertFromSelect[object],
    writer: SqlWriter,
    render_subq: SubqRenderer,
) -> tuple[str, tuple[str, ...]]:
    cols_map = getattr(stmt.table, "__pg_columns__", {})
    if isinstance(stmt, InsertFromSelect) and stmt.from_select_query is not None:
        sub_sql = render_subq(writer, stmt.from_select_query, False)
        col_names = stmt.from_select_cols
        cols_def = ", ".join(quote_ident(c) for c in col_names)
        return (
            f"  SELECT _ifs.*, row_number() OVER () AS _cov_ord\n"  # noqa: S608
            f"  FROM ({indent_sql(sub_sql)}) AS _ifs({cols_def})",
            col_names,
        )
    rows = (
        stmt.rows
        if isinstance(stmt, InsertMany)
        else ((stmt.row_value,) if stmt.row_value is not None else ())
    )
    if not rows:
        return "  SELECT 1 AS _cov_ord WHERE false", ()
    col_names = tuple(
        name
        for name, col in cols_map.items()
        if not (
            getattr(col, "primary_key", False)
            and getattr(col, "identity", False)
            and getattr(rows[0], name, None) is None
        )
        and getattr(col, "generated", None) is None
    )
    if any(isinstance(getattr(r, n, None), (ExprBase, ExprNode)) for r in rows for n in col_names):
        return _values_source_cte_sql(rows, col_names, cols_map, writer), col_names
    arr_phs: list[str] = []
    for n in col_names:
        raw_t = str(cols_map[n].pg_type).removeprefix("custom:")
        arr_t = raw_t if raw_t.endswith("[]") else f"{raw_t}[]"
        ph = writer.bind_value([getattr(r, n, None) for r in rows], arr_t)
        arr_phs.append(f"{ph}::{arr_t}")
    u_cols = ", ".join(f"u.{quote_ident(c)}" for c in col_names)
    u_defs = ", ".join([*(quote_ident(c) for c in col_names), "_cov_ord"])
    sql = (
        f"  SELECT {u_cols}, u._cov_ord\n"  # noqa: S608
        f"  FROM unnest({', '.join(arr_phs)}) WITH ORDINALITY AS u({u_defs})"
    )
    return sql, col_names


def _has_nulls_not_distinct(table: type[Table], target: tuple[str, ...]) -> bool:
    for uq in getattr(table, "__pg_resolved_uniques__", ()):
        if tuple(getattr(uq, "columns", ())) == target and getattr(uq, "nulls_not_distinct", False):
            return True
    for ix in getattr(table, "__pg_resolved_indexes__", ()):
        if (
            getattr(ix, "unique", False)
            and tuple(getattr(ix, "columns", ())) == target
            and getattr(ix, "nulls_not_distinct", False)
        ):
            return True
    return False


def _target_conflict_cols(
    table: type[Table], explicit_targets: tuple[str, ...]
) -> list[tuple[tuple[str, ...], bool]]:
    if explicit_targets:
        return [(explicit_targets, _has_nulls_not_distinct(table, explicit_targets))]
    sets: list[tuple[tuple[str, ...], bool]] = []
    pk: tuple[str, ...] = tuple(getattr(table, "__pg_pk_order__", ()))
    if pk:
        sets.append((pk, False))
    for name, col in getattr(table, "__pg_columns__", {}).items():
        if getattr(col, "unique", False) and (name,) != pk:
            sets.append(((name,), False))
    for uq in getattr(table, "__pg_resolved_uniques__", ()):
        if ucols := tuple(getattr(uq, "columns", ())):
            sets.append((ucols, bool(getattr(uq, "nulls_not_distinct", False))))
    return sets


def _rewrite_excluded_to_s(node: ExprNode) -> ExprNode:
    if isinstance(node, ExcludedNode):
        return ColNode(table="s", name=node.name, pg_type=node.pg_type)
    if isinstance(node, CompareNode):
        return CompareNode(
            op=node.op,
            left=_rewrite_excluded_to_s(node.left),
            right=_rewrite_excluded_to_s(node.right),
        )
    if isinstance(node, BoolCombineNode):
        return BoolCombineNode(
            op=node.op, items=tuple(_rewrite_excluded_to_s(i) for i in node.items)
        )
    if isinstance(node, CaseNode):
        return CaseNode(
            whens=tuple(
                (_rewrite_excluded_to_s(c), _rewrite_excluded_to_s(r)) for c, r in node.whens
            ),
            else_expr=_rewrite_excluded_to_s(node.else_expr) if node.else_expr else None,
        )
    if isinstance(node, FuncNode):
        return FuncNode(name=node.name, args=tuple(_rewrite_excluded_to_s(a) for a in node.args))
    return node


def _catalog_nnd_expr(t_ref: str, cset: tuple[str, ...]) -> str:
    reg_lit = "'" + t_ref.replace("'", "''") + "'::regclass"
    col_lits = ", ".join("'" + c.replace("'", "''") + "'" for c in cset)
    return (
        f"EXISTS (SELECT 1 FROM pg_catalog.pg_index _ci "  # noqa: S608
        f"WHERE _ci.indrelid = {reg_lit} AND _ci.indisunique AND _ci.indnullsnotdistinct "
        f"AND ARRAY(SELECT _ca.attname::text "
        f"FROM unnest(_ci.indkey[0:_ci.indnkeyatts - 1]) WITH ORDINALITY AS _k(_attnum, _ord) "
        f"JOIN pg_catalog.pg_attribute _ca "
        f"ON _ca.attrelid = _ci.indrelid AND _ca.attnum = _k._attnum "
        f"ORDER BY _k._ord) = ARRAY[{col_lits}]::text[])"
    )


def _has_nullable_col(table: type[Table], cset: tuple[str, ...]) -> bool:
    cols_map = getattr(table, "__pg_columns__", {})
    return any(getattr(cols_map.get(c), "nullable", True) for c in cset)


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
            exist_exprs.append(f"EXISTS (SELECT 1 FROM {t_ref} AS _t{idx} WHERE {nnd_join})")  # noqa: S608
            dup_exprs.append(f"({rn_expr})")
        elif _has_nullable_col(table, cset):
            cat_nnd = _catalog_nnd_expr(t_ref, cset)
            nn_guard = " AND ".join(f"s.{quote_ident(c)} IS NOT NULL" for c in cset)
            cond = f"(CASE WHEN {cat_nnd} THEN ({nnd_join}) ELSE ({eq_join}) END)"
            exist_exprs.append(f"EXISTS (SELECT 1 FROM {t_ref} AS _t{idx} WHERE {cond})")  # noqa: S608
            dup_exprs.append(f"((({cat_nnd}) OR ({nn_guard})) AND {rn_expr})")
        else:
            exist_exprs.append(f"EXISTS (SELECT 1 FROM {t_ref} AS _t{idx} WHERE {eq_join})")  # noqa: S608
            dup_exprs.append(f"({rn_expr})")
    return dup_exprs, exist_exprs


def _emit_on_conflict_part(
    stmt: Insert[object] | InsertMany[object] | InsertFromSelect[object],
    src_cols: tuple[str, ...],
    state: ProbeBuilderState,
    writer: SqlWriter,
    ins_ctx: NullContext,
    parts: list[ProbeCtePart],
) -> None:
    oc = stmt.on_conflict
    if oc is None:
        return
    valid_sets = [
        (cs, nnd)
        for cs, nnd in _target_conflict_cols(stmt.table, oc.target_cols)
        if all(c in src_cols for c in cs)
    ]
    if not valid_sets:
        return
    t_ref = writer.format_table_ref(stmt.table)
    t_ident = quote_ident(str(stmt.table.__pg_table__))
    dup_exprs, exist_exprs = _build_conflict_checks(stmt.table, t_ref, valid_sets)
    parts.append(
        ProbeCtePart(
            name="_cov_mdup_0",
            sql=f"  SELECT s.*, ({' OR '.join(dup_exprs)}) AS _cov_dup\n  FROM _cov_msrc_0 AS s",  # noqa: S608
            branch_indices=[],
        )
    )
    first_set, first_nnd = valid_sets[0]
    lj_op = "IS NOT DISTINCT FROM" if first_nnd else "="
    lj_on = " AND ".join(
        f"{t_ident}.{quote_ident(c)} {lj_op} s.{quote_ident(c)}" for c in first_set
    )
    conflict_cond = f"(({' OR '.join(exist_exprs)}) OR (s._cov_dup) IS TRUE)"
    from_sql = f"_cov_mdup_0 AS s\n  LEFT JOIN {t_ref} AS {t_ident} ON {lj_on}"

    did = state.next_decision_id()
    frag = f"ON CONFLICT ({', '.join(oc.target_cols)})" if oc.target_cols else "ON CONFLICT"
    items: list[ProbeItem] = []
    kind_val = SqlBranchKind.ON_CONFLICT_OUTCOME.value
    b_ins = state.add_branch(
        kind=kind_val,
        outcome="inserted",
        sql_fragment=frag,
        description=f"{frag} inserted",
        decision_id=did,
    )
    items.append(ProbeItem(b_ins.index, f"NOT ({conflict_cond})"))
    if oc.kind == "update" and oc.update_where is not None:
        w = share_writer(writer, qualify=True)
        upd_w_sql = w.render_expr(_rewrite_excluded_to_s(oc.update_where.node))
        b_upd = state.add_branch(
            kind=kind_val,
            outcome="conflict_updated",
            sql_fragment=frag,
            description=f"{frag} conflict updated",
            decision_id=did,
        )
        b_skip = state.add_branch(
            kind=kind_val,
            outcome="conflict_skipped",
            sql_fragment=frag,
            description=f"{frag} conflict skipped",
            decision_id=did,
        )
        set_guard = f"({conflict_cond} AND ({upd_w_sql}) IS TRUE)"
        items.append(ProbeItem(b_upd.index, set_guard))
        items.append(ProbeItem(b_skip.index, f"({conflict_cond} AND ({upd_w_sql}) IS NOT TRUE)"))
        env = ExprExtractEnv(state=state, writer=w, ctx=ins_ctx, items=items)
        for _, val in oc.update_assignments:
            if (node := _as_node(val)) is not None:
                extract_value_expr_branches(
                    _rewrite_excluded_to_s(node), env=env, guard_sql=set_guard
                )
    else:
        b_conf = state.add_branch(
            kind=kind_val,
            outcome="conflicted",
            sql_fragment=frag,
            description=f"{frag} conflicted",
            decision_id=did,
        )
        items.append(ProbeItem(b_conf.index, conflict_cond))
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
    """Emit ON CONFLICT (with intra-batch dedup + DO UPDATE WHERE) and RETURNING probes."""
    if stmt.on_conflict is None and not returning_items:
        return
    src_sql, src_cols = _insert_source_cte_sql(stmt, writer, render_subq)
    parts.append(ProbeCtePart(name="_cov_msrc_0", sql=src_sql, branch_indices=[]))
    tbl_name = str(stmt.table.__pg_table__)
    ins_ctx = ctx.with_overrides(default_table=tbl_name, excluded_table=tbl_name)
    _emit_on_conflict_part(stmt, src_cols, state, writer, ins_ctx, parts)

    if returning_items:
        ret_items: list[ProbeItem] = []
        w_ret = share_writer(writer, qualify=False, alias_remap={tbl_name: "s"})
        env = ExprExtractEnv(state=state, writer=w_ret, ctx=ins_ctx, items=ret_items)
        for item in returning_items:
            if (node := _as_node(item)) is not None:
                extract_value_expr_branches(node, env=env)
        if ret_items:
            parts.append(wrap_array_cte(len(parts), ret_items, "_cov_msrc_0 AS s"))


__all__ = [
    "emit_insert_probes",
    "emit_update_delete_probes",
]
