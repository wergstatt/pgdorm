"""Join, outer-join, lateral, temporal, and sugar-provenance SQL coverage probe emitters."""

from dataclasses import dataclass, replace

from pgdorm.enums import JoinKind, LateralJoinKind, SqlBranchKind
from pgdorm.model import BoolCombineNode, ColNode, CompareNode, ExprNode, QueryBuildError
from pgdorm.query._ast import (
    AsofJoinSpec,
    Cte,
    CteRef,
    FuncSource,
    JoinSpec,
    KnnJoinSpec,
    RecursiveCte,
    Select,
    UnnestSource,
    WriteCte,
    is_concrete_table,
    source_alias_name,
    unwrap_table_cls,
)
from pgdorm.query._compile._compile_includes import render_asof_join, render_knn_join
from pgdorm.query._compile._compile_joins import (
    render_join_clause,
    render_lateral_clause,
    render_unnest_source,
)
from pgdorm.query._compile._coverage_expr import (
    ExprExtractEnv,
    ProbeItem,
    extract_predicate_branches,
)
from pgdorm.query._compile._coverage_expr_walk import SubqRenderer
from pgdorm.query._compile._coverage_nullability import NullContext
from pgdorm.query._compile._coverage_types import ProbeBuilderState
from pgdorm.query._compile._ddl_validate import quote_ident
from pgdorm.query._compile._sql_fmt import (
    Ident,
    Sql,
    format_probe_array_cte,
    render_sql_template,
)
from pgdorm.query._compile._writer import SqlWriter, indent_sql

_JOIN_KW: dict[JoinKind, str] = {
    JoinKind.INNER: "JOIN",
    JoinKind.LEFT: "LEFT JOIN",
    JoinKind.RIGHT: "RIGHT JOIN",
    JoinKind.FULL: "FULL JOIN",
    JoinKind.CROSS: "CROSS JOIN",
}


@dataclass(frozen=True, kw_only=True, slots=True)
class ProbeCtePart:
    """Single `_cov_pN` CTE returning `ARRAY[bool, ...]` for a slice of branches."""

    name: str
    sql: str
    branch_indices: list[int]


def render_from_source(writer: SqlWriter, source: object) -> str:
    if is_concrete_table(source):
        return writer.format_table_ref(source)  # ty: ignore[invalid-argument-type]
    if isinstance(source, UnnestSource):
        return render_unnest_source(writer, source)
    if isinstance(source, (Cte, WriteCte, RecursiveCte, CteRef)):
        mapped = writer.alias_remap.get(source.name)
        return quote_ident(mapped) if mapped else quote_ident(source.name)
    if isinstance(source, FuncSource):
        return f"{writer.render_expr(source.func_expr)} AS {quote_ident(source.alias_name)}"
    raise QueryBuildError(f"Unsupported coverage FROM source: {type(source).__name__}")


def render_cov_join_clause(writer: SqlWriter, j: JoinSpec) -> str:
    """Render a JOIN clause respecting `writer.alias_remap` on recursive CTE targets."""
    if isinstance(j.target, (Cte, WriteCte, RecursiveCte, CteRef)):
        mapped = writer.alias_remap.get(j.target.name)
        if mapped and mapped != j.target.name:
            kw = _JOIN_KW[j.kind]
            on_node = _join_on_node(j)
            if on_node is not None:
                return f"{kw} {quote_ident(mapped)} ON {writer.render_expr(on_node)}"
            return f"{kw} {quote_ident(mapped)} ON true"
    return render_join_clause(writer, j, allow_seq_scan=True, unfiltered=True)


def wrap_array_cte(
    part_idx: int,
    items: list[ProbeItem],
    from_sql: str,
    where_sql: str | None = None,
) -> ProbeCtePart:
    name = f"_cov_p{part_idx}"
    aggs = [f"count(*) FILTER (WHERE {it.bool_sql}) > 0" for it in items]
    sql = format_probe_array_cte(aggs, from_sql=from_sql, where_sql=where_sql)
    return ProbeCtePart(name=name, sql=sql, branch_indices=[it.branch_index for it in items])


def _join_on_node(j: JoinSpec) -> ExprNode | None:
    parts: list[ExprNode] = []
    if j.on_expr is not None:
        parts.append(j.on_expr.node)
    elif j.resolved_pair is not None and not j.resolved_pair.use_using:
        rp = j.resolved_pair
        for lc, rc in zip(rp.left_cols, rp.right_cols, strict=True):
            parts.append(
                CompareNode(
                    op="=",
                    left=ColNode(table=rp.left_alias, name=lc),
                    right=ColNode(table=rp.right_alias, name=rc),
                )
            )
    parts.extend(ex.node for ex in j.extra_on)
    if not parts:
        return None
    return parts[0] if len(parts) == 1 else BoolCombineNode(op="AND", items=tuple(parts))


def _non_null_marker_col(target: object, ctx: NullContext) -> str | None:
    if isinstance(target, (Cte, WriteCte, RecursiveCte, CteRef)) or not is_concrete_table(target):
        return None
    alias = source_alias_name(target)
    nn_cols = ctx.not_null_cols.get(alias)
    if not nn_cols:
        return None
    tbl = unwrap_table_cls(target)
    pk_cols = tbl.__pg_meta__.pk_order
    col_name = pk_cols[0] if pk_cols and pk_cols[0] in nn_cols else min(nn_cols)
    return f"{quote_ident(alias)}.{quote_ident(col_name)}"


def _update_prefix_nulls(j: JoinSpec, seen_left: set[str], prefix_nulls: set[str]) -> None:
    r_alias = source_alias_name(j.target)
    if j.kind in (JoinKind.LEFT, JoinKind.FULL):
        prefix_nulls.add(r_alias)
    if j.kind in (JoinKind.RIGHT, JoinKind.FULL):
        prefix_nulls.update(seen_left)
    seen_left.add(r_alias)


def _ctx_with_nulls(ctx: NullContext, nulls: set[str]) -> NullContext:
    return ctx.with_nullified_tables(frozenset(nulls)) if nulls else ctx


def emit_join_on_stage(
    stmt: Select[object],
    state: ProbeBuilderState,
    writer: SqlWriter,
    ctx: NullContext,
    parts: list[ProbeCtePart],
    render_subq: SubqRenderer,
) -> None:
    """Stage 1: probe JOIN ON predicates & nested CASE over pre-join CROSS JOIN prefix."""
    if stmt.source is None:
        return
    prefix_from = render_from_source(writer, stmt.source)
    seen_left: set[str] = {source_alias_name(stmt.source)}
    prefix_nulls: set[str] = set()
    for j in stmt.joins:
        on_node = _join_on_node(j)
        if on_node is not None:
            on_items: list[ProbeItem] = []
            env = ExprExtractEnv(
                state=state, writer=writer, ctx=_ctx_with_nulls(ctx, prefix_nulls), items=on_items
            )
            extract_predicate_branches(
                on_node, clause_kind=None, pred_kind=SqlBranchKind.JOIN_PREDICATE, env=env
            )
            if on_items:
                r_sql = render_from_source(writer, j.target)
                parts.append(
                    wrap_array_cte(len(parts), on_items, f"{prefix_from}\n  CROSS JOIN {r_sql}")
                )
        _update_prefix_nulls(j, seen_left, prefix_nulls)
        prefix_from += "\n  " + render_cov_join_clause(writer, j)
    lat_base_ctx = _ctx_with_nulls(ctx, prefix_nulls)
    for lat in stmt.laterals:
        if lat.on_expr is not None:
            lat_items: list[ProbeItem] = []
            lat_ctx = lat_base_ctx.with_overrides(
                extra_not_null={lat.source.alias_name: frozenset()}
            )
            env = ExprExtractEnv(state=state, writer=writer, ctx=lat_ctx, items=lat_items)
            extract_predicate_branches(
                lat.on_expr.node, clause_kind=None, pred_kind=SqlBranchKind.JOIN_PREDICATE, env=env
            )
            if lat_items:
                lat_sql = render_lateral_clause(
                    writer,
                    replace(lat, kind=LateralJoinKind.CROSS, on_expr=None),
                    render_subq,
                )
                parts.append(wrap_array_cte(len(parts), lat_items, f"{prefix_from}\n  {lat_sql}"))


def _wrapped_marker_join_sql(
    writer: SqlWriter, j: JoinSpec, j_idx: int, r_alias: str
) -> tuple[str, str]:
    r_src = render_from_source(writer, j.target)
    marker_col = f"_cov_j{j_idx}"
    wrapped_target = render_sql_template(
        t"(SELECT true AS {Ident(marker_col)}, * FROM {Sql(r_src)}) AS {Ident(r_alias)}"
    )
    on_node = _join_on_node(j)
    kw = _JOIN_KW[j.kind]
    if on_node is not None:
        clause = f"{kw} {wrapped_target} ON {writer.render_expr(on_node)}"
    elif j.using_cols:
        ucols = ", ".join(quote_ident(c) for c in j.using_cols)
        clause = f"{kw} {wrapped_target} USING ({ucols})"
    else:
        clause = f"{kw} {wrapped_target} ON true"
    return clause, f"{quote_ident(r_alias)}.{marker_col}"


def _build_join_match_items(
    state: ProbeBuilderState,
    kind: JoinKind,
    r_alias: str,
    left_marker: str | None,
    r_marker: str,
) -> list[ProbeItem]:
    did = state.next_decision_id()
    lm = left_marker or "true"
    if kind is JoinKind.LEFT:
        frag = f"LEFT JOIN {r_alias}"
        bm = state.add_branch(
            kind=SqlBranchKind.JOIN_MATCH.value,
            outcome="matched",
            sql_fragment=frag,
            description=f"{frag} matched",
            decision_id=did,
        )
        bu = state.add_branch(
            kind=SqlBranchKind.JOIN_MATCH.value,
            outcome="unmatched",
            sql_fragment=frag,
            description=f"{frag} unmatched",
            decision_id=did,
        )
        return [
            ProbeItem(bm.index, f"{r_marker} IS NOT NULL"),
            ProbeItem(bu.index, f"{r_marker} IS NULL"),
        ]
    if kind is JoinKind.RIGHT:
        frag = f"RIGHT JOIN {r_alias}"
        bm = state.add_branch(
            kind=SqlBranchKind.JOIN_MATCH.value,
            outcome="matched",
            sql_fragment=frag,
            description=f"{frag} matched",
            decision_id=did,
        )
        bu = state.add_branch(
            kind=SqlBranchKind.JOIN_MATCH.value,
            outcome="unmatched",
            sql_fragment=frag,
            description=f"{frag} unmatched",
            decision_id=did,
        )
        return [ProbeItem(bm.index, f"{lm} IS NOT NULL"), ProbeItem(bu.index, f"{lm} IS NULL")]
    if kind is JoinKind.FULL:
        frag = f"FULL JOIN {r_alias}"
        bm = state.add_branch(
            kind=SqlBranchKind.JOIN_MATCH.value,
            outcome="matched",
            sql_fragment=frag,
            description=f"{frag} matched",
            decision_id=did,
        )
        bl = state.add_branch(
            kind=SqlBranchKind.JOIN_MATCH.value,
            outcome="left_only",
            sql_fragment=frag,
            description=f"{frag} left only",
            decision_id=did,
        )
        br = state.add_branch(
            kind=SqlBranchKind.JOIN_MATCH.value,
            outcome="right_only",
            sql_fragment=frag,
            description=f"{frag} right only",
            decision_id=did,
        )
        return [
            ProbeItem(bm.index, f"({lm} IS NOT NULL AND {r_marker} IS NOT NULL)"),
            ProbeItem(bl.index, f"({lm} IS NOT NULL AND {r_marker} IS NULL)"),
            ProbeItem(br.index, f"({lm} IS NULL AND {r_marker} IS NOT NULL)"),
        ]
    if kind is JoinKind.INNER:
        frag = f"JOIN {r_alias}"
        bm = state.add_branch(
            kind=SqlBranchKind.JOIN_MATCH.value,
            outcome="matched",
            sql_fragment=frag,
            description=f"{frag} matched",
            decision_id=did,
        )
        return [ProbeItem(bm.index, "true")]
    return []


def _emit_lateral_and_temporal_matches(
    stmt: Select[object],
    state: ProbeBuilderState,
    writer: SqlWriter,
    prefix_from: str,
    parts: list[ProbeCtePart],
    render_subq: SubqRenderer,
) -> None:
    cur = prefix_from
    for lat_idx, lat in enumerate(stmt.laterals):
        if lat.kind is LateralJoinKind.LEFT:
            lat_alias = lat.source.alias_name
            marker = f"_cov_lat{lat_idx}"
            sub_sql = render_subq(writer, lat.source.query, False)
            lat_from = render_sql_template(
                t"{Sql(cur)}\n  LEFT JOIN LATERAL "
                t"(SELECT true AS {Ident(marker)}, _lat.* "
                t"FROM ({Sql(indent_sql(sub_sql))}) AS _lat) "
                t"AS {Ident(lat_alias)} ON true"
            )
            did = state.next_decision_id()
            frag = f"LEFT JOIN LATERAL {lat_alias}"
            bm = state.add_branch(
                kind=SqlBranchKind.JOIN_MATCH.value,
                outcome="matched",
                sql_fragment=frag,
                description=f"{frag} matched",
                decision_id=did,
            )
            bu = state.add_branch(
                kind=SqlBranchKind.JOIN_MATCH.value,
                outcome="unmatched",
                sql_fragment=frag,
                description=f"{frag} unmatched",
                decision_id=did,
            )
            parts.append(
                wrap_array_cte(
                    len(parts),
                    [
                        ProbeItem(bm.index, f"{quote_ident(lat_alias)}.{marker} IS NOT NULL"),
                        ProbeItem(bu.index, f"{quote_ident(lat_alias)}.{marker} IS NULL"),
                    ],
                    lat_from,
                )
            )
        cur += "\n  " + render_lateral_clause(writer, lat, render_subq)
    for af in stmt.asof_joins:
        _emit_temporal_join_match(state, writer, cur, "ASOF JOIN", af, True, parts)
        cur += "\n  " + render_asof_join(writer, af, allow_seq_scan=True, unfiltered=True)
    for kn in stmt.knn_joins:
        _emit_temporal_join_match(state, writer, cur, "KNN JOIN", kn, False, parts)
        cur += "\n  " + render_knn_join(writer, kn, allow_seq_scan=True, unfiltered=True)


def _emit_temporal_join_match(
    state: ProbeBuilderState,
    writer: SqlWriter,
    prefix_from: str,
    label: str,
    spec: AsofJoinSpec | KnnJoinSpec,
    is_asof: bool,
    parts: list[ProbeCtePart],
) -> None:
    target = spec.target
    alias = source_alias_name(target)
    j_sql = (
        render_asof_join(writer, spec, allow_seq_scan=True, unfiltered=True)
        if isinstance(spec, AsofJoinSpec)
        else render_knn_join(writer, spec, allow_seq_scan=True, unfiltered=True)
    )
    del is_asof
    meta = unwrap_table_cls(target).__pg_meta__
    col = meta.pk_order[0] if meta.pk_order else next(iter(meta.columns or {"ctid": None}))
    marker = f"{quote_ident(alias)}.{quote_ident(col)}"
    did = state.next_decision_id()
    frag = f"{label} {alias}"
    bm = state.add_branch(
        kind=SqlBranchKind.JOIN_MATCH.value,
        outcome="matched",
        sql_fragment=frag,
        description=f"{frag} matched",
        decision_id=did,
    )
    bu = state.add_branch(
        kind=SqlBranchKind.JOIN_MATCH.value,
        outcome="unmatched",
        sql_fragment=frag,
        description=f"{frag} unmatched",
        decision_id=did,
    )
    parts.append(
        wrap_array_cte(
            len(parts),
            [
                ProbeItem(bm.index, f"{marker} IS NOT NULL"),
                ProbeItem(bu.index, f"{marker} IS NULL"),
            ],
            f"{prefix_from}\n  {j_sql}",
        )
    )


def emit_outer_join_matches(
    stmt: Select[object],
    state: ProbeBuilderState,
    writer: SqlWriter,
    ctx: NullContext,
    parts: list[ProbeCtePart],
    render_subq: SubqRenderer,
) -> None:
    """Stage 2a: probe outer join match/unmatched outcomes at each join's exact prefix."""
    if stmt.source is None:
        return
    left_alias = source_alias_name(stmt.source)
    left_marker = _non_null_marker_col(stmt.source, ctx)
    prefix_from = render_from_source(writer, stmt.source)
    if left_marker is None and any(j.kind in (JoinKind.RIGHT, JoinKind.FULL) for j in stmt.joins):
        prefix_from = render_sql_template(
            t"(SELECT true AS _cov_jl, * FROM {Sql(prefix_from)}) AS {Ident(left_alias)}"
        )
        left_marker = f"{quote_ident(left_alias)}._cov_jl"
    for j_idx, j in enumerate(stmt.joins):
        r_alias = source_alias_name(j.target)
        r_marker = _non_null_marker_col(j.target, ctx)
        need = j.kind in (JoinKind.LEFT, JoinKind.RIGHT, JoinKind.FULL) or (
            state.strict and j.kind is JoinKind.INNER
        )
        j_sql = render_cov_join_clause(writer, j)
        if need:
            if r_marker is None:
                clause, r_marker = _wrapped_marker_join_sql(writer, j, j_idx, r_alias)
                wrapped_from = f"{prefix_from}\n  {clause}"
            else:
                wrapped_from = f"{prefix_from}\n  {j_sql}"
            jm_items = _build_join_match_items(state, j.kind, r_alias, left_marker, r_marker)
            parts.append(wrap_array_cte(len(parts), jm_items, wrapped_from))
        prefix_from += f"\n  {j_sql}"
    _emit_lateral_and_temporal_matches(stmt, state, writer, prefix_from, parts, render_subq)


__all__ = [
    "ProbeCtePart",
    "emit_join_on_stage",
    "emit_outer_join_matches",
    "render_cov_join_clause",
    "render_from_source",
    "wrap_array_cte",
]
