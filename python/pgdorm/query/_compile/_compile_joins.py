"""Join, LATERAL, and semi/anti/every SQL compilation helpers plus sugar provenance tags."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from pgdorm.enums import JoinKind, LateralJoinKind
from pgdorm.model import (
    ColBase,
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
    lint_join_pair_indexed,
    source_alias_name,
    unwrap_table_cls,
)
from pgdorm.query._compile._ddl_validate import quote_ident
from pgdorm.query._compile._writer import SqlWriter, indent_sql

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
    for attr in ("left", "right", "expr", "operand", "agg", "predicate"):
        sub = getattr(node, attr, None)
        if isinstance(sub, ExprNode) and _has_subquery_node(sub):
            return True
    for seq_attr in ("args", "items"):
        for item in getattr(node, seq_attr, ()):
            if isinstance(item, ExprNode) and _has_subquery_node(item):
                return True
    return False


def _tag_expr(expr: ExprBase, provenance: str, owner: str) -> ExprBase:
    """Attach sugar provenance metadata (e.g. `default_filter`) to an expression."""
    if _has_subquery_node(expr.node):
        return _SubqueryCarrierExpr(inner=expr, provenance=provenance, owner=owner)
    return expr


def sti_discriminator_predicate(source: AnyTableLike) -> ExprBase | None:
    """Return the STI variant discriminator filter (`col = variant_value`) if applicable."""
    tbl = unwrap_table_cls(source)
    inh = getattr(tbl, "__pg_inheritance__", None)
    disc_col = getattr(inh, "discriminator_col", None) if inh is not None else None
    disc_val = getattr(tbl, "__pg_variant__", None)
    if disc_col is None or disc_val is None:
        return None
    alias = source_alias_name(source)
    col_obj: ColBase | None = getattr(tbl, "__pg_columns__", {}).get(str(disc_col))
    pg_t = col_obj.pg_type if col_obj is not None else "int4"
    node = CompareNode(
        op="=",
        left=ColNode(table=alias, name=str(disc_col), pg_type=pg_t),
        right=LitNode(value=disc_val, pg_type=pg_t),
    )
    return Expr(node, pg_type="bool")


def default_filter_predicate(source: AnyTableLike, *, unfiltered: bool) -> ExprBase | None:
    """Return `Table.__default_filter__()` qualified to `source` alias unless unfiltered."""
    if unfiltered:
        return None
    tbl = unwrap_table_cls(source)
    fn: Callable[[], ExprBase | None] | None = getattr(tbl, "__default_filter__", None)
    if fn is None or not callable(fn):
        return None
    pred = fn()
    if pred is None:
        return None
    alias = source_alias_name(source)
    tname = str(getattr(tbl, "__pg_table__", tbl.__name__.lower()))
    if alias != tname:
        pred = _rebind_table_alias(pred, tname, alias)
    return _tag_expr(pred, "default_filter", alias)


def _rebind_table_alias(expr: ExprBase, old_alias: str, new_alias: str) -> ExprBase:
    return Expr(
        _remap_node_table(expr.node, old_alias, new_alias),
        pg_type=getattr(expr, "_pg_type", None),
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
    return node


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
            ph = writer.bind_value(src.columns[c][i], pg_t)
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
    placeholders: list[str] = []
    col_names: list[str] = []
    for cname, vals in src.columns.items():
        elem_t = src.col_types[cname]
        arr_t = elem_t if elem_t.endswith("[]") else f"{elem_t}[]"
        placeholders.append(writer.bind_value(list(vals), arr_t))
        col_names.append(quote_ident(cname))
    ord_sql = " WITH ORDINALITY" if src.with_ordinality else ""
    if src.with_ordinality:
        col_names.append("ord")
    cols_s = ", ".join(col_names)
    return f"unnest({', '.join(placeholders)}){ord_sql} AS {quote_ident(src.alias_name)}({cols_s})"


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
    extra_preds = [p for p in (sti_pred, df_pred, *j.extra_on) if p is not None]
    if j.kind is JoinKind.CROSS:
        return f"{kw} {target_sql}"
    if j.on_expr is not None:
        on_sql = writer.render_expr(j.on_expr)
        cond_sql = (
            " AND ".join([f"({on_sql})", *(writer.render_expr(p) for p in extra_preds)])
            if extra_preds
            else on_sql
        )
        return f"{kw} {target_sql} ON {cond_sql}"
    assert j.resolved_pair is not None
    lint_join_pair_indexed(j.resolved_pair, allow_seq_scan=allow_seq_scan)
    pair = j.resolved_pair
    if pair.use_using and not extra_preds:
        u_cols = ", ".join(quote_ident(c) for c in pair.right_cols)
        return f"{kw} {target_sql} USING ({u_cols})"
    eqs = [
        f"{quote_ident(pair.left_alias)}.{quote_ident(lc)} = "
        f"{quote_ident(pair.right_alias)}.{quote_ident(rc)}"
        for lc, rc in zip(pair.left_cols, pair.right_cols, strict=True)
    ]
    eqs.extend(writer.render_expr(p) for p in extra_preds)
    return f"{kw} {target_sql} ON {' AND '.join(eqs)}"


def _finish_non_table_join(writer: SqlWriter, kw: str, target_sql: str, j: JoinSpec) -> str:
    if j.kind is JoinKind.CROSS:
        return f"{kw} {target_sql}"
    assert j.on_expr is not None
    return f"{kw} {target_sql} ON {writer.render_expr(j.on_expr)}"


def render_lateral_clause(
    writer: SqlWriter,
    lat: LateralJoinSpec,
    render_subquery: Callable[[SqlWriter, object, bool], str],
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
    writer.qualify_cols = True
    try:
        tbl_sql = writer.format_table_ref(spec.target)
        corr_parts = _semi_correlation_parts(writer, spec, unfiltered=unfiltered)
        if spec.universal:
            assert spec.where_expr is not None
            neg_cond = writer.render_expr(
                IsBoolNode(expr=spec.where_expr.node, value=True, negated=True)
            )
            body_where = " AND ".join([*corr_parts, neg_cond])
            not_exists_sql = "\n".join(
                ["NOT EXISTS (", "  SELECT 1", f"  FROM {tbl_sql}", f"  WHERE {body_where}", ")"]
            )
            if not spec.require_non_empty:
                return [not_exists_sql]
            non_empty_where = " AND ".join(corr_parts)
            exists_sql = "\n".join(
                ["EXISTS (", "  SELECT 1", f"  FROM {tbl_sql}", f"  WHERE {non_empty_where}", ")"]
            )
            return [not_exists_sql, exists_sql]
        all_parts = list(corr_parts)
        if spec.where_expr is not None:
            all_parts.append(writer.render_expr(spec.where_expr))
        kw = "NOT EXISTS" if spec.negated else "EXISTS"
        lines = [f"{kw} (", "  SELECT 1", f"  FROM {tbl_sql}"]
        if all_parts:
            lines.append(f"  WHERE {' AND '.join(all_parts)}")
        lines.append(")")
        return ["\n".join(lines)]
    finally:
        writer.qualify_cols = prev_qual


def _semi_correlation_parts(
    writer: SqlWriter,
    spec: SemiAntiJoinSpec,
    *,
    unfiltered: bool,
) -> list[str]:
    parts: list[str] = []
    if spec.on_expr is not None:
        parts.append(writer.render_expr(spec.on_expr))
    elif spec.resolved_pair is not None:
        pair = spec.resolved_pair
        for rc, lc in zip(pair.right_cols, pair.left_cols, strict=True):
            parts.append(
                f"{quote_ident(pair.right_alias)}.{quote_ident(rc)} = "
                f"{quote_ident(pair.left_alias)}.{quote_ident(lc)}"
            )
    sti_p = sti_discriminator_predicate(spec.target)
    if sti_p is not None:
        parts.append(writer.render_expr(sti_p))
    df_p = default_filter_predicate(spec.target, unfiltered=unfiltered)
    if df_p is not None:
        parts.append(writer.render_expr(df_p))
    return parts
