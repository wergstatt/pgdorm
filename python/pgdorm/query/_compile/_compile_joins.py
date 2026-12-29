"""Join, LATERAL, and semi/anti/every SQL compilation helpers plus sugar provenance tags."""

from collections.abc import Sequence
from dataclasses import dataclass

from pgdorm.enums import JoinKind, LateralJoinKind
from pgdorm.model import (
    ColNode,
    CompareNode,
    ExistsNode,
    Expr,
    ExprBase,
    ExprNode,
    InSubqueryNode,
    IsBoolNode,
    LitNode,
    PgType,
    SubqueryNode,
    Table,
)
from pgdorm.query._ast import (
    AnyTableLike,
    Cte,
    CteRef,
    JoinSpec,
    LateralJoinSpec,
    ReadQuery,
    RecursiveCte,
    SemiAntiJoinSpec,
    UnnestSource,
    WriteCte,
    is_concrete_table,
    lint_join_pair_indexed,
    source_alias_name,
    unwrap_table_cls,
)
from pgdorm.query._clauses import child_expr_nodes, quote_ident
from pgdorm.query._compile._sql_fmt import format_unnest_with_ordinality
from pgdorm.query._compile._writer import SqlWriter, StmtRenderer, indent_sql

_JOIN_KW: dict[JoinKind, str] = {
    JoinKind.INNER: "JOIN",
    JoinKind.LEFT: "LEFT JOIN",
    JoinKind.RIGHT: "RIGHT JOIN",
    JoinKind.FULL: "FULL JOIN",
    JoinKind.CROSS: "CROSS JOIN",
}

_LAT_JOIN_KW: dict[LateralJoinKind, str] = {
    LateralJoinKind.INNER: "JOIN LATERAL",
    LateralJoinKind.LEFT: "LEFT JOIN LATERAL",
    LateralJoinKind.CROSS: "CROSS JOIN LATERAL",
}


def source_scope_entries(sources: Sequence[object]) -> dict[str, str | None]:
    """Build `{visible_alias: schema_or_None}` table-scope entries for `ExprRenderCtx`."""
    return {
        source_alias_name(src): (
            unwrap_table_cls(src).__pg_meta__.schema if is_concrete_table(src) else None
        )
        for src in sources
    }


@dataclass(frozen=True, kw_only=True, slots=True)
class _SubqueryCarrierExpr(ExprBase):
    """Expression wrapper carrying sugar provenance tags over subquery-bearing expressions."""

    inner: ExprBase
    provenance: str
    owner: str

    @property
    def node(self) -> ExprNode:
        return self.inner.node

    def _recompile(self, search_path: str | None) -> ExprNode:
        _ = search_path
        return self.inner.node


def _has_subquery_node(node: ExprNode) -> bool:
    if isinstance(node, (ExistsNode, InSubqueryNode, SubqueryNode)):
        return True
    return any(_has_subquery_node(child) for child in child_expr_nodes(node))


def _tag_expr(expr: ExprBase, provenance: str, owner: str) -> ExprBase:
    """Attach sugar provenance metadata (e.g. `default_filter`) to an expression."""
    if _has_subquery_node(expr.node):
        return _SubqueryCarrierExpr(inner=expr, provenance=provenance, owner=owner)
    return expr


def sti_discriminator_predicate(source: AnyTableLike) -> ExprBase | None:
    """Return the STI variant discriminator filter (`col = variant_value`) if applicable."""
    meta = unwrap_table_cls(source).__pg_meta__
    inh = meta.inheritance
    if inh is None or meta.variant is None:
        return None
    alias = source_alias_name(source)
    col_obj = meta.columns.get(inh.discriminator_col)
    pg_t = col_obj.pg_type if col_obj is not None else "int4"
    node = CompareNode(
        op="=",
        left=ColNode(table=alias, name=inh.discriminator_col, pg_type=pg_t),
        right=LitNode(value=meta.variant, pg_type=pg_t),
    )
    return Expr(node, pg_type="bool")


def default_filter_predicate(source: AnyTableLike, *, unfiltered: bool) -> ExprBase | None:
    """Return `Table.__default_filter__()` qualified to `source` alias unless unfiltered."""
    if unfiltered:
        return None
    tbl = unwrap_table_cls(source)
    if not issubclass(tbl, Table):
        return None
    fn = tbl.__default_filter__
    if not callable(fn):
        return None
    pred = fn()
    if pred is None:
        return None
    alias = source_alias_name(source)
    tname = tbl.__pg_meta__.table or tbl.__name__.lower()
    if alias != tname:
        pred = _rebind_table_alias(pred, tname, alias)
    return _tag_expr(pred, "default_filter", alias)


def _rebind_table_alias(expr: ExprBase, old_alias: str, new_alias: str) -> ExprBase:
    return Expr(
        _remap_node_table(expr.node, old_alias, new_alias),
        pg_type=expr._pg_type,
    )


def _remap_node_table(node: ExprNode, old_alias: str, new_alias: str) -> ExprNode:
    if isinstance(node, ColNode) and (node.table is None or node.table == old_alias):
        return ColNode(
            table=new_alias,
            schema=node.schema,
            name=node.name,
            pg_type=node.pg_type,
            is_system=node.is_system,
        )
    return node.map_children(lambda c: _remap_node_table(c, old_alias, new_alias))


def _render_array_unnest_values(writer: SqlWriter, src: UnnestSource) -> str:
    names = list(src.columns.keys())
    n_rows = len(src.columns[names[0]]) if names else 0
    alias_q = quote_ident(src.alias_name)
    if n_rows == 0:
        nulls = [
            f"cast(NULL AS {PgType.parse(src.col_types[c]).sql}) AS {quote_ident(c)}" for c in names
        ]
        if src.with_ordinality:
            nulls.append("cast(NULL AS BIGINT) AS ord")
        return f"(SELECT {', '.join(nulls)} WHERE FALSE) AS {alias_q}"
    rows: list[str] = []
    for i in range(n_rows):
        cells: list[str] = []
        for c in names:
            pg_t = src.col_types[c]
            dec = src._col_decorators.get(c)
            raw_cell = src.columns[c][i]
            cell_val = (
                raw_cell if (dec is None or raw_cell is None) else dec.process_bind_param(raw_cell)
            )
            ph = writer.bind_value(cell_val, pg_t)
            cells.append(f"cast({ph} AS {PgType.parse(pg_t).sql})")
        if src.with_ordinality:
            cells.append(f"cast({i + 1} AS BIGINT)")
        rows.append(f"({', '.join(cells)})")
    col_names = [quote_ident(c) for c in names]
    if src.with_ordinality:
        col_names.append("ord")
    return f"(VALUES {', '.join(rows)}) AS {alias_q}({', '.join(col_names)})"


def render_unnest_source(writer: SqlWriter, src: UnnestSource) -> str:
    """Render `unnest($1, ...) [WITH ORDINALITY] AS alias(c1, ..., ord)`."""
    if any(t.endswith("[]") for t in src.col_types.values()):
        return _render_array_unnest_values(writer, src)
    col_names = list(src.columns.keys())
    placeholders: list[str] = []
    for cname, vals in src.columns.items():
        raw_t = src.col_types[cname]
        dec = src._col_decorators.get(cname)
        bound_vals = (
            [None if v is None else dec.process_bind_param(v) for v in vals]
            if dec is not None
            else list(vals)
        )
        arr_raw = f"{raw_t}[]"
        ph = writer.bind_value(bound_vals, arr_raw)
        arr_info = PgType.parse(arr_raw)
        if arr_info.oid == 0 or raw_t.startswith("custom:"):
            ph = f"cast({ph} AS {arr_info.sql})"
        placeholders.append(ph)
    return format_unnest_with_ordinality(
        placeholders,
        col_names,
        alias=src.alias_name,
        ordinality_col="ord" if src.with_ordinality else None,
    )


def render_join_clause(
    writer: SqlWriter,
    j: JoinSpec,
    *,
    allow_seq_scan: bool,
    unfiltered: bool,
) -> str:
    """Render a single `JOIN` clause (table, CTE, or UnnestSource)."""
    kw = _JOIN_KW[j.kind]
    if isinstance(j.target, UnnestSource):
        target_sql = render_unnest_source(writer, j.target)
        return _finish_non_table_join(writer, kw, target_sql, j)
    if isinstance(j.target, (Cte, WriteCte, RecursiveCte, CteRef)):
        return _finish_non_table_join(writer, kw, quote_ident(j.target.name), j)
    target_sql = writer.format_table_ref(j.target)
    sti_pred = sti_discriminator_predicate(j.target)
    df_pred = default_filter_predicate(j.target, unfiltered=unfiltered)
    extra_preds = [p for p in (sti_pred, df_pred) if p is not None]
    if j.kind is JoinKind.CROSS:
        return f"{kw} {target_sql}"
    if j.on_expr is not None:
        return f"{kw} {target_sql} ON {writer.render_conjunction([j.on_expr, *extra_preds])}"
    assert j.resolved_pair is not None
    lint_join_pair_indexed(j.resolved_pair, allow_seq_scan=allow_seq_scan)
    pair = j.resolved_pair
    if pair.use_using and not extra_preds:
        u_cols = ", ".join(quote_ident(c) for c in pair.right_cols)
        return f"{kw} {target_sql} USING ({u_cols})"
    eqs: list[str | ExprBase] = [
        f"{quote_ident(pair.left_alias)}.{quote_ident(lc)} = "
        f"{quote_ident(pair.right_alias)}.{quote_ident(rc)}"
        for lc, rc in zip(pair.left_cols, pair.right_cols, strict=True)
    ]
    eqs.extend(extra_preds)
    return f"{kw} {target_sql} ON {writer.render_conjunction(eqs)}"


def _finish_non_table_join(writer: SqlWriter, kw: str, target_sql: str, j: JoinSpec) -> str:
    if j.kind is JoinKind.CROSS:
        return f"{kw} {target_sql}"
    assert j.on_expr is not None
    return f"{kw} {target_sql} ON {writer.render_expr(j.on_expr)}"


def render_lateral_clause(
    writer: SqlWriter,
    lat: LateralJoinSpec,
    render_subquery: StmtRenderer,
) -> str:
    """Render `LEFT|INNER|CROSS JOIN LATERAL (...) AS alias [ON ...]`."""
    if not isinstance(lat.source.query, ReadQuery):
        raise TypeError(
            f"pg.lateral() expects a Select query, got {type(lat.source.query).__name__}"
        )
    kw = _LAT_JOIN_KW[lat.kind]
    prev_qual = writer.qualify_cols
    writer.qualify_cols = True
    try:
        sub_sql = render_subquery(writer, lat.source.query, False)
    finally:
        writer.qualify_cols = prev_qual
    ind = indent_sql(sub_sql)
    alias = quote_ident(lat.source.alias_name)
    if lat.kind is LateralJoinKind.CROSS:
        return f"{kw} (\n{ind}\n) AS {alias}"
    on_sql = writer.render_expr(lat.on_expr) if lat.on_expr is not None else "TRUE"
    return f"{kw} (\n{ind}\n) AS {alias} ON {on_sql}"


def render_semi_anti_predicates(
    writer: SqlWriter,
    specs: Sequence[SemiAntiJoinSpec],
    *,
    allow_seq_scan: bool,
    unfiltered: bool,
) -> list[str]:
    """Render `semi_join` / `anti_join` / `every_join` into `EXISTS`/`NOT EXISTS` predicates."""
    preds: list[str] = []
    for spec in specs:
        if spec.resolved_pair is not None:
            lint_join_pair_indexed(spec.resolved_pair, allow_seq_scan=allow_seq_scan)
        preds.extend(_render_one_semi_anti(writer, spec, unfiltered=unfiltered))
    return preds


def _render_one_semi_anti(
    writer: SqlWriter,
    spec: SemiAntiJoinSpec,
    *,
    unfiltered: bool,
) -> list[str]:
    prev_qual = writer.qualify_cols
    prev_scope = writer.push_table_scope(source_scope_entries((spec.target,)))
    writer.qualify_cols = True
    try:
        tbl_sql = writer.format_table_ref(spec.target)
        corr_parts = _semi_correlation_parts(spec, unfiltered=unfiltered)
        if spec.universal:
            assert spec.where_expr is not None
            neg_node = IsBoolNode(expr=spec.where_expr.node, value=True, negated=True)
            rendered_corr = [
                p if isinstance(p, str) else writer.render_expr(p, parent_prec=20)
                for p in corr_parts
            ]
            body_where = writer.render_conjunction([*rendered_corr, neg_node])
            not_exists_sql = "\n".join(
                ["NOT EXISTS (", "  SELECT 1", f"  FROM {tbl_sql}", f"  WHERE {body_where}", ")"]
            )
            if not spec.require_non_empty:
                return [not_exists_sql]
            non_empty_where = writer.render_conjunction(rendered_corr)
            exists_sql = "\n".join(
                ["EXISTS (", "  SELECT 1", f"  FROM {tbl_sql}", f"  WHERE {non_empty_where}", ")"]
            )
            return [not_exists_sql, exists_sql]
        all_parts: list[str | ExprBase] = list(corr_parts)
        if spec.where_expr is not None:
            all_parts.append(spec.where_expr)
        kw = "NOT EXISTS" if spec.negated else "EXISTS"
        lines = [f"{kw} (", "  SELECT 1", f"  FROM {tbl_sql}"]
        if all_parts:
            lines.append(f"  WHERE {writer.render_conjunction(all_parts)}")
        lines.append(")")
        return ["\n".join(lines)]
    finally:
        writer.qualify_cols = prev_qual
        writer.table_scope = prev_scope


def _semi_correlation_parts(
    spec: SemiAntiJoinSpec,
    *,
    unfiltered: bool,
) -> list[str | ExprBase]:
    parts: list[str | ExprBase] = []
    if spec.on_expr is not None:
        parts.append(spec.on_expr)
    elif spec.resolved_pair is not None:
        pair = spec.resolved_pair
        for rc, lc in zip(pair.right_cols, pair.left_cols, strict=True):
            parts.append(
                f"{quote_ident(pair.right_alias)}.{quote_ident(rc)} = "
                f"{quote_ident(pair.left_alias)}.{quote_ident(lc)}"
            )
    sti_p = sti_discriminator_predicate(spec.target)
    if sti_p is not None:
        parts.append(sti_p)
    df_p = default_filter_predicate(spec.target, unfiltered=unfiltered)
    if df_p is not None:
        parts.append(df_p)
    return parts
