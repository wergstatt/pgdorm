from dataclasses import dataclass, replace
from typing import NoReturn, TypeVar, cast, overload

from pgdorm._pgdorm import RustExpr
from pgdorm.enums import SetOpKind
from pgdorm.model import (
    UNSET,
    AnyTable,
    ColBase,
    ExprBase,
    NamedExpr,
    PgValue,
    QueryBuildError,
    Table,
    TypeTable,
    UnsetType,
    unwrap_table_alias,
)
from pgdorm.query._ast._select_clauses import (
    SelectClausesMixin,
    _append_include_projection,
    _extract_projected_items,
)
from pgdorm.query._clauses import (
    AllTableCols,
    CteSource,
    CteTarget,
    FuncSource,
    IncludeSpec,
    ProjectableExpr,
    Projection,
    QueryRow,
    ReadQuery,
    ResultRow,
    ScalarSource,
    SelectedCols,
    SelectedExprs,
    TableSource,
    UnnestSource,
    _OrderLimitMixin,
    build_selected_exprs,
    resolve_projected_into,
    resolve_select_except,
    resolve_select_into,
    row_model_fields,
    validate_projected_outer_nullability,
)

_ALL_TABLE_COLS = AllTableCols()

_SCALAR_SOURCE = ScalarSource()


_RetT_co = TypeVar("_RetT_co", covariant=True)


class _SetOpChainMixin:
    __slots__ = ()

    def union[R](self: Select[R] | SetOp[R], other: Select[R] | SetOp[R]) -> SetOp[R]:
        return SetOp(_op=SetOpKind.UNION, _left=self, _right=other)

    def union_all[R](self: Select[R] | SetOp[R], other: Select[R] | SetOp[R]) -> SetOp[R]:
        return SetOp(_op=SetOpKind.UNION_ALL, _left=self, _right=other)

    def intersect[R](self: Select[R] | SetOp[R], other: Select[R] | SetOp[R]) -> SetOp[R]:
        return SetOp(_op=SetOpKind.INTERSECT, _left=self, _right=other)

    def intersect_all[R](self: Select[R] | SetOp[R], other: Select[R] | SetOp[R]) -> SetOp[R]:
        return SetOp(_op=SetOpKind.INTERSECT_ALL, _left=self, _right=other)

    def except_[R](self: Select[R] | SetOp[R], other: Select[R] | SetOp[R]) -> SetOp[R]:
        return SetOp(_op=SetOpKind.EXCEPT, _left=self, _right=other)

    def except_all[R](self: Select[R] | SetOp[R], other: Select[R] | SetOp[R]) -> SetOp[R]:
        return SetOp(_op=SetOpKind.EXCEPT_ALL, _left=self, _right=other)


@dataclass(frozen=True, kw_only=True, slots=True)
class Select(SelectClausesMixin, _SetOpChainMixin, ReadQuery[_RetT_co]):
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
            validate_projected_outer_nullability(model, self._source, self._joins, self._projection)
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
        if (
            self._joins
            and isinstance(self._source, TableSource)
            and isinstance(self._projection, (SelectedCols, SelectedExprs))
        ):
            validate_projected_outer_nullability(model, self._source, self._joins, self._projection)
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
class FuncSelect(Select[_RetT_co]):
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


@dataclass(frozen=True, kw_only=True, slots=True)
class SetOpBase(_OrderLimitMixin):
    _op: SetOpKind
    _left: Select[object] | SetOpBase
    _right: Select[object] | SetOpBase
    _into: type[object] | None = None


def set_op_has_row_lock(arm: Select[object] | SetOpBase) -> bool:
    """Return True if any arm in a SetOp tree carries a row-level lock (`FOR UPDATE/SHARE`)."""
    if isinstance(arm, SetOpBase):
        return set_op_has_row_lock(arm._left) or set_op_has_row_lock(arm._right)
    return arm._for_lock is not None


@dataclass(frozen=True, kw_only=True, slots=True)
class SetOp[RetT = ResultRow](SetOpBase, _SetOpChainMixin, ReadQuery[RetT]):
    def into[M](self, model: type[M]) -> SetOp[M]:
        row_model_fields(model)
        base: SetOp[M] = SetOp(_op=self._op, _left=self._left, _right=self._right, _into=model)
        return self._copy_order_limit(base)


def union[RetT](left: Select[RetT] | SetOp[RetT], right: Select[RetT] | SetOp[RetT]) -> SetOp[RetT]:
    return SetOp(_op=SetOpKind.UNION, _left=left, _right=right)


def union_all[RetT](
    left: Select[RetT] | SetOp[RetT], right: Select[RetT] | SetOp[RetT]
) -> SetOp[RetT]:
    return SetOp(_op=SetOpKind.UNION_ALL, _left=left, _right=right)


def intersect[RetT](
    left: Select[RetT] | SetOp[RetT], right: Select[RetT] | SetOp[RetT]
) -> SetOp[RetT]:
    return SetOp(_op=SetOpKind.INTERSECT, _left=left, _right=right)


def intersect_all[RetT](
    left: Select[RetT] | SetOp[RetT], right: Select[RetT] | SetOp[RetT]
) -> SetOp[RetT]:
    return SetOp(_op=SetOpKind.INTERSECT_ALL, _left=left, _right=right)


def except_[RetT](
    left: Select[RetT] | SetOp[RetT], right: Select[RetT] | SetOp[RetT]
) -> SetOp[RetT]:
    return SetOp(_op=SetOpKind.EXCEPT, _left=left, _right=right)


def except_all[RetT](
    left: Select[RetT] | SetOp[RetT], right: Select[RetT] | SetOp[RetT]
) -> SetOp[RetT]:
    return SetOp(_op=SetOpKind.EXCEPT_ALL, _left=left, _right=right)
