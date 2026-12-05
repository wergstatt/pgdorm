from collections.abc import Container, Sequence
from dataclasses import dataclass, replace
from typing import Literal, Self, overload

from pgdorm.model import (
    Assign,
    ColBase,
    Create,
    CtiSubtypeInfo,
    Expr,
    Patch,
    PgValue,
    QueryBuildError,
    Table,
    UnsetType,
)
from pgdorm.query._by_name import (
    InsertOverrideValue,
    merge_assignments,
    table_present_cols,
)
from pgdorm.query._by_name_plan import (
    ByNameInsertPlan,
    build_insert_by_name,
    build_insert_many_plan,
    resolve_typed_insert,
    resolve_typed_insert_many,
)
from pgdorm.query._insert_select import (
    InsertFromSelect as InsertFromSelect,
)
from pgdorm.query._insert_select import (
    InsertSourceQuery,
    _OnConflictMixin,
    _refine_on_conflict,
    resolve_insert_select_columns,
)
from pgdorm.query._insert_select import (
    OnConflictDoNothing as OnConflictDoNothing,
)
from pgdorm.query._insert_select import (
    OnConflictDoSelect as OnConflictDoSelect,
)
from pgdorm.query._insert_select import (
    OnConflictDoUpdate as OnConflictDoUpdate,
)
from pgdorm.query._insert_select import (
    OnConflictSpec as OnConflictSpec,
)
from pgdorm.query._joins import CteTarget
from pgdorm.query._select import (
    Executable,
    UpdateValue,
    _FilterableReturningMixin,
    _ReturningMixin,
    ensure_writable,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class Insert[T: Table](_OnConflictMixin[T], Executable[T]):
    _instance: T | None = None
    _supplied_cols: frozenset[str] | None = None

    def _insert_present_cols(self) -> frozenset[str] | None:
        if self._instance is None:
            return None
        if self._supplied_cols is not None:
            return self._supplied_cols
        return table_present_cols(self._table, (self._instance,))

    @overload
    def values(self, instance: T | Create[T], *, by_name: Literal[False] = False) -> Insert[T]: ...

    @overload
    def values(
        self,
        instance: object,
        *,
        by_name: Literal[True],
        exclude: Sequence[ColBase | str] = (),
        **overrides: InsertOverrideValue,
    ) -> Insert[T]: ...

    def values(
        self,
        instance: object,
        *,
        by_name: bool = False,
        exclude: Sequence[ColBase | str] = (),
        **overrides: InsertOverrideValue,
    ) -> Insert[T]:
        supplied: frozenset[str] | None
        if by_name:
            resolved, supplied = build_insert_by_name(
                self._table, instance, exclude=exclude, overrides=overrides
            )
        else:
            if exclude or overrides:
                raise QueryBuildError(
                    "Insert.values(exclude=...) and **overrides require by_name=True"
                )
            resolved, supplied = resolve_typed_insert(self._table, instance)
        present = supplied if supplied is not None else table_present_cols(self._table, (resolved,))
        refined = _refine_on_conflict(self._table, self._on_conflict, present)
        return replace(self, _instance=resolved, _supplied_cols=supplied, _on_conflict=refined)

    def from_select(
        self,
        query: InsertSourceQuery,
        columns: Sequence[ColBase] | None = None,
    ) -> InsertFromSelect[T]:
        if self._instance is not None:
            raise QueryBuildError("Cannot combine Insert.values(...) with Insert.from_select(...)")
        cols = resolve_insert_select_columns(self._table, columns)
        refined = _refine_on_conflict(self._table, self._on_conflict, frozenset(cols))
        return InsertFromSelect(
            _table=self._table,
            _source=query,
            _columns=cols,
            _on_conflict=refined,
            _returning=self._returning,
            _hydrate_table=self._hydrate_table,
            _tag=self._tag,
            _timeout_ms=self._timeout_ms,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class InsertMany[T: Table](_OnConflictMixin[T], Executable[T]):
    _instances: tuple[Table, ...] = ()
    _by_name_plan: ByNameInsertPlan | None = None

    def _insert_present_cols(self) -> frozenset[str] | None:
        if self._by_name_plan is not None:
            return self._by_name_plan.source_cols
        return table_present_cols(self._table, self._instances) if self._instances else None


@dataclass(frozen=True, kw_only=True, slots=True)
class InsertSubtype[T: Table](_ReturningMixin[T], Executable[T]):
    _values: tuple[tuple[str, PgValue | UnsetType], ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class _FilteredDmlMixin[T: Table](_FilterableReturningMixin[T]):
    _filter: Expr[bool] | None = None
    _allow_full_table_reason: str | None = None

    def allow_full_table(self, *, reason: str) -> Self:
        if not reason.strip():
            raise ValueError("allow_full_table requires a non-empty reason")
        return replace(self, _allow_full_table_reason=reason)

    def where(self, predicate: Expr[bool] | None) -> Self:
        if predicate is None:
            return self
        combined = predicate if self._filter is None else (self._filter & predicate)
        return replace(self, _filter=combined)


@dataclass(frozen=True, kw_only=True, slots=True)
class Update[T: Table](_FilteredDmlMixin[T], Executable[T]):
    _sets: tuple[tuple[str, UpdateValue], ...] = ()
    _from_tables: tuple[type[Table] | CteTarget, ...] = ()

    def from_(self, *sources: type[Table] | CteTarget) -> Update[T]:
        if not sources:
            raise QueryBuildError("Update.from_(...) requires at least one source table or CTE")
        return replace(self, _from_tables=(*self._from_tables, *sources))

    def set(self, *assignments: Assign, **values: UpdateValue | UnsetType) -> Update[T]:
        if unknown := sorted(set(values) - set(self._table.__pg_columns__)):
            raise QueryBuildError(f"Unknown columns on {self._table.__name__}: {unknown}")
        merged = dict(self._sets)
        merge_assignments(self._table, assignments, merged)
        for col_name, val in values.items():
            if not isinstance(val, UnsetType):
                merged[col_name] = val
        if gen := [n for n in merged if self._table.__pg_columns__[n].generated is not None]:
            raise QueryBuildError(f"Cannot UPDATE generated column {gen[0]!r}")
        if stamped := [n for n in merged if self._table.__pg_columns__[n].stamp is not None]:
            raise QueryBuildError(
                f"Cannot UPDATE {stamped[0]!r}: pgdorm maintains created_at/updated_at stamps"
            )
        ordered = tuple(
            (name, merged[name]) for name in self._table.__pg_column_order__ if name in merged
        )
        return replace(self, _sets=ordered)

    def patch(self, patch: Patch[T]) -> Update[T]:
        if patch.target is not self._table:
            raise TypeError(
                f"Cannot apply Patch[{patch.target.__name__}] to update({self._table.__name__})"
            )
        if not patch:
            raise QueryBuildError(
                f"Cannot apply empty Patch[{self._table.__name__}] with no dirty fields"
            )
        return self.set(**patch.to_values())


@dataclass(frozen=True, kw_only=True, slots=True)
class Delete[T: Table](_FilteredDmlMixin[T], Executable[T]):
    _using_tables: tuple[type[Table] | CteTarget, ...] = ()

    def using(self, *sources: type[Table] | CteTarget) -> Delete[T]:
        if not sources:
            raise QueryBuildError("Delete.using(...) requires at least one source table or CTE")
        return replace(self, _using_tables=(*self._using_tables, *sources))


def insert[T: Table](table: type[T]) -> Insert[T]:
    ensure_writable(table, "INSERT into")
    return Insert(_table=table)


def insert_subtype[T: Table](table: type[T], **values: PgValue | UnsetType) -> InsertSubtype[T]:
    ensure_writable(table, "INSERT into")
    if not isinstance(table.__pg_inheritance__, CtiSubtypeInfo):
        raise QueryBuildError(f"{table.__name__} is not a joined=True CTI subtype")
    if unknown := sorted(set(values) - set(table.__pg_own_columns__)):
        raise QueryBuildError(
            f"Unknown or parent-owned columns for insert_subtype({table.__name__}): {unknown}"
        )
    return InsertSubtype(_table=table, _values=tuple(values.items()))


def _build_insert_many[T: Table](
    table: type[T], instances: Sequence[object], *, by_name: bool, exclude: Sequence[ColBase | str]
) -> InsertMany[T]:
    ensure_writable(table, "INSERT into")
    if by_name:
        if isinstance(exclude, str):
            raise QueryBuildError("insert_many(exclude=...) expects a sequence, not a bare str")
        rows = tuple(instances)
        plan = build_insert_many_plan(table, rows, exclude=exclude) if rows else None
        return InsertMany(_table=table, _by_name_plan=plan)
    if exclude:
        raise QueryBuildError("insert_many(exclude=...) requires by_name=True")
    return InsertMany(_table=table, _instances=resolve_typed_insert_many(table, instances))


@overload
def insert_many[T: Table](
    table: type[T], instances: Sequence[T], *, by_name: Literal[False] = False
) -> InsertMany[T]: ...


@overload
def insert_many[T: Table](
    table: type[T],
    instances: Sequence[object],
    *,
    by_name: Literal[True],
    exclude: Sequence[ColBase | str] = (),
) -> InsertMany[T]: ...


def insert_many[T: Table](
    table: type[T],
    instances: Sequence[object],
    *,
    by_name: bool = False,
    exclude: Sequence[ColBase | str] = (),
) -> InsertMany[T]:
    return _build_insert_many(table, instances, by_name=by_name, exclude=exclude)


def update[T: Table](table: type[T]) -> Update[T]:
    ensure_writable(table, "UPDATE")
    return Update(_table=table)


def delete[T: Table](table: type[T]) -> Delete[T]:
    ensure_writable(table, "DELETE from")
    return Delete(_table=table)


def touched_stamp_columns(tbl: type[Table], *, skip: Container[str] = ()) -> tuple[str, ...]:
    """`pg.updated_at()` columns an UPDATE of `tbl` re-stamps with `now()`.

    Joined subtypes only touch their own columns; `skip` holds columns a MERGE arm maps itself.
    """
    own = (
        set(tbl.__pg_own_columns__)
        if isinstance(tbl.__pg_inheritance__, CtiSubtypeInfo)
        else set(tbl.__pg_column_order__)
    )
    return tuple(
        n
        for n in tbl.__pg_column_order__
        if n in own and n not in skip and tbl.__pg_columns__[n].stamp == "updated"
    )
