from collections.abc import Sequence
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
    apply_explicit_conflict_sets,
    auto_conflict_sets,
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
from pgdorm.query._select import (
    Executable,
    LockMode,
    UpdateValue,
    _FilterableReturningMixin,
    _ReturningMixin,
    ensure_writable,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class OnConflictDoNothing:
    target: tuple[str, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class OnConflictDoUpdate:
    target: tuple[str, ...]
    sets: tuple[tuple[str, UpdateValue], ...]
    where: Expr[bool] | None = None
    auto_cols: frozenset[str] = frozenset()


@dataclass(frozen=True, kw_only=True, slots=True)
class OnConflictDoSelect:
    target: tuple[str, ...]
    lock: LockMode | None = None


type OnConflictSpec = OnConflictDoNothing | OnConflictDoUpdate | OnConflictDoSelect


def _build_on_conflict_do_update(
    table: type[Table],
    target: tuple[ColBase, ...],
    *,
    by_name: bool,
    exclude: Sequence[ColBase | str],
    present_cols: frozenset[str] | None,
    update_cols: Sequence[ColBase] | None,
    preserve: Sequence[ColBase] | None,
    assignments: Sequence[Assign],
    where: Expr[bool] | None,
    sets: dict[str, UpdateValue | UnsetType],
) -> OnConflictDoUpdate:
    if not target:
        raise QueryBuildError("on_conflict_do_update requires at least one conflict target column")
    for c in target:
        if table.__pg_columns__.get(c.name) is not c:
            raise QueryBuildError(
                f"Conflict target {c.owner.__name__}.{c.name} does not belong to {table.__name__}"
            )
    if not by_name and exclude:
        raise QueryBuildError("on_conflict_do_update(exclude=...) requires by_name=True")
    target_names = tuple(c.name for c in target)
    merged = auto_conflict_sets(table, target_names, exclude, present_cols) if by_name else {}
    auto_cols = set(merged) - apply_explicit_conflict_sets(
        table,
        merged,
        update_cols=update_cols,
        preserve=preserve,
        assignments=assignments,
        sets=sets,
    )
    if gen := [n for n in merged if table.__pg_columns__[n].generated is not None]:
        raise QueryBuildError(f"Cannot UPDATE generated column {gen[0]!r} in on_conflict_do_update")
    if not merged:
        raise QueryBuildError(
            "on_conflict_do_update requires update_cols=... or at least one column assignment"
        )
    ordered = tuple((name, merged[name]) for name in table.__pg_column_order__ if name in merged)
    return OnConflictDoUpdate(
        target=target_names, sets=ordered, where=where, auto_cols=frozenset(auto_cols)
    )


def _refine_on_conflict(
    table: type[Table], spec: OnConflictSpec | None, present_cols: frozenset[str]
) -> OnConflictSpec | None:
    if not isinstance(spec, OnConflictDoUpdate) or not spec.auto_cols:
        return spec
    kept = tuple((k, v) for k, v in spec.sets if k not in spec.auto_cols or k in present_cols)
    if not kept:
        raise QueryBuildError(
            f"on_conflict_do_update(by_name=True) on {table.__name__} matched 0 columns"
        )
    return replace(spec, sets=kept, auto_cols=spec.auto_cols & present_cols)


@dataclass(frozen=True, kw_only=True, slots=True)
class _OnConflictMixin[T: Table](_ReturningMixin[T]):
    _on_conflict: OnConflictSpec | None = None

    def _insert_present_cols(self) -> frozenset[str] | None:
        return None  # pragma: no cover

    def on_conflict_do_nothing(self, *target: ColBase) -> Self:
        return replace(self, _on_conflict=OnConflictDoNothing(target=tuple(c.name for c in target)))

    def on_conflict_do_update(
        self,
        *target: ColBase,
        by_name: bool = False,
        exclude: Sequence[ColBase | str] = (),
        update_cols: Sequence[ColBase] | None = None,
        preserve: Sequence[ColBase] | None = None,
        assignments: Sequence[Assign] = (),
        where: Expr[bool] | None = None,
        **sets: UpdateValue | UnsetType,
    ) -> Self:
        spec = _build_on_conflict_do_update(
            self._table,
            target,
            by_name=by_name,
            exclude=exclude,
            present_cols=self._insert_present_cols(),
            update_cols=update_cols,
            preserve=preserve,
            assignments=assignments,
            where=where,
            sets=sets,
        )
        return replace(self, _on_conflict=spec)

    def on_conflict_do_select(self, *target: ColBase, for_lock: LockMode | None = None) -> Self:
        spec = OnConflictDoSelect(target=tuple(c.name for c in target), lock=for_lock)
        return replace(self, _on_conflict=spec)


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

    def where(self, predicate: Expr[bool]) -> Self:
        combined = predicate if self._filter is None else (self._filter & predicate)
        return replace(self, _filter=combined)


@dataclass(frozen=True, kw_only=True, slots=True)
class Update[T: Table](_FilteredDmlMixin[T], Executable[T]):
    _sets: tuple[tuple[str, UpdateValue], ...] = ()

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
    pass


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
