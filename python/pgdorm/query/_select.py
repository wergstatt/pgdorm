from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import NoReturn, Self, assert_never, cast, overload

from pgdorm._pgdorm import RustExpr
from pgdorm.enums import GroupByKind, JoinKind, LateralJoinKind
from pgdorm.model import (
    UNSET,
    AnyTable,
    BoolPredicate,
    ColBase,
    Expr,
    ExprBase,
    NamedExpr,
    PgValue,
    QueryBuildError,
    Table,
    TypeTable,
    UnsetType,
    unwrap_table_alias,
)
from pgdorm.query._funcs import GroupBySpec
from pgdorm.query._include import IncludeOptions, IncludeOrderBy, build_include_spec
from pgdorm.query._into import resolve_projected_into, resolve_select_except, resolve_select_into
from pgdorm.query._joins import (
    CrossJoin,
    CteSource,
    CteTarget,
    FuncSource,
    IncludeSpec,
    JoinSpec,
    OnExprJoin,
    ScalarSource,
    SemiJoinSpec,
    TableSource,
    UnnestSource,
    opt_bool_pred,
)
from pgdorm.query._lateral import (
    LateralSubquery,
    build_cte_join,
    build_lateral_join,
    build_selected_exprs,
    build_semi_join,
    build_table_join,
)
from pgdorm.query._seek import SeekCursorVal, build_seek_predicate
from pgdorm.query._select_cols import (
    AllTableCols,
    CteJoinCol,
    CteJoinKey,
    ProjectableExpr,
    Projection,
    QueryRow,
    ReadQuery,
    ResultRow,
    SelectedCols,
    SelectedExprs,
    _and_preds,
    row_model_fields,
)
from pgdorm.query._temporal_joins import JoinSugarMixin


@dataclass(frozen=True, kw_only=True, slots=True)
class SelectClausesMixin(JoinSugarMixin):
    _semi_joins: tuple[SemiJoinSpec, ...] = ()
    _includes: tuple[IncludeSpec, ...] = ()
    _group_by: tuple[GroupBySpec, ...] = ()
    _having: Expr[bool] | None = None
    _allow_seq_scan_reason: str | None = None
    _distinct: tuple[RustExpr, ...] | None = None
    _offset: int | None = None
    _offset_reason: str | None = None

    def join(
        self,
        target: AnyTable | UnnestSource,
        *,
        kind: JoinKind = JoinKind.INNER,
        via: ColBase | tuple[ColBase, ...] | None = None,
        on: BoolPredicate | None = None,
        require_using: bool = False,
    ) -> Self:
        if isinstance(target, UnnestSource):
            if via is not None or require_using:
                raise QueryBuildError(
                    "Joining an UnnestSource does not support via= or require_using="
                )
            on_expr = opt_bool_pred(on, context="Select.join(on=...)")
            if on_expr is None and kind is not JoinKind.CROSS:
                raise QueryBuildError(
                    "Joining an UnnestSource requires on=<predicate> or kind=JoinKind.CROSS"
                )
            pred = OnExprJoin(expr=on_expr) if on_expr is not None else CrossJoin()
            spec = JoinSpec(kind=kind, target=target, predicate=pred)
            return replace(self, _joins=(*self._joins, spec))
        spec = build_table_join(
            self._source,
            self._joins,
            target,
            kind=kind,
            via=via,
            on=on,
            require_using=require_using,
        )
        return replace(self, _joins=(*self._joins, spec))

    def left_join(
        self,
        target: AnyTable | UnnestSource,
        *,
        via: ColBase | tuple[ColBase, ...] | None = None,
        on: BoolPredicate | None = None,
        require_using: bool = False,
    ) -> Self:
        return self.join(target, kind=JoinKind.LEFT, via=via, on=on, require_using=require_using)

    def _add_semi_join(
        self,
        target: AnyTable,
        *,
        negated: bool,
        via: ColBase | tuple[ColBase, ...] | None,
        on: BoolPredicate | None,
        where: BoolPredicate | None,
    ) -> Self:
        spec = build_semi_join(self._source, self._joins, target, negated=negated, via=via, on=on)
        corr = (
            Expr[bool](spec.predicate._rust.with_origin("semi_join_correlation"))
            if on is None
            else spec.predicate
        )
        where_expr = opt_bool_pred(where, context="Select.semi_join(where=...)")
        pred = corr & where_expr if where_expr is not None else corr
        return replace(self, _semi_joins=(*self._semi_joins, replace(spec, predicate=pred)))

    def semi_join(
        self,
        target: AnyTable,
        *,
        via: ColBase | tuple[ColBase, ...] | None = None,
        on: BoolPredicate | None = None,
        where: BoolPredicate | None = None,
    ) -> Self:
        return self._add_semi_join(target, negated=False, via=via, on=on, where=where)

    def anti_join(
        self,
        target: AnyTable,
        *,
        via: ColBase | tuple[ColBase, ...] | None = None,
        on: BoolPredicate | None = None,
        where: BoolPredicate | None = None,
    ) -> Self:
        return self._add_semi_join(target, negated=True, via=via, on=on, where=where)

    def join_lateral(
        self,
        target: LateralSubquery,
        *,
        kind: LateralJoinKind = LateralJoinKind.LEFT,
        on: BoolPredicate | None = None,
    ) -> Self:
        spec = build_lateral_join(target, kind=kind, on=on)
        return replace(self, _joins=(*self._joins, spec))

    def include(
        self,
        child_table: AnyTable,
        *,
        alias: str | None = None,
        through: type[Table] | None = None,
        on: BoolPredicate | None = None,
        where: BoolPredicate | None = None,
        order_by: IncludeOrderBy = None,
        limit: int | None = None,
    ) -> Self:
        spec = build_include_spec(
            self._source,
            self._joins,
            self._includes,
            child_table,
            IncludeOptions(
                alias=alias,
                through=through,
                on=on,
                where=where,
                order_by=order_by,
                limit=limit,
            ),
        )
        return replace(self, _includes=(*self._includes, spec))

    @overload
    def join_cte(
        self,
        target: CteTarget,
        left: CteJoinKey,
        right: CteJoinKey,
        *,
        kind: JoinKind = JoinKind.INNER,
    ) -> Self: ...

    @overload
    def join_cte(
        self,
        target: CteTarget,
        *,
        on: Sequence[tuple[CteJoinCol, CteJoinCol]],
        kind: JoinKind = JoinKind.INNER,
    ) -> Self: ...

    def join_cte(
        self,
        target: CteTarget,
        left: CteJoinKey | None = None,
        right: CteJoinKey | None = None,
        *,
        on: Sequence[tuple[CteJoinCol, CteJoinCol]] | None = None,
        kind: JoinKind = JoinKind.INNER,
    ) -> Self:
        """Join a transient `Cte` or recursive `CteRef` on one or more column pairs."""
        spec = build_cte_join(target, left, right, on=on, kind=kind)
        return replace(self, _joins=(*self._joins, spec))

    def distinct(self, *on: ColBase | ExprBase) -> Self:
        exprs = tuple(it._rust_col() if isinstance(it, ColBase) else it._rust for it in on)
        return replace(self, _distinct=exprs)

    def group_by(self, *items: ColBase | ExprBase | GroupBySpec) -> Self:
        specs: list[GroupBySpec] = []
        for it in items:
            match it:
                case GroupBySpec():
                    specs.append(it)
                case ColBase():
                    specs.append(GroupBySpec(kind=GroupByKind.EXPR, sets=((it._rust_col(),),)))
                case ExprBase():
                    specs.append(GroupBySpec(kind=GroupByKind.EXPR, sets=((it._rust,),)))
                case _:
                    assert_never(it)
        return replace(self, _group_by=(*self._group_by, *specs))

    def having(self, *predicates: BoolPredicate | None) -> Self:
        nxt = _and_preds(self._having, predicates, context="Select.having(...)")
        return self if nxt is self._having else replace(self, _having=nxt)

    def allow_seq_scan(self, *, reason: str) -> Self:
        if not reason.strip():
            raise QueryBuildError("allow_seq_scan requires a non-empty reason")
        return replace(self, _allow_seq_scan_reason=reason)

    def offset(self, n: int, *, reason: str | None = None) -> Self:
        if isinstance(n, bool) or not isinstance(n, int) or n < 0:
            raise QueryBuildError(f"Select.offset(n) requires a non-negative integer, got {n!r}")
        if reason is not None and not reason.strip():
            raise QueryBuildError("Select.offset(...) requires a non-empty reason when provided")
        return replace(self, _offset=n, _offset_reason=reason)

    def seek_after(self, *cursor_vals: SeekCursorVal) -> Self:
        pred = build_seek_predicate(
            self._source, self._joins, self._order_by, cursor_vals, forward=True
        )
        return self.where(pred)

    def seek_before(self, *cursor_vals: SeekCursorVal) -> Self:
        pred = build_seek_predicate(
            self._source, self._joins, self._order_by, cursor_vals, forward=False
        )
        return self.where(pred)


def select_tables_map(
    source: object, joins: Sequence[JoinSpec], tbl: AnyTable | None
) -> dict[str, AnyTable]:
    by_tbl: dict[str, AnyTable] = {}
    if tbl is not None:
        by_tbl[tbl.__pg_table__] = tbl
        if isinstance(source, TableSource) and source.alias is not None:
            by_tbl[source.alias] = tbl
    for j in joins:
        if isinstance(j.target, TableSource):
            by_tbl[j.target.alias or j.target.table.__pg_table__] = j.target.table
            by_tbl[j.target.table.__pg_table__] = j.target.table
    return by_tbl


def resolve_expr_col_ref(
    by_tbl: dict[str, AnyTable], tbl: AnyTable | None, ref: tuple[str | None, str] | None
) -> ColBase | None:
    if ref is None:
        return None
    ref_tbl = by_tbl.get(ref[0]) if ref[0] is not None else tbl
    return ref_tbl.__pg_columns__.get(ref[1]) if ref_tbl is not None else None


def exprs_projected_col_pairs(
    source: object, joins: Sequence[JoinSpec], tbl: AnyTable | None, proj: SelectedExprs
) -> list[tuple[str | None, ColBase | None]]:
    by_tbl = select_tables_map(source, joins, tbl)
    return [
        (cname, col_desc or resolve_expr_col_ref(by_tbl, tbl, col_ref))
        for (cname, _), col_desc, col_ref in zip(
            proj.meta, proj.col_descs, proj.col_refs, strict=True
        )
    ]


def _extract_projected_items(
    source: TableSource, joins: tuple[JoinSpec, ...], projection: SelectedCols | SelectedExprs
) -> list[tuple[str | None, ColBase | None]]:
    if isinstance(projection, SelectedCols):
        return [
            (cname, col)
            for (_, cname), col in zip(projection.cols, projection.col_descs, strict=True)
        ]
    return exprs_projected_col_pairs(source, joins, source.table, projection)


def _append_include_projection(
    projection: SelectedCols | SelectedExprs,
    appended_cols: tuple[tuple[str, str], ...],
) -> Projection:
    inc_nones = (None,) * len(appended_cols)
    if isinstance(projection, SelectedCols):
        return SelectedCols(
            cols=(*projection.cols, *appended_cols),
            pg_types=(*projection.pg_types, *("jsonb" for _ in appended_cols)),
            col_descs=(*projection.col_descs, *inc_nones),
        )
    inc_exprs = tuple((RustExpr.column(cname, qual), None) for qual, cname in appended_cols)
    inc_meta = tuple((None, "jsonb") for _ in appended_cols)
    inc_raw = tuple(
        Expr(RustExpr.column(cname, qual), pg_type="jsonb") for qual, cname in appended_cols
    )
    return SelectedExprs(
        exprs=(*projection.exprs, *inc_exprs),
        meta=(*projection.meta, *inc_meta),
        subqueries=projection.subqueries,
        raw_items=(*projection.raw_items, *inc_raw),
        col_descs=(*projection.col_descs, *inc_nones),
        col_refs=(*projection.col_refs, *inc_nones),
    )


_ALL_TABLE_COLS = AllTableCols()

_SCALAR_SOURCE = ScalarSource()


@dataclass(frozen=True, kw_only=True, slots=True)
class Select[RetT](SelectClausesMixin, ReadQuery[RetT]):
    _projection: Projection = _ALL_TABLE_COLS
    _into: type[object] | None = None

    def _retype[NewRetT](
        self,
        *,
        projection: Projection | UnsetType = UNSET,
        into: type[object] | UnsetType | None = UNSET,
        includes: tuple[IncludeSpec, ...] | UnsetType = UNSET,
    ) -> Select[NewRetT]:
        # typing-boundary: dataclasses.replace preserves RetT; retype phantom RetT -> NewRetT
        return cast(
            Select[NewRetT],
            replace(
                self,
                _projection=self._projection if isinstance(projection, UnsetType) else projection,
                _into=self._into if isinstance(into, UnsetType) else into,
                _includes=self._includes if isinstance(includes, UnsetType) else includes,
            ),
        )

    @overload
    def columns[T1: PgValue](self, c1: ProjectableExpr[T1], /) -> Select[tuple[T1]]: ...

    @overload
    def columns[T1: PgValue, T2: PgValue](
        self, c1: ProjectableExpr[T1], c2: ProjectableExpr[T2], /
    ) -> Select[tuple[T1, T2]]: ...

    @overload
    def columns[T1: PgValue, T2: PgValue, T3: PgValue](
        self, c1: ProjectableExpr[T1], c2: ProjectableExpr[T2], c3: ProjectableExpr[T3], /
    ) -> Select[tuple[T1, T2, T3]]: ...

    @overload
    def columns[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue](
        self,
        c1: ProjectableExpr[T1],
        c2: ProjectableExpr[T2],
        c3: ProjectableExpr[T3],
        c4: ProjectableExpr[T4],
        /,
    ) -> Select[tuple[T1, T2, T3, T4]]: ...

    @overload
    def columns[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue](
        self,
        c1: ProjectableExpr[T1],
        c2: ProjectableExpr[T2],
        c3: ProjectableExpr[T3],
        c4: ProjectableExpr[T4],
        c5: ProjectableExpr[T5],
        /,
    ) -> Select[tuple[T1, T2, T3, T4, T5]]: ...

    @overload
    def columns[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue, T6: PgValue](
        self,
        c1: ProjectableExpr[T1],
        c2: ProjectableExpr[T2],
        c3: ProjectableExpr[T3],
        c4: ProjectableExpr[T4],
        c5: ProjectableExpr[T5],
        c6: ProjectableExpr[T6],
        /,
    ) -> Select[tuple[T1, T2, T3, T4, T5, T6]]: ...

    @overload
    def columns[
        T1: PgValue,
        T2: PgValue,
        T3: PgValue,
        T4: PgValue,
        T5: PgValue,
        T6: PgValue,
        T7: PgValue,
    ](
        self,
        c1: ProjectableExpr[T1],
        c2: ProjectableExpr[T2],
        c3: ProjectableExpr[T3],
        c4: ProjectableExpr[T4],
        c5: ProjectableExpr[T5],
        c6: ProjectableExpr[T6],
        c7: ProjectableExpr[T7],
        /,
    ) -> Select[tuple[T1, T2, T3, T4, T5, T6, T7]]: ...

    @overload
    def columns[
        T1: PgValue,
        T2: PgValue,
        T3: PgValue,
        T4: PgValue,
        T5: PgValue,
        T6: PgValue,
        T7: PgValue,
        T8: PgValue,
    ](
        self,
        c1: ProjectableExpr[T1],
        c2: ProjectableExpr[T2],
        c3: ProjectableExpr[T3],
        c4: ProjectableExpr[T4],
        c5: ProjectableExpr[T5],
        c6: ProjectableExpr[T6],
        c7: ProjectableExpr[T7],
        c8: ProjectableExpr[T8],
        /,
    ) -> Select[tuple[T1, T2, T3, T4, T5, T6, T7, T8]]: ...

    @overload
    def columns(self, *items: ColBase | ExprBase) -> Select[ResultRow]: ...

    def columns(self, *items: ColBase | ExprBase) -> Select[ResultRow]:
        col_items = [it for it in items if isinstance(it, ColBase)]
        if len(col_items) == len(items):
            projected = tuple((c.qualifier, c.name) for c in col_items)
            pg_types = tuple(c.pg_type for c in col_items)
            return self._retype(
                projection=SelectedCols(
                    cols=projected, pg_types=pg_types, col_descs=tuple(col_items)
                )
            )
        return self._retype(projection=build_selected_exprs(items))

    def select_except(self, *cols: ColBase) -> Select[ResultRow]:
        projected, pg_types, col_descs = resolve_select_except(self._source, cols)
        return self._retype(
            projection=SelectedCols(cols=projected, pg_types=pg_types, col_descs=col_descs)
        )

    def into[M](self, model: type[M]) -> Select[M]:
        fields = row_model_fields(model)
        if isinstance(self._projection, AllTableCols) and isinstance(self._source, TableSource):
            projected, pg_types, col_descs, target, narrowed_includes = resolve_select_into(
                model, fields, self._source, self._joins, self._includes, row_model_fields
            )
            return self._retype(
                projection=SelectedCols(cols=projected, pg_types=pg_types, col_descs=col_descs),
                into=target,
                includes=narrowed_includes,
            )
        if isinstance(self._projection, AllTableCols) and isinstance(self._source, FuncSource):
            projected = tuple((self._source.alias, f) for f in fields)
            return self._retype(
                projection=SelectedCols(
                    cols=projected,
                    pg_types=(None,) * len(fields),
                    col_descs=(None,) * len(fields),
                ),
                into=model,
            )
        if (
            self._includes
            and isinstance(self._source, TableSource)
            and isinstance(self._projection, (SelectedCols, SelectedExprs))
        ):
            projected_items = _extract_projected_items(self._source, self._joins, self._projection)
            appended_cols, target, narrowed_includes = resolve_projected_into(
                model,
                fields,
                self._source,
                self._includes,
                projected_items,
                row_model_fields,
            )
            return self._retype(
                projection=_append_include_projection(self._projection, appended_cols),
                into=target,
                includes=narrowed_includes,
            )
        return self._retype(into=model)


@overload
def select[T: Table](table: type[T]) -> Select[T]: ...


@overload
def select[TT: TypeTable](table: type[TT]) -> Select[TT]: ...


@overload
def select(table: CteTarget | UnnestSource) -> Select[ResultRow]: ...


def _reject_multi_arg_select(first: object, extra: tuple[object, ...]) -> NoReturn:
    if isinstance(first, ColBase) and all(isinstance(arg, ColBase) for arg in extra):
        owner = first.owner.__name__
        cols = ", ".join(
            f"{arg.owner.__name__}.{arg.name}"
            for arg in (first, *extra)
            if isinstance(arg, ColBase)
        )
        raise QueryBuildError(
            f"pg.select(...) takes a single Table, Cte, or UnnestSource; "
            f"to project columns, use pg.select({owner}).columns({cols}) instead"
        )
    raise QueryBuildError(
        "pg.select(...) takes a single Table, Cte, or UnnestSource; "
        "use pg.select(Table).columns(...) to project columns "
        "or pg.select_expr(...) for scalar expressions"
    )


def select(table: AnyTable | CteTarget | UnnestSource, *extra: object) -> Select[QueryRow]:
    if extra:
        _reject_multi_arg_select(table, extra)
    # perf: fast-path tables before @runtime_checkable Protocol isinstance(CteTarget)
    if hasattr(table, "__pg_table__"):
        # typing-boundary: __pg_table__ sentinel narrows to AnyTable without Protocol MRO walk
        base_table, table_alias = unwrap_table_alias(table)  # ty: ignore[invalid-argument-type]
        return Select(
            _source=TableSource(table=base_table, alias=table_alias),
            _projection=_ALL_TABLE_COLS,
        )
    match table:
        case CteTarget():
            return Select(_source=CteSource(name=table.name, target=table))
        case UnnestSource():
            return Select(_source=table)
        case ColBase():
            owner = table.owner.__name__
            raise QueryBuildError(
                f"pg.select(...) expects a Table, Cte, or UnnestSource, got column "
                f"{owner}.{table.name}; use pg.select({owner}).columns({owner}.{table.name})"
            )
        case _:
            raise QueryBuildError(
                f"pg.select(...) expects a Table, Cte, or UnnestSource, got {type(table).__name__}"
            )


@overload
def select_expr[T1: PgValue](first: ProjectableExpr[T1], /) -> Select[tuple[T1]]: ...


@overload
def select_expr(first: ExprBase | ColBase, *rest: ExprBase | ColBase) -> Select[ResultRow]: ...


def select_expr(first: ExprBase | ColBase, *rest: ExprBase | ColBase) -> Select[ResultRow]:
    """Build a table-less scalar `SELECT <expr>, ...` query without raw SQL."""
    return Select(_source=_SCALAR_SOURCE, _projection=build_selected_exprs((first, *rest)))


@dataclass(frozen=True, kw_only=True, slots=True)
class FuncSelect[RetT](Select[RetT]):
    """`SELECT ... FROM func(...) AS alias` query with typed `.col(...)` column handles."""

    @overload
    def col[R: PgValue](self, col_name: str, py_type: type[R]) -> NamedExpr[R]: ...

    @overload
    def col(self, col_name: str, py_type: None = None) -> NamedExpr[PgValue]: ...

    def col[R: PgValue](
        self, col_name: str, _py_type: type[R] | None = None
    ) -> NamedExpr[R] | NamedExpr[PgValue]:
        if not isinstance(col_name, str) or not col_name.strip():
            raise QueryBuildError("select_from_func().col(...) requires a non-empty column name")
        assert isinstance(self._source, FuncSource)
        return NamedExpr(
            RustExpr.column(col_name, self._source.alias),
            col_ref=(self._source.alias, col_name),
        )


def select_from_func(func_expr: ExprBase, *, alias: str = "f") -> FuncSelect[ResultRow]:
    """Build a `SELECT ... FROM func(...) AS alias` query over a set-returning function."""
    if not isinstance(func_expr, ExprBase) or func_expr._func is None:
        raise QueryBuildError("pg.select_from_func(...) requires a pg.func(...) expression")
    if not isinstance(alias, str) or not alias.strip():
        raise QueryBuildError("pg.select_from_func(..., alias=...) requires a non-empty alias")
    return FuncSelect(_source=FuncSource(func_expr=func_expr, alias=alias))
