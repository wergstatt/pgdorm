"""`Select.include(...)` materialized-base CTE and structured `SELECT` lowering."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import assert_never

from pgdorm.model import (
    AliasedExpr,
    ColBase,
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
    ROWS_INCLUDE_STRATEGY,
    _IncludeAggStrategy,
    collect_col_refs,
    lint_include_specs,
    order_spec_suffix,
    render_lateral_with_strategy,
    render_strategy_include,
)
from pgdorm.query._compile._compile_nested_inc import (
    NestedIncludeEmitCtx,
    emit_nested_include_ctes,
    pick_unique_cte,
)
from pgdorm.query._compile._sql_fmt import Sql, SqlJoin, format_cte_block, render_sql_template
from pgdorm.query._compile._writer import SqlWriter, indent_sql

_collect_on_expr_col_refs = collect_col_refs


@dataclass(frozen=True, kw_only=True, slots=True)
class RenderedSelectParts:
    """Structured clause decomposition of a single `SELECT` block without string splicing."""

    distinct_prefix: str
    projections: tuple[str, ...]
    from_sql: str
    joins: tuple[str, ...]
    where_sql: str
    tail_lines: tuple[str, ...]

    def render(self) -> str:
        lines = [
            f"SELECT {self.distinct_prefix}{', '.join(self.projections)}",
            f"FROM {self.from_sql}",
            *self.joins,
        ]
        if self.where_sql:
            lines.append(f"WHERE {self.where_sql}")
        lines.extend(self.tail_lines)
        return "\n".join(lines)


def _pick_base_cte_name(sel: Select[object]) -> str:
    used = {
        *((source_alias_name(sel.source),) if sel.source is not None else ()),
        *(source_alias_name(j.target) for j in sel.joins),
        *(lat.source.alias_name for lat in sel.laterals),
    }
    return pick_unique_cte("_pgd_inc_base", used)


def _find_mapped_order_col(
    spec: OrderSpec,
    base_col_map: Mapping[tuple[str, str], str],
    base_cte: str,
    *,
    expr_map: Mapping[ExprNode, str] | None = None,
) -> str | None:
    expr = spec.expr
    mapped: str | None = None
    if isinstance(expr, ColBase):
        mapped = base_col_map.get(_col_owner_key(expr))
    elif isinstance(expr, AliasedExpr):
        mapped = base_col_map.get(("@alias", expr.name))
    if mapped is None and expr_map is not None:
        mapped = expr_map.get(expr.to_expr_node())
    return f"{base_cte}.{mapped} {order_spec_suffix(spec)}" if mapped is not None else None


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
    collect_col_refs(inc.on_expr.node, refs)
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
            remapped_obs.append(f"{base_cte}.{ob_alias} {order_spec_suffix(spec)}")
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
            if packed or inc.to_one
            else tuple(
                i
                for i, c in enumerate(cols)
                if c in meta.columns and meta.columns[c].pg_type.endswith("[]")
            )
        ),
        children=child_slots,
        field_order=(*cols, *(c.field_name for c in child_slots)),
        packed_record=packed,
        to_one=inc.to_one,
        optional=inc.to_one_nullable,
    )


def _effective_include_slots(
    sel: Select[object],
) -> list[tuple[IncludeSpec, NestedIncludeSlot]]:
    bound = {inc.alias for inc, _ in sel.include_slots} if sel.include_slots else set()
    pairs = list(sel.include_slots)
    for inc in sel.includes:
        if inc.alias not in bound:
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
            collect_col_refs(inc.on_expr.node, refs)
            if any(
                rt != t_alias and rt in outer_aliases and (rt, rc) not in projected
                for rt, rc in refs
            ):
                return True
    return any(
        not isinstance(spec.expr, ColBase) or _col_owner_key(spec.expr) not in projected
        for spec in sel.order_by_specs
    )


def _build_distinct_col_map(sel: Select[object]) -> dict[tuple[str, str], str]:
    out: dict[tuple[str, str], str] = {}
    for i, col in enumerate(sel.explicit_columns):
        if isinstance(col, ColBase):
            out[_col_owner_key(col)] = f"_c{i}"
        elif isinstance(col, AliasedExpr):
            out[("@alias", col.name)] = f"_c{i}"
    return out


def _build_distinct_expr_map(sel: Select[object]) -> dict[ExprNode, str]:
    return {
        col.to_expr_node(): f"_c{i}"
        for i, col in enumerate(sel.explicit_columns)
        if isinstance(col, (ExprBase, AliasedExpr))
    }


def _build_distinct_base_items(sel: Select[object]) -> tuple[object, ...]:
    return tuple(
        item.inner.alias(f"_c{i}")
        if isinstance(item, AliasedExpr)
        else (item.alias(f"_c{i}") if isinstance(item, ExprBase) else item)
        for i, item in enumerate(sel.explicit_columns)
    )


def order_item_sql(writer: SqlWriter, spec: OrderSpec, proj_aliases: set[str]) -> str:
    """Render one `ORDER BY` item honoring projected `AliasedExpr` identifiers."""
    if isinstance(spec.expr, AliasedExpr) and spec.expr.name in proj_aliases:
        return f"{quote_ident(spec.expr.name)} {order_spec_suffix(spec)}"
    return writer.write_order_spec(spec, use_cache=True)


def reverse_order_spec(spec: OrderSpec) -> OrderSpec:
    """Invert sort direction and NULLS FIRST/LAST for backward keyset pagination."""
    return replace(
        spec,
        descending=not spec.descending,
        nulls_first=spec.nulls_last,
        nulls_last=spec.nulls_first,
    )


def render_order_clause(writer: SqlWriter, sel: Select[object], *, reverse_order: bool) -> str:
    """Render `ORDER BY ...` body honoring projected `AliasedExpr` references and seek reversal."""
    proj_aliases = {item.name for item in sel.explicit_columns if isinstance(item, AliasedExpr)}
    specs = (
        tuple(reverse_order_spec(o) for o in sel.order_by_specs)
        if reverse_order
        else sel.order_by_specs
    )
    return ", ".join(order_item_sql(writer, o, proj_aliases) for o in specs)


def _append_distinct_tail(
    writer: SqlWriter,
    sel: Select[object],
    order_sel: Select[object],
    tail_lines: list[str],
    *,
    emit_order: bool,
) -> None:
    if emit_order and sel.order_by_specs:
        writer.reuse_exprs = bool(sel.group_by_items or sel.distinct_on)
        rev = sel.seek_spec is not None and sel.seek_spec.before and sel.limit_val is not None
        tail_lines.append(f"ORDER BY {render_order_clause(writer, order_sel, reverse_order=rev)}")
    if sel.limit_val is not None:
        tail_lines.append(f"LIMIT {writer.bind_limit_or_offset(sel.limit_val, label='limit()')}")
    if sel.offset_val is not None:
        tail_lines.append(f"OFFSET {writer.bind_limit_or_offset(sel.offset_val, label='offset()')}")


def build_distinct_lateral_sql(
    writer: SqlWriter,
    sel: Select[object],
    emit_parts: Callable[..., RenderedSelectParts],
    slots: Sequence[tuple[IncludeSpec, NestedIncludeSlot]],
    strategy: _IncludeAggStrategy,
    pick_alias: Callable[[int, IncludeSpec], str],
    *,
    flags: tuple[bool, bool, bool, bool],
) -> tuple[str, int]:
    """Compose `SELECT DISTINCT ... CROSS JOIN LATERAL ...` over `RenderedSelectParts`."""
    allow_seq, unfiltered, alias_base_cols, emit_order = flags
    root_alias = source_alias_name(sel.source) if sel.source else ""
    base_sel = replace(
        sel,
        explicit_columns=_build_distinct_base_items(sel)
        if alias_base_cols
        else sel.explicit_columns,
        includes=(),
        include_slots=(),
        limit_val=None,
        offset_val=None,
        into_target=None,
    )
    with writer.scope(qualify_cols=True, reset_cache=True):
        parts = emit_parts(
            writer, base_sel, allow_seq=allow_seq, unfiltered=unfiltered, emit_order_by=False
        )
        lat_joins: list[str] = []
        inc_projs: list[str] = []
        for idx, (inc, slot) in enumerate(slots):
            j_sql, raw_cols = render_lateral_with_strategy(
                writer,
                inc,
                slot,
                strategy,
                pick_alias(idx, inc),
                root_alias,
                unfiltered=unfiltered,
            )
            lat_joins.append(j_sql)
            if alias_base_cols:
                base = len(inc_projs)
                inc_projs.extend(f"{c} AS _i{base + j}" for j, c in enumerate(raw_cols))
            else:
                inc_projs.extend(raw_cols)
        tail = list(parts.tail_lines)
        _append_distinct_tail(writer, sel, base_sel, tail, emit_order=emit_order)
        merged = replace(
            parts,
            projections=(*parts.projections, *inc_projs),
            joins=(*parts.joins, *lat_joins),
            tail_lines=tuple(tail),
        )
        return merged.render(), len(inc_projs)


def _render_distinct_lateral_select(
    writer: SqlWriter,
    sel: Select[object],
    emit_parts: Callable[..., RenderedSelectParts],
    *,
    allow_seq: bool,
    unfiltered: bool,
) -> str:
    needs_seek_rev = (
        sel.seek_spec is not None and sel.seek_spec.before and sel.limit_val is not None
    )
    sql, n_inc = build_distinct_lateral_sql(
        writer,
        sel,
        emit_parts,
        _effective_include_slots(sel),
        ROWS_INCLUDE_STRATEGY,
        lambda _idx, inc: f"_inc_{inc.alias}",
        flags=(allow_seq, unfiltered, needs_seek_rev, True),
    )
    if not needs_seek_rev:
        return sql
    col_map = _build_distinct_col_map(sel)
    expr_map = _build_distinct_expr_map(sel)
    outer_cols = [
        f"_pgd_seek._c{i} AS {quote_ident(item.name)}"
        if isinstance(item, AliasedExpr)
        else f"_pgd_seek._c{i}"
        for i, item in enumerate(sel.explicit_columns)
    ]
    outer_cols.extend(f"_pgd_seek._i{k}" for k in range(n_inc))
    outer_obs = [
        m
        for spec in sel.order_by_specs
        if (m := _find_mapped_order_col(spec, col_map, "_pgd_seek", expr_map=expr_map)) is not None
    ]
    ob_line = f"\nORDER BY {', '.join(outer_obs)}" if outer_obs else ""
    return f"SELECT {', '.join(outer_cols)}\nFROM (\n{indent_sql(sql)}\n) AS _pgd_seek{ob_line}"


def _append_base_cte_blocks(
    cte_blocks: list[str], used: set[str], base_cte: str, base_sql: str, *, needs_rid: bool
) -> None:
    if needs_rid:
        raw_cte = pick_unique_cte(f"{base_cte}_raw", used)
        cte_blocks.append(format_cte_block(raw_cte, base_sql))
        rid_sql = f"SELECT {raw_cte}.*, row_number() OVER () AS _pgd_rid\nFROM {raw_cte}"
        cte_blocks.append(format_cte_block(base_cte, rid_sql, materialized=True))
    else:
        cte_blocks.append(format_cte_block(base_cte, base_sql, materialized=True))


def render_inc_base_sql(
    writer: SqlWriter,
    sel: Select[object],
    base_projs: list[tuple[object, str]],
    emit_plain: Callable[..., str],
    *,
    allow_seq: bool,
    unfiltered: bool,
) -> str:
    """Render the materialized parent base CTE query for `Select.include(...)`."""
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
        sel, explicit_columns=base_items, includes=(), include_slots=(), into_target=None
    )
    qual = True if bool(sel.joins or sel.laterals or sel.asof_joins or sel.knn_joins) else None
    with writer.scope(qualify_cols=qual):
        return emit_plain(
            writer,
            base_sel,
            exists_mode=False,
            allow_seq=allow_seq,
            unfiltered=unfiltered,
            emit_order_by=keep_inner_order,
            outer_reorders=True,
        )


def emit_decorrelated_includes(
    writer: SqlWriter,
    sel: Select[object],
    base_cte: str,
    used_names: set[str],
    cte_blocks: list[str],
    strategy: _IncludeAggStrategy,
    emit_plain: Callable[..., str],
    *,
    flags: tuple[bool, bool, bool],
) -> tuple[list[str], list[str], dict[str, str], list[str]]:
    """Run shared base-CTE projection, ordering, and multi-level/1-level include lowering."""
    allow_seq, unfiltered, include_secrets = flags
    effective_slots = _effective_include_slots(sel)
    needs_rid = any(slot.packed_record and inc.on_expr is not None for inc, slot in effective_slots)
    base_projs, base_col_map = _build_inc_base_projections(sel)
    remapped_obs = _build_remapped_order_by(sel, base_projs, base_col_map, base_cte)
    base_sql = render_inc_base_sql(
        writer, sel, base_projs, emit_plain, allow_seq=allow_seq, unfiltered=unfiltered
    )
    _append_base_cte_blocks(cte_blocks, used_names, base_cte, base_sql, needs_rid=needs_rid)
    nested_ctx = NestedIncludeEmitCtx(
        writer=writer,
        used_names=used_names,
        cte_blocks=cte_blocks,
        unfiltered=unfiltered,
        json_mode=strategy.as_cte,
        include_secrets=include_secrets,
    )
    inc_joins: list[str] = []
    inc_cols: list[str] = []
    inc_expr_map: dict[str, str] = {}
    for idx, (inc, slot) in enumerate(effective_slots):
        pfx = f"_c{idx}" if strategy.as_cte else f"_inc_{idx}"
        if slot.packed_record:
            j_sql, j_expr = emit_nested_include_ctes(
                nested_ctx,
                inc,
                slot,
                parent_cte=base_cte,
                parent_col_map=base_col_map,
                parent_rid_col="_pgd_rid" if needs_rid else None,
                prefix=pfx,
            )
            inc_joins.append(j_sql)
            inc_cols.append(j_expr)
            inc_expr_map[inc.alias] = j_expr
            continue
        j_alias = (
            pick_unique_cte(f"_c{idx}", used_names) if strategy.as_cte else f"_inc_{inc.alias}"
        )
        cte_sql, j_sql, j_cols = render_strategy_include(
            writer,
            inc,
            slot,
            strategy,
            base_col_map,
            j_alias,
            base_cte=base_cte,
            unfiltered=unfiltered,
        )
        if cte_sql is not None:
            cte_blocks.append(cte_sql)
        inc_joins.append(j_sql)
        inc_cols.extend(j_cols)
        inc_expr_map[inc.alias] = j_cols[0]
    return inc_joins, inc_cols, inc_expr_map, remapped_obs


def compile_select_with_includes_parts(
    writer: SqlWriter,
    sel: Select[object],
    emit_plain: Callable[..., str],
    emit_parts: Callable[..., RenderedSelectParts],
    *,
    allow_seq: bool,
    unfiltered: bool,
) -> tuple[list[str], str]:
    """Lower `Select.include(...)` to `(cte_blocks, outer_select_sql)`."""
    lint_include_specs(sel.includes, allow_seq_scan=allow_seq)
    if _distinct_needs_lateral_fallback(sel):
        if any(inc.children for inc in sel.includes):
            raise QueryBuildError(
                "SELECT DISTINCT with nested includes requires projecting the parent join key"
            )
        return [], _render_distinct_lateral_select(
            writer, sel, emit_parts, allow_seq=allow_seq, unfiltered=unfiltered
        )
    base_cte = _pick_base_cte_name(sel)
    used_names: set[str] = {base_cte, *_outer_source_aliases(sel)}
    cte_blocks: list[str] = []
    inc_joins, inc_cols, _, remapped_obs = emit_decorrelated_includes(
        writer,
        sel,
        base_cte,
        used_names,
        cte_blocks,
        ROWS_INCLUDE_STRATEGY,
        emit_plain,
        flags=(allow_seq, unfiltered, False),
    )
    outer_cols = [
        f"{base_cte}._c{i} AS {quote_ident(item.name)}"
        if isinstance(item, AliasedExpr)
        else f"{base_cte}._c{i}"
        for i, item in enumerate(sel.explicit_columns)
    ]
    outer_cols.extend(inc_cols)
    outer_lines = [
        render_sql_template(t"SELECT {SqlJoin(outer_cols)}\nFROM {Sql(base_cte)}"),
        *inc_joins,
    ]
    if remapped_obs:
        outer_lines.append("ORDER BY " + ", ".join(remapped_obs))
    return cte_blocks, "\n".join(outer_lines)
