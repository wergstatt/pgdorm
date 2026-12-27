"""Sugar (`include`, `seek_after`/`seek_before`, `semi_join`/`anti_join`) coverage emitters."""

from pgdorm.enums import SqlBranchKind
from pgdorm.query._ast import IncludeSpec, Select, SemiAntiJoinSpec, source_alias_name
from pgdorm.query._compile._coverage_expr import ProbeItem
from pgdorm.query._compile._coverage_joins import ProbeCtePart, wrap_array_cte
from pgdorm.query._compile._coverage_types import ProbeBuilderState
from pgdorm.query._compile._ddl_validate import quote_ident
from pgdorm.query._compile._writer import SqlWriter


def _include_exists_sql(stmt: Select[object], inc: IncludeSpec, writer: SqlWriter) -> str:
    child_sql = writer.format_table_ref(inc.target)
    p_alias = inc.parent_alias or (source_alias_name(stmt.source) if stmt.source else "")
    c_alias = source_alias_name(inc.target)
    if inc.through is not None:
        th_sql = writer.format_table_ref(inc.through)
        th_alias = source_alias_name(inc.through)
        p_cond = " AND ".join(
            f"{quote_ident(th_alias)}.{quote_ident(tc)} = {quote_ident(p_alias)}.{quote_ident(pc)}"
            for pc, tc in zip(inc.parent_cols, inc.through_parent_cols, strict=True)
        )
        c_cond = " AND ".join(
            f"{quote_ident(c_alias)}.{quote_ident(cc)} = {quote_ident(th_alias)}.{quote_ident(tc)}"
            for tc, cc in zip(inc.through_child_cols, inc.through_target_cols, strict=True)
        )
        w_parts = [p_cond] if p_cond else []
        if inc.where_expr is not None:
            w_parts.append(writer.render_expr(inc.where_expr))
        where_sql = " AND ".join(w_parts) or "true"
        q_from = f"{th_sql} JOIN {child_sql} ON {c_cond or 'true'}"
        return f"EXISTS (SELECT 1 FROM {q_from} WHERE {where_sql})"  # noqa: S608
    conds = [
        f"{quote_ident(c_alias)}.{quote_ident(cc)} = {quote_ident(p_alias)}.{quote_ident(pc)}"
        for pc, cc in zip(inc.parent_cols, inc.child_cols, strict=True)
    ]
    if inc.where_expr is not None:
        conds.append(writer.render_expr(inc.where_expr))
    return f"EXISTS (SELECT 1 FROM {child_sql} WHERE {' AND '.join(conds) or 'true'})"  # noqa: S608


def _emit_include_probe(
    stmt: Select[object],
    inc: IncludeSpec,
    state: ProbeBuilderState,
    writer: SqlWriter,
    base_from: str,
    parts: list[ProbeCtePart],
) -> None:
    did = state.next_decision_id()
    frag = f"include({inc.alias})"
    bh = state.add_branch(
        kind=SqlBranchKind.INCLUDE_CHILDREN.value,
        outcome="has_children",
        sql_fragment=frag,
        description=f"{frag} has children",
        decision_id=did,
    )
    bn = state.add_branch(
        kind=SqlBranchKind.INCLUDE_CHILDREN.value,
        outcome="empty",
        sql_fragment=frag,
        description=f"{frag} has no children",
        decision_id=did,
    )
    ex_sql = _include_exists_sql(stmt, inc, writer)
    parts.append(
        wrap_array_cte(
            len(parts),
            [ProbeItem(bh.index, ex_sql), ProbeItem(bn.index, f"NOT ({ex_sql})")],
            base_from,
        )
    )


def _emit_semi_anti_probe(
    sa: SemiAntiJoinSpec,
    state: ProbeBuilderState,
    writer: SqlWriter,
    base_from: str,
    parts: list[ProbeCtePart],
) -> None:
    did = state.next_decision_id()
    t_alias = source_alias_name(sa.target)
    frag = f"{'NOT ' if sa.negated else ''}EXISTS ({t_alias})"
    bt = state.add_branch(
        kind=SqlBranchKind.WHERE_PREDICATE.value,
        outcome="true",
        sql_fragment=frag,
        description=f"{frag} is TRUE",
        decision_id=did,
    )
    bf = state.add_branch(
        kind=SqlBranchKind.WHERE_PREDICATE.value,
        outcome="false",
        sql_fragment=frag,
        description=f"{frag} is FALSE",
        decision_id=did,
    )
    t_sql = writer.format_table_ref(sa.target)
    conds: list[str] = []
    if sa.resolved_pair is not None:
        rp = sa.resolved_pair
        la, ra = quote_ident(rp.left_alias), quote_ident(rp.right_alias)
        conds.extend(
            f"{la}.{quote_ident(lc)} = {ra}.{quote_ident(rc)}"
            for lc, rc in zip(rp.left_cols, rp.right_cols, strict=True)
        )
    if sa.on_expr is not None:
        conds.append(writer.render_expr(sa.on_expr))
    if sa.where_expr is not None:
        conds.append(writer.render_expr(sa.where_expr))
    w_part = f" WHERE {' AND '.join(conds)}" if conds else ""
    ex_sql = f"{'NOT ' if sa.negated else ''}EXISTS (SELECT 1 FROM {t_sql}{w_part})"  # noqa: S608
    parts.append(
        wrap_array_cte(
            len(parts),
            [
                ProbeItem(bt.index, f"({ex_sql}) IS TRUE"),
                ProbeItem(bf.index, f"({ex_sql}) IS FALSE"),
            ],
            base_from,
        )
    )


def emit_sugar_probes(
    stmt: Select[object],
    state: ProbeBuilderState,
    writer: SqlWriter,
    base_from: str,
    parts: list[ProbeCtePart],
) -> None:
    """Emit probes for `include`, `seek_after`/`seek_before`, and semi/anti joins."""
    for inc in stmt.includes:
        _emit_include_probe(stmt, inc, state, writer, base_from, parts)
    if stmt.seek_spec is not None and stmt.order_by_specs:
        did = state.next_decision_id()
        frag = "seek_before" if stmt.seek_spec.before else "seek_after"
        ba = state.add_branch(
            kind=SqlBranchKind.SEEK_CURSOR.value,
            outcome="after_cursor",
            sql_fragment=frag,
            description=f"{frag} matched",
            decision_id=did,
        )
        bb = state.add_branch(
            kind=SqlBranchKind.SEEK_CURSOR.value,
            outcome="before_or_at_cursor",
            sql_fragment=frag,
            description=f"{frag} skipped",
            decision_id=did,
        )
        col_sql = writer.render_expr(stmt.order_by_specs[0].expr)
        val_ph = writer.bind_value(stmt.seek_spec.values[0], None)
        op = "<" if stmt.seek_spec.before else ">"
        parts.append(
            wrap_array_cte(
                len(parts),
                [
                    ProbeItem(ba.index, f"({col_sql} {op} {val_ph}) IS TRUE"),
                    ProbeItem(bb.index, f"({col_sql} {op} {val_ph}) IS NOT TRUE"),
                ],
                base_from,
            )
        )
    for sa in stmt.semi_anti_joins:
        _emit_semi_anti_probe(sa, state, writer, base_from, parts)


__all__ = ["emit_sugar_probes"]
