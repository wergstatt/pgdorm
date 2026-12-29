"""Decorrelated CTE PostgreSQL server-side JSON compiler (`JsonMode.SERVER`)."""

from dataclasses import dataclass, replace

from pgdorm.model import QueryBuildError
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
from pgdorm.query._compile._compile_cte import format_with_clause, render_cte_blocks
from pgdorm.query._compile._compile_includes import lint_include_specs
from pgdorm.query._compile._compile_json_obj import (
    flat_obj_override,
    render_include_item_json,
    render_nested_plan_json,
)
from pgdorm.query._compile._compile_nested_inc import pick_unique_cte
from pgdorm.query._compile._compile_select import (
    _emit_plain_select,
    emit_select_parts,
    validate_row_lock,
    validate_unordered_limit,
)
from pgdorm.query._compile._compile_select_inc import (
    _build_distinct_base_items,
    _build_distinct_col_map,
    _build_distinct_expr_map,
    _distinct_needs_lateral_fallback,
    _effective_include_slots,
    _find_mapped_order_col,
    build_distinct_lateral_sql,
    emit_decorrelated_includes,
)
from pgdorm.query._compile._compiled import CompiledQuery
from pgdorm.query._compile._shape_hash import compute_shape_hash
from pgdorm.query._compile._sql_fmt import format_cte_block
from pgdorm.query._compile._writer import SqlWriter, indent_sql

_pick_unique_alias = pick_unique_cte
_ = (_build_distinct_base_items, _build_distinct_col_map)


@dataclass(frozen=True, kw_only=True, slots=True)
class ServerJsonIncludeStrategy:
    """`json_agg` / `jsonb_agg` include strategy for 1-RTT `JsonMode.SERVER`."""

    include_secrets: bool = False
    as_cte: bool = True

    def _item_sql(self, inc: IncludeSpec, slot: NestedIncludeSlot) -> str:
        return render_include_item_json(
            unwrap_table_cls(inc.target),
            source_alias_name(inc.target),
            slot.elem_cls,
            slot.col_names,
            include_secrets=self.include_secrets,
        )

    def equi_aggs_and_cols(
        self, inc: IncludeSpec, slot: NestedIncludeSlot, join_alias: str, order_sql: str
    ) -> tuple[list[str], list[str]]:
        j_q = quote_ident(join_alias)
        if inc.to_one:
            return [f"{self._item_sql(inc, slot)} AS items"], [f"{j_q}.items"]
        return (
            [f"json_agg({self._item_sql(inc, slot)}{order_sql}) AS items"],
            [f"coalesce({j_q}.items, '[]'::json)"],
        )

    def lateral_sub_and_cols(
        self,
        writer: SqlWriter,
        inc: IncludeSpec,
        slot: NestedIncludeSlot,
        join_alias: str,
        sql_parts: tuple[str, str, str],
        *,
        distinct: bool = False,
    ) -> tuple[str, list[str]]:
        from_sql, where_line, order_s = sql_parts
        raw_item = self._item_sql(inc, slot)
        j_q = quote_ident(join_alias)
        if inc.to_one:
            item_sql = f"({raw_item})::jsonb" if distinct else raw_item
            return f"SELECT {item_sql} AS items\nFROM {from_sql}{where_line}", [f"{j_q}.items"]
        agg_fn, empty_lit, item_sql, col_expr = (
            ("jsonb_agg", "'[]'::jsonb", f"({raw_item})::jsonb", f"{j_q}.items")
            if distinct
            else ("json_agg", "'[]'::json", raw_item, f"coalesce({j_q}.items, '[]'::json)")
        )
        if inc.limit is not None:
            lim_ph = writer.bind_value(inc.limit, "int8")
            ord_line = f"\nORDER BY {order_s}" if order_s else ""
            inner = (
                f"SELECT {item_sql} AS _item\nFROM {from_sql}{where_line}{ord_line}\nLIMIT {lim_ph}"
            )
            sub = (
                f"SELECT coalesce({agg_fn}(_sub._item), {empty_lit}) AS items\n"
                f"FROM (\n{indent_sql(inner)}\n) AS _sub"
            )
            return sub, [col_expr]
        agg_ord = f" ORDER BY {order_s}" if order_s else ""
        sub = (
            f"SELECT coalesce({agg_fn}({item_sql}{agg_ord}), {empty_lit}) AS items\n"
            f"FROM {from_sql}{where_line}"
        )
        return sub, [col_expr]


def _strip_op_tag(sql: str, op_tag: str | None) -> tuple[str, str]:
    if op_tag is not None:
        marker = f"\n/* op:{op_tag} */"
        if sql.endswith(marker):
            return sql[: -len(marker)], marker
    return sql, ""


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
    strategy = ServerJsonIncludeStrategy(include_secrets=include_secrets)
    if _distinct_needs_lateral_fallback(sel):
        if any(inc.children for inc in sel.includes):
            raise QueryBuildError(
                "SELECT DISTINCT with nested includes requires projecting the parent join key"
            )
        slots = _effective_include_slots(sel)
        has_page = sel.limit_val is not None or sel.offset_val is not None
        body_sql, _ = build_distinct_lateral_sql(
            writer,
            sel,
            emit_select_parts,
            slots,
            strategy,
            lambda idx, _inc: _pick_unique_alias(f"_c{idx}", used),
            flags=(allow_seq, unfiltered, True, has_page),
        )
        col_map = _build_distinct_col_map(sel)
        expr_map = _build_distinct_expr_map(sel)
        inc_expr_map = {inc.alias: f"{base_cte}._i{idx}" for idx, (inc, _) in enumerate(slots)}
        remapped_obs = [
            mapped
            for spec in sel.order_by_specs
            if (mapped := _find_mapped_order_col(spec, col_map, base_cte, expr_map=expr_map))
            is not None
        ]
        cte_blocks.append(format_cte_block(base_cte, body_sql, materialized=True))
        return inc_expr_map, [], remapped_obs
    outer_joins, _, inc_expr_map, remapped_obs = emit_decorrelated_includes(
        writer, sel, base_cte, used, cte_blocks, strategy, _emit_plain_select, flags=flags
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
    is_rec, cte_blocks = (
        render_cte_blocks(writer, all_ctes, render_stmt_recursive) if all_ctes else (False, [])
    )
    inc_expr_map, outer_joins, remapped_obs = _build_nested_json_ctes(
        writer, sel, base_cte, used, cte_blocks, flags=(allow_seq, unfiltered, include_secrets)
    )
    root_obj = render_nested_plan_json(
        plan, base_cte, inc_expr_map, sel.explicit_columns, include_secrets=include_secrets
    )
    with_prefix = format_with_clause(is_rec, cte_blocks)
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
    return _finish_server_json(compiled, writer, "\n".join(lines) + tag_suffix)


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
    is_rec, cte_blocks = render_cte_blocks(writer, all_ctes, render_stmt_recursive)
    main_sql = render_stmt_recursive(writer, main_stmt, False)
    cte_blocks.append(format_cte_block("_pgdorm_j", main_sql))
    proj = f"SELECT {row_expr}" if single else f"SELECT coalesce(json_agg({row_expr}), '[]'::json)"
    wrapped = f"{format_with_clause(is_rec, cte_blocks)}\n{proj}\nFROM _pgdorm_j{tag_suffix}"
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
