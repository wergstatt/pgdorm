"""`SELECT DISTINCT` + `.include(...)` lateral JSONB lowering for `JsonMode.SERVER`."""

from collections.abc import Callable, Sequence
from dataclasses import replace

from pgdorm.model import AliasedExpr, ColBase, ExprBase, TableInfo
from pgdorm.query._ast import IncludeSpec, Select, source_alias_name, unwrap_table_cls
from pgdorm.query._clauses import NestedIncludeSlot
from pgdorm.query._compile._compile_includes import (
    _append_target_filters,
    _equi_include_from_and_keys,
    _temporal_from_ref,
)
from pgdorm.query._compile._compile_json_obj import render_include_item_json
from pgdorm.query._compile._ddl_validate import quote_ident
from pgdorm.query._compile._sql_fmt import format_cte_block
from pgdorm.query._compile._writer import SqlWriter, indent_sql


def _render_distinct_lateral_sub(
    writer: SqlWriter,
    item_sql: str,
    from_sql: str,
    where_line: str,
    order_s: str,
    *,
    limit: int | None,
) -> str:
    if limit is not None:
        lim_ph = writer.bind_value(limit, "int8")
        ord_line = f"\nORDER BY {order_s}" if order_s else ""
        inner = (
            f"SELECT ({item_sql})::jsonb AS _item\n"
            f"FROM {from_sql}{where_line}{ord_line}\n"
            f"LIMIT {lim_ph}"
        )
        return (
            "SELECT coalesce(jsonb_agg(_sub._item), '[]'::jsonb) AS items\n"
            f"FROM (\n{indent_sql(inner)}\n) AS _sub"
        )
    agg_ord = f" ORDER BY {order_s}" if order_s else ""
    return (
        f"SELECT coalesce(jsonb_agg(({item_sql})::jsonb{agg_ord}), '[]'::jsonb) AS items\n"
        f"FROM {from_sql}{where_line}"
    )


def _render_distinct_lateral_item(
    writer: SqlWriter,
    sel: Select[object],
    inc: IncludeSpec,
    slot: NestedIncludeSlot,
    child_alias: str,
    *,
    unfiltered: bool,
    include_secrets: bool,
) -> str:
    target_alias = source_alias_name(inc.target)
    target_tbl = unwrap_table_cls(inc.target)
    item_sql = render_include_item_json(
        target_tbl, target_alias, slot.elem_cls, slot.col_names, include_secrets=include_secrets
    )
    root_alias = source_alias_name(sel.source) if sel.source else ""
    wheres: list[str] = []
    if inc.on_expr is not None:
        from_sql = _temporal_from_ref(writer, inc.target, target_alias)
        wheres.append(writer.render_expr(inc.on_expr))
    else:
        from_sql, key_cols = _equi_include_from_and_keys(writer, inc, target_alias)
        p_alias = quote_ident(inc.parent_alias or root_alias)
        for pc, kc in zip(inc.parent_cols, key_cols, strict=True):
            wheres.append(f"{kc} = {p_alias}.{quote_ident(pc)}")
    _append_target_filters(writer, inc.target, inc.where_expr, wheres, unfiltered=unfiltered)
    where_line = f"\nWHERE {' AND '.join(wheres)}" if wheres else ""
    order_s = ", ".join(writer.write_order_spec(o) for o in inc.order_by) if inc.order_by else ""
    sub = _render_distinct_lateral_sub(
        writer, item_sql, from_sql, where_line, order_s, limit=inc.limit
    )
    return f"CROSS JOIN LATERAL (\n{indent_sql(sub)}\n) AS {quote_ident(child_alias)}"


def _append_distinct_tail_clauses(writer: SqlWriter, sel: Select[object], lines: list[str]) -> None:
    if sel.limit_val is None and sel.offset_val is None:
        return
    if sel.order_by_specs:
        lines.append(
            "ORDER BY " + ", ".join(writer.write_order_spec(o) for o in sel.order_by_specs)
        )
    if sel.limit_val is not None:
        lines.append(f"LIMIT {writer.bind_value(sel.limit_val, 'int8')}")
    if sel.offset_val is not None:
        lines.append(f"OFFSET {writer.bind_value(sel.offset_val, 'int8')}")


def _build_distinct_col_map(sel: Select[object]) -> dict[tuple[str, str], str]:
    col_map: dict[tuple[str, str], str] = {}
    for i, col in enumerate(sel.explicit_columns):
        if isinstance(col, ColBase):
            owner = col.table_alias
            if owner is None:
                meta = TableInfo.try_of(col.owner)
                owner = meta.table if meta is not None else ""
            col_map[(owner, col.name)] = f"_c{i}"
    return col_map


def _build_distinct_base_items(sel: Select[object]) -> tuple[object, ...]:
    return tuple(
        item.inner.alias(f"_c{i}")
        if isinstance(item, AliasedExpr)
        else (item.alias(f"_c{i}") if isinstance(item, ExprBase) else item)
        for i, item in enumerate(sel.explicit_columns)
    )


def build_distinct_lateral_cte(
    writer: SqlWriter,
    sel: Select[object],
    base_cte: str,
    emit_plain: Callable[..., str],
    slots: Sequence[tuple[IncludeSpec, NestedIncludeSlot]],
    pick_alias: Callable[[str], str],
    *,
    flags: tuple[bool, bool, bool],
) -> tuple[str, dict[str, str], dict[tuple[str, str], str]]:
    """Build `WITH _p AS MATERIALIZED (SELECT DISTINCT ... CROSS JOIN LATERAL ...)`."""
    allow_seq, unfiltered, include_secrets = flags
    col_map = _build_distinct_col_map(sel)
    base_sel = replace(
        sel,
        explicit_columns=_build_distinct_base_items(sel),
        includes=(),
        include_slots=(),
        order_by_specs=(),
        limit_val=None,
        offset_val=None,
        into_target=None,
    )
    prev_qual = writer.qualify_cols
    writer.qualify_cols = True
    try:
        lines = emit_plain(
            writer, base_sel, exists_mode=False, allow_seq=allow_seq, unfiltered=unfiltered
        ).splitlines()
        inc_expr_map: dict[str, str] = {}
        inc_cols: list[str] = []
        lat_joins: list[str] = []
        for idx, (inc, slot) in enumerate(slots):
            c_alias = pick_alias(f"_c{idx}")
            lat_joins.append(
                _render_distinct_lateral_item(
                    writer,
                    sel,
                    inc,
                    slot,
                    c_alias,
                    unfiltered=unfiltered,
                    include_secrets=include_secrets,
                )
            )
            inc_cols.append(f"{quote_ident(c_alias)}.items AS _i{idx}")
            inc_expr_map[inc.alias] = f"{base_cte}._i{idx}"
        lines[0] = f"{lines[0]}, {', '.join(inc_cols)}"
        insert_at = next(
            (i for i, ln in enumerate(lines) if ln.startswith(("WHERE ", "GROUP BY ", "HAVING "))),
            len(lines),
        )
        lines[insert_at:insert_at] = lat_joins
        _append_distinct_tail_clauses(writer, sel, lines)
        return (
            format_cte_block(base_cte, "\n".join(lines), materialized=True),
            inc_expr_map,
            col_map,
        )
    finally:
        writer.qualify_cols = prev_qual
