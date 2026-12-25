from dataclasses import dataclass, replace
from typing import assert_never

from pgdorm._pgdorm import RustCompiledQuery, RustExpr
from pgdorm.model import (
    AnyTable,
    ColBase,
    Expr,
    ExprBase,
    PgValue,
    QueryBuildError,
    _SubqueryCarrierExpr,
)
from pgdorm.query._ast import Select
from pgdorm.query._clauses import (
    AllTableCols,
    CteSource,
    FuncSource,
    JoinCompileSpec,
    ScalarSource,
    SelectCompileSpec,
    SelectedCols,
    SelectedExprs,
    TableSource,
    UnnestCompileSpec,
    UnnestSource,
    check_row_lock_compatibility,
)
from pgdorm.query._compile._compile_ddl import resolve_schema
from pgdorm.query._compile._compile_include import compile_select_with_decorrelated_includes
from pgdorm.query._compile._compile_joins import (
    _apply_semi_joins,
    _check_join_lint,
    _compile_include_join,
    _compile_join_spec,
    and_filter,
    relation_filter,
)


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
        is_cte_ref=isinstance(stmt._source, CteSource) and src.from_func is None,
        unnest_from=src.unnest_from,
        distinct=distinct_list,
        from_func=src.from_func,
    )


def _compile_select_joins[RetT](
    stmt: Select[RetT],
    eff_filter: Expr[bool] | None,
    *,
    search_path: str | None,
    use_user_filters: bool,
) -> tuple[list[JoinCompileSpec] | None, Expr[bool] | None]:
    if not stmt._joins and not stmt._includes:
        return None, eff_filter
    joins_spec: list[JoinCompileSpec] = []
    for j in stmt._joins:
        jspec, cross_f = _compile_join_spec(
            j,
            search_path=search_path,
            include_user_filters=use_user_filters,
            unfiltered_reason=stmt._unfiltered_reason,
            compile_select_fn=compile_select,
        )
        joins_spec.append(jspec)
        eff_filter = and_filter(eff_filter, cross_f)
    return joins_spec, eff_filter


def compile_select[RetT](stmt: Select[RetT], *, search_path: str | None) -> RustCompiledQuery:
    if stmt._includes and stmt._into is None:
        raise QueryBuildError(
            "Select.include(...) requires .into(RowModel) to project and hydrate nested collections"
        )
    _check_join_lint(stmt)
    check_row_lock_compatibility(stmt)

    use_user_filters = stmt._unfiltered_reason is None
    src = _resolve_select_source(stmt, search_path=search_path, use_user_filters=use_user_filters)
    eff_filter = _apply_semi_joins(
        stmt, src.eff_filter, search_path=search_path, compile_select_fn=compile_select
    )
    cols, select_exprs = _resolve_projection(
        stmt, src.tbl, src.table_alias, search_path=search_path
    )
    joins_spec, eff_filter = _compile_select_joins(
        stmt, eff_filter, search_path=search_path, use_user_filters=use_user_filters
    )
    if stmt._includes:
        base_joins = list(joins_spec) if joins_spec else None

        def _make_base_spec(
            base_exprs: list[tuple[RustExpr, str | None]], keep_order: bool
        ) -> SelectCompileSpec:
            spec = _build_select_spec(
                stmt,
                src,
                cols=[],
                select_exprs=base_exprs,
                joins_spec=base_joins,
                eff_filter=eff_filter,
                search_path=search_path,
            )
            return replace(spec, order_by=spec.order_by if keep_order else None, tag=None)

        if (
            decorr_q := compile_select_with_decorrelated_includes(
                stmt,
                base_spec_fn=_make_base_spec,
                cols=cols,
                select_exprs=select_exprs,
                search_path=search_path,
                compile_select_fn=compile_select,
            )
        ) is not None:
            return decorr_q
        assert joins_spec is not None
        for inc in stmt._includes:
            joins_spec.append(
                _compile_include_join(
                    inc,
                    search_path=search_path,
                    unfiltered_reason=stmt._unfiltered_reason,
                    compile_select_fn=compile_select,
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


def subquery[T: PgValue](sub: Select[tuple[T]], *, pg_type: str | None = None) -> Expr[T | None]:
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
