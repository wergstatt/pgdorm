"""Sugar (`include`, `seek_after`/`seek_before`) coverage emitters."""

from pgdorm.enums import SqlBranchKind
from pgdorm.model import ExprBase
from pgdorm.query._ast import IncludeSpec, Select, source_alias_name
from pgdorm.query._clauses import quote_ident
from pgdorm.query._compile._compile_select import render_seek_predicate
from pgdorm.query._compile._coverage_joins import (
    ProbeCtePart,
    emit_decision_items,
    wrap_array_cte,
)
from pgdorm.query._compile._coverage_types import Outcome, ProbeBuilderState
from pgdorm.query._compile._sql_fmt import format_exists_probe
from pgdorm.query._compile._writer import SqlWriter


def _include_exists_sql(stmt: Select[object], inc: IncludeSpec, writer: SqlWriter) -> str:
    child_sql = writer.format_table_ref(inc.target)
    p_alias = inc.parent_alias or (source_alias_name(stmt.source) if stmt.source else "")
    c_alias = source_alias_name(inc.target)
    if inc.through is not None:
        th_sql = writer.format_table_ref(inc.through)
        th_alias = source_alias_name(inc.through)
        p_parts: list[str | ExprBase] = [
            f"{quote_ident(th_alias)}.{quote_ident(tc)} = {quote_ident(p_alias)}.{quote_ident(pc)}"
            for pc, tc in zip(inc.parent_cols, inc.through_parent_cols, strict=True)
        ]
        c_cond = writer.render_conjunction(
            [
                f"{quote_ident(c_alias)}.{quote_ident(cc)} = "
                f"{quote_ident(th_alias)}.{quote_ident(tc)}"
                for tc, cc in zip(inc.through_child_cols, inc.through_target_cols, strict=True)
            ]
        )
        if inc.where_expr is not None:
            p_parts.append(inc.where_expr)
        where_sql = writer.render_conjunction(p_parts) or "true"
        q_from = f"{th_sql} JOIN {child_sql} ON {c_cond or 'true'}"
        return format_exists_probe(q_from, where_sql)
    conds: list[str | ExprBase] = [
        f"{quote_ident(c_alias)}.{quote_ident(cc)} = {quote_ident(p_alias)}.{quote_ident(pc)}"
        for pc, cc in zip(inc.parent_cols, inc.child_cols, strict=True)
    ]
    if inc.where_expr is not None:
        conds.append(inc.where_expr)
    return format_exists_probe(child_sql, writer.render_conjunction(conds) or "true")


def _emit_include_probe(
    stmt: Select[object],
    inc: IncludeSpec,
    state: ProbeBuilderState,
    writer: SqlWriter,
    base_from: str,
    parts: list[ProbeCtePart],
) -> None:
    frag = f"include({inc.alias})"
    ex_sql = _include_exists_sql(stmt, inc, writer)
    items = emit_decision_items(
        state,
        kind=SqlBranchKind.INCLUDE_CHILDREN,
        fragment=frag,
        outcomes=(
            Outcome(name="has_children", sql=ex_sql, description=f"{frag} has children"),
            Outcome(name="empty", sql=f"NOT ({ex_sql})", description=f"{frag} has no children"),
        ),
    )
    parts.append(wrap_array_cte(len(parts), items, base_from))


def emit_sugar_probes(
    stmt: Select[object],
    state: ProbeBuilderState,
    writer: SqlWriter,
    base_from: str,
    parts: list[ProbeCtePart],
) -> None:
    """Emit probes for `include` and `seek_after`/`seek_before`."""
    for inc in stmt.includes:
        _emit_include_probe(stmt, inc, state, writer, base_from, parts)
    if stmt.seek_spec is not None and stmt.order_by_specs:
        frag = "seek_before" if stmt.seek_spec.before else "seek_after"
        seek_sql = render_seek_predicate(writer, stmt)
        items = emit_decision_items(
            state,
            kind=SqlBranchKind.SEEK_CURSOR,
            fragment=frag,
            outcomes=(
                Outcome(
                    name="after_cursor",
                    sql=f"({seek_sql}) IS TRUE",
                    description=f"{frag} matched",
                ),
                Outcome(
                    name="before_or_at_cursor",
                    sql=f"({seek_sql}) IS NOT TRUE",
                    description=f"{frag} skipped",
                ),
            ),
        )
        parts.append(wrap_array_cte(len(parts), items, base_from))
