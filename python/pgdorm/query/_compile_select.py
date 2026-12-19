from dataclasses import dataclass, replace
from typing import Literal, assert_never, overload

from pgdorm._pgdorm import RustCompiledDdl, RustCompiledQuery, RustExpr
from pgdorm.enums import JoinKind, SetOpKind
from pgdorm.model import (
    AnyTable,
    ColBase,
    Expr,
    ExprBase,
    OrderSpec,
    PartitionBounds,
    PgValue,
    QueryBuildError,
    StiVariantInfo,
    Table,
    _SubqueryCarrierExpr,
    and_,
    make_func_expr,
)
from pgdorm.query._compile_specs import (
    CteCompileSpec,
    JoinCompileSpec,
    JoinOnPairSpec,
    SelectCompileSpec,
    UnnestCompileSpec,
    _SelectFromFuncCompileSpec,
)
from pgdorm.query._include import build_include_row_expr
from pgdorm.query._joins import (
    AsofLateralSpec,
    CrossJoin,
    CteSource,
    FuncSource,
    IncludeSpec,
    JoinLintError,
    JoinSpec,
    LateralSource,
    NearestLateralSpec,
    OnExprJoin,
    OnJoin,
    ScalarSource,
    TableSource,
    UnnestSource,
    UsingJoin,
)
from pgdorm.query._lateral import check_row_lock_compatibility
from pgdorm.query._select import AllTableCols, Select, SelectedCols
from pgdorm.query._select_cols import SelectedExprs


def resolve_schema(tbl: AnyTable, search_path: str | None) -> str | None:
    return "pg_temp" if tbl.__pg_temp_mode__ is not None else (tbl.__pg_schema__ or search_path)


def compile_type_table_seed(
    tbl: AnyTable, *, search_path: str | None = None
) -> tuple[str, RustCompiledQuery]:
    pk_name = f"{tbl.__pg_table__}_id"
    compiled = RustCompiledQuery.compile_type_table_seed(
        tbl.__pg_schema__ or search_path,
        tbl.__pg_table__,
        pk_name,
        tbl.__pg_columns__[pk_name].rust_pg_type,
        list(tbl.__pg_type_seeds__),
    )
    return compiled.sql, compiled


@dataclass(frozen=True, kw_only=True, slots=True)
class AttachPartitionDdlSpec:
    schema: str | None
    parent: str
    partition_schema: str | None
    partition: str
    for_values: str | None
    is_default: bool


@dataclass(frozen=True, kw_only=True, slots=True)
class DetachPartitionDdlSpec:
    schema: str | None
    parent: str
    partition_schema: str | None
    partition: str
    concurrently: bool
    finalize: bool


def _resolve_partition_bounds(
    parent: type[Table],
    *,
    bounds: PartitionBounds | None,
    for_values: str | None,
    default: bool,
    op_name: str,
) -> tuple[str | None, bool]:
    if bounds is not None:
        if for_values is not None or default:
            raise QueryBuildError(
                f"{op_name}() accepts either `bounds=...` or `for_values=`/`default=True`, not both"
            )
        parent_part = parent.__pg_partition_by__
        expected = parent_part.strategy if parent_part is not None else None
        return bounds.to_sql(expected_strategy=expected)
    return for_values, default


def _resolve_partition_target(
    partition: type[Table] | str, default_schema: str | None
) -> tuple[str | None, str]:
    if isinstance(partition, str):
        if "." in partition:
            p_schema, p_name = partition.split(".", 1)
            return p_schema, p_name
        return default_schema, partition
    return partition.__pg_schema__ or default_schema, partition.__pg_table__


def compile_create_partition(
    parent: type[Table],
    *,
    name: str,
    bounds: PartitionBounds | None = None,
    for_values: str | None = None,
    default: bool = False,
    if_not_exists: bool = True,
    search_path: str | None = None,
) -> RustCompiledDdl:
    eff_values, eff_default = _resolve_partition_bounds(
        parent, bounds=bounds, for_values=for_values, default=default, op_name="create_partition"
    )
    return RustCompiledDdl.create_partition(
        parent.__pg_schema__ or search_path,
        parent.__pg_table__,
        name,
        for_values=eff_values,
        is_default=eff_default,
        if_not_exists=if_not_exists,
    )


def compile_attach_partition(
    parent: type[Table],
    partition: type[Table] | str,
    *,
    bounds: PartitionBounds | None = None,
    for_values: str | None = None,
    default: bool = False,
    search_path: str | None = None,
) -> RustCompiledDdl:
    eff_values, eff_default = _resolve_partition_bounds(
        parent, bounds=bounds, for_values=for_values, default=default, op_name="attach_partition"
    )
    parent_schema = parent.__pg_schema__ or search_path
    part_schema, part_name = _resolve_partition_target(partition, parent_schema)
    return RustCompiledDdl.attach_partition(
        AttachPartitionDdlSpec(
            schema=parent_schema,
            parent=parent.__pg_table__,
            partition_schema=part_schema,
            partition=part_name,
            for_values=eff_values,
            is_default=eff_default,
        )
    )


def compile_detach_partition(
    parent: type[Table],
    partition: type[Table] | str,
    *,
    concurrently: bool = True,
    finalize: bool = False,
    search_path: str | None = None,
) -> RustCompiledDdl:
    parent_schema = parent.__pg_schema__ or search_path
    part_schema, part_name = _resolve_partition_target(partition, parent_schema)
    return RustCompiledDdl.detach_partition(
        DetachPartitionDdlSpec(
            schema=parent_schema,
            parent=parent.__pg_table__,
            partition_schema=part_schema,
            partition=part_name,
            concurrently=concurrently,
            finalize=finalize,
        )
    )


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
    return compile_select(arm, search_path=search_path)


def _compile_lateral_subquery(
    sub: object, *, search_path: str | None, unfiltered_reason: str | None = None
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
            return compile_select(asof_sel, search_path=search_path)
        case NearestLateralSpec():
            le_arm = _compile_nearest_arm(
                sub,
                sub.le_predicate,
                sub.le_dist,
                descending=True,
                search_path=search_path,
                unfiltered_reason=unfiltered_reason,
            )
            gt_arm = _compile_nearest_arm(
                sub,
                sub.gt_predicate,
                sub.gt_dist,
                descending=False,
                search_path=search_path,
                unfiltered_reason=unfiltered_reason,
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
            return compile_select(sub, search_path=search_path)
        case _:
            raise TypeError(f"pg.lateral() expects a Select query, got {type(sub).__name__}")


def _compile_join_spec(
    j: JoinSpec,
    *,
    search_path: str | None,
    include_user_filters: bool = True,
    unfiltered_reason: str | None = None,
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
                sub, search_path=search_path, unfiltered_reason=unfiltered_reason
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
    if inc.limit is None:
        agg = make_func_expr("jsonb_agg", (row_arr,), pg_type="jsonb", agg_order_by=inc.order_by)
        items_expr = RustExpr.func("coalesce", [agg._rust, empty_arr])
        sub: Select[object] = Select(
            _source=inner_src,
            _joins=inner_joins,
            _projection=SelectedExprs(exprs=((items_expr, "items"),)),
            _filter=inner_filter,
            _unfiltered_reason=unfiltered_reason,
        )
        compiled_lat = compile_select(sub, search_path=search_path)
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
                    name="_lim", columns=[], base=compile_select(lim_sub, search_path=search_path)
                )
            ],
            compile_select(outer_agg, search_path=search_path),
        )
    return JoinCompileSpec(
        kind=JoinKind.CROSS, alias=inc.lat_alias, lateral_subquery=compiled_lat, origin="include"
    )


def _apply_semi_joins(
    stmt: Select[object], eff_filter: Expr[bool] | None, *, search_path: str | None
) -> Expr[bool] | None:
    for sj in stmt._semi_joins:
        sub: Select[object] = Select(
            _source=sj.target,
            _filter=sj.predicate,
            _unfiltered_reason=stmt._unfiltered_reason,
        )
        ex = Expr[bool](RustExpr.exists(compile_select(sub, search_path=search_path), sj.negated))
        eff_filter = and_filter(eff_filter, ex)
    return eff_filter


@dataclass(frozen=True, kw_only=True, slots=True)
class _ResolvedSelectSource:
    tbl: AnyTable | None = None
    schema: str | None = None
    table_name: str = ""
    table_alias: str | None = None
    eff_filter: Expr[bool] | None = None
    unnest_from: UnnestCompileSpec | None = None
    from_func: tuple[RustExpr, str] | None = None


def _resolve_select_source(
    stmt: Select[object],
    *,
    search_path: str | None,
    use_user_filters: bool,
) -> _ResolvedSelectSource:
    match stmt._source:
        case TableSource(table=src_tbl, alias=table_alias):
            eff_filter = and_filter(
                relation_filter(
                    src_tbl, qualifier=table_alias, include_user_filters=use_user_filters
                ),
                stmt._filter,
            )
            return _ResolvedSelectSource(
                tbl=src_tbl,
                schema=resolve_schema(src_tbl, search_path),
                table_name=src_tbl.__pg_table__,
                table_alias=table_alias,
                eff_filter=eff_filter,
            )
        case CteSource(name=cte_name):
            return _ResolvedSelectSource(table_name=cte_name, eff_filter=stmt._filter)
        case UnnestSource() as u:
            return _ResolvedSelectSource(eff_filter=stmt._filter, unnest_from=u._to_compile_spec())
        case FuncSource(func_expr=fe, alias=alias):
            return _ResolvedSelectSource(
                eff_filter=stmt._filter,
                from_func=(fe._rust_for_search_path(search_path), alias),
            )
        case ScalarSource():
            return _ResolvedSelectSource(eff_filter=stmt._filter)
        case _:
            assert_never(stmt._source)


def _resolve_all_table_cols(
    stmt: Select[object],
    tbl: AnyTable | None,
    table_alias: str | None,
) -> list[tuple[str | None, str]]:
    source = stmt._source
    if isinstance(source, CteSource):
        raise QueryBuildError(
            f"pg.select({source.name}) requires .columns({source.name}[...], ...) "
            "to specify the projected CTE columns."
        )
    if isinstance(source, UnnestSource):
        return [(source.alias, c) for c in source.columns]
    if isinstance(source, FuncSource):
        return [(source.alias, source.alias)]
    assert tbl is not None
    qual = table_alias or tbl.__pg_table__
    cols: list[tuple[str | None, str]] = [(qual, c) for c in tbl.__pg_column_order__]
    if tbl.__pg_optimistic_lock__:
        cols.append((qual, "xmin"))
    return cols


def _resolve_projection(
    stmt: Select[object],
    tbl: AnyTable | None,
    table_alias: str | None,
    *,
    search_path: str | None,
) -> tuple[list[tuple[str | None, str]], list[tuple[RustExpr, str | None]] | None]:
    match stmt._projection:
        case AllTableCols():
            return _resolve_all_table_cols(stmt, tbl, table_alias), None
        case SelectedCols(cols=proj_cols):
            return list(proj_cols), None
        case SelectedExprs(exprs=proj_exprs, subqueries=proj_subs, raw_items=raw_items):
            if search_path is not None and proj_subs:
                rebuilt = [
                    (it._rust_for_search_path(search_path), it._alias)
                    if isinstance(it, ExprBase)
                    else (it._rust_col(), None)
                    for it in raw_items
                ]
                return [], rebuilt
            return [], list(proj_exprs)
        case _:
            assert_never(stmt._projection)


def compile_table_select(
    tbl: AnyTable, *, search_path: str | None, unfiltered_reason: str | None = None
) -> RustCompiledQuery:
    return compile_select(
        Select(_source=TableSource(table=tbl), _unfiltered_reason=unfiltered_reason),
        search_path=search_path,
    )


def _build_select_spec[RetT](
    stmt: Select[RetT],
    src: _ResolvedSelectSource,
    *,
    cols: list[tuple[str | None, str]],
    select_exprs: list[tuple[RustExpr, str | None]] | None,
    joins_spec: list[JoinCompileSpec] | None,
    eff_filter: Expr[bool] | None,
    search_path: str | None,
) -> SelectCompileSpec:
    filter_rust = eff_filter._rust_for_search_path(search_path) if eff_filter is not None else None
    having_rust = (
        stmt._having._rust_for_search_path(search_path) if stmt._having is not None else None
    )
    distinct_list = list(stmt._distinct) if stmt._distinct is not None else None
    if src.from_func is not None:
        return _SelectFromFuncCompileSpec(
            schema=src.schema,
            table=src.table_name,
            columns=cols,
            joins=joins_spec,
            filter=filter_rust,
            order_by=stmt._order_by or None,
            limit=stmt._limit,
            offset=stmt._offset,
            tag=stmt._tag,
            table_alias=src.table_alias,
            select_exprs=select_exprs,
            group_by=stmt._group_by or None,
            having=having_rust,
            for_lock=stmt._for_lock,
            is_cte_ref=False,
            unnest_from=None,
            distinct=distinct_list,
            from_func=src.from_func,
        )
    return SelectCompileSpec(
        schema=src.schema,
        table=src.table_name,
        columns=cols,
        joins=joins_spec,
        filter=filter_rust,
        order_by=stmt._order_by or None,
        limit=stmt._limit,
        offset=stmt._offset,
        tag=stmt._tag,
        table_alias=src.table_alias,
        select_exprs=select_exprs,
        group_by=stmt._group_by or None,
        having=having_rust,
        for_lock=stmt._for_lock,
        is_cte_ref=isinstance(stmt._source, CteSource),
        unnest_from=src.unnest_from,
        distinct=distinct_list,
    )


def compile_select[RetT](stmt: Select[RetT], *, search_path: str | None) -> RustCompiledQuery:
    if stmt._includes and stmt._into is None:
        raise QueryBuildError(
            "Select.include(...) requires .into(RowModel) to project and hydrate nested collections"
        )
    _check_join_lint(stmt)
    check_row_lock_compatibility(stmt)

    use_user_filters = stmt._unfiltered_reason is None
    src = _resolve_select_source(stmt, search_path=search_path, use_user_filters=use_user_filters)
    eff_filter = _apply_semi_joins(stmt, src.eff_filter, search_path=search_path)
    cols, select_exprs = _resolve_projection(
        stmt, src.tbl, src.table_alias, search_path=search_path
    )
    joins_spec: list[JoinCompileSpec] | None = None
    if stmt._joins or stmt._includes:
        joins_spec = []
        for j in stmt._joins:
            jspec, cross_f = _compile_join_spec(
                j,
                search_path=search_path,
                include_user_filters=use_user_filters,
                unfiltered_reason=stmt._unfiltered_reason,
            )
            joins_spec.append(jspec)
            eff_filter = and_filter(eff_filter, cross_f)
        for inc in stmt._includes:
            joins_spec.append(
                _compile_include_join(
                    inc,
                    search_path=search_path,
                    unfiltered_reason=stmt._unfiltered_reason,
                )
            )
    return RustCompiledQuery.compile_select(
        _build_select_spec(
            stmt,
            src,
            cols=cols,
            select_exprs=select_exprs,
            joins_spec=joins_spec,
            eff_filter=eff_filter,
            search_path=search_path,
        )
    )


def exists[RetT](sub: Select[RetT]) -> Expr[bool]:
    return _SubqueryCarrierExpr(
        RustExpr.exists(compile_select(sub, search_path=None), False),
        subqueries=(sub,),
        recompile=lambda sp: RustExpr.exists(compile_select(sub, search_path=sp), False),
    )


def not_exists[RetT](sub: Select[RetT]) -> Expr[bool]:
    return _SubqueryCarrierExpr(
        RustExpr.exists(compile_select(sub, search_path=None), True),
        subqueries=(sub,),
        recompile=lambda sp: RustExpr.exists(compile_select(sub, search_path=sp), True),
    )


@overload
def subquery[T: PgValue](
    sub: Select[tuple[T]], *, pg_type: str | None = None
) -> Expr[T | None]: ...


@overload
def subquery[RetT](sub: Select[RetT], *, pg_type: str | None = None) -> Expr[PgValue]: ...


def subquery[RetT](sub: Select[RetT], *, pg_type: str | None = None) -> ExprBase:
    if not isinstance(sub, Select):
        raise TypeError(f"pg.subquery() requires a Select query, got {type(sub).__name__}")
    if pg_type is None:
        if isinstance(sub._projection, SelectedCols) and len(sub._projection.pg_types) == 1:
            pg_type = sub._projection.pg_types[0]
        elif isinstance(sub._projection, SelectedExprs) and len(sub._projection.meta) == 1:
            pg_type = sub._projection.meta[0][1]
    return _SubqueryCarrierExpr(
        RustExpr.scalar_subquery(compile_select(sub, search_path=None)),
        subqueries=(sub,),
        recompile=lambda sp: RustExpr.scalar_subquery(compile_select(sub, search_path=sp)),
        pg_type=pg_type,
    )


def _in_subquery_expr[RetT](
    lhs: ColBase | ExprBase, sub: Select[RetT], *, negated: bool
) -> Expr[bool]:
    lhs_rust = lhs._to_rust_value()
    return _SubqueryCarrierExpr(
        RustExpr.in_subquery(lhs_rust, compile_select(sub, search_path=None), negated),
        subqueries=(*getattr(lhs, "_subqueries", ()), sub),
        recompile=lambda sp: RustExpr.in_subquery(
            lhs._rust_for_search_path(sp) if isinstance(lhs, ExprBase) else lhs_rust,
            compile_select(sub, search_path=sp),
            negated,
        ),
    )


def in_subquery[RetT](lhs: ColBase | ExprBase, sub: Select[RetT]) -> Expr[bool]:
    return _in_subquery_expr(lhs, sub, negated=False)


def not_in_subquery[RetT](lhs: ColBase | ExprBase, sub: Select[RetT]) -> Expr[bool]:
    return _in_subquery_expr(lhs, sub, negated=True)
