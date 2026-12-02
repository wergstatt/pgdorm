from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Self, assert_never, cast, overload

from pgdorm._pgdorm import RustExpr
from pgdorm.model import (
    UNSET,
    ColBase,
    CtiSubtypeInfo,
    Expr,
    ExprBase,
    PgValue,
    Table,
    UnsetType,
    unwrap_table_alias,
)
from pgdorm.query._agg import GroupBySpec, RowLockWait
from pgdorm.query._into import resolve_into
from pgdorm.query._joins import (
    CteSource,
    CteTarget,
    FromSource,
    JoinKind,
    JoinSpec,
    OnJoin,
    ScalarSource,
    UsingJoin,
    resolve_join,
)
from pgdorm.query._joins import TableSource as TableSource
from pgdorm.query._select_cols import (
    AllTableCols as AllTableCols,
)
from pgdorm.query._select_cols import (
    CteJoinCol as CteJoinCol,
)
from pgdorm.query._select_cols import (
    CteJoinKey as CteJoinKey,
)
from pgdorm.query._select_cols import (
    CurrvalRef as CurrvalRef,
)
from pgdorm.query._select_cols import (
    Executable as Executable,
)
from pgdorm.query._select_cols import (
    LockMode as LockMode,
)
from pgdorm.query._select_cols import (
    ProjectableExpr as ProjectableExpr,
)
from pgdorm.query._select_cols import (
    Projection as Projection,
)
from pgdorm.query._select_cols import (
    QueryRow as QueryRow,
)
from pgdorm.query._select_cols import (
    ReadQuery as ReadQuery,
)
from pgdorm.query._select_cols import (
    ResultRow as ResultRow,
)
from pgdorm.query._select_cols import (
    Returning as Returning,
)
from pgdorm.query._select_cols import (
    ReturningExpr as ReturningExpr,
)
from pgdorm.query._select_cols import (
    ReturningRef as ReturningRef,
)
from pgdorm.query._select_cols import (
    ReturningRefBase as ReturningRefBase,
)
from pgdorm.query._select_cols import (
    ReturningTarget as ReturningTarget,
)
from pgdorm.query._select_cols import (
    RowLockSpec as RowLockSpec,
)
from pgdorm.query._select_cols import (
    SelectedCols as SelectedCols,
)
from pgdorm.query._select_cols import (
    SelectedExprs as SelectedExprs,
)
from pgdorm.query._select_cols import (
    UnsafeDmlError as UnsafeDmlError,
)
from pgdorm.query._select_cols import (
    UpdateValue as UpdateValue,
)
from pgdorm.query._select_cols import (
    _FilterableReturningMixin as _FilterableReturningMixin,
)
from pgdorm.query._select_cols import (
    _OrderLimitMixin as _OrderLimitMixin,
)
from pgdorm.query._select_cols import (
    _ReturningMixin as _ReturningMixin,
)
from pgdorm.query._select_cols import (
    _TaggableMixin as _TaggableMixin,
)
from pgdorm.query._select_cols import (
    _TimeoutMixin as _TimeoutMixin,
)
from pgdorm.query._select_cols import (
    _WhereOrderLimitMixin as _WhereOrderLimitMixin,
)
from pgdorm.query._select_cols import (
    currval as currval,
)
from pgdorm.query._select_cols import (
    ensure_writable as ensure_writable,
)
from pgdorm.query._select_cols import (
    merge_action as merge_action,
)
from pgdorm.query._select_cols import (
    new as new,
)
from pgdorm.query._select_cols import (
    normalize_cte_join_pairs,
)
from pgdorm.query._select_cols import (
    normalize_returning as normalize_returning,
)
from pgdorm.query._select_cols import (
    old as old,
)
from pgdorm.query._select_cols import (
    quote_ident as quote_ident,
)
from pgdorm.query._select_cols import (
    row_model_fields as row_model_fields,
)

_ALL_TABLE_COLS = AllTableCols()
_SCALAR_SOURCE = ScalarSource()


def _build_selected_exprs(items: Sequence[ColBase | ExprBase]) -> SelectedExprs:
    exprs: list[tuple[RustExpr, str | None]] = []
    meta: list[tuple[str | None, str | None]] = []
    for it in items:
        if isinstance(it, ColBase):
            exprs.append((it._rust_col(), None))
            meta.append((it.name, it.pg_type))
        else:
            exprs.append((it._rust, it._alias))
            col_name = it._alias or (it._col_ref[1] if it._col_ref is not None else None)
            meta.append((col_name, it._pg_type))
    return SelectedExprs(exprs=tuple(exprs), meta=tuple(meta))


@dataclass(frozen=True, kw_only=True, slots=True)
class Select[RetT](_WhereOrderLimitMixin, ReadQuery[RetT]):
    _source: FromSource
    _projection: Projection = _ALL_TABLE_COLS
    _joins: tuple[JoinSpec, ...] = ()
    _group_by: tuple[GroupBySpec, ...] = ()
    _having: Expr[bool] | None = None
    _qualify: Expr[bool] | None = None
    _for_lock: RowLockSpec | None = None
    _allow_seq_scan_reason: str | None = None
    _into: type[object] | None = None
    _distinct: tuple[RustExpr, ...] | None = None

    def join(
        self,
        target: type[Table],
        *,
        kind: JoinKind = "inner",
        via: ColBase | tuple[ColBase, ...] | None = None,
        require_using: bool = False,
    ) -> Select[RetT]:
        if getattr(target, "__pg_is_cte__", False):
            raise TypeError(
                "Select.join(...) only joins schema Tables along declared foreign keys; "
                "use .join_cte(cte, left_col, right_col) for CTE targets."
            )
        if not isinstance(self._source, TableSource):
            raise TypeError("Cannot join a Table onto a table-less or CTE-rooted Select")
        root_tbl = (
            self._source.table
            if self._source.alias is None
            else self._source.table.alias(self._source.alias)
        )
        existing = (
            root_tbl,
            *(
                j.target.table if j.target.alias is None else j.target.table.alias(j.target.alias)
                for j in self._joins
                if isinstance(j.target, TableSource)
            ),
        )
        spec = resolve_join(existing, target, kind=kind, via=via, require_using=require_using)
        return replace(self, _joins=(*self._joins, spec))

    @overload
    def join_cte(
        self,
        target: CteTarget,
        left: CteJoinKey,
        right: CteJoinKey,
        *,
        kind: JoinKind = "inner",
    ) -> Select[RetT]: ...

    @overload
    def join_cte(
        self,
        target: CteTarget,
        *,
        on: Sequence[tuple[CteJoinCol, CteJoinCol]],
        kind: JoinKind = "inner",
    ) -> Select[RetT]: ...

    def join_cte(
        self,
        target: CteTarget,
        left: CteJoinKey | None = None,
        right: CteJoinKey | None = None,
        *,
        on: Sequence[tuple[CteJoinCol, CteJoinCol]] | None = None,
        kind: JoinKind = "inner",
    ) -> Select[RetT]:
        """Join a transient `Cte` or recursive `CteRef` on one or more column pairs."""
        if not getattr(target, "__pg_is_cte__", False):
            raise TypeError(
                "Select.join_cte(...) only accepts a Cte or CteRef target; "
                "use .join(Table) for foreign-key table joins."
            )
        pairs = normalize_cte_join_pairs(target, left, right, on)
        spec = JoinSpec(
            kind=kind, target=CteSource(name=target.name), predicate=OnJoin(pairs=pairs)
        )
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
        return self._retype(projection=_build_selected_exprs(items))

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
                    specs.append(GroupBySpec(kind="expr", sets=((it._rust_col(),),)))
                case ExprBase():
                    specs.append(GroupBySpec(kind="expr", sets=((it._rust,),)))
                case _:
                    assert_never(it)
        return replace(self, _group_by=(*self._group_by, *specs))

    def having(self, predicate: Expr[bool]) -> Select[RetT]:
        combined = predicate if self._having is None else (self._having & predicate)
        return replace(self, _having=combined)

    def qualify(self, predicate: Expr[bool]) -> Select[RetT]:
        combined = predicate if self._qualify is None else (self._qualify & predicate)
        return replace(self, _qualify=combined)

    def _with_lock(
        self,
        mode: LockMode,
        *,
        of: Sequence[type[Table]] = (),
        nowait: bool = False,
        skip_locked: bool = False,
    ) -> Select[RetT]:
        if nowait and skip_locked:
            raise ValueError("Cannot combine nowait=True and skip_locked=True")
        wait: RowLockWait = "nowait" if nowait else ("skip_locked" if skip_locked else "wait")
        of_names = tuple(getattr(t, "__pg_alias__", None) or t.__pg_table__ for t in of)
        return replace(self, _for_lock=RowLockSpec(mode=mode, of_tables=of_names, wait=wait))

    def for_update(
        self, *, of: Sequence[type[Table]] = (), nowait: bool = False, skip_locked: bool = False
    ) -> Select[RetT]:
        return self._with_lock("update", of=of, nowait=nowait, skip_locked=skip_locked)

    def for_no_key_update(
        self, *, of: Sequence[type[Table]] = (), nowait: bool = False, skip_locked: bool = False
    ) -> Select[RetT]:
        return self._with_lock("no_key_update", of=of, nowait=nowait, skip_locked=skip_locked)

    def for_share(
        self, *, of: Sequence[type[Table]] = (), nowait: bool = False, skip_locked: bool = False
    ) -> Select[RetT]:
        return self._with_lock("share", of=of, nowait=nowait, skip_locked=skip_locked)

    def for_key_share(
        self, *, of: Sequence[type[Table]] = (), nowait: bool = False, skip_locked: bool = False
    ) -> Select[RetT]:
        return self._with_lock("key_share", of=of, nowait=nowait, skip_locked=skip_locked)

    def allow_seq_scan(self, *, reason: str) -> Select[RetT]:
        if not reason.strip():
            raise ValueError("allow_seq_scan requires a non-empty reason")
        return replace(self, _allow_seq_scan_reason=reason)


@overload
def select[T: Table](table: type[T]) -> Select[T]: ...


@overload
def select(table: CteTarget) -> Select[ResultRow]: ...


def select(table: type[Table] | CteTarget) -> Select[QueryRow]:
    if isinstance(table, CteTarget):
        return Select(_source=CteSource(name=table.name))
    base_table, table_alias = unwrap_table_alias(table)
    joins: list[JoinSpec] = []
    cur: type[Table] = base_table
    while isinstance(cur.__pg_inheritance__, CtiSubtypeInfo):
        cti_info = cur.__pg_inheritance__
        joins.append(
            JoinSpec(
                kind="inner",
                target=TableSource(table=cti_info.parent),
                predicate=UsingJoin(cols=(cti_info.pk_name,)),
            )
        )
        cur = cti_info.parent
    return Select(
        _source=TableSource(table=base_table, alias=table_alias),
        _projection=_ALL_TABLE_COLS,
        _joins=tuple(joins),
    )


@overload
def select_expr[T1: PgValue](first: ProjectableExpr[T1], /) -> Select[tuple[T1]]: ...


@overload
def select_expr(first: ExprBase | ColBase, *rest: ExprBase | ColBase) -> Select[ResultRow]: ...


def select_expr(first: ExprBase | ColBase, *rest: ExprBase | ColBase) -> Select[ResultRow]:
    """Build a table-less scalar `SELECT <expr>, ...` query without raw SQL."""
    return Select(_source=_SCALAR_SOURCE, _projection=_build_selected_exprs((first, *rest)))
