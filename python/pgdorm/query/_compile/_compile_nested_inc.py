"""Recursive multi-level `Select.include(...)` CTE compiler (binary `record[]` & JSON)."""

from collections.abc import Mapping
from dataclasses import dataclass

from pgdorm.model import ColBase, ColNode, ExprBase, ExprNode, OrderSpec
from pgdorm.query._ast import (
    AnyTableLike,
    IncludeSpec,
    source_alias_name,
    unwrap_table_cls,
)
from pgdorm.query._clauses import NestedIncludeSlot, quote_ident
from pgdorm.query._compile._compile_includes import (
    _append_target_filters,
    _equi_include_from_and_keys,
    _temporal_from_ref,
    packed_record_item,
    remap_on_node,
)
from pgdorm.query._compile._compile_json_obj import render_packed_include_item_json
from pgdorm.query._compile._sql_fmt import Sql, SqlJoin, format_cte_block, render_sql_template
from pgdorm.query._compile._writer import SqlWriter, indent_sql


@dataclass(frozen=True, kw_only=True, slots=True)
class NestedIncludeEmitCtx:
    """Shared mutable accumulator for recursive multi-level include CTE lowering."""

    writer: SqlWriter
    used_names: set[str]
    cte_blocks: list[str]
    unfiltered: bool
    json_mode: bool = False
    include_secrets: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class _RowsCtePlan:
    rows_cte: str
    agg_cte: str
    parent_join_cols: tuple[str, ...]
    order_refs: tuple[str, ...]
    child_plans: tuple[tuple[IncludeSpec, NestedIncludeSlot, _RowsCtePlan], ...]


def pick_unique_cte(prefix: str, used: set[str]) -> str:
    """Allocate a collision-free CTE identifier starting from `prefix`."""
    if prefix not in used:
        used.add(prefix)
        return prefix
    n = 1
    while f"{prefix}_{n}" in used:
        n += 1
    chosen = f"{prefix}_{n}"
    used.add(chosen)
    return chosen


def _order_suffix(spec: OrderSpec) -> str:
    direction = "DESC" if spec.descending else "ASC"
    nulls = " NULLS FIRST" if spec.nulls_first else (" NULLS LAST" if spec.nulls_last else "")
    return f"{direction}{nulls}"


def _collect_col_refs(node: ExprNode, out: list[tuple[str, str]]) -> None:
    if isinstance(node, ColNode) and node.table is not None:
        out.append((node.table, node.name))
        return
    for child in node.children():
        _collect_col_refs(child, out)


def _add_unique_col(col_name: str, seen: set[str], needed: list[str]) -> None:
    if col_name not in seen:
        seen.add(col_name)
        needed.append(col_name)


def _collect_child_needed_cols(inc: IncludeSpec) -> tuple[list[str], bool]:
    target_alias = source_alias_name(inc.target)
    needed: list[str] = []
    seen: set[str] = set()
    needs_rid = False
    for child in inc.children:
        for pc in child.parent_cols:
            _add_unique_col(pc, seen, needed)
        if child.on_expr is None:
            continue
        needs_rid = True
        refs: list[tuple[str, str]] = []
        _collect_col_refs(child.on_expr.node, refs)
        for ref_tbl, ref_col in refs:
            if ref_tbl == target_alias:
                _add_unique_col(ref_col, seen, needed)
    return needed, needs_rid


def _col_matches_target(col: ColBase, target: AnyTableLike, target_alias: str) -> bool:
    if col.table_alias is not None:
        return col.table_alias == target_alias
    return col.owner is unwrap_table_cls(target)


def _build_target_selects(
    writer: SqlWriter,
    inc: IncludeSpec,
    slot: NestedIncludeSlot,
    rows_cte: str,
) -> tuple[list[tuple[str, str]], dict[str, str], tuple[str, ...], bool]:
    target_alias = source_alias_name(inc.target)
    t_q = quote_ident(target_alias)
    row_col_map: dict[str, str] = {}
    target_selects: list[tuple[str, str]] = []
    for i, cname in enumerate(slot.col_names):
        alias = f"_s{i}"
        target_selects.append((f"{t_q}.{quote_ident(cname)}", alias))
        row_col_map[cname] = alias
    extra_cols, needs_rid = _collect_child_needed_cols(inc)
    for cname in extra_cols:
        if cname not in row_col_map:
            alias = f"_x{len(target_selects)}"
            target_selects.append((f"{t_q}.{quote_ident(cname)}", alias))
            row_col_map[cname] = alias
    order_refs: list[str] = []
    cte_q = quote_ident(rows_cte)
    for ob_i, spec in enumerate(inc.order_by):
        if (
            isinstance(spec.expr, ColBase)
            and _col_matches_target(spec.expr, inc.target, target_alias)
            and spec.expr.name in row_col_map
        ):
            order_refs.append(f"{cte_q}.{row_col_map[spec.expr.name]} {_order_suffix(spec)}")
        else:
            ob_alias = f"_ob{ob_i}"
            target_selects.append((writer.render_expr(spec.expr), ob_alias))
            order_refs.append(f"{cte_q}.{ob_alias} {_order_suffix(spec)}")
    return target_selects, row_col_map, tuple(order_refs), needs_rid


def _render_on_rows_body(
    ctx: NestedIncludeEmitCtx,
    inc: IncludeSpec,
    target_selects: list[tuple[str, str]],
    *,
    parent_cte: str,
    parent_col_map: Mapping[tuple[str, str], str],
    parent_rid_col: str,
    needs_rid: bool,
) -> str:
    writer = ctx.writer
    target_alias = source_alias_name(inc.target)
    from_sql = _temporal_from_ref(writer, inc.target, target_alias)
    assert inc.on_expr is not None
    wheres: list[str | ExprBase | ExprNode] = [
        remap_on_node(inc.on_expr.node, parent_cte, parent_col_map)
    ]
    _append_target_filters(inc.target, inc.where_expr, wheres, unfiltered=ctx.unfiltered)
    sub_projs = ", ".join(f"{expr} AS {alias}" for expr, alias in target_selects)
    sub_lines = [
        f"SELECT {sub_projs}",
        f"FROM {from_sql}",
        f"WHERE {writer.render_conjunction(wheres)}",
    ]
    if inc.limit is not None:
        order_s = ", ".join(writer.write_order_spec(o) for o in inc.order_by)
        sub_lines.append(f"ORDER BY {order_s}")
        sub_lines.append(f"LIMIT {writer.bind_value(inc.limit, 'int8')}")
    sub_sql = "\n".join(sub_lines)
    p_q = quote_ident(parent_cte)
    sel_parts = [f"{p_q}.{parent_rid_col} AS _pk0", *(f"_sub.{a}" for _, a in target_selects)]
    if needs_rid:
        sel_parts.append("row_number() OVER () AS _rid")
    return (
        f"SELECT {', '.join(sel_parts)}\n"
        f"FROM {p_q}\n"
        f"CROSS JOIN LATERAL (\n{indent_sql(sub_sql)}\n) AS _sub"
    )


def _render_limit_rows_body(
    ctx: NestedIncludeEmitCtx,
    inc: IncludeSpec,
    target_selects: list[tuple[str, str]],
    *,
    parent_cte: str,
    parent_join_cols: tuple[str, ...],
    needs_rid: bool,
) -> str:
    writer = ctx.writer
    target_alias = source_alias_name(inc.target)
    from_sql, key_cols = _equi_include_from_and_keys(writer, inc, target_alias)
    p_q = quote_ident(parent_cte)
    kp_selects = [f"{p_q}.{bc} AS _pk{i}" for i, bc in enumerate(parent_join_cols)]
    wheres: list[str | ExprBase | ExprNode] = [
        f"{kc} = _kp._pk{i}" for i, kc in enumerate(key_cols)
    ]
    _append_target_filters(inc.target, inc.where_expr, wheres, unfiltered=ctx.unfiltered)
    order_s = ", ".join(writer.write_order_spec(o) for o in inc.order_by)
    assert inc.limit is not None
    lim_ph = writer.bind_value(inc.limit, "int8")
    sub_projs = ", ".join(f"{expr} AS {alias}" for expr, alias in target_selects)
    sub_sql = (
        f"SELECT {sub_projs}\n"
        f"FROM {from_sql}\n"
        f"WHERE {writer.render_conjunction(wheres)}\n"
        f"ORDER BY {order_s}\n"
        f"LIMIT {lim_ph}"
    )
    sel_parts = [
        *(f"_kp._pk{i}" for i in range(len(parent_join_cols))),
        *(f"_sub.{a}" for _, a in target_selects),
    ]
    if needs_rid:
        sel_parts.append("row_number() OVER () AS _rid")
    return render_sql_template(
        t"SELECT {SqlJoin(sel_parts)}\n"
        t"FROM (\n  SELECT DISTINCT {SqlJoin(kp_selects)}\n  FROM {Sql(p_q)}\n) AS _kp\n"
        t"CROSS JOIN LATERAL (\n{Sql(indent_sql(sub_sql))}\n) AS _sub"
    )


def _render_equi_rows_body(
    ctx: NestedIncludeEmitCtx,
    inc: IncludeSpec,
    target_selects: list[tuple[str, str]],
    *,
    parent_cte: str,
    parent_join_cols: tuple[str, ...],
    depth: int,
    needs_rid: bool,
) -> str:
    writer = ctx.writer
    target_alias = source_alias_name(inc.target)
    from_sql, key_cols = _equi_include_from_and_keys(writer, inc, target_alias)
    p_q = quote_ident(parent_cte)
    wheres: list[str | ExprBase | ExprNode]
    if len(key_cols) > 1:
        rhs = [f"{p_q}.{bc}" for bc in parent_join_cols]
        wheres = [
            render_sql_template(
                t"({SqlJoin(key_cols)}) IN (\n"
                t"  SELECT DISTINCT {SqlJoin(rhs)}\n"
                t"  FROM {Sql(p_q)}\n)"
            )
        ]
    else:
        dist = "DISTINCT " if depth > 0 else ""
        wheres = [
            render_sql_template(
                t"{Sql(key_cols[0])} = ANY (ARRAY (\n"
                t"  SELECT {Sql(dist)}{Sql(p_q)}.{Sql(parent_join_cols[0])}\n"
                t"  FROM {Sql(p_q)}\n))"
            )
        ]
    _append_target_filters(inc.target, inc.where_expr, wheres, unfiltered=ctx.unfiltered)
    where_sql = writer.render_conjunction(wheres)
    sel_parts = [
        *(f"{kc} AS _pk{i}" for i, kc in enumerate(key_cols)),
        *(f"{expr} AS {alias}" for expr, alias in target_selects),
    ]
    if needs_rid:
        sel_parts.append("row_number() OVER () AS _rid")
    return render_sql_template(
        t"SELECT {SqlJoin(sel_parts)}\nFROM {Sql(from_sql)}\nWHERE {Sql(where_sql)}"
    )


def _emit_rows_tree(
    ctx: NestedIncludeEmitCtx,
    inc: IncludeSpec,
    slot: NestedIncludeSlot,
    *,
    parent_cte: str,
    parent_col_map: Mapping[tuple[str, str], str],
    parent_rid_col: str | None,
    prefix: str,
    depth: int,
) -> _RowsCtePlan:
    rows_cte = pick_unique_cte(f"{prefix}_r", ctx.used_names)
    agg_cte = pick_unique_cte(f"{prefix}_a", ctx.used_names)
    target_selects, row_col_map, order_refs, needs_rid = _build_target_selects(
        ctx.writer, inc, slot, rows_cte
    )
    if inc.on_expr is not None:
        assert parent_rid_col is not None
        parent_join_cols: tuple[str, ...] = (parent_rid_col,)
        body = _render_on_rows_body(
            ctx,
            inc,
            target_selects,
            parent_cte=parent_cte,
            parent_col_map=parent_col_map,
            parent_rid_col=parent_rid_col,
            needs_rid=needs_rid,
        )
    else:
        p_alias = inc.parent_alias or ""
        parent_join_cols = tuple(parent_col_map[(p_alias, pc)] for pc in inc.parent_cols)
        if inc.limit is not None:
            body = _render_limit_rows_body(
                ctx,
                inc,
                target_selects,
                parent_cte=parent_cte,
                parent_join_cols=parent_join_cols,
                needs_rid=needs_rid,
            )
        else:
            body = _render_equi_rows_body(
                ctx,
                inc,
                target_selects,
                parent_cte=parent_cte,
                parent_join_cols=parent_join_cols,
                depth=depth,
                needs_rid=needs_rid,
            )
    ctx.cte_blocks.append(format_cte_block(rows_cte, body, materialized=True))
    target_alias = source_alias_name(inc.target)
    child_col_map = {(target_alias, k): v for k, v in row_col_map.items()}
    inc_by_alias = {c.alias: c for c in inc.children}
    child_plans: list[tuple[IncludeSpec, NestedIncludeSlot, _RowsCtePlan]] = []
    for c_idx, c_slot in enumerate(slot.children):
        c_inc = inc_by_alias[c_slot.alias]
        c_plan = _emit_rows_tree(
            ctx,
            c_inc,
            c_slot,
            parent_cte=rows_cte,
            parent_col_map=child_col_map,
            parent_rid_col="_rid" if needs_rid else None,
            prefix=f"{prefix}_{c_idx}",
            depth=depth + 1,
        )
        child_plans.append((c_inc, c_slot, c_plan))
    return _RowsCtePlan(
        rows_cte=rows_cte,
        agg_cte=agg_cte,
        parent_join_cols=parent_join_cols,
        order_refs=order_refs,
        child_plans=tuple(child_plans),
    )


def _emit_agg_tree(
    ctx: NestedIncludeEmitCtx,
    plan: _RowsCtePlan,
    inc: IncludeSpec,
    slot: NestedIncludeSlot,
) -> None:
    for c_inc, c_slot, c_plan in plan.child_plans:
        _emit_agg_tree(ctx, c_plan, c_inc, c_slot)
    r_q = quote_ident(plan.rows_cte)
    n_pkeys = len(plan.parent_join_cols)
    k_cols = [f"{r_q}._pk{i}" for i in range(n_pkeys)]
    k_selects = [f"{kc} AS _k{i}" for i, kc in enumerate(k_cols)]
    order_sql = f" ORDER BY {', '.join(plan.order_refs)}" if plan.order_refs else ""
    target_tbl = unwrap_table_cls(inc.target)
    t_cols = target_tbl.__pg_meta__.columns
    child_joins: list[str] = []
    child_json_map: dict[str, str] = {}
    for _, c_slot, c_plan in plan.child_plans:
        ca_q = quote_ident(c_plan.agg_cte)
        on_parts = [
            f"{ca_q}._k{i} = {r_q}.{pcol}" for i, pcol in enumerate(c_plan.parent_join_cols)
        ]
        child_joins.append(f"LEFT JOIN {ca_q} ON {ctx.writer.render_conjunction(on_parts)}")
        child_json_map[c_slot.field_name] = f"coalesce({ca_q}.items, '[]'::json)"
    if ctx.json_mode:
        item_sql = render_packed_include_item_json(
            target_tbl,
            plan.rows_cte,
            slot,
            child_json_map,
            include_secrets=ctx.include_secrets,
        )
        agg_expr = f"json_agg({item_sql}{order_sql}) AS items"
    else:
        scalar_items = [
            packed_record_item(f"{r_q}._s{i}", t_cols.get(cn))
            for i, cn in enumerate(slot.col_names)
        ]
        child_items = [f"{quote_ident(c_plan.agg_cte)}._items" for _, _, c_plan in plan.child_plans]
        row_items = ", ".join([*scalar_items, *child_items])
        agg_expr = f"array_agg(ROW({row_items}){order_sql}) AS _items"
    lines = [
        f"SELECT {', '.join([*k_selects, agg_expr])}",
        f"FROM {r_q}",
        *child_joins,
        f"GROUP BY {', '.join(k_cols)}",
    ]
    ctx.cte_blocks.append(format_cte_block(plan.agg_cte, "\n".join(lines)))


def emit_nested_include_ctes(
    ctx: NestedIncludeEmitCtx,
    inc: IncludeSpec,
    slot: NestedIncludeSlot,
    *,
    parent_cte: str,
    parent_col_map: Mapping[tuple[str, str], str],
    parent_rid_col: str | None = None,
    prefix: str = "_inc",
) -> tuple[str, str]:
    """Emit top-down rows CTEs and bottom-up agg CTEs for a multi-level include tree."""
    prev_qual = ctx.writer.qualify_cols
    ctx.writer.qualify_cols = True
    try:
        plan = _emit_rows_tree(
            ctx,
            inc,
            slot,
            parent_cte=parent_cte,
            parent_col_map=parent_col_map,
            parent_rid_col=parent_rid_col,
            prefix=prefix,
            depth=0,
        )
        _emit_agg_tree(ctx, plan, inc, slot)
    finally:
        ctx.writer.qualify_cols = prev_qual
    agg_q = quote_ident(plan.agg_cte)
    p_q = quote_ident(parent_cte)
    on_parts = [f"{agg_q}._k{i} = {p_q}.{pcol}" for i, pcol in enumerate(plan.parent_join_cols)]
    join_sql = f"LEFT JOIN {agg_q} ON {ctx.writer.render_conjunction(on_parts)}"
    outer_expr = f"coalesce({agg_q}.items, '[]'::json)" if ctx.json_mode else f"{agg_q}._items"
    return join_sql, outer_expr
