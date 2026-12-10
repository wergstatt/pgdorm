from dataclasses import replace
from typing import Self, assert_never

from pgdorm._pgdorm import RustCompiledDdl, RustCompiledQuery, RustExpr
from pgdorm.enums import SetOpKind
from pgdorm.model import (
    AnyTable,
    ColBase,
    Expr,
    ExprBase,
    OrderSpec,
    PgValue,
    QueryBuildError,
    StiVariantInfo,
    Table,
)
from pgdorm.query._compile_specs import (
    JoinCompileSpec,
    JoinOnPairSpec,
    SelectCompileSpec,
    UnnestCompileSpec,
)
from pgdorm.query._cti_scope import column_qualifier, cti_parent_joins
from pgdorm.query._joins import (
    AsofLateralSpec,
    CrossJoin,
    CteSource,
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


def compile_create_partition(
    parent: type[Table],
    *,
    name: str,
    for_values: str | None = None,
    default: bool = False,
    search_path: str | None = None,
) -> RustCompiledDdl:
    return RustCompiledDdl.create_partition(
        parent.__pg_schema__ or search_path,
        parent.__pg_table__,
        name,
        for_values=for_values,
        is_default=default,
    )


def and_filter(base: Expr[bool] | None, extra: Expr[bool] | None) -> Expr[bool] | None:
    if base is None or extra is None:
        return extra if base is None else base
    combined = base & extra
    subs = (*getattr(base, "_subqueries", ()), *getattr(extra, "_subqueries", ()))
    return _SubqueryExpr(combined._rust, subqueries=subs) if subs else combined


def relation_filter(
    tbl: AnyTable, *, qualifier: str | None = None, include_user_filters: bool = True
) -> Expr[bool] | None:
    combined: Expr[bool] | None = None
    if isinstance(sti_info := tbl.__pg_inheritance__, StiVariantInfo):
        col = tbl.__pg_columns__[sti_info.discriminator_col]
        combined = (col._with_alias(qualifier) if qualifier is not None else col)._eq_raw(
            sti_info.variant
        )
    if include_user_filters and tbl.__pg_filters__:
        target: AnyTable = tbl.alias(qualifier) if qualifier is not None else tbl
        for fn in tbl.__pg_filters__:
            combined = and_filter(combined, fn(target))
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
    exprs = (
        *(
            (RustExpr.column(c, column_qualifier(tbl, alias, c)), None)
            for c in tbl.__pg_column_order__
        ),
        (dist, "_pgdorm_dist"),
    )
    order_qual = column_qualifier(tbl, alias, sub.order_col)
    arm: Select[object] = Select(
        _source=sub.target,
        _joins=cti_parent_joins(tbl, alias, using=True),
        _projection=SelectedExprs(exprs=exprs),
        _filter=pred,
        _order_by=(OrderSpec(table=order_qual, column=sub.order_col, descending=descending),),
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
                table=column_qualifier(sub.target.table, sub.target.alias, sub.order_col),
                column=sub.order_col,
                descending=sub.descending,
            )
            asof_sel: Select[object] = Select(
                _source=sub.target,
                _joins=cti_parent_joins(sub.target.table, sub.target.alias, using=True),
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
            spec = JoinCompileSpec(kind=j.kind, alias=lat_alias, lateral_subquery=compiled_lat)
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
                extra_filter=rel_f._rust if rel_f is not None else None,
            ), None
        case OnExprJoin(expr=oexpr):
            on_rust = oexpr._rust if rel_f is None else (oexpr & rel_f)._rust
            return replace(spec, on_expr=on_rust), None
        case CrossJoin():
            return spec, rel_f
        case _:
            assert_never(j.predicate)


def _check_join_lint(stmt: Select[object]) -> None:
    if stmt._allow_seq_scan_reason is None:
        for warn in (
            *(j.lint_warning for j in stmt._joins),
            *(sj.lint_warning for sj in stmt._semi_joins),
        ):
            if warn is not None:
                raise JoinLintError(warn)


def _outer_qualifiers(stmt: Select[object]) -> frozenset[str]:
    """Outer names a correlated subquery must not shadow with its own ancestor joins."""
    sources = (stmt._source, *(j.target for j in stmt._joins))
    return frozenset(s.alias or s.table.__pg_table__ for s in sources if isinstance(s, TableSource))


def _apply_semi_joins(
    stmt: Select[object], eff_filter: Expr[bool] | None, *, search_path: str | None
) -> Expr[bool] | None:
    for sj in stmt._semi_joins:
        sub: Select[object] = Select(
            _source=sj.target,
            _joins=cti_parent_joins(
                sj.target.table, sj.target.alias, using=True, present=_outer_qualifiers(stmt)
            ),
            _filter=sj.predicate,
            _unfiltered_reason=stmt._unfiltered_reason,
        )
        ex = Expr[bool](RustExpr.exists(compile_select(sub, search_path=search_path), sj.negated))
        eff_filter = and_filter(eff_filter, ex)
    return eff_filter


def _resolve_select_source(
    stmt: Select[object],
    *,
    search_path: str | None,
    use_user_filters: bool,
) -> tuple[
    AnyTable | None,
    str | None,
    str,
    str | None,
    Expr[bool] | None,
    UnnestCompileSpec | None,
]:
    match stmt._source:
        case TableSource(table=src_tbl, alias=table_alias):
            eff_filter = and_filter(
                relation_filter(
                    src_tbl, qualifier=table_alias, include_user_filters=use_user_filters
                ),
                stmt._filter,
            )
            return (
                src_tbl,
                resolve_schema(src_tbl, search_path),
                src_tbl.__pg_table__,
                table_alias,
                eff_filter,
                None,
            )
        case CteSource(name=cte_name):
            return None, None, cte_name, None, stmt._filter, None
        case UnnestSource() as u:
            return None, None, "", None, stmt._filter, u._to_compile_spec()
        case ScalarSource():
            return None, None, "", None, stmt._filter, None
        case _:
            assert_never(stmt._source)


def _resolve_projection(
    stmt: Select[object], tbl: AnyTable | None, table_alias: str | None
) -> tuple[list[tuple[str | None, str]], list[tuple[RustExpr, str | None]] | None]:
    match stmt._projection:
        case AllTableCols():
            if isinstance(stmt._source, CteSource):
                name = stmt._source.name
                raise QueryBuildError(
                    f"pg.select({name}) requires .columns({name}.col(...), ...) "
                    "to specify the projected CTE columns."
                )
            if isinstance(stmt._source, UnnestSource):
                return [(stmt._source.alias, c) for c in stmt._source.columns], None
            cols: list[tuple[str | None, str]] = (
                [(column_qualifier(tbl, table_alias, c), c) for c in tbl.__pg_column_order__]
                if tbl is not None
                else []
            )
            if tbl is not None and tbl.__pg_optimistic_lock__:
                cols.append((table_alias or tbl.__pg_table__, "xmin"))
            return cols, None
        case SelectedCols(cols=proj_cols):
            return list(proj_cols), None
        case SelectedExprs(exprs=proj_exprs):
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


def compile_select[RetT](stmt: Select[RetT], *, search_path: str | None) -> RustCompiledQuery:
    _check_join_lint(stmt)

    use_user_filters = stmt._unfiltered_reason is None
    tbl, schema, table_name, table_alias, eff_filter, unnest_from = _resolve_select_source(
        stmt, search_path=search_path, use_user_filters=use_user_filters
    )
    eff_filter = _apply_semi_joins(stmt, eff_filter, search_path=search_path)
    cols, select_exprs = _resolve_projection(stmt, tbl, table_alias)
    joins_spec: list[JoinCompileSpec] | None = None
    if stmt._joins:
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
    return RustCompiledQuery.compile_select(
        SelectCompileSpec(
            schema=schema,
            table=table_name,
            columns=cols,
            joins=joins_spec,
            filter=eff_filter._rust if eff_filter is not None else None,
            order_by=stmt._order_by or None,
            limit=stmt._limit,
            offset=stmt._offset,
            tag=stmt._tag,
            table_alias=table_alias,
            select_exprs=select_exprs,
            group_by=stmt._group_by or None,
            having=stmt._having._rust if stmt._having is not None else None,
            qualify=stmt._qualify._rust if stmt._qualify is not None else None,
            for_lock=stmt._for_lock,
            is_cte_ref=isinstance(stmt._source, CteSource),
            unnest_from=unnest_from,
            distinct=list(stmt._distinct) if stmt._distinct is not None else None,
        )
    )


class _SubqueryExpr[T](Expr[T]):
    __slots__ = ("_subqueries",)
    _subqueries: tuple[Select[object], ...]

    def __init__(
        self,
        rust: RustExpr,
        *,
        subqueries: tuple[Select[object], ...],
        pg_type: str | None = None,
        alias: str | None = None,
    ) -> None:
        super().__init__(rust, pg_type=pg_type, alias=alias)
        self._subqueries = subqueries

    def alias(self, name: str) -> Self:
        return type(self)(
            self._rust, subqueries=self._subqueries, pg_type=self._pg_type, alias=name
        )


class ScalarExpr[T](_SubqueryExpr[T]):
    """Typed scalar subquery expression usable in queries and `@pg.function` bodies."""

    __slots__ = ()

    @property
    def _select(self) -> Select[object]:
        return self._subqueries[0]


def exists[RetT](sub: Select[RetT]) -> Expr[bool]:
    return _SubqueryExpr(
        RustExpr.exists(compile_select(sub, search_path=None), False), subqueries=(sub,)
    )


def not_exists[RetT](sub: Select[RetT]) -> Expr[bool]:
    return _SubqueryExpr(
        RustExpr.exists(compile_select(sub, search_path=None), True), subqueries=(sub,)
    )


def subquery[RetT](sub: Select[RetT], *, pg_type: str | None = None) -> Expr[PgValue]:
    return _SubqueryExpr(
        RustExpr.scalar_subquery(compile_select(sub, search_path=None)),
        subqueries=(sub,),
        pg_type=pg_type,
    )


def scalar[RetT](sub: Select[RetT], *, pg_type: str | None = None) -> ScalarExpr[PgValue]:
    if not isinstance(sub, Select):
        raise TypeError(f"pg.scalar() requires a Select query, got {type(sub).__name__}")
    if (
        pg_type is None
        and isinstance(sub._projection, SelectedCols)
        and len(sub._projection.pg_types) == 1
    ):
        pg_type = sub._projection.pg_types[0]
    return ScalarExpr(
        RustExpr.scalar_subquery(compile_select(sub, search_path=None)),
        subqueries=(sub,),
        pg_type=pg_type,
    )


def _in_subquery_expr[RetT](
    lhs: ColBase | ExprBase, sub: Select[RetT], *, negated: bool
) -> Expr[bool]:
    lhs_rust = lhs._rust_col() if isinstance(lhs, ColBase) else lhs._rust
    return _SubqueryExpr(
        RustExpr.in_subquery(lhs_rust, compile_select(sub, search_path=None), negated),
        subqueries=(sub,),
    )


def in_subquery[RetT](lhs: ColBase | ExprBase, sub: Select[RetT]) -> Expr[bool]:
    return _in_subquery_expr(lhs, sub, negated=False)


def not_in_subquery[RetT](lhs: ColBase | ExprBase, sub: Select[RetT]) -> Expr[bool]:
    return _in_subquery_expr(lhs, sub, negated=True)
