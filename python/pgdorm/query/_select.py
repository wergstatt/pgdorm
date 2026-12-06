from dataclasses import dataclass, replace
from typing import cast, overload

from pgdorm.model import (
    UNSET,
    AnyTable,
    ColBase,
    ExprBase,
    PgValue,
    QueryBuildError,
    Table,
    TypeTable,
    UnsetType,
    unwrap_table_alias,
)
from pgdorm.query._into import resolve_into, resolve_select_except
from pgdorm.query._joins import CteSource, CteTarget, ScalarSource
from pgdorm.query._joins import TableSource as TableSource
from pgdorm.query._lateral import (
    build_cti_joins,
    build_selected_exprs,
)
from pgdorm.query._select_clauses import SelectClausesMixin
from pgdorm.query._select_cols import (
    AllTableCols,
    CteJoinCol,
    CteJoinKey,
    CurrvalRef,
    Executable,
    ProjectableExpr,
    Projection,
    QueryRow,
    ReadQuery,
    ResultRow,
    Returning,
    ReturningExpr,
    ReturningRef,
    ReturningRefBase,
    ReturningTarget,
    RowLockSpec,
    SelectedCols,
    SelectedExprs,
    UnsafeDmlError,
    UpdateValue,
    _FilterableReturningMixin,
    _OrderLimitMixin,
    _ReturningMixin,
    _TaggableMixin,
    _TimeoutMixin,
    _WhereOrderLimitMixin,
    currval,
    ensure_writable,
    merge_action,
    new,
    normalize_returning,
    old,
    quote_ident,
    row_model_fields,
)
from pgdorm.query._unnest import UnnestSource

__all__ = [
    "AllTableCols",
    "CteJoinCol",
    "CteJoinKey",
    "CurrvalRef",
    "Executable",
    "ProjectableExpr",
    "Projection",
    "QueryRow",
    "ReadQuery",
    "ResultRow",
    "Returning",
    "ReturningExpr",
    "ReturningRef",
    "ReturningRefBase",
    "ReturningTarget",
    "RowLockSpec",
    "Select",
    "SelectedCols",
    "SelectedExprs",
    "TableSource",
    "UnsafeDmlError",
    "UpdateValue",
    "_FilterableReturningMixin",
    "_OrderLimitMixin",
    "_ReturningMixin",
    "_TaggableMixin",
    "_TimeoutMixin",
    "_WhereOrderLimitMixin",
    "currval",
    "ensure_writable",
    "merge_action",
    "new",
    "normalize_returning",
    "old",
    "quote_ident",
    "row_model_fields",
    "select",
    "select_expr",
]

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
    ) -> Select[NewRetT]:
        # typing-boundary: dataclasses.replace preserves RetT; retype phantom RetT -> NewRetT
        return cast(
            Select[NewRetT],
            replace(
                self,
                _projection=self._projection if isinstance(projection, UnsetType) else projection,
                _into=self._into if isinstance(into, UnsetType) else into,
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
            return self._retype(projection=SelectedCols(cols=projected, pg_types=pg_types))
        return self._retype(projection=build_selected_exprs(items))

    def select_except(self, *cols: ColBase) -> Select[ResultRow]:
        projected, pg_types = resolve_select_except(self._source, cols)
        return self._retype(projection=SelectedCols(cols=projected, pg_types=pg_types))

    def into[M](self, model: type[M]) -> Select[M]:
        fields = row_model_fields(model)
        if isinstance(self._projection, AllTableCols) and isinstance(self._source, TableSource):
            projected, pg_types, target = resolve_into(
                model, fields, self._source, self._joins, row_model_fields
            )
            return self._retype(
                projection=SelectedCols(cols=projected, pg_types=pg_types),
                into=target,
            )
        return self._retype(into=model)


@overload
def select[T: Table](table: type[T]) -> Select[T]: ...
@overload
def select[TT: TypeTable](table: type[TT]) -> Select[TT]: ...
@overload
def select(table: CteTarget | UnnestSource) -> Select[ResultRow]: ...
def select(table: AnyTable | CteTarget | UnnestSource) -> Select[QueryRow]:
    if isinstance(table, CteTarget):
        return Select(_source=CteSource(name=table.name, target=table))
    if isinstance(table, UnnestSource):
        return Select(_source=table)
    if isinstance(table, ColBase):
        owner = table.owner.__name__
        raise QueryBuildError(
            f"pg.select(...) expects a Table, Cte, or UnnestSource, got column "
            f"{owner}.{table.name}; use pg.select({owner}).columns({owner}.{table.name}) instead"
        )
    if not hasattr(table, "__pg_table__"):
        raise QueryBuildError(
            f"pg.select(...) expects a Table, Cte, or UnnestSource, got {type(table).__name__}"
        )
    base_table, table_alias = unwrap_table_alias(table)
    return Select(
        _source=TableSource(table=base_table, alias=table_alias),
        _projection=_ALL_TABLE_COLS,
        _joins=build_cti_joins(base_table, table_alias),
    )


@overload
def select_expr[T1: PgValue](first: ProjectableExpr[T1], /) -> Select[tuple[T1]]: ...
@overload
def select_expr(first: ExprBase | ColBase, *rest: ExprBase | ColBase) -> Select[ResultRow]: ...
def select_expr(first: ExprBase | ColBase, *rest: ExprBase | ColBase) -> Select[ResultRow]:
    """Build a table-less scalar `SELECT <expr>, ...` query without raw SQL."""
    return Select(_source=_SCALAR_SOURCE, _projection=build_selected_exprs((first, *rest)))
