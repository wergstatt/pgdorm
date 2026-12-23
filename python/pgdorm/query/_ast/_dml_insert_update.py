from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from typing import Literal, Self, overload

from pgdorm.model import (
    UNSET,
    AnyTable,
    Assign,
    BoolPredicate,
    ColBase,
    Create,
    Expr,
    Patch,
    QueryBuildError,
    Table,
    TypeTable,
    UnsetType,
)
from pgdorm.query._ast._insert_select import (
    InsertFromSelect,
    InsertSourceQuery,
    _OnConflictMixin,
    _refine_on_conflict,
    resolve_insert_select_columns,
)
from pgdorm.query._clauses import (
    ByNameInsertPlan,
    CteTarget,
    Executable,
    InsertOverrideValue,
    UnnestSource,
    UpdateValue,
    _and_preds,
    _FilterableReturningMixin,
    build_insert_by_name,
    build_insert_from_kwargs,
    build_insert_many_plan,
    ensure_not_bare_sti_root,
    ensure_writable,
    merge_assignments,
    plan_supplied_cols,
    reject_str_exclude,
    resolve_typed_insert,
    resolve_typed_insert_many,
    table_supplied_cols,
    validate_writable_columns,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class _AllowFullTableMixin[T: Table](_FilterableReturningMixin[T]):
    _allow_full_table_reason: str | None = None

    def allow_full_table(self, *, reason: str) -> Self:
        if not reason.strip():
            raise QueryBuildError("allow_full_table requires a non-empty reason")
        return replace(self, _allow_full_table_reason=reason)


@dataclass(frozen=True, kw_only=True, slots=True)
class Insert[T: Table](_OnConflictMixin[T], Executable[T]):
    _instance: T | None = None
    _supplied_cols: frozenset[str] | None = None

    def _insert_present_cols(self) -> frozenset[str] | None:
        if self._instance is None:
            return None
        if self._supplied_cols is not None:
            return self._supplied_cols
        return table_supplied_cols((self._instance,))

    @overload
    def values(
        self,
        instance: T | Create[T],
        /,
        *,
        by_name: Literal[False] = False,
        **overrides: InsertOverrideValue,
    ) -> Insert[T]: ...

    @overload
    def values(
        self,
        instance: object,
        /,
        *,
        by_name: Literal[True],
        exclude: Sequence[ColBase | str] = (),
        **overrides: InsertOverrideValue,
    ) -> Insert[T]: ...

    @overload
    def values(
        self,
        **overrides: InsertOverrideValue,
    ) -> Insert[T]: ...

    def values(
        self,
        instance: object = UNSET,
        /,
        *,
        by_name: bool = False,
        exclude: Sequence[ColBase | str] = (),
        **overrides: InsertOverrideValue,
    ) -> Insert[T]:
        if self._instance is not None:
            raise QueryBuildError(
                "Insert.values(...) has already been called on this Insert statement"
            )
        if isinstance(instance, list) or (
            isinstance(instance, tuple)
            and not isinstance(getattr(type(instance), "_fields", None), tuple)
        ):
            tname = self._table.__name__
            raise TypeError(
                f"Insert({tname}).values(...) expects a single row, got "
                f"{type(instance).__name__}; use pg.insert_many({tname}, rows) for bulk inserts"
            )
        supplied: frozenset[str] | None
        if isinstance(instance, UnsetType):
            if by_name:
                raise QueryBuildError("Insert.values(by_name=True) requires a source instance")
            if exclude:
                raise QueryBuildError("Insert.values(exclude=...) requires by_name=True")
            resolved, supplied = build_insert_from_kwargs(self._table, overrides)
        elif by_name:
            resolved, supplied = build_insert_by_name(
                self._table, instance, exclude=exclude, overrides=overrides
            )
        else:
            if exclude:
                raise QueryBuildError("Insert.values(exclude=...) requires by_name=True")
            resolved, supplied = resolve_typed_insert(self._table, instance, overrides=overrides)
        ensure_not_bare_sti_root(resolved)
        present = supplied if supplied is not None else table_supplied_cols((resolved,))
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
        return self._copy_tags(
            InsertFromSelect(
                _table=self._table,
                _source=query,
                _columns=cols,
                _on_conflict=refined,
                _returning=self._returning,
                _hydrate_table=self._hydrate_table,
            )
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class InsertMany[T: Table](_OnConflictMixin[T], Executable[T]):
    _instances: tuple[Table, ...] = ()
    _by_name_plan: ByNameInsertPlan | None = None

    def _insert_present_cols(self) -> frozenset[str] | None:
        if self._by_name_plan is not None:
            return plan_supplied_cols(self._by_name_plan.source, self._by_name_plan.source_cols)
        return table_supplied_cols(self._instances) if self._instances else None


@dataclass(frozen=True, kw_only=True, slots=True)
class _FilteredDmlMixin[T: Table](_AllowFullTableMixin[T]):
    _filter: Expr[bool] | None = None

    def where(self, *predicates: BoolPredicate | None) -> Self:
        nxt = _and_preds(self._filter, predicates, context=f"{type(self).__name__}.where(...)")
        return self if nxt is self._filter else replace(self, _filter=nxt)


def _validate_dml_sources(
    sources: tuple[AnyTable | CteTarget | UnnestSource, ...], method: str
) -> None:
    if not sources:
        raise QueryBuildError(f"{method} requires at least one source table, CTE, or unnest source")
    for src in sources:
        if isinstance(src, (CteTarget, UnnestSource)):
            continue
        base: object = getattr(src, "__pg_alias_target__", src)
        if not (
            isinstance(base, type)
            and issubclass(base, (Table, TypeTable))
            and base not in (Table, TypeTable)
            and not getattr(base, "__pg_abstract__", False)
        ):
            raise QueryBuildError(
                f"{method} expects a concrete Table/TypeTable, CTE, or UnnestSource, "
                f"got {type(src).__name__}"
            )


@dataclass(frozen=True, kw_only=True, slots=True)
class Update[T: Table](_FilteredDmlMixin[T], Executable[T]):
    _sets: tuple[tuple[str, UpdateValue], ...] = ()
    _from_tables: tuple[AnyTable | CteTarget | UnnestSource, ...] = ()
    _origin: Literal["shortcut_update_by_pk", "optimistic_lock_update"] | None = None

    def from_(self, *sources: AnyTable | CteTarget | UnnestSource) -> Update[T]:
        _validate_dml_sources(sources, "Update.from_(...)")
        return replace(self, _from_tables=(*self._from_tables, *sources))

    def set(self, *assignments: Assign[T], **values: UpdateValue | UnsetType) -> Update[T]:
        for item in assignments:
            if isinstance(item, Patch):
                raise QueryBuildError("Pass pg.Patch[T] to `.patch(body)` instead of `.set(...)`")
            if not isinstance(item, Assign):
                raise QueryBuildError(
                    "Update.set(...) positional arguments must be Col.to(value) assignments, "
                    f"got {type(item).__name__}"
                )
        if unknown := sorted(set(values) - set(self._table.__pg_columns__)):
            raise QueryBuildError(f"Unknown columns on {self._table.__name__}: {unknown}")
        merged = dict(self._sets)
        merge_assignments(self._table, assignments, merged)
        merged.update(
            {col_name: val for col_name, val in values.items() if not isinstance(val, UnsetType)}
        )
        validate_writable_columns(self._table, merged, "Update.set", allow_updated_stamp=False)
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
        return self.set(**patch.to_dict())


@overload
def insert[T: Table](target: type[T]) -> Insert[T]: ...


@overload
def insert[T: Table](target: T | Create[T]) -> Insert[T]: ...


def insert[T: Table](target: type[T] | T | Create[T]) -> Insert[T]:
    if isinstance(target, Create):
        tbl: type[T] = target.target
        ensure_writable(tbl, "INSERT into")
        return Insert(_table=tbl).values(target)
    if isinstance(target, Table):
        tbl = type(target)
        ensure_writable(tbl, "INSERT into")
        return Insert(_table=tbl).values(target)
    ensure_writable(target, "INSERT into")
    return Insert(_table=target)


def _build_insert_many[T: Table](
    table: type[T], instances: Sequence[object], *, by_name: bool, exclude: Sequence[ColBase | str]
) -> InsertMany[T]:
    ensure_writable(table, "INSERT into")
    if by_name:
        reject_str_exclude(exclude, "insert_many")
        rows = tuple(instances)
        plan = build_insert_many_plan(table, rows, exclude=exclude) if rows else None
        return InsertMany(_table=table, _by_name_plan=plan)
    if exclude:
        raise QueryBuildError("insert_many(exclude=...) requires by_name=True")
    typed_rows = resolve_typed_insert_many(table, instances)
    for row in typed_rows:
        ensure_not_bare_sti_root(row)
    return InsertMany(_table=table, _instances=typed_rows)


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


@overload
def update[T: Table](target: type[T]) -> Update[T]: ...


@overload
def update[T: Table](target: Patch[T]) -> Update[T]: ...


def update[T: Table](target: type[T] | Patch[T]) -> Update[T]:
    if isinstance(target, Patch):
        tbl: type[T] = target.target
        ensure_writable(tbl, "UPDATE")
        return Update(_table=tbl).patch(target)
    ensure_writable(target, "UPDATE")
    return Update(_table=target)


def touched_stamp_columns(tbl: type[Table], *, skip: Collection[str] = ()) -> tuple[str, ...]:
    """`pg.updated_at()` columns an UPDATE of `tbl` re-stamps with `now()`."""
    out: list[str] = []
    for n in tbl.__pg_column_order__:
        col = tbl.__pg_columns__[n]
        if col.stamp != "updated" or n in skip:
            continue
        if col.stamp_ignore and skip and all(k in col.stamp_ignore for k in skip):
            continue
        out.append(n)
    return tuple(out)
