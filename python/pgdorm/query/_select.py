from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Self, assert_never, cast, overload

from pgdorm._pgdorm import RustExpr
from pgdorm.enums import (
    AsofDirection,
    GroupByKind,
    JoinKind,
    LateralJoinKind,
)
from pgdorm.model import (
    UNSET,
    AnyTable,
    ColBase,
    Expr,
    ExprBase,
    PgValue,
    Table,
    TypeTable,
    UnsetType,
    unwrap_table_alias,
)
from pgdorm.query._agg import GroupBySpec
from pgdorm.query._into import resolve_into
from pgdorm.query._joins import (
    CteSource,
    CteTarget,
    FromSource,
    JoinSpec,
    ScalarSource,
    SemiJoinSpec,
)
from pgdorm.query._joins import TableSource as TableSource
from pgdorm.query._lateral import (
    LateralSubquery,
    RowLockMixin,
    build_cte_join,
    build_cti_joins,
    build_lateral_join,
    build_selected_exprs,
    build_semi_join,
    build_table_join,
)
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
from pgdorm.query._temporal_joins import TemporalBy, build_asof_join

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
class Select[RetT](RowLockMixin, ReadQuery[RetT]):
    _source: FromSource
    _projection: Projection = _ALL_TABLE_COLS
    _joins: tuple[JoinSpec, ...] = ()
    _semi_joins: tuple[SemiJoinSpec, ...] = ()
    _group_by: tuple[GroupBySpec, ...] = ()
    _having: Expr[bool] | None = None
    _qualify: Expr[bool] | None = None
    _allow_seq_scan_reason: str | None = None
    _into: type[object] | None = None
    _distinct: tuple[RustExpr, ...] | None = None

    def join(
        self,
        target: AnyTable,
        *,
        kind: JoinKind = JoinKind.INNER,
        via: ColBase | tuple[ColBase, ...] | None = None,
        on: Expr[bool] | None = None,
        require_using: bool = False,
    ) -> Select[RetT]:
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

    def semi_join(
        self,
        target: AnyTable,
        *,
        via: ColBase | tuple[ColBase, ...] | None = None,
        on: Expr[bool] | None = None,
        where: Expr[bool] | None = None,
    ) -> Select[RetT]:
        spec = build_semi_join(
            self._source, self._joins, target, negated=False, via=via, on=on, where=where
        )
        return replace(self, _semi_joins=(*self._semi_joins, spec))

    def anti_join(
        self,
        target: AnyTable,
        *,
        via: ColBase | tuple[ColBase, ...] | None = None,
        on: Expr[bool] | None = None,
        where: Expr[bool] | None = None,
    ) -> Select[RetT]:
        spec = build_semi_join(
            self._source, self._joins, target, negated=True, via=via, on=on, where=where
        )
        return replace(self, _semi_joins=(*self._semi_joins, spec))

    def asof_join(
        self,
        target: AnyTable,
        *,
        on_at: tuple[ColBase | ExprBase, ColBase],
        by: TemporalBy | None = None,
        via: ColBase | tuple[ColBase, ...] | None = None,
        direction: AsofDirection = AsofDirection.BACKWARD,
        tolerance: PgValue | None = None,
        where: Expr[bool] | None = None,
        kind: LateralJoinKind = LateralJoinKind.LEFT,
    ) -> Select[RetT]:
        spec = build_asof_join(
            self._source,
            self._joins,
            target,
            on_at=on_at,
            by=by,
            via=via,
            direction=direction,
            tolerance=tolerance,
            where=where,
            kind=kind,
        )
        return replace(self, _joins=(*self._joins, spec))

    def join_lateral(
        self,
        target: LateralSubquery,
        *,
        kind: LateralJoinKind = LateralJoinKind.LEFT,
        on: Expr[bool] | None = None,
    ) -> Select[RetT]:
        spec = build_lateral_join(target, kind=kind, on=on)
        return replace(self, _joins=(*self._joins, spec))

    @overload
    def join_cte(
        self,
        target: CteTarget,
        left: CteJoinKey,
        right: CteJoinKey,
        *,
        kind: JoinKind = JoinKind.INNER,
    ) -> Select[RetT]: ...

    @overload
    def join_cte(
        self,
        target: CteTarget,
        *,
        on: Sequence[tuple[CteJoinCol, CteJoinCol]],
        kind: JoinKind = JoinKind.INNER,
    ) -> Select[RetT]: ...

    def join_cte(
        self,
        target: CteTarget,
        left: CteJoinKey | None = None,
        right: CteJoinKey | None = None,
        *,
        on: Sequence[tuple[CteJoinCol, CteJoinCol]] | None = None,
        kind: JoinKind = JoinKind.INNER,
    ) -> Select[RetT]:
        """Join a transient `Cte` or recursive `CteRef` on one or more column pairs."""
        spec = build_cte_join(target, left, right, on=on, kind=kind)
        return replace(self, _joins=(*self._joins, spec))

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

    def distinct(self, *on: ColBase | ExprBase) -> Self:
        exprs = tuple(it._rust_col() if isinstance(it, ColBase) else it._rust for it in on)
        return replace(self, _distinct=exprs)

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

    def group_by(self, *items: ColBase | ExprBase | GroupBySpec) -> Select[RetT]:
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

    def having(self, predicate: Expr[bool]) -> Select[RetT]:
        combined = predicate if self._having is None else (self._having & predicate)
        return replace(self, _having=combined)

    def qualify(self, predicate: Expr[bool]) -> Select[RetT]:
        combined = predicate if self._qualify is None else (self._qualify & predicate)
        return replace(self, _qualify=combined)

    def allow_seq_scan(self, *, reason: str) -> Select[RetT]:
        if not reason.strip():
            raise ValueError("allow_seq_scan requires a non-empty reason")
        return replace(self, _allow_seq_scan_reason=reason)


@overload
def select[T: Table](table: type[T]) -> Select[T]: ...
@overload
def select[TT: TypeTable](table: type[TT]) -> Select[TT]: ...
@overload
def select(table: CteTarget) -> Select[ResultRow]: ...
def select(table: AnyTable | CteTarget) -> Select[QueryRow]:
    if isinstance(table, CteTarget):
        return Select(_source=CteSource(name=table.name))
    base_table, table_alias = unwrap_table_alias(table)
    return Select(
        _source=TableSource(table=base_table, alias=table_alias),
        _projection=_ALL_TABLE_COLS,
        _joins=build_cti_joins(base_table),
    )


@overload
def select_expr[T1: PgValue](first: ProjectableExpr[T1], /) -> Select[tuple[T1]]: ...
@overload
def select_expr(first: ExprBase | ColBase, *rest: ExprBase | ColBase) -> Select[ResultRow]: ...
def select_expr(first: ExprBase | ColBase, *rest: ExprBase | ColBase) -> Select[ResultRow]:
    """Build a table-less scalar `SELECT <expr>, ...` query without raw SQL."""
    return Select(_source=_SCALAR_SOURCE, _projection=build_selected_exprs((first, *rest)))
