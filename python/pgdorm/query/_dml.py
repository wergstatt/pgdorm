from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import cast, overload

from pgdorm.model import (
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
    ResultRow,
    ReturningExpr,
    ReturningRefBase,
    ReturningTarget,
    Select,
    UpdateValue,
    _FilterableMixin,
    _TimeoutMixin,
    normalize_returning,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class OnConflictDoNothing:
    target: tuple[str, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class OnConflictDoUpdate:
    target: tuple[str, ...]
    sets: tuple[tuple[str, UpdateValue], ...]
    where: Expr | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class OnConflictDoSelect:
    target: tuple[str, ...]
    lock: LockMode | None = None


type OnConflictSpec = OnConflictDoNothing | OnConflictDoUpdate | OnConflictDoSelect


def _build_on_conflict_do_update(
    table: type[Table],
    target: tuple[ColBase, ...],
    *,
    update_cols: Sequence[ColBase] | None,
    where: Expr | None,
    sets: dict[str, UpdateValue | UnsetType],
) -> OnConflictDoUpdate:
    if not target:
        raise QueryBuildError("on_conflict_do_update requires at least one conflict target column")
    target_names = tuple(c.name for c in target)
    merged: dict[str, UpdateValue] = {}
    if update_cols is not None:
        for c in update_cols:
            if c.name not in table.__pg_columns__:
                raise QueryBuildError(
                    f"Unknown column {c.name!r} in update_cols for {table.__name__}"
                )
            merged[c.name] = excluded(c)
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
class Insert[T: Table, RetT](_TimeoutMixin, Executable[RetT]):
    _table: type[T]
    _instance: T | None = None
    _on_conflict: OnConflictSpec | None = None
    _returning: tuple[ReturningRefBase, ...] = ()
    _hydrate_table: bool = False
    _tag: str | None = None

    def values(self, instance: T | Create[T]) -> Insert[T, RetT]:
        resolved = instance.to_model() if isinstance(instance, Create) else instance
        return replace(self, _instance=resolved)

    def on_conflict_do_nothing(self, *target: ColBase) -> Insert[T, RetT]:
        return replace(self, _on_conflict=OnConflictDoNothing(target=tuple(c.name for c in target)))

    def on_conflict_do_update(
        self,
        *target: ColBase,
        update_cols: Sequence[ColBase] | None = None,
        where: Expr | None = None,
        **sets: UpdateValue | UnsetType,
    ) -> Insert[T, RetT]:
        spec = _build_on_conflict_do_update(
            self._table, target, update_cols=update_cols, where=where, sets=sets
        )
        return replace(self, _on_conflict=spec)

    def on_conflict_do_select(
        self,
        *target: ColBase,
        for_lock: LockMode | None = None,
    ) -> Insert[T, RetT]:
        return replace(
            self,
            _on_conflict=OnConflictDoSelect(target=tuple(c.name for c in target), lock=for_lock),
        )

    @overload
    def returning(self, target: type[T], /) -> Insert[T, T]: ...

    @overload
    def returning[T1: PgValue](self, c1: ReturningExpr[T1], /) -> Insert[T, tuple[T1]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], /
    ) -> Insert[T, tuple[T1, T2]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], c3: ReturningExpr[T3], /
    ) -> Insert[T, tuple[T1, T2, T3]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        /,
    ) -> Insert[T, tuple[T1, T2, T3, T4]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        /,
    ) -> Insert[T, tuple[T1, T2, T3, T4, T5]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue, T6: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        /,
    ) -> Insert[T, tuple[T1, T2, T3, T4, T5, T6]]: ...

    @overload
    def returning[
        T1: PgValue,
        T2: PgValue,
        T3: PgValue,
        T4: PgValue,
        T5: PgValue,
        T6: PgValue,
        T7: PgValue,
    ](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        c7: ReturningExpr[T7],
        /,
    ) -> Insert[T, tuple[T1, T2, T3, T4, T5, T6, T7]]: ...

    @overload
    def returning[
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
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        c7: ReturningExpr[T7],
        c8: ReturningExpr[T8],
        /,
    ) -> Insert[T, tuple[T1, T2, T3, T4, T5, T6, T7, T8]]: ...

    @overload
    def returning(self, *targets: ColBase | ReturningRefBase) -> Insert[T, ResultRow]: ...

    def returning(self, *targets: ReturningTarget) -> Insert[T, T | ResultRow]:
        hydrate_table, refs = normalize_returning(self._table, targets)
        return cast(
            Insert[T, T | ResultRow],
            replace(self, _returning=refs, _hydrate_table=hydrate_table),
        )

    def tag(self, op_name: str) -> Insert[T, RetT]:
        return replace(self, _tag=op_name)


@dataclass(frozen=True, kw_only=True, slots=True)
class InsertMany[T: Table, RetT](_TimeoutMixin, Executable[RetT]):
    _table: type[T]
    _instances: tuple[T, ...]
    _on_conflict: OnConflictSpec | None = None
    _returning: tuple[ReturningRefBase, ...] = ()
    _hydrate_table: bool = False
    _tag: str | None = None

    def on_conflict_do_nothing(self, *target: ColBase) -> InsertMany[T, RetT]:
        return replace(self, _on_conflict=OnConflictDoNothing(target=tuple(c.name for c in target)))

    def on_conflict_do_update(
        self,
        *target: ColBase,
        update_cols: Sequence[ColBase] | None = None,
        where: Expr | None = None,
        **sets: UpdateValue | UnsetType,
    ) -> InsertMany[T, RetT]:
        spec = _build_on_conflict_do_update(
            self._table, target, update_cols=update_cols, where=where, sets=sets
        )
        return replace(self, _on_conflict=spec)

    def on_conflict_do_select(
        self,
        *target: ColBase,
        for_lock: LockMode | None = None,
    ) -> InsertMany[T, RetT]:
        return replace(
            self,
            _on_conflict=OnConflictDoSelect(target=tuple(c.name for c in target), lock=for_lock),
        )

    @overload
    def returning(self, target: type[T], /) -> InsertMany[T, T]: ...

    @overload
    def returning[T1: PgValue](self, c1: ReturningExpr[T1], /) -> InsertMany[T, tuple[T1]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], /
    ) -> InsertMany[T, tuple[T1, T2]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], c3: ReturningExpr[T3], /
    ) -> InsertMany[T, tuple[T1, T2, T3]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        /,
    ) -> InsertMany[T, tuple[T1, T2, T3, T4]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        /,
    ) -> InsertMany[T, tuple[T1, T2, T3, T4, T5]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue, T6: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        /,
    ) -> InsertMany[T, tuple[T1, T2, T3, T4, T5, T6]]: ...

    @overload
    def returning[
        T1: PgValue,
        T2: PgValue,
        T3: PgValue,
        T4: PgValue,
        T5: PgValue,
        T6: PgValue,
        T7: PgValue,
    ](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        c7: ReturningExpr[T7],
        /,
    ) -> InsertMany[T, tuple[T1, T2, T3, T4, T5, T6, T7]]: ...

    @overload
    def returning[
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
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        c7: ReturningExpr[T7],
        c8: ReturningExpr[T8],
        /,
    ) -> InsertMany[T, tuple[T1, T2, T3, T4, T5, T6, T7, T8]]: ...

    @overload
    def returning(self, *targets: ColBase | ReturningRefBase) -> InsertMany[T, ResultRow]: ...

    def returning(self, *targets: ReturningTarget) -> InsertMany[T, T | ResultRow]:
        hydrate_table, refs = normalize_returning(self._table, targets)
        return cast(
            InsertMany[T, T | ResultRow],
            replace(self, _returning=refs, _hydrate_table=hydrate_table),
        )

    def tag(self, op_name: str) -> InsertMany[T, RetT]:
        return replace(self, _tag=op_name)


@dataclass(frozen=True, kw_only=True, slots=True)
class InsertSubtype[T: Table, RetT](_TimeoutMixin, Executable[RetT]):
    _table: type[T]
    _values: tuple[tuple[str, PgValue | UnsetType], ...]
    _returning: tuple[ReturningRefBase, ...] = ()
    _hydrate_table: bool = False
    _tag: str | None = None

    @overload
    def returning(self, target: type[T], /) -> InsertSubtype[T, T]: ...

    @overload
    def returning[T1: PgValue](self, c1: ReturningExpr[T1], /) -> InsertSubtype[T, tuple[T1]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], /
    ) -> InsertSubtype[T, tuple[T1, T2]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], c3: ReturningExpr[T3], /
    ) -> InsertSubtype[T, tuple[T1, T2, T3]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        /,
    ) -> InsertSubtype[T, tuple[T1, T2, T3, T4]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        /,
    ) -> InsertSubtype[T, tuple[T1, T2, T3, T4, T5]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue, T6: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        /,
    ) -> InsertSubtype[T, tuple[T1, T2, T3, T4, T5, T6]]: ...

    @overload
    def returning[
        T1: PgValue,
        T2: PgValue,
        T3: PgValue,
        T4: PgValue,
        T5: PgValue,
        T6: PgValue,
        T7: PgValue,
    ](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        c7: ReturningExpr[T7],
        /,
    ) -> InsertSubtype[T, tuple[T1, T2, T3, T4, T5, T6, T7]]: ...

    @overload
    def returning[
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
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        c7: ReturningExpr[T7],
        c8: ReturningExpr[T8],
        /,
    ) -> InsertSubtype[T, tuple[T1, T2, T3, T4, T5, T6, T7, T8]]: ...

    @overload
    def returning(self, *targets: ColBase | ReturningRefBase) -> InsertSubtype[T, ResultRow]: ...

    def returning(self, *targets: ReturningTarget) -> InsertSubtype[T, T | ResultRow]:
        hydrate_table, refs = normalize_returning(self._table, targets)
        return cast(
            InsertSubtype[T, T | ResultRow],
            replace(self, _returning=refs, _hydrate_table=hydrate_table),
        )

    def tag(self, op_name: str) -> InsertSubtype[T, RetT]:
        return replace(self, _tag=op_name)


@dataclass(frozen=True, kw_only=True, slots=True)
class Update[T: Table, RetT](_FilterableMixin, Executable[RetT]):
    _table: type[T]
    _sets: tuple[tuple[str, UpdateValue], ...] = ()
    _filter: Expr | None = None
    _returning: tuple[ReturningRefBase, ...] = ()
    _hydrate_table: bool = False
    _tag: str | None = None
    _allow_full_table_reason: str | None = None

    def set(self, **values: UpdateValue | UnsetType) -> Update[T, RetT]:
        unknown = set(values) - set(self._table.__pg_columns__)
        if unknown:
            raise AttributeError(f"Unknown columns on {self._table.__name__}: {sorted(unknown)}")
        for col_name in values:
            if self._table.__pg_columns__[col_name].generated is not None:
                raise ValueError(f"Cannot UPDATE generated column {col_name!r}")
        merged = dict(self._sets)
        for col_name, val in values.items():
            if not isinstance(val, UnsetType):
                merged[col_name] = val
        ordered = tuple(
            (name, merged[name]) for name in self._table.__pg_column_order__ if name in merged
        )
        return replace(self, _sets=ordered)

    def patch(self, patch: Patch[T]) -> Update[T, RetT]:
        if patch.target is not self._table:
            raise TypeError(
                f"Cannot apply Patch[{patch.target.__name__}] to update({self._table.__name__})"
            )
        if not patch:
            raise ValueError(
                f"Cannot apply empty Patch[{self._table.__name__}] with no dirty fields"
            )
        return self.set(**patch.to_values())

    def allow_full_table(self, *, reason: str) -> Update[T, RetT]:
        if not reason.strip():
            raise ValueError("allow_full_table requires a non-empty reason")
        return replace(self, _allow_full_table_reason=reason)

    def where(self, predicate: Expr) -> Update[T, RetT]:
        combined = predicate if self._filter is None else (self._filter & predicate)
        return replace(self, _filter=combined)

    @overload
    def returning(self, target: type[T], /) -> Update[T, T]: ...

    @overload
    def returning[T1: PgValue](self, c1: ReturningExpr[T1], /) -> Update[T, tuple[T1]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], /
    ) -> Update[T, tuple[T1, T2]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], c3: ReturningExpr[T3], /
    ) -> Update[T, tuple[T1, T2, T3]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        /,
    ) -> Update[T, tuple[T1, T2, T3, T4]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        /,
    ) -> Update[T, tuple[T1, T2, T3, T4, T5]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue, T6: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        /,
    ) -> Update[T, tuple[T1, T2, T3, T4, T5, T6]]: ...

    @overload
    def returning[
        T1: PgValue,
        T2: PgValue,
        T3: PgValue,
        T4: PgValue,
        T5: PgValue,
        T6: PgValue,
        T7: PgValue,
    ](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        c7: ReturningExpr[T7],
        /,
    ) -> Update[T, tuple[T1, T2, T3, T4, T5, T6, T7]]: ...

    @overload
    def returning[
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
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        c7: ReturningExpr[T7],
        c8: ReturningExpr[T8],
        /,
    ) -> Update[T, tuple[T1, T2, T3, T4, T5, T6, T7, T8]]: ...

    @overload
    def returning(self, *targets: ColBase | ReturningRefBase) -> Update[T, ResultRow]: ...

    def returning(self, *targets: ReturningTarget) -> Update[T, T | ResultRow]:
        hydrate_table, refs = normalize_returning(self._table, targets)
        return cast(
            Update[T, T | ResultRow],
            replace(self, _returning=refs, _hydrate_table=hydrate_table),
        )

    def tag(self, op_name: str) -> Update[T, RetT]:
        return replace(self, _tag=op_name)


@dataclass(frozen=True, kw_only=True, slots=True)
class Delete[T: Table, RetT](_FilterableMixin, Executable[RetT]):
    _table: type[T]
    _filter: Expr | None = None
    _returning: tuple[ReturningRefBase, ...] = ()
    _hydrate_table: bool = False
    _tag: str | None = None
    _allow_full_table_reason: str | None = None

    def allow_full_table(self, *, reason: str) -> Delete[T, RetT]:
        if not reason.strip():
            raise ValueError("allow_full_table requires a non-empty reason")
        return replace(self, _allow_full_table_reason=reason)

    def where(self, predicate: Expr) -> Delete[T, RetT]:
        combined = predicate if self._filter is None else (self._filter & predicate)
        return replace(self, _filter=combined)

    @overload
    def returning(self, target: type[T], /) -> Delete[T, T]: ...

    @overload
    def returning[T1: PgValue](self, c1: ReturningExpr[T1], /) -> Delete[T, tuple[T1]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], /
    ) -> Delete[T, tuple[T1, T2]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], c3: ReturningExpr[T3], /
    ) -> Delete[T, tuple[T1, T2, T3]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        /,
    ) -> Delete[T, tuple[T1, T2, T3, T4]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        /,
    ) -> Delete[T, tuple[T1, T2, T3, T4, T5]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue, T6: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        /,
    ) -> Delete[T, tuple[T1, T2, T3, T4, T5, T6]]: ...

    @overload
    def returning[
        T1: PgValue,
        T2: PgValue,
        T3: PgValue,
        T4: PgValue,
        T5: PgValue,
        T6: PgValue,
        T7: PgValue,
    ](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        c7: ReturningExpr[T7],
        /,
    ) -> Delete[T, tuple[T1, T2, T3, T4, T5, T6, T7]]: ...

    @overload
    def returning[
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
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        c7: ReturningExpr[T7],
        c8: ReturningExpr[T8],
        /,
    ) -> Delete[T, tuple[T1, T2, T3, T4, T5, T6, T7, T8]]: ...

    @overload
    def returning(self, *targets: ColBase | ReturningRefBase) -> Delete[T, ResultRow]: ...

    def returning(self, *targets: ReturningTarget) -> Delete[T, T | ResultRow]:
        hydrate_table, refs = normalize_returning(self._table, targets)
        return cast(
            Delete[T, T | ResultRow],
            replace(self, _returning=refs, _hydrate_table=hydrate_table),
        )

    def tag(self, op_name: str) -> Delete[T, RetT]:
        return replace(self, _tag=op_name)


type DmlStatement[T: Table, S: Table, RetT] = (
    Insert[T, RetT]
    | InsertMany[T, RetT]
    | InsertSubtype[T, RetT]
    | Update[T, RetT]
    | Delete[T, RetT]
    | Merge[T, S, RetT]
)
type Statement[T: Table, S: Table, RetT] = Select[RetT] | DmlStatement[T, S, RetT]


def insert[T: Table](table: type[T]) -> Insert[T, T]:
    ensure_writable(table, "INSERT into")
    return Insert(_table=table)


def insert_subtype[T: Table](table: type[T], **values: PgValue | UnsetType) -> InsertSubtype[T, T]:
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


def insert_many[T: Table](table: type[T], instances: Sequence[T]) -> InsertMany[T, T]:
    ensure_writable(table, "INSERT into")
    return InsertMany(_table=table, _instances=tuple(instances))


def update[T: Table](table: type[T]) -> Update[T, T]:
    ensure_writable(table, "UPDATE")
    return Update(_table=table)


def delete[T: Table](table: type[T]) -> Delete[T, T]:
    ensure_writable(table, "DELETE from")
    return Delete(_table=table)
