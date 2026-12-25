"""Decorrelated child aggregate subquery and fallback join builders for `Select.include(...)`."""

from dataclasses import replace

from pgdorm._pgdorm import RustExpr
from pgdorm.enums import GroupByKind, JoinKind
from pgdorm.model import Expr, FuncCallOptions, build_func_expr
from pgdorm.query._ast import Select
from pgdorm.query._clauses import (
    CteSource,
    GroupBySpec,
    IncludeSpec,
    JoinCompileSpec,
    JoinOnPairSpec,
    SelectedCols,
    SelectedExprs,
    TableSource,
    build_include_row_expr,
)
from pgdorm.query._compile._compile_joins import (
    _compile_include_join,
    _SelectCompiler,
    and_filter,
)


def _build_corr_filter(
    inc: IncludeSpec,
    base_name: str,
    base_key_cols: list[str],
    *,
    search_path: str | None,
    compile_select_fn: _SelectCompiler,
) -> Expr[bool]:
    if len(inc.correlation_pairs) == 1:
        _, _, iq, ic = inc.correlation_pairs[0]
        key_sub = compile_select_fn(
            Select(
                _source=CteSource(name=base_name),
                _projection=SelectedCols(cols=((base_name, base_key_cols[0]),)),
            ),
            search_path=search_path,
        )
        corr_rust = RustExpr.eq_any_array_subquery(RustExpr.column(ic, iq), key_sub).with_origin(
            "semi_join_correlation"
        )
        return Expr[bool](corr_rust)
    key_sub = compile_select_fn(
        Select(
            _source=CteSource(name=base_name),
            _projection=SelectedCols(cols=tuple((base_name, bk) for bk in base_key_cols)),
            _distinct=(),
        ),
        search_path=search_path,
    )
    lhs = RustExpr.tuple_([RustExpr.column(ic, iq) for _, _, iq, ic in inc.correlation_pairs])
    return Expr[bool](
        RustExpr.in_subquery(lhs, key_sub, False).with_origin("semi_join_correlation")
    )


def _build_decorr_include_join(
    inc: IncludeSpec,
    base_name: str,
    base_key_cols: list[str],
    *,
    search_path: str | None,
    unfiltered_reason: str | None,
    allow_seq_scan_reason: str | None,
    compile_select_fn: _SelectCompiler,
) -> JoinCompileSpec:
    if inc.through is not None:
        assert inc.through_join is not None
        inner_qual = inc.through.alias or inc.through.table.__pg_table__
        inner_src = TableSource(table=inc.through.table, alias=inner_qual)
        inner_joins = (replace(inc.through_join, lint_warning=None),)
    else:
        inner_qual = inc.child.alias or inc.child.table.__pg_table__
        inner_src = TableSource(table=inc.child.table, alias=inner_qual)
        inner_joins = ()

    corr_expr = _build_corr_filter(
        inc,
        base_name,
        base_key_cols,
        search_path=search_path,
        compile_select_fn=compile_select_fn,
    )
    inner_filter = and_filter(corr_expr, inc.where)
    gb_sets = tuple((RustExpr.column(ic, iq),) for _, _, iq, ic in inc.correlation_pairs)
    agg_exprs: list[tuple[RustExpr, str | None]] = [
        (RustExpr.column(ic, iq), f"_k{ki}")
        for ki, (_, _, iq, ic) in enumerate(inc.correlation_pairs)
    ]
    if inc.columnar:
        assert inc.projected_cols is not None
        child_qual = inc.child.alias or inc.child.table.__pg_table__
        for ci, cname in enumerate(inc.projected_cols):
            agg = build_func_expr(
                "array_agg",
                (Expr(RustExpr.column(cname, child_qual)),),
                options=FuncCallOptions(agg_order_by=inc.order_by),
            )
            agg_exprs.append((agg._rust, f"_a{ci}"))
    else:
        agg = build_func_expr(
            "jsonb_agg",
            (build_include_row_expr(inc),),
            options=FuncCallOptions(pg_type="jsonb", agg_order_by=inc.order_by),
        )
        agg_exprs.append((agg._rust, "items"))

    agg_sub: Select[object] = Select(
        _source=inner_src,
        _joins=inner_joins,
        _projection=SelectedExprs(exprs=tuple(agg_exprs)),
        _filter=inner_filter,
        _group_by=(GroupBySpec(kind=GroupByKind.EXPR, sets=gb_sets),),
        _unfiltered_reason=unfiltered_reason,
        _allow_seq_scan_reason=allow_seq_scan_reason,
    )
    compiled_agg = compile_select_fn(agg_sub, search_path=search_path)
    on_pairs = [
        JoinOnPairSpec(
            left_table=inc.lat_alias,
            left_col=f"_k{ki}",
            right_table=base_name,
            right_col=bk,
        )
        for ki, bk in enumerate(base_key_cols)
    ]
    return JoinCompileSpec(
        kind=JoinKind.LEFT,
        alias=inc.lat_alias,
        lateral_subquery=compiled_agg,
        on_pairs=on_pairs,
        origin="include_decorrelated",
    )


def _rewrite_fallback_include(
    inc: IncludeSpec,
    base_name: str,
    base_key_cols: list[str],
    outer_quals: set[str],
) -> IncludeSpec | None:
    if inc.correlation_pairs:
        pred: Expr[bool] | None = None
        for (_, _, iq, ic), bk in zip(inc.correlation_pairs, base_key_cols, strict=True):
            eq = Expr[bool](
                RustExpr.binary(RustExpr.column(ic, iq), "=", RustExpr.column(bk, base_name))
            )
            pred = eq if pred is None else (pred & eq)
        assert pred is not None
        return replace(inc, correlation=Expr[bool](pred._rust.with_origin("semi_join_correlation")))
    if any(t in outer_quals for t in inc.correlation._rust.referenced_tables()):
        return None
    return inc


def collect_fallback_includes(
    includes: tuple[IncludeSpec, ...],
    decorr_aliases: set[str],
    base_name: str,
    key_cols_by_inc: dict[str, list[str]],
    outer_quals: set[str],
) -> dict[str, IncludeSpec] | None:
    """Rewrite non-decorrelated sibling includes to correlate against the base CTE."""
    rewritten: dict[str, IncludeSpec] = {}
    for inc in includes:
        if inc.lat_alias in decorr_aliases:
            continue
        rw = _rewrite_fallback_include(
            inc, base_name, key_cols_by_inc.get(inc.lat_alias, []), outer_quals
        )
        if rw is None:
            return None
        rewritten[inc.lat_alias] = rw
    return rewritten


def build_outer_joins(
    stmt: Select[object],
    decorr_aliases: set[str],
    base_name: str,
    key_cols_by_inc: dict[str, list[str]],
    rewritten_fallbacks: dict[str, IncludeSpec],
    *,
    search_path: str | None,
    compile_select_fn: _SelectCompiler,
) -> list[JoinCompileSpec]:
    """Build outer `LEFT JOIN` (decorrelated) and `CROSS JOIN LATERAL` (fallback) specs."""
    outer_joins: list[JoinCompileSpec] = []
    for inc in stmt._includes:
        if inc.lat_alias in decorr_aliases:
            outer_joins.append(
                _build_decorr_include_join(
                    inc,
                    base_name,
                    key_cols_by_inc[inc.lat_alias],
                    search_path=search_path,
                    unfiltered_reason=stmt._unfiltered_reason,
                    allow_seq_scan_reason=stmt._allow_seq_scan_reason,
                    compile_select_fn=compile_select_fn,
                )
            )
        else:
            outer_joins.append(
                _compile_include_join(
                    rewritten_fallbacks[inc.lat_alias],
                    search_path=search_path,
                    unfiltered_reason=stmt._unfiltered_reason,
                    compile_select_fn=compile_select_fn,
                )
            )
    return outer_joins
