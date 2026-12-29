"""Decorrelated CTE PostgreSQL server-side JSON compiler (`JsonMode.SERVER`)."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace

from pgdorm.model import AliasedExpr, ColBase, ExprBase, ExprNode, QueryBuildError, TableInfo
from pgdorm.query._ast import (
    IncludeSpec,
    Returning,
    Select,
    SetOp,
    WithQuery,
    WriteWithQuery,
    source_alias_name,
    unwrap_table_cls,
)
from pgdorm.query._clauses import NestedIncludeSlot, NestedIntoTarget, quote_ident
from pgdorm.query._compile._compile_core import _collect_all_ctes, render_stmt_recursive
from pgdorm.query._compile._compile_cte import render_cte_list
from pgdorm.query._compile._compile_includes import (
    _append_target_filters,
    _equi_include_from_and_keys,
    _temporal_from_ref,
    lint_include_specs,
    remap_on_node,
)
from pgdorm.query._compile._compile_json_obj import (
    flat_obj_override,
    render_include_item_json,
    render_nested_plan_json,
)
from pgdorm.query._compile._compile_nested_inc import (
    NestedIncludeEmitCtx,
    emit_nested_include_ctes,
)
from pgdorm.query._compile._compile_select import (
    _emit_plain_select,
    reverse_order_spec,
    validate_row_lock,
    validate_unordered_limit,
)
from pgdorm.query._compile._compile_select_inc import (
    _append_base_cte_blocks,
    _build_inc_base_projections,
    _build_remapped_order_by,
    _distinct_needs_lateral_fallback,
    _effective_include_slots,
    _find_mapped_order_col,
)
from pgdorm.query._compile._compiled import CompiledQuery
from pgdorm.query._compile._shape_hash import compute_shape_hash
from pgdorm.query._compile._sql_fmt import Sql, SqlJoin, format_cte_block, render_sql_template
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
    wheres: list[str | ExprBase | ExprNode] = []
    if inc.on_expr is not None:
        from_sql = _temporal_from_ref(writer, inc.target, target_alias)
        wheres.append(inc.on_expr)
    else:
        from_sql, key_cols = _equi_include_from_and_keys(writer, inc, target_alias)
        p_alias = quote_ident(inc.parent_alias or root_alias)
        for pc, kc in zip(inc.parent_cols, key_cols, strict=True):
            wheres.append(f"{kc} = {p_alias}.{quote_ident(pc)}")
    _append_target_filters(inc.target, inc.where_expr, wheres, unfiltered=unfiltered)
    where_line = f"\nWHERE {writer.render_conjunction(wheres)}" if wheres else ""
    order_s = ", ".join(writer.write_order_spec(o) for o in inc.order_by) if inc.order_by else ""
    sub = _render_distinct_lateral_sub(
        writer, item_sql, from_sql, where_line, order_s, limit=inc.limit
    )
    return f"CROSS JOIN LATERAL (\n{indent_sql(sub)}\n) AS {quote_ident(child_alias)}"


def _append_distinct_tail_clauses(writer: SqlWriter, sel: Select[object], lines: list[str]) -> None:
    if sel.limit_val is None and sel.offset_val is None:
        return
    if sel.order_by_specs:
        specs = (
            tuple(reverse_order_spec(o) for o in sel.order_by_specs)
            if sel.seek_spec is not None and sel.seek_spec.before and sel.limit_val is not None
            else sel.order_by_specs
        )
        lines.append("ORDER BY " + ", ".join(writer.write_order_spec(o) for o in specs))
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
        limit_val=None,
        offset_val=None,
        into_target=None,
    )
    prev_qual = writer.qualify_cols
    writer.qualify_cols = True
    try:
        lines = emit_plain(
            writer,
            base_sel,
            exists_mode=False,
            allow_seq=allow_seq,
            unfiltered=unfiltered,
            emit_order_by=False,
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
        if inc_cols:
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
    cur = stmt_ast
    while isinstance(cur, (WithQuery, WriteWithQuery)):
        cur = cur.query
    return cur if isinstance(cur, Select) else None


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
        wheres: list[str | ExprBase | ExprNode]
        if len(key_cols) > 1:
            rhs = [f"{ctx.base_cte}.{bc}" for bc in base_keys]
            wheres = [
                render_sql_template(
                    t"({SqlJoin(key_cols)}) IN (\n  SELECT DISTINCT {SqlJoin(rhs)}\n"
                    t"  FROM {Sql(ctx.base_cte)}\n)"
                )
            ]
        else:
            bk0 = base_keys[0]
            wheres = [
                render_sql_template(
                    t"{Sql(key_cols[0])} = ANY (\n  SELECT {Sql(ctx.base_cte)}.{Sql(bk0)}\n"
                    t"  FROM {Sql(ctx.base_cte)}\n)"
                )
            ]
        _append_target_filters(inc.target, inc.where_expr, wheres, unfiltered=ctx.unfiltered)
        where_sql = writer.render_conjunction(wheres)
        agg = f"json_agg({item_sql}{order_sql}) AS items"
        body = render_sql_template(
            t"SELECT {SqlJoin([*k_selects, agg])}\n"
            t"FROM {Sql(from_sql)}\n"
            t"WHERE {Sql(where_sql)}\n"
            t"GROUP BY {SqlJoin(key_cols)}"
        )
        cte_sql = format_cte_block(child_cte, body)
        on_parts = [
            f"{quote_ident(child_cte)}._k{i} = {ctx.base_cte}.{bc}"
            for i, bc in enumerate(base_keys)
        ]
        join_sql = f"LEFT JOIN {quote_ident(child_cte)} ON {writer.render_conjunction(on_parts)}"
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
        wheres: list[str | ExprBase | ExprNode] = []
        if inc.on_expr is not None:
            from_sql = _temporal_from_ref(writer, inc.target, target_alias)
            wheres.append(remap_on_node(inc.on_expr.node, ctx.base_cte, ctx.base_col_map))
        else:
            from_sql, key_cols = _equi_include_from_and_keys(writer, inc, target_alias)
            for pc, kc in zip(inc.parent_cols, key_cols, strict=True):
                bc = ctx.base_col_map[(inc.parent_alias or "", pc)]
                wheres.append(f"{kc} = {ctx.base_cte}.{bc}")
        _append_target_filters(inc.target, inc.where_expr, wheres, unfiltered=ctx.unfiltered)
        where_line = f"\nWHERE {writer.render_conjunction(wheres)}" if wheres else ""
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
        into_target=None,
    )
    prev_qual = writer.qualify_cols
    if bool(sel.joins or sel.laterals or sel.asof_joins or sel.knn_joins):
        writer.qualify_cols = True
    try:
        return _emit_plain_select(
            writer,
            base_sel,
            exists_mode=False,
            allow_seq=allow_seq,
            unfiltered=unfiltered,
            emit_order_by=keep_inner_order,
            outer_reorders=True,
        )
    finally:
        writer.qualify_cols = prev_qual


def _emit_include_ctes_and_joins(
    ctx: _JsonEmitCtx,
    effective_slots: Sequence[tuple[IncludeSpec, NestedIncludeSlot]],
    used: set[str],
    cte_blocks: list[str],
    *,
    parent_rid_col: str | None = None,
) -> tuple[dict[str, str], list[str]]:
    inc_expr_map: dict[str, str] = {}
    outer_joins: list[str] = []
    nested_ctx = NestedIncludeEmitCtx(
        writer=ctx.writer,
        used_names=used,
        cte_blocks=cte_blocks,
        unfiltered=ctx.unfiltered,
        json_mode=True,
        include_secrets=ctx.include_secrets,
    )
    for idx, (inc, slot) in enumerate(effective_slots):
        if slot.packed_record:
            c_join, c_expr = emit_nested_include_ctes(
                nested_ctx,
                inc,
                slot,
                parent_cte=ctx.base_cte,
                parent_col_map=ctx.base_col_map,
                parent_rid_col=parent_rid_col,
                prefix=f"_c{idx}",
            )
            inc_expr_map[inc.alias] = c_expr
            outer_joins.append(c_join)
            continue
        child_alias = _pick_unique_alias(f"_c{idx}", used)
        inc_expr_map[inc.alias] = f"coalesce({quote_ident(child_alias)}.items, '[]'::json)"
        if inc.on_expr is None and inc.limit is None:
            c_cte, c_join = _render_equi_json_cte(ctx, inc, slot, child_alias)
            cte_blocks.append(c_cte)
            outer_joins.append(c_join)
        else:
            outer_joins.append(_render_lateral_json_join(ctx, inc, slot, child_alias))
    return inc_expr_map, outer_joins


def _build_nested_json_ctes(
    writer: SqlWriter,
    sel: Select[object],
    base_cte: str,
    used: set[str],
    cte_blocks: list[str],
    *,
    flags: tuple[bool, bool, bool],
) -> tuple[dict[str, str], list[str], list[str]]:
    allow_seq, unfiltered, include_secrets = flags
    if _distinct_needs_lateral_fallback(sel):
        if any(inc.children for inc in sel.includes):
            raise QueryBuildError(
                "SELECT DISTINCT with nested includes requires projecting the parent join key"
            )
        base_cte_sql, inc_expr_map, col_map = build_distinct_lateral_cte(
            writer,
            sel,
            base_cte,
            _emit_plain_select,
            _effective_include_slots(sel),
            lambda pfx: _pick_unique_alias(pfx, used),
            flags=flags,
        )
        remapped_obs = [
            mapped
            for spec in sel.order_by_specs
            if (mapped := _find_mapped_order_col(spec, col_map, base_cte)) is not None
        ]
        cte_blocks.append(base_cte_sql)
        return inc_expr_map, [], remapped_obs
    effective_slots = _effective_include_slots(sel)
    needs_rid = any(slot.packed_record and inc.on_expr is not None for inc, slot in effective_slots)
    base_projs, base_col_map = _build_inc_base_projections(sel)
    remapped_obs = _build_remapped_order_by(sel, base_projs, base_col_map, base_cte)
    base_sql = _render_base_cte_sql(
        writer, sel, base_projs, allow_seq=allow_seq, unfiltered=unfiltered
    )
    _append_base_cte_blocks(cte_blocks, used, base_cte, base_sql, needs_rid=needs_rid)
    ctx = _JsonEmitCtx(
        writer=writer,
        base_cte=base_cte,
        base_col_map=base_col_map,
        unfiltered=unfiltered,
        include_secrets=include_secrets,
    )
    inc_expr_map, outer_joins = _emit_include_ctes_and_joins(
        ctx,
        effective_slots,
        used,
        cte_blocks,
        parent_rid_col="_pgd_rid" if needs_rid else None,
    )
    return inc_expr_map, outer_joins, remapped_obs


def _compile_nested_select_json(
    compiled: CompiledQuery,
    sel: Select[object],
    *,
    single: bool,
    include_secrets: bool,
    tag_suffix: str,
) -> CompiledQuery:
    plan = sel.into_target.plan if isinstance(sel.into_target, NestedIntoTarget) else None
    if plan is None:
        raise QueryBuildError(
            "JsonMode.SERVER requires .into(RowModel) on Select.include(...) queries"
        )
    validate_row_lock(sel)
    validate_unordered_limit(sel)
    allow_seq = sel.allow_seq_scan_reason is not None
    unfiltered = sel.unfiltered_reason is not None
    lint_include_specs(sel.includes, allow_seq_scan=allow_seq)
    bound_vals = (
        {n: v for n, v in zip(compiled.param_names, compiled.params, strict=True) if n}
        if any(compiled.param_names)
        else None
    )
    writer = SqlWriter(
        search_path=compiled.search_path,
        bound_values=bound_vals,
        subquery_renderer=render_stmt_recursive,
    )
    assert compiled.stmt_ast is not None
    all_ctes, _ = _collect_all_ctes(compiled.stmt_ast)
    used = _collect_used_names(sel, {c.name for c in all_ctes})
    base_cte = _pick_unique_alias("_p", used)
    cte_blocks: list[str] = []
    if all_ctes:
        cte_blocks.append(
            render_cte_list(writer, all_ctes, render_stmt_recursive).removeprefix("WITH ")
        )
    inc_expr_map, outer_joins, remapped_obs = _build_nested_json_ctes(
        writer,
        sel,
        base_cte,
        used,
        cte_blocks,
        flags=(allow_seq, unfiltered, include_secrets),
    )
    root_obj = render_nested_plan_json(
        plan, base_cte, inc_expr_map, sel.explicit_columns, include_secrets=include_secrets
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
    return _finish_server_json(compiled, writer, wrapped)


def _finish_server_json(compiled: CompiledQuery, writer: SqlWriter, wrapped: str) -> CompiledQuery:
    p_types, c_tags = tuple(writer.param_types), tuple(writer.custom_tags)
    return replace(
        compiled,
        sql=wrapped,
        params=tuple(writer.params),
        param_types=p_types,
        param_oids=tuple(writer.param_oids),
        custom_tags=c_tags,
        shape_hash=compute_shape_hash(wrapped, p_types, custom_tags=c_tags),
        is_server_json=True,
        result_formats=[],
    )


def _wrap_write_with_server_json(
    compiled: CompiledQuery,
    stmt: WriteWithQuery[object],
    row_expr: str,
    *,
    single: bool,
    tag_suffix: str,
) -> CompiledQuery:
    all_ctes, main_stmt = _collect_all_ctes(stmt)
    if not isinstance(main_stmt, (Select, SetOp, Returning)):
        raise QueryBuildError(
            "wrap_server_json() requires a SELECT query or DML with returning(...)"
        )
    bound_vals = (
        {n: v for n, v in zip(compiled.param_names, compiled.params, strict=True) if n}
        if any(compiled.param_names)
        else None
    )
    writer = SqlWriter(
        search_path=compiled.search_path,
        bound_values=bound_vals,
        subquery_renderer=render_stmt_recursive,
    )
    cte_sql = render_cte_list(writer, all_ctes, render_stmt_recursive)
    main_sql = render_stmt_recursive(writer, main_stmt, False)
    proj = f"SELECT {row_expr}" if single else f"SELECT coalesce(json_agg({row_expr}), '[]'::json)"
    wrapped = (
        f"{cte_sql},\n{format_cte_block('_pgdorm_j', main_sql)}\n{proj}\nFROM _pgdorm_j{tag_suffix}"
    )
    return _finish_server_json(compiled, writer, wrapped)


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
        sel.includes or sel.include_slots or isinstance(sel.into_target, NestedIntoTarget)
    ):
        return _compile_nested_select_json(
            compiled, sel, single=single, include_secrets=include_secrets, tag_suffix=tag_suffix
        )
    if isinstance(compiled.stmt_ast, WriteWithQuery):
        obj_expr = flat_obj_override(compiled.stmt_ast, include_secrets=include_secrets)
        row_expr = obj_expr if obj_expr is not None else "row_to_json(_pgdorm_j)"
        return _wrap_write_with_server_json(
            compiled, compiled.stmt_ast, row_expr, single=single, tag_suffix=tag_suffix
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
    if upper_head.startswith(("INSERT", "UPDATE", "DELETE", "MERGE")):
        proj = (
            f"SELECT {row_expr}" if single else f"SELECT coalesce(json_agg({row_expr}), '[]'::json)"
        )
        wrapped = (
            f"WITH {format_cte_block('_pgdorm_j', body_sql)}\n{proj}\nFROM _pgdorm_j{tag_suffix}"
        )
    elif single:
        wrapped = f"SELECT {row_expr}\nFROM (\n{indent_sql(body_sql)}\n) AS _pgdorm_j{tag_suffix}"
    else:
        wrapped = (
            f"SELECT coalesce(json_agg({row_expr}), '[]'::json)\n"
            f"FROM (\n{indent_sql(body_sql)}\n) AS _pgdorm_j{tag_suffix}"
        )
    new_hash = compute_shape_hash(wrapped, compiled.param_types, custom_tags=compiled.custom_tags)
    return replace(
        compiled, sql=wrapped, shape_hash=new_hash, is_server_json=True, result_formats=[]
    )
