from collections.abc import Sequence
from dataclasses import dataclass, replace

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
from pgdorm.query._agg import excluded
from pgdorm.query._merge import Merge, ensure_writable
from pgdorm.query._select import (
    Executable,
    LockMode,
    Select,
    UpdateValue,
    _FilterableReturningMixin,
    _ReturningMixin,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class OnConflictDoNothing:
    target: tuple[str, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class OnConflictDoUpdate:
    target: tuple[str, ...]
    sets: tuple[tuple[str, UpdateValue], ...]
    where: Expr[bool] | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class OnConflictDoSelect:
    target: tuple[str, ...]
    lock: LockMode | None = None


type OnConflictSpec = OnConflictDoNothing | OnConflictDoUpdate | OnConflictDoSelect


def _merge_assignments(
    table: type[Table],
    assignments: Sequence[Assign],
    target_map: dict[str, UpdateValue],
) -> None:
    for item in assignments:
        col = item.column
        if table.__pg_columns__.get(col.name) is not col:
            raise QueryBuildError(
                f"Column {col.owner.__name__}.{col.name} does not belong to {table.__name__}"
            )
        if not isinstance(item.value, UnsetType):
            target_map[col.name] = item.value


def _build_on_conflict_do_update(
    table: type[Table],
    target: tuple[ColBase, ...],
    *,
    update_cols: Sequence[ColBase] | None,
    preserve: Sequence[ColBase] | None,
    assignments: Sequence[Assign],
    where: Expr[bool] | None,
    sets: dict[str, UpdateValue | UnsetType],
) -> OnConflictDoUpdate:
    if not target:
        raise QueryBuildError("on_conflict_do_update requires at least one conflict target column")
    target_names = tuple(c.name for c in target)
    merged: dict[str, UpdateValue] = {}
    for col_group in (update_cols, preserve):
        if col_group is not None:
            for c in col_group:
                if c.name not in table.__pg_columns__:
                    raise QueryBuildError(
                        f"Unknown column {c.name!r} in update_cols for {table.__name__}"
                    )
                merged[c.name] = excluded(c)
    _merge_assignments(table, assignments, merged)
    unknown = set(sets) - set(table.__pg_columns__)
    if unknown:
        raise QueryBuildError(
            f"Unknown columns in on_conflict_do_update for {table.__name__}: {sorted(unknown)}"
        )
    for col_name, val in sets.items():
        if not isinstance(val, UnsetType):
            merged[col_name] = val
    for col_name in merged:
        if table.__pg_columns__[col_name].generated is not None:
            raise QueryBuildError(
                f"Cannot UPDATE generated column {col_name!r} in on_conflict_do_update"
            )
    if not merged:
        raise QueryBuildError(
            "on_conflict_do_update requires update_cols=... or at least one column assignment"
        )
    ordered = tuple((name, merged[name]) for name in table.__pg_column_order__ if name in merged)
    return OnConflictDoUpdate(target=target_names, sets=ordered, where=where)


@dataclass(frozen=True, kw_only=True, slots=True)
class Insert[T: Table](_ReturningMixin[T], Executable[T]):
    _instance: T | None = None
    _on_conflict: OnConflictSpec | None = None

    def values(self, instance: T | Create[T]) -> Insert[T]:
        resolved = instance.to_model() if isinstance(instance, Create) else instance
        return replace(self, _instance=resolved)

    def on_conflict_do_nothing(self, *target: ColBase) -> Insert[T]:
        return replace(self, _on_conflict=OnConflictDoNothing(target=tuple(c.name for c in target)))

    def on_conflict_do_update(
        self,
        *target: ColBase,
        update_cols: Sequence[ColBase] | None = None,
        preserve: Sequence[ColBase] | None = None,
        assignments: Sequence[Assign] = (),
        where: Expr[bool] | None = None,
        **sets: UpdateValue | UnsetType,
    ) -> Insert[T]:
        spec = _build_on_conflict_do_update(
            self._table,
            target,
            update_cols=update_cols,
            preserve=preserve,
            assignments=assignments,
            where=where,
            sets=sets,
        )
        return replace(self, _on_conflict=spec)

    def on_conflict_do_select(
        self,
        *target: ColBase,
        for_lock: LockMode | None = None,
    ) -> Insert[T]:
        return replace(
            self,
            _on_conflict=OnConflictDoSelect(target=tuple(c.name for c in target), lock=for_lock),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class InsertMany[T: Table](_ReturningMixin[T], Executable[T]):
    _instances: tuple[T, ...]
    _on_conflict: OnConflictSpec | None = None

    def on_conflict_do_nothing(self, *target: ColBase) -> InsertMany[T]:
        return replace(self, _on_conflict=OnConflictDoNothing(target=tuple(c.name for c in target)))

    def on_conflict_do_update(
        self,
        *target: ColBase,
        update_cols: Sequence[ColBase] | None = None,
        preserve: Sequence[ColBase] | None = None,
        assignments: Sequence[Assign] = (),
        where: Expr[bool] | None = None,
        **sets: UpdateValue | UnsetType,
    ) -> InsertMany[T]:
        spec = _build_on_conflict_do_update(
            self._table,
            target,
            update_cols=update_cols,
            preserve=preserve,
            assignments=assignments,
            where=where,
            sets=sets,
        )
        return replace(self, _on_conflict=spec)

    def on_conflict_do_select(
        self,
        *target: ColBase,
        for_lock: LockMode | None = None,
    ) -> InsertMany[T]:
        return replace(
            self,
            _on_conflict=OnConflictDoSelect(target=tuple(c.name for c in target), lock=for_lock),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class InsertSubtype[T: Table](_ReturningMixin[T], Executable[T]):
    _values: tuple[tuple[str, PgValue | UnsetType], ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class Update[T: Table](_FilterableReturningMixin[T], Executable[T]):
    _sets: tuple[tuple[str, UpdateValue], ...] = ()
    _filter: Expr[bool] | None = None
    _allow_full_table_reason: str | None = None

    def set(self, *assignments: Assign, **values: UpdateValue | UnsetType) -> Update[T]:
        unknown = set(values) - set(self._table.__pg_columns__)
        if unknown:
            raise AttributeError(f"Unknown columns on {self._table.__name__}: {sorted(unknown)}")
        merged = dict(self._sets)
        _merge_assignments(self._table, assignments, merged)
        for col_name, val in values.items():
            if not isinstance(val, UnsetType):
                merged[col_name] = val
        for col_name in merged:
            if self._table.__pg_columns__[col_name].generated is not None:
                raise ValueError(f"Cannot UPDATE generated column {col_name!r}")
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
            raise ValueError(
                f"Cannot apply empty Patch[{self._table.__name__}] with no dirty fields"
            )
        return self.set(**patch.to_values())

    def allow_full_table(self, *, reason: str) -> Update[T]:
        if not reason.strip():
            raise ValueError("allow_full_table requires a non-empty reason")
        return replace(self, _allow_full_table_reason=reason)

    def where(self, predicate: Expr[bool]) -> Update[T]:
        combined = predicate if self._filter is None else (self._filter & predicate)
        return replace(self, _filter=combined)


@dataclass(frozen=True, kw_only=True, slots=True)
class Delete[T: Table](_FilterableReturningMixin[T], Executable[T]):
    _filter: Expr[bool] | None = None
    _allow_full_table_reason: str | None = None

    def allow_full_table(self, *, reason: str) -> Delete[T]:
        if not reason.strip():
            raise ValueError("allow_full_table requires a non-empty reason")
        return replace(self, _allow_full_table_reason=reason)

    def where(self, predicate: Expr[bool]) -> Delete[T]:
        combined = predicate if self._filter is None else (self._filter & predicate)
        return replace(self, _filter=combined)


type DmlStatement[T: Table = Table, S: Table = Table] = (
    Insert[T] | InsertMany[T] | InsertSubtype[T] | Update[T] | Delete[T] | Merge[T, S]
)
type Statement[T: Table = Table, S: Table = Table, RetT = T] = Select[RetT] | DmlStatement[T, S]


def insert[T: Table](table: type[T]) -> Insert[T]:
    ensure_writable(table, "INSERT into")
    return Insert(_table=table)


def insert_subtype[T: Table](table: type[T], **values: PgValue | UnsetType) -> InsertSubtype[T]:
    ensure_writable(table, "INSERT into")
    if not isinstance(table.__pg_inheritance__, CtiSubtypeInfo):
        raise ValueError(f"{table.__name__} is not a joined=True CTI subtype")
    allowed = set(table.__pg_own_columns__)
    unknown = set(values) - allowed
    if unknown:
        raise AttributeError(
            f"Unknown or parent-owned columns for insert_subtype({table.__name__}): "
            f"{sorted(unknown)}"
        )
    return InsertSubtype(_table=table, _values=tuple(values.items()))


def insert_many[T: Table](table: type[T], instances: Sequence[T]) -> InsertMany[T]:
    ensure_writable(table, "INSERT into")
    return InsertMany(_table=table, _instances=tuple(instances))


def update[T: Table](table: type[T]) -> Update[T]:
    ensure_writable(table, "UPDATE")
    return Update(_table=table)


def delete[T: Table](table: type[T]) -> Delete[T]:
    ensure_writable(table, "DELETE from")
    return Delete(_table=table)
