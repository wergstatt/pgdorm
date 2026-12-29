"""Sugar (`include`, `seek_after`/`seek_before`) coverage emitters."""

from pgdorm.enums import SqlBranchKind
from pgdorm.model import ExprBase, ExprNode
from pgdorm.query._ast import IncludeSpec, Select, source_alias_name
from pgdorm.query._clauses import quote_ident
from pgdorm.query._compile._compile_includes import append_target_filters
from pgdorm.query._compile._compile_select import lower_select_seek
from pgdorm.query._compile._coverage_joins import (
    ProbeCtePart,
    emit_decision_items,
    wrap_array_cte,
)
from pgdorm.query._compile._coverage_types import Outcome, ProbeBuilderState
from pgdorm.query._compile._sql_fmt import format_exists_probe
from pgdorm.query._compile._writer import SqlWriter


def _include_exists_sql(inc: IncludeSpec, parent_alias: str, writer: SqlWriter) -> str:
    with writer.scope(qualify_cols=True):
        child_sql = writer.format_table_ref(inc.target)
        p_alias = inc.parent_alias or parent_alias
        c_alias = source_alias_name(inc.target)
        if inc.through is not None:
            th_sql = writer.format_table_ref(inc.through)
            th_alias = source_alias_name(inc.through)
            p_parts: list[str | ExprBase | ExprNode] = [
                f"{quote_ident(th_alias)}.{quote_ident(tc)} = "
                f"{quote_ident(p_alias)}.{quote_ident(pc)}"
                for pc, tc in zip(inc.parent_cols, inc.through_parent_cols, strict=True)
            ]
            c_cond = writer.render_conjunction(
                [
                    f"{quote_ident(c_alias)}.{quote_ident(cc)} = "
                    f"{quote_ident(th_alias)}.{quote_ident(tc)}"
                    for tc, cc in zip(inc.through_child_cols, inc.through_target_cols, strict=True)
                ]
            )
            append_target_filters(inc.target, inc.where_expr, p_parts, unfiltered=writer.unfiltered)
            where_sql = writer.render_conjunction(p_parts) or "true"
            q_from = f"{th_sql} JOIN {child_sql} ON {c_cond or 'true'}"
            return format_exists_probe(q_from, where_sql)
        conds: list[str | ExprBase | ExprNode]
        if inc.on_expr is not None:
            conds = [inc.on_expr]
        else:
            conds = [
                f"{quote_ident(c_alias)}.{quote_ident(cc)} = "
                f"{quote_ident(p_alias)}.{quote_ident(pc)}"
                for pc, cc in zip(inc.parent_cols, inc.child_cols, strict=True)
            ]
        append_target_filters(inc.target, inc.where_expr, conds, unfiltered=writer.unfiltered)
        return format_exists_probe(child_sql, writer.render_conjunction(conds) or "true")


def _extend_from_for_child_include(
    base_from: str, inc: IncludeSpec, parent_alias: str, writer: SqlWriter
) -> str:
    with writer.scope(qualify_cols=True):
        child_sql = writer.format_table_ref(inc.target)
        p_alias = inc.parent_alias or parent_alias
        c_alias = source_alias_name(inc.target)
        if inc.through is not None:
            th_sql = writer.format_table_ref(inc.through)
            th_alias = source_alias_name(inc.through)
            p_cond = (
                writer.render_conjunction(
                    [
                        f"{quote_ident(th_alias)}.{quote_ident(tc)} = "
                        f"{quote_ident(p_alias)}.{quote_ident(pc)}"
                        for pc, tc in zip(inc.parent_cols, inc.through_parent_cols, strict=True)
                    ]
                )
                or "true"
            )
            c_conds: list[str | ExprBase | ExprNode] = [
                f"{quote_ident(c_alias)}.{quote_ident(cc)} = "
                f"{quote_ident(th_alias)}.{quote_ident(tc)}"
                for tc, cc in zip(inc.through_child_cols, inc.through_target_cols, strict=True)
            ]
            append_target_filters(inc.target, inc.where_expr, c_conds, unfiltered=writer.unfiltered)
            return (
                f"{base_from}\nJOIN {th_sql} ON {p_cond}\n"
                f"JOIN {child_sql} ON {writer.render_conjunction(c_conds) or 'true'}"
            )
        conds: list[str | ExprBase | ExprNode]
        if inc.on_expr is not None:
            conds = [inc.on_expr]
        else:
            conds = [
                f"{quote_ident(c_alias)}.{quote_ident(cc)} = "
                f"{quote_ident(p_alias)}.{quote_ident(pc)}"
                for pc, cc in zip(inc.parent_cols, inc.child_cols, strict=True)
            ]
        append_target_filters(inc.target, inc.where_expr, conds, unfiltered=writer.unfiltered)
        return f"{base_from}\nJOIN {child_sql} ON {writer.render_conjunction(conds) or 'true'}"


def _emit_include_probe(
    inc: IncludeSpec,
    parent_alias: str,
    state: ProbeBuilderState,
    writer: SqlWriter,
    base_from: str,
    parts: list[ProbeCtePart],
    *,
    path: str = "",
) -> None:
    cur_path = f"{path}.{inc.alias}" if path else inc.alias
    frag = f"include({cur_path})"
    ex_sql = _include_exists_sql(inc, parent_alias, writer)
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
    if inc.children:
        child_from = _extend_from_for_child_include(base_from, inc, parent_alias, writer)
        child_parent = source_alias_name(inc.target)
        for child in inc.children:
            _emit_include_probe(
                child, child_parent, state, writer, child_from, parts, path=cur_path
            )


def emit_sugar_probes(
    stmt: Select[object],
    state: ProbeBuilderState,
    writer: SqlWriter,
    base_from: str,
    parts: list[ProbeCtePart],
) -> None:
    """Emit probes for `include` and `seek_after`/`seek_before`."""
    root_alias = source_alias_name(stmt.source) if stmt.source else ""
    for inc in stmt.includes:
        _emit_include_probe(inc, root_alias, state, writer, base_from, parts)
    if stmt.seek_spec is not None and stmt.order_by_specs:
        frag = "seek_before" if stmt.seek_spec.before else "seek_after"
        seek_sql = writer.render_expr(lower_select_seek(stmt))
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
