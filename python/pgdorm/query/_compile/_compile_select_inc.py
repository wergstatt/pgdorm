"""`Select.include(...)` materialized-base CTE lowering helpers."""

from collections.abc import Callable
from dataclasses import replace
from typing import assert_never

from pgdorm.model import (
    AliasedExpr,
    ColBase,
    ColNode,
    ExprBase,
    ExprNode,
    OrderSpec,
    QueryBuildError,
    TableAlias,
    TableInfo,
    TypeTableAlias,
)
from pgdorm.query._ast import (
    Cte,
    CteRef,
    FromSource,
    FuncSource,
    IncludeSpec,
    LateralSource,
    RecursiveCte,
    Select,
    UnnestSource,
    WriteCte,
    is_concrete_table,
    source_alias_name,
    unwrap_table_cls,
)
from pgdorm.query._clauses import NestedIncludeSlot, quote_ident
from pgdorm.query._compile._compile_includes import (
    _append_target_filters,
    include_agg_select,
    lint_include_specs,
    render_include_join_and_selects,
)
from pgdorm.query._compile._compile_nested_inc import (
    NestedIncludeEmitCtx,
    emit_nested_include_ctes,
    pick_unique_cte,
)
from pgdorm.query._compile._sql_fmt import Sql, SqlJoin, format_cte_block, render_sql_template
from pgdorm.query._compile._writer import SqlWriter, indent_sql


def _order_suffix(spec: OrderSpec) -> str:
    direction = "DESC" if spec.descending else "ASC"
    nulls = " NULLS FIRST" if spec.nulls_first else (" NULLS LAST" if spec.nulls_last else "")
    return f"{direction}{nulls}"


def _pick_base_cte_name(sel: Select[object]) -> str:
    used: set[str] = set()
    if sel.source is not None:
        used.add(source_alias_name(sel.source))
    for j in sel.joins:
        used.add(source_alias_name(j.target))
    for lat in sel.laterals:
        used.add(lat.source.alias_name)
    name = "_pgd_inc_base"
    suffix = 1
    while name in used:
        name = f"_pgd_inc_base_{suffix}"
        suffix += 1
    return name


def _find_mapped_order_col(
    spec: OrderSpec, base_col_map: dict[tuple[str, str], str], base_cte: str
) -> str | None:
    if isinstance(spec.expr, ColBase):
        mapped = base_col_map.get(_col_owner_key(spec.expr))
        if mapped is not None:
            return f"{base_cte}.{mapped} {_order_suffix(spec)}"
    return None


def _find_source_by_alias(sel: Select[object], alias: str) -> FromSource:
    if sel.source is not None and source_alias_name(sel.source) == alias:
        return sel.source
    for j in sel.joins:
        if source_alias_name(j.target) == alias:
            return j.target
    assert sel.source is not None
    return sel.source


def _outer_source_aliases(sel: Select[object]) -> dict[str, FromSource]:
    out: dict[str, FromSource] = {}
    if sel.source is not None:
        out[source_alias_name(sel.source)] = sel.source
    for j in sel.joins:
        out[source_alias_name(j.target)] = j.target
    return out


def _resolve_source_col(src: FromSource, col_name: str) -> object:
    if is_concrete_table(src):
        col = unwrap_table_cls(src).__pg_meta__.columns[col_name]
        return (
            col.for_alias(src.alias_name) if isinstance(src, (TableAlias, TypeTableAlias)) else col
        )
    if isinstance(
        src, (Cte, WriteCte, RecursiveCte, CteRef, UnnestSource, LateralSource, FuncSource)
    ):
        return src.col(col_name)
    assert_never(src)


def _collect_on_expr_col_refs(node: ExprNode, out: list[tuple[str, str]]) -> None:
    if isinstance(node, ColNode) and node.table is not None:
        out.append((node.table, node.name))
        return
    for child in node.children():
        _collect_on_expr_col_refs(child, out)


def _append_on_expr_cols(
    inc: IncludeSpec,
    outer_sources: dict[str, FromSource],
    base_projs: list[tuple[object, str]],
    base_col_map: dict[tuple[str, str], str],
) -> None:
    if inc.on_expr is None:
        return
    t_alias = source_alias_name(inc.target)
    refs: list[tuple[str, str]] = []
    _collect_on_expr_col_refs(inc.on_expr.node, refs)
    for ref_tbl, ref_col in refs:
        if (
            ref_tbl != t_alias
            and ref_tbl in outer_sources
            and (ref_tbl, ref_col) not in base_col_map
        ):
            cname = f"_c{len(base_projs)}"
            base_projs.append((_resolve_source_col(outer_sources[ref_tbl], ref_col), cname))
            base_col_map[(ref_tbl, ref_col)] = cname


def _append_unprojected_inc_keys(
    sel: Select[object],
    base_projs: list[tuple[object, str]],
    base_col_map: dict[tuple[str, str], str],
) -> None:
    root_alias = source_alias_name(sel.source) if sel.source else ""
    outer_sources = _outer_source_aliases(sel)
    k_idx = 0
    for inc in sel.includes:
        p_alias = inc.parent_alias or root_alias
        is_comp = len(inc.parent_cols) > 1
        for pc in inc.parent_cols:
            if (p_alias, pc) in base_col_map:
                continue
            cname = f"_k{k_idx}" if is_comp else f"_c{len(base_projs)}"
            k_idx += int(is_comp)
            base_projs.append((_resolve_source_col(_find_source_by_alias(sel, p_alias), pc), cname))
            base_col_map[(p_alias, pc)] = cname
        _append_on_expr_cols(inc, outer_sources, base_projs, base_col_map)


def _build_inc_base_projections(
    sel: Select[object],
) -> tuple[list[tuple[object, str]], dict[tuple[str, str], str]]:
    base_projs: list[tuple[object, str]] = []
    base_col_map: dict[tuple[str, str], str] = {}
    for idx, col in enumerate(sel.explicit_columns):
        cname = f"_c{idx}"
        base_projs.append((col, cname))
        if isinstance(col, ColBase):
            base_col_map[_col_owner_key(col)] = cname
    _append_unprojected_inc_keys(sel, base_projs, base_col_map)
    return base_projs, base_col_map


def _build_remapped_order_by(
    sel: Select[object],
    base_projs: list[tuple[object, str]],
    base_col_map: dict[tuple[str, str], str],
    base_cte: str,
) -> list[str]:
    remapped_obs: list[str] = []
    for ob_idx, spec in enumerate(sel.order_by_specs):
        mapped_ob = _find_mapped_order_col(spec, base_col_map, base_cte)
        if mapped_ob is not None:
            remapped_obs.append(mapped_ob)
        else:
            ob_alias = f"_ob{ob_idx}"
            base_projs.append((spec.expr, ob_alias))
            remapped_obs.append(f"{base_cte}.{ob_alias} {_order_suffix(spec)}")
    return remapped_obs


def _col_owner_key(col: ColBase) -> tuple[str, str]:
    owner = col.table_alias
    if owner is None:
        meta = TableInfo.try_of(col.owner)
        owner = meta.table if meta is not None else ""
    return owner, col.name


def _default_include_slot(inc: IncludeSpec, *, ancestor_packed: bool = False) -> NestedIncludeSlot:
    tbl = unwrap_table_cls(inc.target)
    meta = tbl.__pg_meta__
    cols = list(meta.columns.keys())
    if meta.optimistic_lock and "xmin" not in cols:
        cols.append("xmin")
    packed = ancestor_packed or bool(inc.children)
    child_slots = tuple(_default_include_slot(c, ancestor_packed=True) for c in inc.children)
    return NestedIncludeSlot(
        field_name=inc.alias,
        alias=inc.alias,
        elem_cls=tbl,
        col_indices=(),
        col_names=tuple(cols),
        row_wrapped_cols=(
            ()
            if packed
            else tuple(
                i
                for i, c in enumerate(cols)
                if c in meta.columns and meta.columns[c].pg_type.endswith("[]")
            )
        ),
        children=child_slots,
        field_order=(*cols, *(c.field_name for c in child_slots)),
        packed_record=packed,
    )


def _effective_include_slots(
    sel: Select[object],
) -> list[tuple[IncludeSpec, NestedIncludeSlot]]:
    if sel.include_slots:
        bound = {inc.alias for inc, _ in sel.include_slots}
        pairs = list(sel.include_slots)
    else:
        bound = set()
        pairs = []
    for inc in sel.includes:
        if inc.alias in bound:
            continue
        pairs.append((inc, _default_include_slot(inc)))
    return pairs


def _distinct_needs_lateral_fallback(sel: Select[object]) -> bool:
    if not sel.distinct_flag:
        return False
    projected = {_col_owner_key(c) for c in sel.explicit_columns if isinstance(c, ColBase)}
    root_alias = source_alias_name(sel.source) if sel.source else ""
    outer_aliases = set(_outer_source_aliases(sel))
    for inc in sel.includes:
        p_alias = inc.parent_alias or root_alias
        if any((p_alias, pc) not in projected for pc in inc.parent_cols):
            return True
        if inc.on_expr is not None:
            t_alias = source_alias_name(inc.target)
            refs: list[tuple[str, str]] = []
            _collect_on_expr_col_refs(inc.on_expr.node, refs)
            if any(
                rt != t_alias and rt in outer_aliases and (rt, rc) not in projected
                for rt, rc in refs
            ):
                return True
    return any(
        not isinstance(spec.expr, ColBase) or _col_owner_key(spec.expr) not in projected
        for spec in sel.order_by_specs
    )


def _render_distinct_lateral_select(
    writer: SqlWriter,
    sel: Select[object],
    emit_plain: Callable[..., str],
    *,
    allow_seq: bool,
    unfiltered: bool,
) -> str:
    root_alias = source_alias_name(sel.source) if sel.source else ""
    prev_qual = writer.qualify_cols
    writer.qualify_cols = True
    try:
        base_sel = replace(sel, includes=(), include_slots=(), into_target=None)
        base_sql = emit_plain(
            writer, base_sel, exists_mode=False, allow_seq=allow_seq, unfiltered=unfiltered
        )
        lines = base_sql.splitlines()
        inc_cols: list[str] = []
        inc_joins: list[str] = []
        for inc, slot in _effective_include_slots(sel):
            t_alias = source_alias_name(inc.target)
            t_cols = unwrap_table_cls(inc.target).__pg_meta__.columns
            j_alias = f"_inc_{inc.alias}"
            from_sql = writer.format_table_ref(inc.target)
            order_s = (
                " ORDER BY " + ", ".join(writer.write_order_spec(o) for o in inc.order_by)
                if inc.order_by
                else ""
            )
            aggs = [
                include_agg_select(t_alias, c, t_cols.get(c), order_sql=order_s, idx=i)
                for i, c in enumerate(slot.col_names)
            ]
            p_alias = inc.parent_alias or root_alias
            conds: list[str | ExprBase | ExprNode] = [
                f"{quote_ident(t_alias)}.{quote_ident(cc)} = "
                f"{quote_ident(p_alias)}.{quote_ident(pc)}"
                for pc, cc in zip(inc.parent_cols, inc.child_cols, strict=True)
            ]
            _append_target_filters(inc.target, inc.where_expr, conds, unfiltered=unfiltered)
            sub = (
                f"SELECT {', '.join(aggs)}\nFROM {from_sql}\n"
                f"WHERE {writer.render_conjunction(conds)}"
            )
            lat_sql = f"CROSS JOIN LATERAL (\n{indent_sql(sub)}\n) AS {quote_ident(j_alias)}"
            inc_joins.append(lat_sql)
            inc_cols.extend(f"{quote_ident(j_alias)}._a{i}" for i in range(len(slot.col_names)))
        lines[0] = f"{lines[0]}, {', '.join(inc_cols)}"
        insert_at = next(
            (
                i
                for i, ln in enumerate(lines)
                if ln.startswith(
                    ("WHERE ", "GROUP BY ", "HAVING ", "ORDER BY ", "LIMIT ", "OFFSET ")
                )
            ),
            len(lines),
        )
        lines[insert_at:insert_at] = inc_joins
        return "\n".join(lines)
    finally:
        writer.qualify_cols = prev_qual


def _append_base_cte_blocks(
    cte_blocks: list[str],
    used: set[str],
    base_cte: str,
    base_sql: str,
    *,
    needs_rid: bool,
) -> None:
    if needs_rid:
        raw_cte = pick_unique_cte(f"{base_cte}_raw", used)
        cte_blocks.append(format_cte_block(raw_cte, base_sql))
        rid_sql = f"SELECT {raw_cte}.*, row_number() OVER () AS _pgd_rid\nFROM {raw_cte}"
        cte_blocks.append(format_cte_block(base_cte, rid_sql, materialized=True))
    else:
        cte_blocks.append(format_cte_block(base_cte, base_sql, materialized=True))


def _render_inc_base_sql(
    writer: SqlWriter,
    sel: Select[object],
    base_projs: list[tuple[object, str]],
    emit_plain: Callable[..., str],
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
        return emit_plain(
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


def _emit_outer_include_joins(
    nested_ctx: NestedIncludeEmitCtx,
    effective_slots: list[tuple[IncludeSpec, NestedIncludeSlot]],
    base_col_map: dict[tuple[str, str], str],
    *,
    base_cte: str,
    needs_rid: bool,
) -> tuple[list[str], list[str]]:
    inc_joins: list[str] = []
    inc_cols: list[str] = []
    for idx, (inc, slot) in enumerate(effective_slots):
        if slot.packed_record:
            j_sql, j_expr = emit_nested_include_ctes(
                nested_ctx,
                inc,
                slot,
                parent_cte=base_cte,
                parent_col_map=base_col_map,
                parent_rid_col="_pgd_rid" if needs_rid else None,
                prefix=f"_inc_{idx}",
            )
            inc_joins.append(j_sql)
            inc_cols.append(j_expr)
        else:
            j_sql, j_cols = render_include_join_and_selects(
                nested_ctx.writer,
                inc,
                slot,
                base_col_map,
                base_cte=base_cte,
                unfiltered=nested_ctx.unfiltered,
            )
            inc_joins.append(j_sql)
            inc_cols.extend(j_cols)
    return inc_joins, inc_cols


def compile_select_with_includes(
    writer: SqlWriter,
    sel: Select[object],
    emit_plain: Callable[..., str],
    *,
    allow_seq: bool,
    unfiltered: bool,
) -> str:
    """Lower `Select.include(...)` to materialized base CTE + aggregate joins."""
    lint_include_specs(sel.includes, allow_seq_scan=allow_seq)
    if _distinct_needs_lateral_fallback(sel):
        if any(inc.children for inc in sel.includes):
            raise QueryBuildError(
                "SELECT DISTINCT with nested includes requires projecting the parent join key"
            )
        return _render_distinct_lateral_select(
            writer, sel, emit_plain, allow_seq=allow_seq, unfiltered=unfiltered
        )
    base_cte = _pick_base_cte_name(sel)
    base_projs, base_col_map = _build_inc_base_projections(sel)
    remapped_obs = _build_remapped_order_by(sel, base_projs, base_col_map, base_cte)
    base_sql = _render_inc_base_sql(
        writer, sel, base_projs, emit_plain, allow_seq=allow_seq, unfiltered=unfiltered
    )
    outer_cols = [
        f"{base_cte}._c{i} AS {quote_ident(item.name)}"
        if isinstance(item, AliasedExpr)
        else f"{base_cte}._c{i}"
        for i, item in enumerate(sel.explicit_columns)
    ]
    effective_slots = _effective_include_slots(sel)
    needs_rid = any(slot.packed_record and inc.on_expr is not None for inc, slot in effective_slots)
    used_names: set[str] = {base_cte, *_outer_source_aliases(sel)}
    cte_blocks: list[str] = []
    _append_base_cte_blocks(cte_blocks, used_names, base_cte, base_sql, needs_rid=needs_rid)
    nested_ctx = NestedIncludeEmitCtx(
        writer=writer, used_names=used_names, cte_blocks=cte_blocks, unfiltered=unfiltered
    )
    inc_joins, inc_cols = _emit_outer_include_joins(
        nested_ctx, effective_slots, base_col_map, base_cte=base_cte, needs_rid=needs_rid
    )
    outer_cols.extend(inc_cols)
    outer_lines = [
        "WITH " + ",\n".join(cte_blocks),
        render_sql_template(t"SELECT {SqlJoin(outer_cols)}\nFROM {Sql(base_cte)}"),
        *inc_joins,
    ]
    if remapped_obs:
        outer_lines.append("ORDER BY " + ", ".join(remapped_obs))
    return "\n".join(outer_lines)
