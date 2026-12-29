"""Temporal (`asof_join`, `knn_join`) and `Select.include(...)` SQL compilation helpers."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Protocol

from pgdorm.enums import AsofDirection, LateralJoinKind
from pgdorm.model import (
    ColBase,
    ColNode,
    ExprBase,
    ExprNode,
    OrderSpec,
    PgType,
    TableAlias,
    TypeTableAlias,
)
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
from pgdorm.query._clauses import NestedIncludeSlot, quote_ident
from pgdorm.query._compile._compile_joins import (
    default_filter_predicate,
    sti_discriminator_predicate,
)
from pgdorm.query._compile._sql_fmt import Sql, SqlJoin, format_cte_block, render_sql_template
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
    with writer.scope(qualify_cols=True):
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
            wheres.append(spec.where_expr)
        where_sql = writer.render_conjunction(wheres)
        lim_ph = writer.bind_value(1, "int8")
        inner = (
            f"SELECT {proj}\n"
            f"FROM {from_ref}\n"
            f"WHERE {where_sql}\n"
            f"ORDER BY {r_at} {order_dir}\n"
            f"LIMIT {lim_ph}"
        )
        return f"{kw} (\n{indent_sql(inner)}\n) AS {quote_ident(alias)} ON TRUE"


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
    with writer.scope(qualify_cols=True):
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
        wheres.append(spec.where_expr)
    where_sql = writer.render_conjunction(wheres)
    k_ph = writer.bind_value(spec.k, "int8")
    return (
        f"SELECT {proj}, {dist_expr} AS _pgdorm_dist\n"
        f"FROM {from_ref}\n"
        f"WHERE {where_sql}\n"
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
) -> list[str | ExprBase | ExprNode]:
    alias = source_alias_name(target)
    wheres: list[str | ExprBase | ExprNode] = [
        f"{quote_ident(alias)}.{quote_ident(r_col.name)} = {writer.render_expr(l_expr)}"
        for l_expr, r_col in by_pairs
    ]
    sti_p = sti_discriminator_predicate(target)
    if sti_p is not None:
        wheres.append(sti_p)
    df_p = default_filter_predicate(target, unfiltered=unfiltered)
    if df_p is not None:
        wheres.append(df_p)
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
    """Validate FK index coverage recursively on all `Select.include(...)` specs."""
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
        if inc.children:
            lint_include_specs(inc.children, allow_seq_scan=False)


def order_spec_suffix(spec: OrderSpec) -> str:
    """Format `ASC|DESC[ NULLS FIRST|LAST]` suffix for an `OrderSpec`."""
    direction = "DESC" if spec.descending else "ASC"
    nulls = " NULLS FIRST" if spec.nulls_first else (" NULLS LAST" if spec.nulls_last else "")
    return f"{direction}{nulls}"


def collect_col_refs(node: ExprNode, out: list[tuple[str, str]]) -> None:
    """Collect `(table, name)` pairs from qualified `ColNode`s in `node`."""
    if isinstance(node, ColNode) and node.table is not None:
        out.append((node.table, node.name))
        return
    for child in node.children():
        collect_col_refs(child, out)


class _IncludeAggStrategy(Protocol):
    """Strategy interface separating include relation lowering from row vs JSON aggregation."""

    @property
    def as_cte(self) -> bool: ...

    def equi_aggs_and_cols(
        self, inc: IncludeSpec, slot: NestedIncludeSlot, join_alias: str, order_sql: str
    ) -> tuple[list[str], list[str]]: ...

    def lateral_sub_and_cols(
        self,
        writer: SqlWriter,
        inc: IncludeSpec,
        slot: NestedIncludeSlot,
        join_alias: str,
        sql_parts: tuple[str, str, str],
        *,
        distinct: bool = False,
    ) -> tuple[str, list[str]]: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class RowsIncludeStrategy:
    """Columnar `array_agg(...)` include strategy for Python object/DTO hydration."""

    as_cte: bool = False

    def equi_aggs_and_cols(
        self, inc: IncludeSpec, slot: NestedIncludeSlot, join_alias: str, order_sql: str
    ) -> tuple[list[str], list[str]]:
        target_alias = source_alias_name(inc.target)
        t_cols = unwrap_table_cls(inc.target).__pg_meta__.columns
        j_q = quote_ident(join_alias)
        if inc.to_one:
            projs = [
                f"{quote_ident(target_alias)}.{quote_ident(c)} AS _a{i}"
                for i, c in enumerate(slot.col_names)
            ]
            return projs, [f"{j_q}._a{i}" for i in range(len(slot.col_names))]
        aggs = [
            include_agg_select(target_alias, c, t_cols.get(c), order_sql=order_sql, idx=i)
            for i, c in enumerate(slot.col_names)
        ]
        return aggs, [f"{j_q}._a{i}" for i in range(len(slot.col_names))]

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
        _ = distinct
        from_sql, where_line, order_s = sql_parts
        target_alias = source_alias_name(inc.target)
        t_cols = unwrap_table_cls(inc.target).__pg_meta__.columns
        j_q = quote_ident(join_alias)
        cols = [f"{j_q}._a{i}" for i in range(len(slot.col_names))]
        if inc.to_one:
            projs = ", ".join(
                f"{quote_ident(target_alias)}.{quote_ident(c)} AS _a{i}"
                for i, c in enumerate(slot.col_names)
            )
            return f"SELECT {projs}\nFROM {from_sql}{where_line}", cols
        if inc.limit is not None:
            lim_ph = writer.bind_value(inc.limit, "int8")
            order_line = f"\nORDER BY {order_s}" if order_s else ""
            lim_cols = ", ".join(
                f"{quote_ident(target_alias)}.{quote_ident(c)} AS _c{i}"
                for i, c in enumerate(slot.col_names)
            )
            lim_cte = f"SELECT {lim_cols}\nFROM {from_sql}{where_line}{order_line}\nLIMIT {lim_ph}"
            aggs = ", ".join(
                f"array_agg({include_agg_item(f'_lim._c{i}', t_cols.get(c))}) AS _a{i}"
                for i, c in enumerate(slot.col_names)
            )
            return f"WITH {format_cte_block('_lim', lim_cte)}\nSELECT {aggs}\nFROM _lim", cols
        order_agg = f" ORDER BY {order_s}" if order_s else ""
        aggs = ", ".join(
            include_agg_select(target_alias, c, t_cols.get(c), order_sql=order_agg, idx=i)
            for i, c in enumerate(slot.col_names)
        )
        return f"SELECT {aggs}\nFROM {from_sql}{where_line}", cols


ROWS_INCLUDE_STRATEGY = RowsIncludeStrategy()


def render_strategy_include(
    writer: SqlWriter,
    inc: IncludeSpec,
    slot: NestedIncludeSlot,
    strategy: _IncludeAggStrategy,
    base_col_map: Mapping[tuple[str, str], str],
    join_alias: str,
    *,
    base_cte: str,
    unfiltered: bool,
) -> tuple[str | None, str, list[str]]:
    """Lower one 1-level `IncludeSpec` (decorrelated equi-join or lateral) via `strategy`."""
    with writer.scope(qualify_cols=True):
        if inc.on_expr is not None or inc.limit is not None:
            join_sql, cols = render_lateral_with_strategy(
                writer,
                inc,
                slot,
                strategy,
                join_alias,
                (base_cte, base_col_map),
                unfiltered=unfiltered,
            )
            return None, join_sql, cols
        return _render_equi_with_strategy(
            writer,
            inc,
            slot,
            strategy,
            base_col_map,
            join_alias,
            base_cte=base_cte,
            unfiltered=unfiltered,
        )


_BINARY_CUSTOM_TYPES = frozenset({"custom:point", "custom:box", "custom:point[]", "custom:box[]"})
_TEXT_ONLY_INCL_TYPES = frozenset({"tsquery", "regconfig", "jsonpath"})


def _needs_custom_incl_cast(pg_t: str) -> bool:
    return (
        bool(pg_t)
        and (
            pg_t.startswith("custom:")
            or PgType.parse(pg_t).oid == 0
            or pg_t.rstrip("[]") in _TEXT_ONLY_INCL_TYPES
        )
        and pg_t not in _BINARY_CUSTOM_TYPES
    )


def include_agg_item(ref_sql: str, col: ColBase | None) -> str:
    """Format one column expression for `array_agg(...)` inside `Select.include()`."""
    pg_t = col.pg_type if col is not None else ""
    is_custom_cast = _needs_custom_incl_cast(pg_t)
    if pg_t.endswith("[]"):
        inner = f"cast({ref_sql} AS TEXT[])" if is_custom_cast else ref_sql
        return f"ROW({inner})"
    return f"cast({ref_sql} AS TEXT)" if is_custom_cast else ref_sql


def packed_record_item(ref_sql: str, col: ColBase | None) -> str:
    """Format one scalar column inside a packed `ROW(...)` nested include record."""
    pg_t = col.pg_type if col is not None else ""
    if not _needs_custom_incl_cast(pg_t):
        return ref_sql
    return f"cast({ref_sql} AS TEXT[])" if pg_t.endswith("[]") else f"cast({ref_sql} AS TEXT)"


def include_agg_select(
    alias: str, col_name: str, col: ColBase | None, *, order_sql: str = "", idx: int
) -> str:
    """Render `array_agg(<item><order>) AS _a<idx>` for one `Select.include()` column."""
    ref = f"{quote_ident(alias)}.{quote_ident(col_name)}"
    return f"array_agg({include_agg_item(ref, col)}{order_sql}) AS _a{idx}"


def _render_equi_with_strategy(
    writer: SqlWriter,
    inc: IncludeSpec,
    slot: NestedIncludeSlot,
    strategy: _IncludeAggStrategy,
    base_col_map: Mapping[tuple[str, str], str],
    join_alias: str,
    *,
    base_cte: str,
    unfiltered: bool,
) -> tuple[str | None, str, list[str]]:
    target_alias = source_alias_name(inc.target)
    order_sql = (
        " ORDER BY " + ", ".join(writer.write_order_spec(o) for o in inc.order_by)
        if inc.order_by
        else ""
    )
    agg_exprs, outer_cols = strategy.equi_aggs_and_cols(inc, slot, join_alias, order_sql)
    from_sql, key_cols = _equi_include_from_and_keys(writer, inc, target_alias)
    base_keys = [base_col_map[(inc.parent_alias or "", pc)] for pc in inc.parent_cols]
    k_selects = [f"{kc} AS _k{i}" for i, kc in enumerate(key_cols)]
    wheres: list[str | ExprBase | ExprNode]
    if len(key_cols) > 1:
        rhs_cols = [f"{base_cte}.{bc}" for bc in base_keys]
        wheres = [
            render_sql_template(
                t"({SqlJoin(key_cols)}) IN (\n  SELECT DISTINCT {SqlJoin(rhs_cols)}\n"
                t"  FROM {Sql(base_cte)}\n)"
            )
        ]
    else:
        rhs_open, rhs_close = ("", ")") if strategy.as_cte else ("ARRAY (", "))")
        wheres = [
            render_sql_template(
                t"{Sql(kc)} = ANY ({Sql(rhs_open)}\n  SELECT {Sql(base_cte)}.{Sql(bc)}\n"
                t"  FROM {Sql(base_cte)}\n{Sql(rhs_close)}"
            )
            for kc, bc in zip(key_cols, base_keys, strict=True)
        ]
    append_target_filters(inc.target, inc.where_expr, wheres, unfiltered=unfiltered)
    where_sql = writer.render_conjunction(wheres)
    group_line = "" if inc.to_one else f"\nGROUP BY {', '.join(key_cols)}"
    sub = render_sql_template(
        t"SELECT {SqlJoin([*k_selects, *agg_exprs])}\n"
        t"FROM {Sql(from_sql)}\n"
        t"WHERE {Sql(where_sql)}{Sql(group_line)}"
    )
    j_q = quote_ident(join_alias)
    on_sql = writer.render_conjunction(
        [f"{j_q}._k{i} = {base_cte}.{bc}" for i, bc in enumerate(base_keys)]
    )
    if strategy.as_cte:
        return format_cte_block(join_alias, sub), f"LEFT JOIN {j_q} ON {on_sql}", outer_cols
    return None, f"LEFT JOIN (\n{indent_sql(sub)}\n) AS {j_q} ON {on_sql}", outer_cols


def _is_through_pair_unique(inc: IncludeSpec) -> bool:
    assert inc.through is not None
    meta = unwrap_table_cls(inc.through).__pg_meta__
    pair_cols = set(inc.through_parent_cols) | set(inc.through_child_cols)
    if meta.pk_order and set(meta.pk_order).issubset(pair_cols):
        return True
    if any(col.unique for cname, col in meta.columns.items() if cname in pair_cols):
        return True
    if any(
        uq.columns and not uq.without_overlaps and set(uq.columns).issubset(pair_cols)
        for uq in meta.resolved_uniques
    ):
        return True
    return any(
        ix.unique
        and ix.where_sql is None
        and ix.where_expr is None
        and ix.columns
        and not any(ix.exprs)
        and set(ix.columns).issubset(pair_cols)
        for ix in meta.resolved_indexes
    )


def _through_source_sql(writer: SqlWriter, inc: IncludeSpec, th_alias: str) -> str:
    assert inc.through is not None
    if _is_through_pair_unique(inc):
        return _temporal_from_ref(writer, inc.through, th_alias)
    cols = tuple(dict.fromkeys((*inc.through_parent_cols, *inc.through_child_cols)))
    col_sql = ", ".join(quote_ident(c) for c in cols)
    sub = f"SELECT DISTINCT {col_sql}\nFROM {writer.format_table_ref(inc.through)}"
    return f"(\n{indent_sql(sub)}\n) AS {quote_ident(th_alias)}"


def _equi_include_from_and_keys(
    writer: SqlWriter, inc: IncludeSpec, target_alias: str
) -> tuple[str, list[str]]:
    if inc.through is not None:
        th_alias = source_alias_name(inc.through)
        cond = _through_join_cond(
            th_alias, inc.through_child_cols, target_alias, inc.through_target_cols
        )
        from_sql = (
            f"{_through_source_sql(writer, inc, th_alias)}\n"
            f"JOIN {writer.format_table_ref(inc.target)} {cond}"
        )
        keys = [f"{quote_ident(th_alias)}.{quote_ident(c)}" for c in inc.through_parent_cols]
        return from_sql, keys
    from_sql = _temporal_from_ref(writer, inc.target, target_alias)
    keys = [f"{quote_ident(target_alias)}.{quote_ident(c)}" for c in inc.child_cols]
    return from_sql, keys


def append_target_filters(
    target: AnyTableLike,
    where_expr: ExprBase | None,
    wheres: list[str | ExprBase | ExprNode],
    *,
    unfiltered: bool,
) -> None:
    sti_p = sti_discriminator_predicate(target)
    if sti_p is not None:
        wheres.append(sti_p)
    df_p = default_filter_predicate(target, unfiltered=unfiltered)
    if df_p is not None:
        wheres.append(df_p)
    if where_expr is not None:
        wheres.append(where_expr)


_append_target_filters = append_target_filters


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


def remap_on_node(
    node: ExprNode, base_cte: str, base_col_map: Mapping[tuple[str, str], str]
) -> ExprNode:
    """Rewrite outer-source `ColNode` refs in `include(on=...)` to `{base_cte}.{col}`."""
    if isinstance(node, ColNode) and node.table is not None:
        mapped = base_col_map.get((node.table, node.name))
        return replace(node, table=base_cte, name=mapped) if mapped is not None else node
    return node.map_children(lambda child: remap_on_node(child, base_cte, base_col_map))


type _LateralScope = tuple[str, Mapping[tuple[str, str], str]] | str


def _collect_lateral_from_and_wheres(
    writer: SqlWriter,
    inc: IncludeSpec,
    parent_scope: _LateralScope,
    *,
    unfiltered: bool,
) -> tuple[str, list[str | ExprBase | ExprNode]]:
    target_alias = source_alias_name(inc.target)
    wheres: list[str | ExprBase | ExprNode] = []
    if inc.on_expr is not None:
        from_sql = _temporal_from_ref(writer, inc.target, target_alias)
        wheres.append(
            remap_on_node(inc.on_expr.node, parent_scope[0], parent_scope[1])
            if isinstance(parent_scope, tuple)
            else inc.on_expr
        )
    else:
        from_sql, key_cols = _equi_include_from_and_keys(writer, inc, target_alias)
        if isinstance(parent_scope, tuple):
            base_cte, base_col_map = parent_scope
            for pc, kc in zip(inc.parent_cols, key_cols, strict=True):
                bc = base_col_map.get((inc.parent_alias or "", pc), quote_ident(pc))
                wheres.append(f"{kc} = {base_cte}.{bc}")
        else:
            p_q = quote_ident(inc.parent_alias or parent_scope)
            for pc, kc in zip(inc.parent_cols, key_cols, strict=True):
                wheres.append(f"{kc} = {p_q}.{quote_ident(pc)}")
    append_target_filters(inc.target, inc.where_expr, wheres, unfiltered=unfiltered)
    return from_sql, wheres


def render_lateral_with_strategy(
    writer: SqlWriter,
    inc: IncludeSpec,
    slot: NestedIncludeSlot,
    strategy: _IncludeAggStrategy,
    join_alias: str,
    parent_scope: _LateralScope,
    *,
    unfiltered: bool,
) -> tuple[str, list[str]]:
    """Lower one lateral include (`on=`, `limit=`, or `SELECT DISTINCT`) via `strategy`."""
    from_sql, wheres = _collect_lateral_from_and_wheres(
        writer, inc, parent_scope, unfiltered=unfiltered
    )
    where_line = f"\nWHERE {writer.render_conjunction(wheres)}" if wheres else ""
    order_s = ", ".join(writer.write_order_spec(o) for o in inc.order_by) if inc.order_by else ""
    sub, cols = strategy.lateral_sub_and_cols(
        writer,
        inc,
        slot,
        join_alias,
        (from_sql, where_line, order_s),
        distinct=isinstance(parent_scope, str),
    )
    if inc.to_one:
        return (
            f"LEFT JOIN LATERAL (\n{indent_sql(sub)}\n) AS {quote_ident(join_alias)} ON true",
            cols,
        )
    return f"CROSS JOIN LATERAL (\n{indent_sql(sub)}\n) AS {quote_ident(join_alias)}", cols
