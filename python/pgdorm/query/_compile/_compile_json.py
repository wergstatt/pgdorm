"""Decorrelated CTE PostgreSQL server-side JSON compiler (`JsonMode.SERVER`)."""

from collections.abc import Mapping
from dataclasses import dataclass, replace

from pgdorm.model import AliasedExpr, ColNode, ExprBase, QueryBuildError
from pgdorm.query._ast import (
    IncludeSpec,
    Select,
    WithQuery,
    source_alias_name,
    unwrap_table_cls,
)
from pgdorm.query._clauses import NestedIncludeSlot, NestedIntoPlan
from pgdorm.query._compile._compile_core import _collect_all_ctes, render_stmt_recursive
from pgdorm.query._compile._compile_includes import (
    _append_target_filters,
    _equi_include_from_and_keys,
    _temporal_from_ref,
    lint_include_specs,
)
from pgdorm.query._compile._compile_json_obj import (
    flat_obj_override,
    render_include_item_json,
    render_nested_plan_json,
)
from pgdorm.query._compile._compile_select import (
    _emit_plain_select,
    render_cte_list,
    validate_row_lock,
)
from pgdorm.query._compile._compile_select_inc import (
    _build_inc_base_projections,
    _build_remapped_order_by,
    _effective_include_slots,
)
from pgdorm.query._compile._compiled import CompiledQuery
from pgdorm.query._compile._ddl_validate import quote_ident
from pgdorm.query._compile._shape_hash import compute_shape_hash
from pgdorm.query._compile._writer import SqlWriter, indent_sql


@dataclass(frozen=True, kw_only=True, slots=True)
class _JsonEmitCtx:
    writer: SqlWriter
    base_cte: str
    base_col_map: Mapping[tuple[str, str], str]
    unfiltered: bool
    include_secrets: bool


def _strip_op_tag(sql: str, op_tag: str | None) -> tuple[str, str]:
    if op_tag is not None:
        marker = f"\n/* op:{op_tag} */"
        if sql.endswith(marker):
            return sql[: -len(marker)], marker
    return sql, ""


def _pick_unique_alias(prefix: str, used: set[str]) -> str:
    if prefix not in used:
        used.add(prefix)
        return prefix
    n = 1
    while f"{prefix}_{n}" in used:
        n += 1
    chosen = f"{prefix}_{n}"
    used.add(chosen)
    return chosen


def _collect_used_names(sel: Select[object], cte_names: set[str]) -> set[str]:
    used = set(cte_names)
    if sel.source is not None:
        used.add(source_alias_name(sel.source))
    for j in sel.joins:
        used.add(source_alias_name(j.target))
    for lat in sel.laterals:
        used.add(lat.source.alias_name)
    return used


def _unwrap_select_ast(stmt_ast: object) -> Select[object] | None:
    if isinstance(stmt_ast, Select):
        return stmt_ast
    if isinstance(stmt_ast, WithQuery) and isinstance(stmt_ast.query, Select):
        return stmt_ast.query
    return None


def _render_equi_json_cte(
    ctx: _JsonEmitCtx,
    inc: IncludeSpec,
    slot: NestedIncludeSlot,
    child_cte: str,
) -> tuple[str, str]:
    writer = ctx.writer
    target_alias = source_alias_name(inc.target)
    target_tbl = unwrap_table_cls(inc.target)
    prev_qual = writer.qualify_cols
    writer.qualify_cols = True
    try:
        item_sql = render_include_item_json(
            target_tbl,
            target_alias,
            slot.elem_cls,
            slot.col_names,
            include_secrets=ctx.include_secrets,
        )
        order_sql = (
            " ORDER BY " + ", ".join(writer.write_order_spec(o) for o in inc.order_by)
            if inc.order_by
            else ""
        )
        from_sql, key_cols = _equi_include_from_and_keys(writer, inc, target_alias)
        base_keys = [ctx.base_col_map[(inc.parent_alias or "", pc)] for pc in inc.parent_cols]
        k_selects = [f"{kc} AS _k{i}" for i, kc in enumerate(key_cols)]
        sel_kw = "SELECT "
        if len(key_cols) > 1:
            lhs = ", ".join(key_cols)
            rhs = ", ".join(f"{ctx.base_cte}.{bc}" for bc in base_keys)
            wheres = [f"({lhs}) IN (\n  {sel_kw}DISTINCT {rhs}\n  FROM {ctx.base_cte}\n)"]
        else:
            wheres = [
                f"{key_cols[0]} = ANY (\n  {sel_kw}{ctx.base_cte}.{base_keys[0]}\n  "
                f"FROM {ctx.base_cte}\n)"
            ]
        _append_target_filters(
            writer, inc.target, inc.where_expr, wheres, unfiltered=ctx.unfiltered
        )
        agg = f"json_agg({item_sql}{order_sql}) AS items"
        body = "\n".join(
            [
                f"SELECT {', '.join([*k_selects, agg])}",
                f"FROM {from_sql}",
                f"WHERE {' AND '.join(wheres)}",
                f"GROUP BY {', '.join(key_cols)}",
            ]
        )
        cte_sql = f"{quote_ident(child_cte)} AS (\n{indent_sql(body)}\n)"
        on_parts = [
            f"{quote_ident(child_cte)}._k{i} = {ctx.base_cte}.{bc}"
            for i, bc in enumerate(base_keys)
        ]
        join_sql = f"LEFT JOIN {quote_ident(child_cte)} ON {' AND '.join(on_parts)}"
        return cte_sql, join_sql
    finally:
        writer.qualify_cols = prev_qual


def _render_lateral_json_join(
    ctx: _JsonEmitCtx,
    inc: IncludeSpec,
    slot: NestedIncludeSlot,
    child_alias: str,
) -> str:
    writer = ctx.writer
    target_alias = source_alias_name(inc.target)
    target_tbl = unwrap_table_cls(inc.target)
    prev_qual = writer.qualify_cols
    writer.qualify_cols = True
    try:
        item_sql = render_include_item_json(
            target_tbl,
            target_alias,
            slot.elem_cls,
            slot.col_names,
            include_secrets=ctx.include_secrets,
        )
        wheres: list[str] = []
        if inc.on_expr is not None:
            from_sql = _temporal_from_ref(writer, inc.target, target_alias)
            remapped = _remap_on_node(inc.on_expr.node, ctx.base_cte, ctx.base_col_map)
            wheres.append(writer.render_expr(remapped))
        else:
            from_sql, key_cols = _equi_include_from_and_keys(writer, inc, target_alias)
            for pc, kc in zip(inc.parent_cols, key_cols, strict=True):
                bc = ctx.base_col_map[(inc.parent_alias or "", pc)]
                wheres.append(f"{kc} = {ctx.base_cte}.{bc}")
        _append_target_filters(
            writer, inc.target, inc.where_expr, wheres, unfiltered=ctx.unfiltered
        )
        where_line = f"\nWHERE {' AND '.join(wheres)}" if wheres else ""
        order_s = (
            ", ".join(writer.write_order_spec(o) for o in inc.order_by) if inc.order_by else ""
        )
        sub = _render_lateral_json_sub(
            writer, item_sql, from_sql, where_line, order_s, limit=inc.limit
        )
        return f"CROSS JOIN LATERAL (\n{indent_sql(sub)}\n) AS {quote_ident(child_alias)}"
    finally:
        writer.qualify_cols = prev_qual


def _render_lateral_json_sub(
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
        inner = f"SELECT {item_sql} AS _item\nFROM {from_sql}{where_line}{ord_line}\nLIMIT {lim_ph}"
        return (
            "SELECT coalesce(json_agg(_sub._item), '[]'::json) AS items\n"
            f"FROM (\n{indent_sql(inner)}\n) AS _sub"
        )
    agg_ord = f" ORDER BY {order_s}" if order_s else ""
    return (
        f"SELECT coalesce(json_agg({item_sql}{agg_ord}), '[]'::json) AS items\n"
        f"FROM {from_sql}{where_line}"
    )


def _remap_field_val(
    val: object, base_cte: str, base_col_map: Mapping[tuple[str, str], str]
) -> object:
    if isinstance(val, tuple):
        return tuple(_remap_on_node(x, base_cte, base_col_map) for x in val)
    if hasattr(val, "__dataclass_fields__"):
        return _remap_on_node(val, base_cte, base_col_map)
    return val


def _remap_on_node(
    node: object, base_cte: str, base_col_map: Mapping[tuple[str, str], str]
) -> object:
    if isinstance(node, ColNode) and node.table is not None:
        mapped = base_col_map.get((node.table, node.name))
        return replace(node, table=base_cte, name=mapped) if mapped is not None else node
    dc_fields: Mapping[str, object] | None = getattr(node, "__dataclass_fields__", None)
    if dc_fields is None:
        return node
    updates: dict[str, object] = {}
    for fname in dc_fields:
        val = getattr(node, fname)
        new_v = _remap_field_val(val, base_cte, base_col_map)
        if new_v != val:
            updates[fname] = new_v
    return replace(node, **updates) if updates else node  # ty: ignore[invalid-argument-type]


def _render_base_cte_sql(
    writer: SqlWriter,
    sel: Select[object],
    base_projs: list[tuple[object, str]],
    *,
    allow_seq: bool,
    unfiltered: bool,
) -> str:
    base_items = tuple(
        item.inner.alias(cname)
        if isinstance(item, AliasedExpr)
        else (item.alias(cname) if isinstance(item, ExprBase) else item)
        for item, cname in base_projs
    )
    keep_inner_order = (
        sel.limit_val is not None or sel.offset_val is not None or bool(sel.distinct_on)
    )
    base_sel = replace(
        sel,
        explicit_columns=base_items,
        includes=(),
        include_slots=(),
        order_by_specs=sel.order_by_specs if keep_inner_order else (),
        into_target=None,
    )
    prev_qual = writer.qualify_cols
    if bool(sel.joins or sel.laterals or sel.asof_joins or sel.knn_joins):
        writer.qualify_cols = True
    try:
        return _emit_plain_select(
            writer, base_sel, exists_mode=False, allow_seq=allow_seq, unfiltered=unfiltered
        )
    finally:
        writer.qualify_cols = prev_qual


def _emit_include_ctes_and_joins(
    ctx: _JsonEmitCtx,
    sel: Select[object],
    used: set[str],
    cte_blocks: list[str],
) -> tuple[dict[str, str], list[str]]:
    inc_alias_map: dict[str, str] = {}
    outer_joins: list[str] = []
    for idx, (inc, slot) in enumerate(_effective_include_slots(sel)):
        child_alias = _pick_unique_alias(f"_c{idx}", used)
        inc_alias_map[inc.alias] = child_alias
        if inc.on_expr is None and inc.limit is None:
            c_cte, c_join = _render_equi_json_cte(ctx, inc, slot, child_alias)
            cte_blocks.append(c_cte)
            outer_joins.append(c_join)
        else:
            outer_joins.append(_render_lateral_json_join(ctx, inc, slot, child_alias))
    return inc_alias_map, outer_joins


def _compile_nested_select_json(
    compiled: CompiledQuery,
    sel: Select[object],
    *,
    single: bool,
    include_secrets: bool,
    tag_suffix: str,
) -> CompiledQuery:
    plan: NestedIntoPlan | None = getattr(sel.into_target, "_plan", None)
    if plan is None:
        raise QueryBuildError(
            "JsonMode.SERVER requires .into(RowModel) on Select.include(...) queries"
        )
    validate_row_lock(sel)
    allow_seq = sel.allow_seq_scan_reason is not None
    unfiltered = sel.unfiltered_reason is not None
    lint_include_specs(sel.includes, allow_seq_scan=allow_seq)
    bound_vals = (
        dict(zip(compiled.param_names, compiled.params, strict=True))
        if compiled.param_names
        else None
    )
    writer = SqlWriter(
        search_path=compiled.search_path,
        bound_values=bound_vals,
        subquery_renderer=render_stmt_recursive,
    )
    all_ctes, _ = _collect_all_ctes(compiled.stmt_ast)
    used = _collect_used_names(sel, {c.name for c in all_ctes})
    base_cte = _pick_unique_alias("_p", used)
    cte_blocks: list[str] = []
    if all_ctes:
        cte_blocks.append(
            render_cte_list(writer, all_ctes, render_stmt_recursive).removeprefix("WITH ")
        )
    base_projs, base_col_map = _build_inc_base_projections(sel)
    remapped_obs = _build_remapped_order_by(sel, base_projs, base_col_map, base_cte)
    base_sql = _render_base_cte_sql(
        writer, sel, base_projs, allow_seq=allow_seq, unfiltered=unfiltered
    )
    cte_blocks.append(f"{base_cte} AS MATERIALIZED (\n{indent_sql(base_sql)}\n)")
    ctx = _JsonEmitCtx(
        writer=writer,
        base_cte=base_cte,
        base_col_map=base_col_map,
        unfiltered=unfiltered,
        include_secrets=include_secrets,
    )
    inc_alias_map, outer_joins = _emit_include_ctes_and_joins(ctx, sel, used, cte_blocks)
    root_obj = render_nested_plan_json(
        plan, base_cte, inc_alias_map, sel.explicit_columns, include_secrets=include_secrets
    )
    with_prefix = "WITH " + ",\n".join(cte_blocks)
    if single:
        lines = [with_prefix, f"SELECT {root_obj}", f"FROM {base_cte}", *outer_joins]
        if remapped_obs:
            lines.append("ORDER BY " + ", ".join(remapped_obs))
    else:
        agg_ord = f" ORDER BY {', '.join(remapped_obs)}" if remapped_obs else ""
        lines = [
            with_prefix,
            f"SELECT coalesce(json_agg({root_obj}{agg_ord}), '[]'::json)",
            f"FROM {base_cte}",
            *outer_joins,
        ]
    wrapped = "\n".join(lines) + tag_suffix
    p_types, c_tags = tuple(writer.param_types), tuple(writer.custom_tags)
    return replace(
        compiled,
        sql=wrapped,
        params=tuple(writer.params),
        param_types=p_types,
        param_oids=tuple(writer.param_oids),
        custom_tags=c_tags,
        shape_hash=compute_shape_hash(wrapped, p_types, custom_tags=c_tags),
        result_formats=[],
    )


def compile_server_json(
    compiled: CompiledQuery,
    *,
    single: bool,
    include_secrets: bool = False,
) -> CompiledQuery:
    """Compile any `Select` or `RETURNING` DML into 1-RTT PostgreSQL server-side JSON."""
    body_sql, tag_suffix = _strip_op_tag(compiled.sql, compiled.op_tag)
    sel = _unwrap_select_ast(compiled.stmt_ast)
    if sel is not None and (
        sel.includes or sel.include_slots or hasattr(sel.into_target, "__pg_nested_plan__")
    ):
        return _compile_nested_select_json(
            compiled, sel, single=single, include_secrets=include_secrets, tag_suffix=tag_suffix
        )
    upper_head = body_sql.lstrip().upper()
    if (
        not upper_head.startswith(("SELECT", "WITH", "TABLE", "VALUES"))
        and "RETURNING " not in upper_head
    ):
        raise QueryBuildError(
            "wrap_server_json() requires a SELECT query or DML with returning(...)"
        )
    obj_expr = flat_obj_override(compiled.stmt_ast, include_secrets=include_secrets)
    row_expr = obj_expr if obj_expr is not None else "row_to_json(_pgdorm_j)"
    indented = "\n".join(f"  {line}" for line in body_sql.splitlines())
    if upper_head.startswith(("INSERT", "UPDATE", "DELETE", "MERGE")):
        proj = (
            f"SELECT {row_expr}" if single else f"SELECT coalesce(json_agg({row_expr}), '[]'::json)"
        )
        wrapped = f"WITH _pgdorm_j AS (\n{indented}\n)\n{proj}\nFROM _pgdorm_j{tag_suffix}"
    elif single:
        wrapped = f"SELECT {row_expr}\nFROM (\n{indented}\n) AS _pgdorm_j{tag_suffix}"
    else:
        wrapped = (
            f"SELECT coalesce(json_agg({row_expr}), '[]'::json)\n"
            f"FROM (\n{indented}\n) AS _pgdorm_j{tag_suffix}"
        )
    new_hash = compute_shape_hash(wrapped, compiled.param_types, custom_tags=compiled.custom_tags)
    return replace(compiled, sql=wrapped, shape_hash=new_hash, result_formats=[])
