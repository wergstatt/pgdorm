from dataclasses import replace
from typing import Literal, Protocol, assert_never

from pgdorm._pgdorm import RustCompiledQuery, RustExpr
from pgdorm.enums import JoinKind, SetOpKind
from pgdorm.model import (
    AnyTable,
    Expr,
    FuncCallOptions,
    OrderSpec,
    StiVariantInfo,
    _SubqueryCarrierExpr,
    and_,
    build_func_expr,
)
from pgdorm.query._ast import Select
from pgdorm.query._clauses import (
    AsofLateralSpec,
    CrossJoin,
    CteCompileSpec,
    CteSource,
    IncludeSpec,
    JoinCompileSpec,
    JoinLintError,
    JoinOnPairSpec,
    JoinSpec,
    LateralSource,
    NearestLateralSpec,
    OnExprJoin,
    OnJoin,
    SelectedExprs,
    TableSource,
    UnnestSource,
    UsingJoin,
    build_include_row_expr,
)
from pgdorm.query._compile._compile_ddl import resolve_schema


def and_filter(base: Expr[bool] | None, extra: Expr[bool] | None) -> Expr[bool] | None:
    return and_(base, extra)


def _tag_expr(
    expr: Expr[bool],
    kind: Literal["default_filter", "sti_discriminator"],
    target: str,
) -> Expr[bool]:
    if isinstance(expr, _SubqueryCarrierExpr):
        prev_recompile = expr._recompile
        return _SubqueryCarrierExpr(
            expr._rust.with_origin(kind, target),
            subqueries=expr._subqueries,
            recompile=lambda sp: prev_recompile(sp).with_origin(kind, target),
            pg_type=expr._pg_type,
            alias=expr._alias,
            func=expr._func,
        )
    return Expr[bool](expr._rust.with_origin(kind, target), pg_type=expr._pg_type)


class _SelectCompiler(Protocol):
    def __call__(self, stmt: Select[object], *, search_path: str | None) -> RustCompiledQuery: ...


def relation_filter(
    tbl: AnyTable, *, qualifier: str | None = None, include_user_filters: bool = True
) -> Expr[bool] | None:
    combined: Expr[bool] | None = None
    table_key = f"{tbl.__pg_schema__}.{tbl.__pg_table__}" if tbl.__pg_schema__ else tbl.__pg_table__
    if isinstance(sti_info := tbl.__pg_inheritance__, StiVariantInfo):
        col = tbl.__pg_columns__[sti_info.discriminator_col]
        sti_expr = (col._with_alias(qualifier) if qualifier is not None else col)._eq_raw(
            sti_info.variant
        )
        combined = _tag_expr(sti_expr, "sti_discriminator", table_key)
    if include_user_filters and tbl.__pg_filters__:
        target: AnyTable = tbl.alias(qualifier) if qualifier is not None else tbl
        for fn in tbl.__pg_filters__:
            if (flt := fn(target)) is not None:
                combined = and_filter(combined, _tag_expr(flt, "default_filter", table_key))
    return combined


def _compile_nearest_arm(
    sub: NearestLateralSpec,
    pred: Expr[bool],
    dist: RustExpr,
    *,
    descending: bool,
    search_path: str | None,
    unfiltered_reason: str | None = None,
    compile_select_fn: _SelectCompiler,
) -> RustCompiledQuery:
    tbl, alias = sub.target.table, sub.target.alias
    qual = alias or tbl.__pg_table__
    exprs = (
        *((RustExpr.column(c, qual), None) for c in tbl.__pg_column_order__),
        (dist, "_pgdorm_dist"),
    )
    arm: Select[object] = Select(
        _source=sub.target,
        _projection=SelectedExprs(exprs=exprs),
        _filter=pred,
        _order_by=(OrderSpec(table=qual, column=sub.order_col, descending=descending),),
        _limit=sub.k,
        _unfiltered_reason=unfiltered_reason,
    )
    return compile_select_fn(arm, search_path=search_path)


def _compile_lateral_subquery(
    sub: object,
    *,
    search_path: str | None,
    unfiltered_reason: str | None = None,
    compile_select_fn: _SelectCompiler,
) -> RustCompiledQuery:
    match sub:
        case AsofLateralSpec():
            ob = OrderSpec(
                table=sub.target.alias or sub.target.table.__pg_table__,
                column=sub.order_col,
                descending=sub.descending,
            )
            asof_sel: Select[object] = Select(
                _source=sub.target,
                _filter=sub.predicate,
                _order_by=(ob,),
                _limit=1,
                _unfiltered_reason=unfiltered_reason,
            )
            return compile_select_fn(asof_sel, search_path=search_path)
        case NearestLateralSpec():
            le_arm = _compile_nearest_arm(
                sub,
                sub.le_predicate,
                sub.le_dist,
                descending=True,
                search_path=search_path,
                unfiltered_reason=unfiltered_reason,
                compile_select_fn=compile_select_fn,
            )
            gt_arm = _compile_nearest_arm(
                sub,
                sub.gt_predicate,
                sub.gt_dist,
                descending=False,
                search_path=search_path,
                unfiltered_reason=unfiltered_reason,
                compile_select_fn=compile_select_fn,
            )
            return RustCompiledQuery.compile_set_op(
                SetOpKind.UNION_ALL,
                le_arm,
                gt_arm,
                [
                    OrderSpec(table=None, column="_pgdorm_dist", descending=False),
                    OrderSpec(table=None, column=sub.order_col, descending=False),
                ],
                sub.k,
                None,
            )
        case Select():
            return compile_select_fn(sub, search_path=search_path)
        case _:
            raise TypeError(f"pg.lateral() expects a Select query, got {type(sub).__name__}")


def _compile_join_spec(
    j: JoinSpec,
    *,
    search_path: str | None,
    include_user_filters: bool = True,
    unfiltered_reason: str | None = None,
    compile_select_fn: _SelectCompiler,
) -> tuple[JoinCompileSpec, Expr[bool] | None]:
    rel_f: Expr[bool] | None = None
    match j.target:
        case TableSource(table=j_tbl, alias=j_alias):
            rel_f = relation_filter(
                j_tbl, qualifier=j_alias, include_user_filters=include_user_filters
            )
            spec = JoinCompileSpec(
                kind=j.kind,
                schema=resolve_schema(j_tbl, search_path),
                table=j_tbl.__pg_table__,
                alias=j_alias,
            )
        case CteSource(name=cte_name):
            spec = JoinCompileSpec(kind=j.kind, table=cte_name)
        case LateralSource(subquery=sub, alias=lat_alias):
            compiled_lat = _compile_lateral_subquery(
                sub,
                search_path=search_path,
                unfiltered_reason=unfiltered_reason,
                compile_select_fn=compile_select_fn,
            )
            join_origin: Literal["asof_join", "knn_join"] | None = (
                "asof_join"
                if isinstance(sub, AsofLateralSpec)
                else ("knn_join" if isinstance(sub, NearestLateralSpec) else None)
            )
            spec = JoinCompileSpec(
                kind=j.kind, alias=lat_alias, lateral_subquery=compiled_lat, origin=join_origin
            )
        case UnnestSource() as u:
            spec = JoinCompileSpec(kind=j.kind, alias=u.alias, unnest=u._to_compile_spec())
        case _:
            assert_never(j.target)
    match j.predicate:
        case UsingJoin(cols=ucols):
            return replace(spec, using_cols=list(ucols)), None
        case OnJoin(pairs=opairs):
            return replace(
                spec,
                on_pairs=[JoinOnPairSpec.from_tuple(p) for p in opairs],
                extra_filter=(
                    rel_f._rust_for_search_path(search_path) if rel_f is not None else None
                ),
            ), None
        case OnExprJoin(expr=oexpr):
            combined_on = oexpr if rel_f is None else (oexpr & rel_f)
            return replace(spec, on_expr=combined_on._rust_for_search_path(search_path)), None
        case CrossJoin():
            return spec, rel_f
        case _:
            assert_never(j.predicate)


def _check_join_lint(stmt: Select[object]) -> None:
    if stmt._allow_seq_scan_reason is None:
        for warn in (
            *(j.lint_warning for j in stmt._joins),
            *(sj.lint_warning for sj in stmt._semi_joins),
            *(inc.lint_warning for inc in stmt._includes),
        ):
            if warn is not None:
                raise JoinLintError(warn)


def _compile_include_join(
    inc: IncludeSpec,
    *,
    search_path: str | None,
    unfiltered_reason: str | None = None,
    compile_select_fn: _SelectCompiler,
) -> JoinCompileSpec:
    row_arr = build_include_row_expr(inc)
    if inc.through is not None:
        assert inc.through_join is not None
        # Always alias inner FROM so SQL emission forces table qualification across lateral scopes.
        inner_qual = inc.through.alias or inc.through.table.__pg_table__
        inner_src = TableSource(table=inc.through.table, alias=inner_qual)
        inner_joins: tuple[JoinSpec, ...] = (inc.through_join,)
    else:
        inner_qual = inc.child.alias or inc.child.table.__pg_table__
        inner_src = TableSource(table=inc.child.table, alias=inner_qual)
        inner_joins = ()
    inner_filter = and_filter(inc.correlation, inc.where)
    empty_arr = RustExpr.func("jsonb_build_array", [])
    if inc.limit is None and inc.columnar:
        assert inc.projected_cols is not None
        child_qual = inc.child.alias or inc.child.table.__pg_table__
        arr_exprs = tuple(
            (
                build_func_expr(
                    "array_agg",
                    (Expr(RustExpr.column(cname, child_qual)),),
                    options=FuncCallOptions(agg_order_by=inc.order_by),
                )._rust,
                f"_a{ci}",
            )
            for ci, cname in enumerate(inc.projected_cols)
        )
        sub_col: Select[object] = Select(
            _source=inner_src,
            _joins=inner_joins,
            _projection=SelectedExprs(exprs=arr_exprs),
            _filter=inner_filter,
            _unfiltered_reason=unfiltered_reason,
        )
        compiled_lat = compile_select_fn(sub_col, search_path=search_path)
    elif inc.limit is None:
        agg = build_func_expr(
            "jsonb_agg",
            (row_arr,),
            options=FuncCallOptions(pg_type="jsonb", agg_order_by=inc.order_by),
        )
        items_expr = RustExpr.func("coalesce", [agg._rust, empty_arr])
        sub: Select[object] = Select(
            _source=inner_src,
            _joins=inner_joins,
            _projection=SelectedExprs(exprs=((items_expr, "items"),)),
            _filter=inner_filter,
            _unfiltered_reason=unfiltered_reason,
        )
        compiled_lat = compile_select_fn(sub, search_path=search_path)
    else:
        lim_sub: Select[object] = Select(
            _source=inner_src,
            _joins=inner_joins,
            _projection=SelectedExprs(exprs=((row_arr._rust, "_row"),)),
            _filter=inner_filter,
            _order_by=inc.order_by,
            _limit=inc.limit,
            _unfiltered_reason=unfiltered_reason,
        )
        agg_expr = RustExpr.func("jsonb_agg", [RustExpr.column("_row", "_lim")])
        items_expr = RustExpr.func("coalesce", [agg_expr, empty_arr])
        outer_agg: Select[object] = Select(
            _source=CteSource(name="_lim"),
            _projection=SelectedExprs(exprs=((items_expr, "items"),)),
        )
        compiled_lat = RustCompiledQuery.compile_with_ctes(
            [
                CteCompileSpec(
                    name="_lim",
                    columns=[],
                    base=compile_select_fn(lim_sub, search_path=search_path),
                )
            ],
            compile_select_fn(outer_agg, search_path=search_path),
        )
    return JoinCompileSpec(
        kind=JoinKind.CROSS, alias=inc.lat_alias, lateral_subquery=compiled_lat, origin="include"
    )


def _apply_semi_joins(
    stmt: Select[object],
    eff_filter: Expr[bool] | None,
    *,
    search_path: str | None,
    compile_select_fn: _SelectCompiler,
) -> Expr[bool] | None:
    for sj in stmt._semi_joins:
        sub: Select[object] = Select(
            _source=sj.target,
            _filter=sj.predicate,
            _unfiltered_reason=stmt._unfiltered_reason,
        )
        ex = Expr[bool](
            RustExpr.exists(compile_select_fn(sub, search_path=search_path), sj.negated)
        )
        eff_filter = and_filter(eff_filter, ex)
    return eff_filter
