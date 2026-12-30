"""Canonical SQL compiler for `Select` (projections, joins, seek, grouping, includes)."""

from functools import lru_cache

from pgdorm.enums import GroupByKind, JoinKind, RowLockMode, RowLockWait
from pgdorm.model import (
    AliasedExpr,
    BoolCombineNode,
    ColBase,
    ColNode,
    CompareNode,
    ExprBase,
    ExprNode,
    IsNullNode,
    LitNode,
    NamedExpr,
    OrderSpec,
    ParamNode,
    ParamRef,
    QueryBuildError,
    TableAlias,
    TableInfo,
    TableMeta,
    TupleNode,
    TypeTableAlias,
    TypeTableMeta,
    UntypedParamRef,
)
from pgdorm.query._ast import (
    Cte,
    CteRef,
    FuncSource,
    RecursiveCte,
    Select,
    SelectSource,
    UnnestSource,
    WriteCte,
    is_concrete_table,
    is_seek_col_nullable,
    lint_join_pair_indexed,
    lower_semi_anti_spec,
    outer_join_nullified_aliases,
    source_alias_name,
    unwrap_table_cls,
)
from pgdorm.query._clauses import GroupByItem, RowLock, quote_ident
from pgdorm.query._compile._compile_cte import format_with_clause
from pgdorm.query._compile._compile_includes import (
    order_spec_suffix,
    render_asof_join,
    render_knn_join,
)
from pgdorm.query._compile._compile_joins import (
    default_filter_predicate,
    render_join_clause,
    render_lateral_clause,
    render_unnest_source,
    source_scope_entries,
    sti_discriminator_predicate,
)
from pgdorm.query._compile._compile_select_inc import (
    RenderedSelectParts,
    compile_select_with_includes_parts,
    render_order_clause,
    reverse_order_spec,
)
from pgdorm.query._compile._writer import SqlWriter, indent_sql

_LOCK_MODE_SQL: dict[RowLockMode, str] = {
    RowLockMode.UPDATE: "FOR UPDATE",
    RowLockMode.NO_KEY_UPDATE: "FOR NO KEY UPDATE",
    RowLockMode.SHARE: "FOR SHARE",
    RowLockMode.KEY_SHARE: "FOR KEY SHARE",
}


def validate_row_lock(sel: Select[object]) -> None:
    """Reject illegal PostgreSQL row-level locking combinations eagerly at compile time."""
    if sel.row_lock is None:
        return
    if sel.source is None:
        raise QueryBuildError("Row-level locking is not allowed on a scalar SELECT")
    if sel.distinct_flag or sel.distinct_on:
        raise QueryBuildError("Row-level locking cannot be combined with DISTINCT")
    if sel.group_by_items:
        raise QueryBuildError("Row-level locking cannot be combined with GROUP BY")
    if sel.having_preds:
        raise QueryBuildError("Row-level locking cannot be combined with HAVING")
    _check_lock_projections(sel.explicit_columns)


def _check_lock_projections(items: tuple[object, ...]) -> None:
    for item in items:
        inner = item.inner if isinstance(item, AliasedExpr) else item
        if not isinstance(inner, ExprBase):
            continue
        if inner.contains_aggregate():
            raise QueryBuildError("Row-level locking cannot be combined with aggregate projections")
        if inner.contains_window():
            raise QueryBuildError("Row-level locking cannot be combined with window projections")


def _extract_eq_col_name(node: ExprNode, table_aliases: set[str]) -> str | None:
    if not isinstance(node, CompareNode) or node.op != "=":
        return None
    for col_side, val_side in ((node.left, node.right), (node.right, node.left)):
        if (
            isinstance(col_side, ColNode)
            and (col_side.table is None or col_side.table in table_aliases)
            and isinstance(val_side, (ParamNode, LitNode))
        ):
            return col_side.name
    return None


def _collect_root_eq_cols(preds: tuple[ExprBase, ...], table_aliases: set[str]) -> set[str]:
    eq_cols: set[str] = set()
    stack: list[ExprNode] = [p.node for p in preds]
    while stack:
        node = stack.pop()
        if isinstance(node, BoolCombineNode) and node.op == "AND":
            stack.extend(node.items)
        elif (col_name := _extract_eq_col_name(node, table_aliases)) is not None:
            eq_cols.add(col_name)
    return eq_cols


def _has_proven_unique_predicate(sel: Select[object]) -> bool:
    if (
        sel.joins
        or sel.laterals
        or sel.asof_joins
        or sel.knn_joins
        or sel.source is None
        or not is_concrete_table(sel.source)
    ):
        return False
    tbl = unwrap_table_cls(sel.source)
    meta = tbl.__pg_meta__
    eq_cols = _collect_root_eq_cols(sel.where_preds, {meta.table, source_alias_name(sel.source)})
    if not eq_cols:
        return False
    if meta.pk_order and set(meta.pk_order).issubset(eq_cols):
        return True
    if any(col.unique for name, col in meta.columns.items() if name in eq_cols):
        return True
    return any(
        uq.columns and not uq.without_overlaps and set(uq.columns).issubset(eq_cols)
        for uq in meta.resolved_uniques
    )


def _is_single_row_aggregate(sel: Select[object]) -> bool:
    if sel.group_by_items or not sel.explicit_columns:
        return False
    for item in sel.explicit_columns:
        inner = item.inner if isinstance(item, AliasedExpr) else item
        if isinstance(inner, ExprBase) and inner.contains_aggregate():
            return True
    return False


def validate_unordered_limit(sel: Select[object], *, exists_mode: bool = False) -> None:
    """Reject `LIMIT n` (n > 0) without `ORDER BY` unless proven deterministic or opted out."""
    if (
        exists_mode
        or sel.limit_val is None
        or (isinstance(sel.limit_val, int) and sel.limit_val == 0)
        or sel.order_by_specs
        or sel.row_lock is not None
        or sel.limit_unordered_reason is not None
        or sel.source is None
    ):
        return
    if _has_proven_unique_predicate(sel) or _is_single_row_aggregate(sel):
        return
    raise QueryBuildError(
        "LIMIT without ORDER BY produces non-deterministic row order in PostgreSQL; "
        "add .order_by(...) or pass .limit(n, allow_unordered=True, reason='...')"
    )


def _prepare_select_flags(
    writer: SqlWriter,
    sel: Select[object],
    *,
    exists_mode: bool = False,
    allow_seq_scan_override: bool = False,
) -> tuple[bool, bool]:
    validate_row_lock(sel)
    validate_unordered_limit(sel, exists_mode=exists_mode)
    allow_seq = (
        allow_seq_scan_override
        or (sel.allow_seq_scan_reason is not None)
        or (sel.inherit_outer_scope and writer.allow_seq_scan)
    )
    unfiltered = (sel.unfiltered_reason is not None) or (
        sel.inherit_outer_scope and writer.unfiltered
    )
    if sel.corr_fk_pair is not None:
        lint_join_pair_indexed(sel.corr_fk_pair, allow_seq_scan=allow_seq)
    return allow_seq, unfiltered


def compile_select_body_with_ctes(writer: SqlWriter, sel: Select[object]) -> tuple[list[str], str]:
    """Compile `Select.include(...)` into `(cte_blocks, outer_select_sql)`."""
    allow_seq, unfiltered = _prepare_select_flags(writer, sel)
    if sel.into_target is None:
        raise QueryBuildError("Select.include() requires .into(RowModel) before compiling")
    with writer.scope(allow_seq_scan=allow_seq, unfiltered=unfiltered):
        return compile_select_with_includes_parts(
            writer,
            sel,
            _emit_plain_select,
            emit_select_parts,
            allow_seq=allow_seq,
            unfiltered=unfiltered,
        )


def compile_select_body(
    writer: SqlWriter,
    sel: Select[object],
    *,
    exists_mode: bool = False,
    allow_seq_scan_override: bool = False,
) -> str:
    """Render a `Select` AST into canonical PostgreSQL SQL."""
    if sel.includes:
        ctes, body = compile_select_body_with_ctes(writer, sel)
        return f"{format_with_clause(False, ctes)}\n{body}" if ctes else body
    allow_seq, unfiltered = _prepare_select_flags(
        writer, sel, exists_mode=exists_mode, allow_seq_scan_override=allow_seq_scan_override
    )
    has_multi_source = bool(sel.joins or sel.laterals or sel.asof_joins or sel.knn_joins)
    is_aliased_root = isinstance(sel.source, (TableAlias, TypeTableAlias, UnnestSource, FuncSource))
    qual = True if (has_multi_source or is_aliased_root or exists_mode) else None
    with writer.scope(qualify_cols=qual, allow_seq_scan=allow_seq, unfiltered=unfiltered):
        return _emit_plain_select(
            writer, sel, exists_mode=exists_mode, allow_seq=allow_seq, unfiltered=unfiltered
        )


_ = reverse_order_spec


def _emit_plain_select(
    writer: SqlWriter,
    sel: Select[object],
    *,
    exists_mode: bool,
    allow_seq: bool,
    unfiltered: bool,
    emit_order_by: bool = True,
    outer_reorders: bool = False,
) -> str:
    needs_seek_reverse = (
        not exists_mode
        and sel.seek_spec is not None
        and sel.seek_spec.before
        and sel.limit_val is not None
    )
    if needs_seek_reverse and not outer_reorders:
        return _emit_seek_before_page(writer, sel, allow_seq=allow_seq, unfiltered=unfiltered)
    return _emit_select_core(
        writer,
        sel,
        exists_mode=exists_mode,
        allow_seq=allow_seq,
        unfiltered=unfiltered,
        emit_order_by=emit_order_by,
        reverse_order=needs_seek_reverse,
    )


def _append_select_body_lines(
    writer: SqlWriter,
    sel: Select[object],
    lines: list[str],
    *,
    exists_mode: bool,
    allow_seq: bool,
    unfiltered: bool,
    emit_order_by: bool,
    reverse_order: bool,
) -> str:
    writer.reuse_exprs = False
    if sel.source is not None:
        lines.append(f"FROM {_render_from_source(writer, sel.source)}")
    _append_join_lines(writer, sel, lines, allow_seq=allow_seq, unfiltered=unfiltered)
    where_sql = _collect_where_sql(writer, sel, unfiltered=unfiltered)
    if where_sql:
        lines.append(f"WHERE {where_sql}")
    writer.reuse_exprs = bool(sel.group_by_items or sel.distinct_on)
    _append_tail_clauses(
        writer,
        sel,
        lines,
        exists_mode=exists_mode,
        emit_order_by=emit_order_by,
        reverse_order=reverse_order,
    )
    return "\n".join(lines)


_EMPTY_TABLE_SCOPE: dict[str, str | None] = {}


@lru_cache(maxsize=512)
def _cached_table_cls_scope(cls: TableMeta | TypeTableMeta) -> dict[str, str | None]:
    meta = TableInfo.of(cls)
    return {meta.table: meta.schema}


@lru_cache(maxsize=512)
def _cached_alias_scope(alias: str, schema: str | None) -> dict[str, str | None]:
    return {alias: schema}


def _single_source_scope(src: SelectSource) -> dict[str, str | None]:
    if isinstance(src, (TableMeta, TypeTableMeta)):
        return _cached_table_cls_scope(src)
    schema = unwrap_table_cls(src).__pg_meta__.schema if is_concrete_table(src) else None
    return _cached_alias_scope(source_alias_name(src), schema)


def _select_table_scope(sel: Select[object]) -> dict[str, str | None]:
    if not (sel.joins or sel.laterals or sel.asof_joins or sel.knn_joins):
        return _EMPTY_TABLE_SCOPE if sel.source is None else _single_source_scope(sel.source)
    assert sel.source is not None
    return source_scope_entries(
        (
            sel.source,
            *(j.target for j in sel.joins),
            *(lat.source for lat in sel.laterals),
            *(aj.target for aj in sel.asof_joins),
            *(kj.target for kj in sel.knn_joins),
        )
    )


def _emit_select_core(
    writer: SqlWriter,
    sel: Select[object],
    *,
    exists_mode: bool,
    allow_seq: bool,
    unfiltered: bool,
    emit_order_by: bool = True,
    reverse_order: bool = False,
) -> str:
    with writer.scope(reset_cache=True, table_scope=_select_table_scope(sel)):
        if exists_mode:
            select_line = "SELECT 1"
        else:
            writer.reuse_exprs = bool(sel.distinct_on or sel.group_by_items)
            distinct_s = _render_distinct(writer, sel)
            proj_s = _render_select_projection(writer, sel)
            select_line = f"SELECT {distinct_s}{proj_s}"
        return _append_select_body_lines(
            writer,
            sel,
            [select_line],
            exists_mode=exists_mode,
            allow_seq=allow_seq,
            unfiltered=unfiltered,
            emit_order_by=emit_order_by,
            reverse_order=reverse_order,
        )


def _emit_seek_before_page(
    writer: SqlWriter,
    sel: Select[object],
    *,
    allow_seq: bool,
    unfiltered: bool,
) -> str:
    """Emit reversed-ORDER BY inner page wrapped in an outer ORDER BY restoring query order."""
    with writer.scope(reset_cache=True, table_scope=_select_table_scope(sel)):
        writer.reuse_exprs = bool(sel.distinct_on or sel.group_by_items)
        distinct_s = _render_distinct(writer, sel)
        proj_pairs = _render_proj_pairs(writer, sel)
        inner_items = [f"{expr_sql} AS _c{i}" for i, (expr_sql, _, _) in enumerate(proj_pairs)]
        inner_items.extend(
            f"{writer.render_expr(spec.expr, use_cache=True)} AS _ob{j}"
            for j, spec in enumerate(sel.order_by_specs)
        )
        inner_sql = _append_select_body_lines(
            writer,
            sel,
            [f"SELECT {distinct_s}{', '.join(inner_items)}"],
            exists_mode=False,
            allow_seq=allow_seq,
            unfiltered=unfiltered,
            emit_order_by=True,
            reverse_order=True,
        )
    outer_cols = [
        f"_pgd_seek._c{i} AS {quote_ident(name)}" if name is not None else f"_pgd_seek._c{i}"
        for i, (_, name, _) in enumerate(proj_pairs)
    ]
    outer_ob = ", ".join(
        f"_pgd_seek._ob{j} {order_spec_suffix(spec)}" for j, spec in enumerate(sel.order_by_specs)
    )
    return (
        f"SELECT {', '.join(outer_cols)}\n"
        f"FROM (\n{indent_sql(inner_sql)}\n) AS _pgd_seek\n"
        f"ORDER BY {outer_ob}"
    )


def _append_join_lines(
    writer: SqlWriter,
    sel: Select[object],
    lines: list[str],
    *,
    allow_seq: bool,
    unfiltered: bool,
) -> None:
    for j in sel.joins:
        lines.append(render_join_clause(writer, j, allow_seq_scan=allow_seq, unfiltered=unfiltered))
    for lat in sel.laterals:
        assert writer.subquery_renderer is not None
        lines.append(render_lateral_clause(writer, lat, writer.subquery_renderer))
    for af in sel.asof_joins:
        lines.append(render_asof_join(writer, af, allow_seq_scan=allow_seq, unfiltered=unfiltered))
    for kn in sel.knn_joins:
        lines.append(render_knn_join(writer, kn, allow_seq_scan=allow_seq, unfiltered=unfiltered))


def _append_source_scope_preds(
    src: object, out: list[ExprBase | ExprNode], *, unfiltered: bool
) -> None:
    if not is_concrete_table(src):
        return
    if (sti_p := sti_discriminator_predicate(src)) is not None:
        out.append(sti_p)
    if (df_p := default_filter_predicate(src, unfiltered=unfiltered)) is not None:
        out.append(df_p)


def _collect_where_sql(writer: SqlWriter, sel: Select[object], *, unfiltered: bool) -> str:
    expr_preds: list[ExprBase | ExprNode] = list(sel.corr_preds)
    if sel.source is not None:
        _append_source_scope_preds(sel.source, expr_preds, unfiltered=unfiltered)
    for j in sel.joins:
        if j.kind is JoinKind.CROSS:
            _append_source_scope_preds(j.target, expr_preds, unfiltered=unfiltered)
    expr_preds.extend(sel.where_preds)
    for spec in sel.semi_anti_joins:
        expr_preds.extend(lower_semi_anti_spec(spec))
    if sel.seek_spec is not None:
        expr_preds.append(lower_select_seek(sel))
    return writer.render_conjunction(expr_preds)


def emit_select_parts(
    writer: SqlWriter,
    sel: Select[object],
    *,
    allow_seq: bool,
    unfiltered: bool,
    emit_order_by: bool = True,
) -> RenderedSelectParts:
    """Decompose `sel` into structured `RenderedSelectParts` without string splitting."""
    assert sel.source is not None
    with writer.scope(table_scope=_select_table_scope(sel)):
        writer.reuse_exprs = bool(sel.distinct_on or sel.group_by_items)
        distinct_s = _render_distinct(writer, sel)
        projs = tuple(
            f"{expr_sql} AS {quote_ident(name)}" if is_alias and name is not None else expr_sql
            for expr_sql, name, is_alias in _render_proj_pairs(writer, sel)
        )
        writer.reuse_exprs = False
        from_sql = _render_from_source(writer, sel.source)
        joins: list[str] = []
        _append_join_lines(writer, sel, joins, allow_seq=allow_seq, unfiltered=unfiltered)
        where_sql = _collect_where_sql(writer, sel, unfiltered=unfiltered)
        tail: list[str] = []
        _append_tail_clauses(
            writer, sel, tail, exists_mode=False, emit_order_by=emit_order_by, reverse_order=False
        )
        return RenderedSelectParts(
            distinct_prefix=distinct_s,
            projections=projs,
            from_sql=from_sql,
            joins=tuple(joins),
            where_sql=where_sql,
            tail_lines=tuple(tail),
        )


def _append_tail_clauses(
    writer: SqlWriter,
    sel: Select[object],
    lines: list[str],
    *,
    exists_mode: bool,
    emit_order_by: bool = True,
    reverse_order: bool = False,
) -> None:
    if sel.group_by_items:
        gb = ", ".join(_render_group_by_item(writer, it) for it in sel.group_by_items)
        lines.append(f"GROUP BY {gb}")
    if sel.having_preds:
        lines.append(f"HAVING {writer.render_conjunction(sel.having_preds)}")
    if sel.order_by_specs and emit_order_by and not exists_mode:
        lines.append(f"ORDER BY {render_order_clause(writer, sel, reverse_order=reverse_order)}")
    if sel.limit_val is not None:
        lines.append(f"LIMIT {writer.bind_limit_or_offset(sel.limit_val, label='limit()')}")
    if sel.offset_val is not None:
        lines.append(f"OFFSET {writer.bind_limit_or_offset(sel.offset_val, label='offset()')}")
    if sel.row_lock is not None and not writer.strip_row_locks:
        lines.append(_render_row_lock(sel.row_lock))


def _render_distinct(writer: SqlWriter, sel: Select[object]) -> str:
    if sel.distinct_on:
        items = ", ".join(writer.render_expr(e, use_cache=True) for e in sel.distinct_on)
        return f"DISTINCT ON ({items}) "
    return "DISTINCT " if sel.distinct_flag else ""


def _render_func_proj_pairs(src: FuncSource) -> list[tuple[str, str | None, bool]]:
    alias_q = quote_ident(src.alias_name)
    if src.column_defs:
        cols = [c for c, _ in src.column_defs]
        if src.with_ordinality:
            cols.append("ord")
        return [(f"{alias_q}.{quote_ident(c)}", c, False) for c in cols]
    if src.with_ordinality:
        return [(f"{alias_q}.{alias_q}", src.alias_name, False), (f"{alias_q}.ord", "ord", False)]
    return [(f"{alias_q}.{alias_q}", src.alias_name, False)]


def _render_proj_pairs(
    writer: SqlWriter, sel: Select[object]
) -> list[tuple[str, str | None, bool]]:
    if sel.explicit_columns:
        return [
            (writer.render_expr(item.node), item.name, True)
            if isinstance(item, AliasedExpr)
            else (
                writer.render_expr(item),
                item.name if isinstance(item, (ColBase, NamedExpr)) else None,
                False,
            )
            for item in sel.explicit_columns
        ]
    src = sel.source
    if src is None:
        raise QueryBuildError("Scalar Select requires at least one column or expression")
    if isinstance(src, (Cte, WriteCte, RecursiveCte, CteRef)):
        raise QueryBuildError(f"Selecting from CTE '{src.name}' requires .columns(...) explicitly")
    if isinstance(src, UnnestSource):
        return _render_unnest_proj_pairs(writer, src)
    if isinstance(src, FuncSource):
        return _render_func_proj_pairs(src)
    return _render_table_proj_pairs(writer, src)


def _render_select_projection(writer: SqlWriter, sel: Select[object]) -> str:
    return ", ".join(
        f"{expr_sql} AS {quote_ident(name)}" if is_alias and name is not None else expr_sql
        for expr_sql, name, is_alias in _render_proj_pairs(writer, sel)
    )


def _render_unnest_proj_pairs(
    writer: SqlWriter, src: UnnestSource
) -> list[tuple[str, str | None, bool]]:
    cols = list(src.columns.keys())
    if src.with_ordinality:
        cols.append("ord")
    prefix = f"{quote_ident(src.alias_name)}." if writer.qualify_cols else ""
    return [(f"{prefix}{quote_ident(c)}", c, False) for c in cols]


def _render_table_proj_pairs(writer: SqlWriter, src: object) -> list[tuple[str, str | None, bool]]:
    meta = unwrap_table_cls(src).__pg_meta__
    alias = source_alias_name(src)
    t_cols = list(meta.columns.keys())
    if meta.optimistic_lock and "xmin" not in t_cols:
        t_cols.append("xmin")
    prefix = f"{quote_ident(alias)}." if writer.qualify_cols else ""
    return [(f"{prefix}{quote_ident(c)}", c, False) for c in t_cols]


def _render_from_source(writer: SqlWriter, src: SelectSource) -> str:
    if isinstance(src, UnnestSource):
        return render_unnest_source(writer, src)
    if isinstance(src, FuncSource):
        return _render_func_from(writer, src)
    if isinstance(src, (Cte, WriteCte, RecursiveCte, CteRef)):
        return quote_ident(src.name)
    return writer.format_table_ref(src)


def _render_func_from(writer: SqlWriter, src: FuncSource) -> str:
    fn_sql = writer.render_expr(src.func_expr)
    ord_s = " WITH ORDINALITY" if src.with_ordinality else ""
    if src.column_defs:
        cols = [quote_ident(c) for c, _ in src.column_defs]
        if src.with_ordinality:
            cols.append("ord")
        return f"{fn_sql}{ord_s} AS {quote_ident(src.alias_name)}({', '.join(cols)})"
    if src.with_ordinality:
        al_q = quote_ident(src.alias_name)
        return f"{fn_sql}{ord_s} AS {al_q}({al_q}, ord)"
    return f"{fn_sql}{ord_s} AS {quote_ident(src.alias_name)}"


def _render_group_by_item(writer: SqlWriter, item: GroupByItem | ExprBase) -> str:
    if not isinstance(item, GroupByItem):
        return writer.render_expr(item, use_cache=True)
    if item.kind is GroupByKind.ROLLUP:
        return f"ROLLUP ({', '.join(writer.render_expr(e, use_cache=True) for e in item.exprs)})"
    if item.kind is GroupByKind.CUBE:
        return f"CUBE ({', '.join(writer.render_expr(e, use_cache=True) for e in item.exprs)})"
    groups = [
        f"({', '.join(writer.render_expr(e, use_cache=True) for e in grp)})" for grp in item.sets
    ]
    return f"GROUPING SETS ({', '.join(groups)})"


def _seek_op(descending: bool, before: bool) -> str:
    if before:
        return ">" if descending else "<"
    return "<" if descending else ">"


def _seek_pg_type(spec: OrderSpec) -> str | None:
    if isinstance(spec.expr, ColBase):
        return spec.expr.pg_type
    return spec.expr._pg_type if isinstance(spec.expr, ExprBase) else None


def _seek_val_node(val: object, pg_type: str | None) -> ExprNode:
    if isinstance(val, ParamRef):
        return ParamNode(
            name=val.name, pg_type=val.pg_type or pg_type or "text", binder=val._slot_binder()
        )
    if isinstance(val, UntypedParamRef):
        return ParamNode(name=val.name, pg_type=pg_type or "text")
    if isinstance(val, ExprBase):
        return val.node
    return LitNode(value=val, pg_type=pg_type)


def lower_select_seek(sel: Select[object]) -> ExprNode:
    """Lower `sel.seek_spec` to a pure `ExprNode` tree accounting for outer-join nullification."""
    assert sel.seek_spec is not None
    nullified = outer_join_nullified_aliases(
        sel.source, sel.joins, sel.laterals, sel.asof_joins, sel.knn_joins
    )
    return lower_seek_predicate(
        sel.order_by_specs,
        sel.seek_spec.values,
        before=sel.seek_spec.before,
        nullified=nullified,
    )


def lower_seek_predicate(
    specs: tuple[OrderSpec, ...],
    vals: tuple[object, ...],
    *,
    before: bool,
    nullified: frozenset[str] = frozenset(),
) -> ExprNode:
    """Lower keyset `OrderSpec`s and cursor values purely into an algebraic `ExprNode` tree."""
    has_nullable = any(
        isinstance(s.expr, ColBase) and is_seek_col_nullable(s.expr, nullified) for s in specs
    )
    if not has_nullable and len(specs) > 1 and len({s.descending for s in specs}) == 1:
        return CompareNode(
            op=_seek_op(specs[0].descending, before),
            left=TupleNode(items=tuple(s.expr.to_expr_node() for s in specs)),
            right=TupleNode(
                items=tuple(
                    _seek_val_node(v, _seek_pg_type(s)) for s, v in zip(specs, vals, strict=True)
                )
            ),
        )
    return _lower_trichotomy_seek(specs, vals, before=before, nullified=nullified)


def _lower_null_cursor_seek(col: ExprNode, rest: ExprNode | None, *, nulls_after: bool) -> ExprNode:
    if rest is None:
        return IsNullNode(expr=col, negated=True)
    if nulls_after:
        return BoolCombineNode(op="AND", items=(IsNullNode(expr=col), rest))
    return BoolCombineNode(op="OR", items=(IsNullNode(expr=col, negated=True), rest))


def _lower_trichotomy_seek(
    specs: tuple[OrderSpec, ...],
    vals: tuple[object, ...],
    *,
    before: bool,
    nullified: frozenset[str],
) -> ExprNode:
    s0, v0 = specs[0], vals[0]
    col = s0.expr.to_expr_node()
    strict_op = _seek_op(s0.descending, before)
    is_null_col = isinstance(s0.expr, ColBase) and is_seek_col_nullable(s0.expr, nullified)
    nulls_after = bool(is_null_col and (s0.nulls_last if not before else s0.nulls_first))
    has_rest = len(specs) > 1
    if v0 is None:
        rest = (
            _lower_trichotomy_seek(specs[1:], vals[1:], before=before, nullified=nullified)
            if has_rest
            else None
        )
        return _lower_null_cursor_seek(col, rest, nulls_after=nulls_after)
    val_node = _seek_val_node(v0, _seek_pg_type(s0))
    lt_cmp = CompareNode(op=strict_op, left=col, right=val_node)
    if not has_rest:
        return (
            BoolCombineNode(op="OR", items=(lt_cmp, IsNullNode(expr=col)))
            if nulls_after
            else lt_cmp
        )
    le_op = "<=" if strict_op == "<" else ">="
    le_cmp = CompareNode(op=le_op, left=col, right=val_node)
    rest = _lower_trichotomy_seek(specs[1:], vals[1:], before=before, nullified=nullified)
    if nulls_after:
        is_null = IsNullNode(expr=col)
        return BoolCombineNode(
            op="AND",
            items=(
                BoolCombineNode(op="OR", items=(le_cmp, is_null)),
                BoolCombineNode(op="OR", items=(lt_cmp, is_null, rest)),
            ),
        )
    return BoolCombineNode(
        op="AND",
        items=(le_cmp, BoolCombineNode(op="OR", items=(lt_cmp, rest))),
    )


def _render_row_lock(lock: RowLock) -> str:
    base = _LOCK_MODE_SQL[lock.mode]
    if lock.of:
        base += f" OF {', '.join(quote_ident(source_alias_name(t)) for t in lock.of)}"
    if lock.wait is RowLockWait.NOWAIT:
        return f"{base} NOWAIT"
    return f"{base} SKIP LOCKED" if lock.wait is RowLockWait.SKIP_LOCKED else base
