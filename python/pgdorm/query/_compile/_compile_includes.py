"""Temporal (`asof_join`, `knn_join`) and `Select.include(...)` SQL compilation helpers."""

import dataclasses
from collections.abc import Mapping, Sequence
from dataclasses import replace

from pgdorm.enums import AsofDirection, LateralJoinKind
from pgdorm.model import ColBase, ColNode, ExprBase, TableAlias, TypeTableAlias
from pgdorm.query._ast import (
    AnyTableLike,
    AsofJoinSpec,
    IncludeSpec,
    KnnJoinSpec,
    ResolvedJoinPair,
    lint_join_pair_indexed,
    lint_temporal_index,
    source_alias_name,
    unwrap_table_cls,
)
from pgdorm.query._clauses import NestedIncludeSlot
from pgdorm.query._compile._compile_joins import (
    default_filter_predicate,
    sti_discriminator_predicate,
)
from pgdorm.query._compile._ddl_validate import quote_ident
from pgdorm.query._compile._sql_fmt import format_cte_block
from pgdorm.query._compile._writer import SqlWriter, indent_sql

_LAT_JOIN_KW: dict[LateralJoinKind, str] = {
    LateralJoinKind.INNER: "JOIN LATERAL",
    LateralJoinKind.LEFT: "LEFT JOIN LATERAL",
    LateralJoinKind.CROSS: "CROSS JOIN LATERAL",
}


def render_asof_join(
    writer: SqlWriter,
    spec: AsofJoinSpec,
    *,
    allow_seq_scan: bool,
    unfiltered: bool,
) -> str:
    """Render `LEFT|INNER JOIN LATERAL (SELECT ... ORDER BY ... LIMIT $N) AS alias ON TRUE`."""
    lint_temporal_index(spec.target, spec.by_pairs, spec.on_at_right, allow_seq_scan=allow_seq_scan)
    tbl = unwrap_table_cls(spec.target)
    alias = source_alias_name(spec.target)
    t_cols = tbl.__pg_meta__.columns
    kw = _LAT_JOIN_KW[spec.kind]
    prev_qual = writer.qualify_cols
    writer.qualify_cols = True
    try:
        proj = ", ".join(f"{quote_ident(alias)}.{quote_ident(c)}" for c in t_cols)
        from_ref = _temporal_from_ref(writer, spec.target, alias)
        wheres = _temporal_base_wheres(writer, spec.target, spec.by_pairs, unfiltered=unfiltered)
        r_at = f"{quote_ident(alias)}.{quote_ident(spec.on_at_right.name)}"
        l_at = writer.render_expr(spec.on_at_left)
        op, order_dir, tol_op, tol_sign = _asof_direction_sql(spec.direction)
        wheres.append(f"{r_at} {op} {l_at}")
        if spec.tolerance is not None:
            tol_ph = writer.bind_value(spec.tolerance, None)
            wheres.append(f"{r_at} {tol_op} {l_at} {tol_sign} {tol_ph}")
        if spec.where_expr is not None:
            wheres.append(writer.render_expr(spec.where_expr))
        lim_ph = writer.bind_value(1, "int8")
        inner = (
            f"SELECT {proj}\n"
            f"FROM {from_ref}\n"
            f"WHERE {' AND '.join(wheres)}\n"
            f"ORDER BY {r_at} {order_dir}\n"
            f"LIMIT {lim_ph}"
        )
        return f"{kw} (\n{indent_sql(inner)}\n) AS {quote_ident(alias)} ON TRUE"
    finally:
        writer.qualify_cols = prev_qual


def render_knn_join(
    writer: SqlWriter,
    spec: KnnJoinSpec,
    *,
    allow_seq_scan: bool,
    unfiltered: bool,
) -> str:
    """Render two-way `UNION ALL` nearest-neighbor lateral join."""
    lint_temporal_index(spec.target, spec.by_pairs, spec.on_at_right, allow_seq_scan=allow_seq_scan)
    tbl = unwrap_table_cls(spec.target)
    alias = source_alias_name(spec.target)
    t_cols = tbl.__pg_meta__.columns
    kw = _LAT_JOIN_KW[spec.kind]
    prev_qual = writer.qualify_cols
    writer.qualify_cols = True
    try:
        proj = ", ".join(f"{quote_ident(alias)}.{quote_ident(c)}" for c in t_cols)
        from_ref = _temporal_from_ref(writer, spec.target, alias)
        r_at = f"{quote_ident(alias)}.{quote_ident(spec.on_at_right.name)}"
        l_at = writer.render_expr(spec.on_at_left)
        back_sql = _render_knn_arm(
            writer,
            spec,
            proj=proj,
            from_ref=from_ref,
            r_at=r_at,
            l_at=l_at,
            backward=True,
            unfiltered=unfiltered,
        )
        fwd_sql = _render_knn_arm(
            writer,
            spec,
            proj=proj,
            from_ref=from_ref,
            r_at=r_at,
            l_at=l_at,
            backward=False,
            unfiltered=unfiltered,
        )
        k_outer = writer.bind_value(spec.k, "int8")
        body = (
            f"(\n{indent_sql(back_sql)}\n)\n"
            f"UNION ALL\n"
            f"(\n{indent_sql(fwd_sql)}\n)\n"
            f"ORDER BY _pgdorm_dist ASC, {quote_ident(spec.on_at_right.name)} ASC\n"
            f"LIMIT {k_outer}"
        )
        return f"{kw} (\n{indent_sql(body)}\n) AS {quote_ident(alias)} ON TRUE"
    finally:
        writer.qualify_cols = prev_qual


def _render_knn_arm(
    writer: SqlWriter,
    spec: KnnJoinSpec,
    *,
    proj: str,
    from_ref: str,
    r_at: str,
    l_at: str,
    backward: bool,
    unfiltered: bool,
) -> str:
    wheres = _temporal_base_wheres(writer, spec.target, spec.by_pairs, unfiltered=unfiltered)
    if backward:
        wheres.append(f"{r_at} <= {l_at}")
        dist_expr = f"{l_at} - {r_at}"
        order_dir = "DESC"
        if spec.max_distance is not None:
            wheres.append(f"{r_at} >= {l_at} - {writer.bind_value(spec.max_distance, None)}")
    else:
        wheres.append(f"{r_at} > {l_at}")
        dist_expr = f"{r_at} - {l_at}"
        order_dir = "ASC"
        if spec.max_distance is not None:
            wheres.append(f"{r_at} <= {l_at} + {writer.bind_value(spec.max_distance, None)}")
    if spec.where_expr is not None:
        wheres.append(writer.render_expr(spec.where_expr))
    k_ph = writer.bind_value(spec.k, "int8")
    return (
        f"SELECT {proj}, {dist_expr} AS _pgdorm_dist\n"
        f"FROM {from_ref}\n"
        f"WHERE {' AND '.join(wheres)}\n"
        f"ORDER BY {r_at} {order_dir}\n"
        f"LIMIT {k_ph}"
    )


def _temporal_from_ref(writer: SqlWriter, target: AnyTableLike, alias: str) -> str:
    if isinstance(target, (TableAlias, TypeTableAlias)):
        return writer.format_table_ref(target)
    return f"{writer.format_table_ref(target)} AS {quote_ident(alias)}"


def _temporal_base_wheres(
    writer: SqlWriter,
    target: AnyTableLike,
    by_pairs: Sequence[tuple[ExprBase, ColBase]],
    *,
    unfiltered: bool,
) -> list[str]:
    alias = source_alias_name(target)
    wheres: list[str] = [
        f"{quote_ident(alias)}.{quote_ident(r_col.name)} = {writer.render_expr(l_expr)}"
        for l_expr, r_col in by_pairs
    ]
    sti_p = sti_discriminator_predicate(target)
    if sti_p is not None:
        wheres.append(writer.render_expr(sti_p))
    df_p = default_filter_predicate(target, unfiltered=unfiltered)
    if df_p is not None:
        wheres.append(writer.render_expr(df_p))
    return wheres


def _asof_direction_sql(direction: AsofDirection) -> tuple[str, str, str, str]:
    if direction is AsofDirection.BACKWARD:
        return ("<=", "DESC", ">=", "-")
    if direction is AsofDirection.BACKWARD_STRICT:
        return ("<", "DESC", ">=", "-")
    if direction is AsofDirection.FORWARD:
        return (">=", "ASC", "<=", "+")
    return (">", "ASC", "<=", "+")


def lint_include_specs(includes: Sequence[IncludeSpec], *, allow_seq_scan: bool) -> None:
    """Validate FK index coverage on all `Select.include(...)` specs."""
    if allow_seq_scan:
        return
    for inc in includes:
        if inc.fk_table is not None and inc.fk_cols:
            lint_join_pair_indexed(
                ResolvedJoinPair(
                    left_alias=inc.parent_alias or "",
                    left_cols=inc.parent_cols,
                    right_alias=inc.alias,
                    right_cols=inc.child_cols,
                    use_using=False,
                    fk_table=inc.fk_table,
                    fk_cols=inc.fk_cols,
                    fk_auto_index=inc.fk_auto_index,
                ),
                allow_seq_scan=False,
            )


def render_include_join_and_selects(
    writer: SqlWriter,
    inc: IncludeSpec,
    slot: NestedIncludeSlot,
    base_col_map: dict[tuple[str, str], str],
    *,
    base_cte: str = "_pgd_inc_base",
    unfiltered: bool,
) -> tuple[str, list[str]]:
    """Render one `include()` lowering (materialized CTE `= ANY(ARRAY(...))` or LATERAL)."""
    target_alias = source_alias_name(inc.target)
    inc_join_alias = f"_inc_{inc.alias}"
    prev_qual = writer.qualify_cols
    writer.qualify_cols = True
    try:
        if inc.on_expr is not None or inc.limit is not None:
            return _render_lateral_include(
                writer,
                inc,
                slot,
                base_col_map,
                inc_join_alias,
                base_cte=base_cte,
                unfiltered=unfiltered,
            )
        return _render_equi_include(
            writer,
            inc,
            slot,
            base_col_map,
            target_alias,
            inc_join_alias,
            base_cte=base_cte,
            unfiltered=unfiltered,
        )
    finally:
        writer.qualify_cols = prev_qual


def _jsonb_row_item(target_alias: str, col_name: str, col: ColBase | None) -> str:
    ref = f"{quote_ident(target_alias)}.{quote_ident(col_name)}"
    pg_t = col.pg_type if col is not None else ""
    if pg_t.startswith("numeric") and pg_t.endswith("[]"):
        return f"cast({ref} AS TEXT[])"
    return ref


def _include_uses_jsonb_items(inc: IncludeSpec, slot: NestedIncludeSlot) -> bool:
    t_cols = unwrap_table_cls(inc.target).__pg_meta__.columns
    return any(
        (col := t_cols.get(c)) is not None and col.pg_type.endswith("[]") for c in slot.col_names
    )


def _render_equi_include(
    writer: SqlWriter,
    inc: IncludeSpec,
    slot: NestedIncludeSlot,
    base_col_map: dict[tuple[str, str], str],
    target_alias: str,
    inc_join_alias: str,
    *,
    base_cte: str = "_pgd_inc_base",
    unfiltered: bool,
) -> tuple[str, list[str]]:
    order_sql = (
        " ORDER BY " + ", ".join(writer.write_order_spec(o) for o in inc.order_by)
        if inc.order_by
        else ""
    )
    use_jsonb = slot.is_jsonb_rows or _include_uses_jsonb_items(inc, slot)
    if use_jsonb:
        t_cols = unwrap_table_cls(inc.target).__pg_meta__.columns
        row_items = ", ".join(
            _jsonb_row_item(target_alias, c, t_cols.get(c)) for c in slot.col_names
        )
        agg_exprs = [f"jsonb_agg(jsonb_build_array({row_items}){order_sql}) AS items"]
        outer_cols = [f"coalesce({quote_ident(inc_join_alias)}.items, jsonb_build_array())"]
    else:
        agg_exprs = [
            f"array_agg({quote_ident(target_alias)}.{quote_ident(c)}{order_sql}) AS _a{i}"
            for i, c in enumerate(slot.col_names)
        ]
        outer_cols = [f"{quote_ident(inc_join_alias)}._a{i}" for i in range(len(slot.col_names))]
    from_sql, key_cols = _equi_include_from_and_keys(writer, inc, target_alias)
    base_keys = [base_col_map[(inc.parent_alias or "", pc)] for pc in inc.parent_cols]
    k_selects = [f"{kc} AS _k{i}" for i, kc in enumerate(key_cols)]
    sel_kw = "SELECT "
    if len(key_cols) > 1:
        lhs_tup = ", ".join(key_cols)
        rhs_cols = ", ".join(f"{base_cte}.{bc}" for bc in base_keys)
        wheres = [f"({lhs_tup}) IN (\n  {sel_kw}DISTINCT {rhs_cols}\n  FROM {base_cte}\n)"]
    else:
        wheres = [
            f"{kc} = ANY (ARRAY (\n  {sel_kw}{base_cte}.{bc}\n  FROM {base_cte}\n))"
            for kc, bc in zip(key_cols, base_keys, strict=True)
        ]
    _append_target_filters(writer, inc.target, inc.where_expr, wheres, unfiltered=unfiltered)
    sub = "\n".join(
        [
            " ".join(("SELECT", ", ".join([*k_selects, *agg_exprs]))),
            f"FROM {from_sql}",
            f"WHERE {' AND '.join(wheres)}",
            f"GROUP BY {', '.join(key_cols)}",
        ]
    )
    on_parts = [
        f"{quote_ident(inc_join_alias)}._k{i} = {base_cte}.{bc}"
        for i, bc in enumerate(base_keys)
    ]
    join_sql = (
        f"LEFT JOIN (\n{indent_sql(sub)}\n) AS {quote_ident(inc_join_alias)} "
        f"ON {' AND '.join(on_parts)}"
    )
    return join_sql, outer_cols


def _equi_include_from_and_keys(
    writer: SqlWriter, inc: IncludeSpec, target_alias: str
) -> tuple[str, list[str]]:
    if inc.through is not None:
        th_alias = source_alias_name(inc.through)
        cond = _through_join_cond(
            th_alias, inc.through_child_cols, target_alias, inc.through_target_cols
        )
        from_sql = (
            f"{_temporal_from_ref(writer, inc.through, th_alias)}\n"
            f"JOIN {writer.format_table_ref(inc.target)} {cond}"
        )
        keys = [f"{quote_ident(th_alias)}.{quote_ident(c)}" for c in inc.through_parent_cols]
        return from_sql, keys
    from_sql = _temporal_from_ref(writer, inc.target, target_alias)
    keys = [f"{quote_ident(target_alias)}.{quote_ident(c)}" for c in inc.child_cols]
    return from_sql, keys


def _append_target_filters(
    writer: SqlWriter,
    target: AnyTableLike,
    where_expr: ExprBase | None,
    wheres: list[str],
    *,
    unfiltered: bool,
) -> None:
    sti_p = sti_discriminator_predicate(target)
    if sti_p is not None:
        wheres.append(writer.render_expr(sti_p))
    df_p = default_filter_predicate(target, unfiltered=unfiltered)
    if df_p is not None:
        wheres.append(writer.render_expr(df_p))
    if where_expr is not None:
        wheres.append(writer.render_expr(where_expr))


def _through_join_cond(
    th_alias: str, th_cols: tuple[str, ...], tgt_alias: str, tgt_cols: tuple[str, ...]
) -> str:
    if th_cols == tgt_cols:
        return f"USING ({', '.join(quote_ident(c) for c in tgt_cols)})"
    eqs = [
        f"{quote_ident(th_alias)}.{quote_ident(a)} = {quote_ident(tgt_alias)}.{quote_ident(b)}"
        for a, b in zip(th_cols, tgt_cols, strict=True)
    ]
    return "ON " + " AND ".join(eqs)


def _remap_field_val(
    val: object, base_cte: str, base_col_map: Mapping[tuple[str, str], str]
) -> object:
    if isinstance(val, tuple):
        return tuple(remap_on_node(x, base_cte, base_col_map) for x in val)
    if dataclasses.is_dataclass(val) and not isinstance(val, type):
        return remap_on_node(val, base_cte, base_col_map)
    return val


def remap_on_node(
    node: object, base_cte: str, base_col_map: Mapping[tuple[str, str], str]
) -> object:
    """Rewrite outer-source `ColNode` refs in `include(on=...)` to `{base_cte}.{col}`."""
    if isinstance(node, ColNode) and node.table is not None:
        mapped = base_col_map.get((node.table, node.name))
        return replace(node, table=base_cte, name=mapped) if mapped is not None else node
    if not dataclasses.is_dataclass(node) or isinstance(node, type):
        return node
    updates: dict[str, object] = {}
    for f in dataclasses.fields(node):
        val = getattr(node, f.name)
        new_v = _remap_field_val(val, base_cte, base_col_map)
        if new_v != val:
            updates[f.name] = new_v
    return replace(node, **updates) if updates else node


def _render_lateral_include(
    writer: SqlWriter,
    inc: IncludeSpec,
    slot: NestedIncludeSlot,
    base_col_map: dict[tuple[str, str], str],
    inc_join_alias: str,
    *,
    base_cte: str = "_pgd_inc_base",
    unfiltered: bool,
) -> tuple[str, list[str]]:
    target_alias = source_alias_name(inc.target)
    t_cols = unwrap_table_cls(inc.target).__pg_meta__.columns
    row_items = ", ".join(_jsonb_row_item(target_alias, c, t_cols.get(c)) for c in slot.col_names)
    wheres: list[str] = []
    if inc.on_expr is not None:
        from_sql = _temporal_from_ref(writer, inc.target, target_alias)
        remapped = remap_on_node(inc.on_expr.node, base_cte, base_col_map)
        wheres.append(writer.render_expr(remapped))
    else:
        from_sql, key_cols = _equi_include_from_and_keys(writer, inc, target_alias)
        for pc, kc in zip(inc.parent_cols, key_cols, strict=True):
            bc = base_col_map.get((inc.parent_alias or "", pc), quote_ident(pc))
            wheres.append(f"{kc} = {base_cte}.{bc}")
    _append_target_filters(writer, inc.target, inc.where_expr, wheres, unfiltered=unfiltered)
    where_line = f"\nWHERE {' AND '.join(wheres)}" if wheres else ""
    order_line = (
        "\nORDER BY " + ", ".join(writer.write_order_spec(o) for o in inc.order_by)
        if inc.order_by
        else ""
    )
    if inc.limit is not None:
        lim_ph = writer.bind_value(inc.limit, "int8")
        lim_cte = (
            f"SELECT jsonb_build_array({row_items}) AS _row\n"
            f"FROM {from_sql}{where_line}{order_line}\n"
            f"LIMIT {lim_ph}"
        )
        sub = (
            f"WITH {format_cte_block('_lim', lim_cte)}\n"
            f"SELECT coalesce(jsonb_agg(_lim._row), '[]'::jsonb) AS _rows\n"
            f"FROM _lim"
        )
    else:
        sub = (
            f"SELECT coalesce(jsonb_agg(jsonb_build_array({row_items}){order_line}), '[]'::jsonb) "
            f"AS _rows\nFROM {from_sql}{where_line}"
        )
    join_sql = f"CROSS JOIN LATERAL (\n{indent_sql(sub)}\n) AS {quote_ident(inc_join_alias)}"
    return join_sql, [f"{quote_ident(inc_join_alias)}._rows"]
