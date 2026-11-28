import math
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any, Literal, Self, assert_never, cast, overload

from pgdorm.query._agg import GroupBySpec, RowLockWait, excluded
from pgdorm.query._joins import (
    CteSource,
    CteTarget,
    FromSource,
    JoinKind,
    JoinSpec,
    OnJoin,
    ScalarSource,
    TableSource,
    UsingJoin,
    resolve_join,
)
from pgdorm.schema import (
    UNSET,
    Col,
    Create,
    CtiSubtypeInfo,
    Expr,
    OrderSpec,
    Patch,
    QueryBuildError,
    Table,
    TableRef,
)

LockMode = Literal["update", "no_key_update", "share", "key_share"]


def _parse_timeout_ms(timeout: float | int | timedelta) -> int:
    secs = timeout.total_seconds() if isinstance(timeout, timedelta) else float(timeout)
    if not math.isfinite(secs) or secs <= 0:
        raise ValueError(f"statement timeout must be a positive finite duration, got {timeout!r}")
    return max(1, round(secs * 1000))


class _TimeoutMixin:
    __slots__ = ()

    def timeout(self, duration: float | int | timedelta) -> Self:
        """Apply a per-statement PostgreSQL `statement_timeout` fused at 0 extra RTT."""
        return cast(Self, replace(cast(Any, self), _timeout_ms=_parse_timeout_ms(duration)))


class _FilterableMixin(_TimeoutMixin):
    __slots__ = ()

    def unfiltered(self, *, reason: str) -> Self:
        """Bypass declarative table `default_filter`s (never bypasses STI discriminator scope)."""
        if not reason.strip():
            raise ValueError("unfiltered requires a non-empty reason")
        return cast(Self, replace(cast(Any, self), _unfiltered_reason=reason))


def quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


@dataclass(frozen=True, kw_only=True, slots=True)
class ReturningRef:
    kind: Literal["col", "old", "new", "merge_action"]
    column: str


def old(col: Col[Any]) -> ReturningRef:
    return ReturningRef(kind="old", column=col.name)


def new(col: Col[Any]) -> ReturningRef:
    return ReturningRef(kind="new", column=col.name)


def merge_action() -> ReturningRef:
    return ReturningRef(kind="merge_action", column="")


@dataclass(frozen=True, kw_only=True, slots=True)
class CurrvalRef:
    table: TableRef
    column: str


def currval(col: Col[int]) -> int:
    return cast(int, CurrvalRef(table=col.owner, column=col.name))


def _normalize_returning(
    table: type[Table],
    targets: tuple[Any, ...],
) -> tuple[bool, tuple[ReturningRef, ...]]:
    if len(targets) == 1 and targets[0] is table:
        cols = [ReturningRef(kind="col", column=name) for name in table.__pg_column_order__]
        if table.__pg_optimistic_lock__:
            cols.append(ReturningRef(kind="col", column="xmin"))
        return True, tuple(cols)

    refs: list[ReturningRef] = []
    for item in targets:
        match item:
            case ReturningRef():
                refs.append(item)
            case Col():
                refs.append(ReturningRef(kind="col", column=item.name))
            case _:
                raise TypeError(f"Invalid RETURNING target: {item!r}")
    return False, tuple(refs)


@dataclass(frozen=True, kw_only=True, slots=True)
class RowLockSpec:
    mode: LockMode
    of_tables: tuple[str, ...] = ()
    wait: RowLockWait = "wait"


@dataclass(frozen=True, kw_only=True, slots=True)
class AllTableCols:
    pass


@dataclass(frozen=True, kw_only=True, slots=True)
class SelectedCols:
    cols: tuple[tuple[str | None, str], ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class SelectedExprs:
    exprs: tuple[tuple[Any, str | None], ...]


type Projection = AllTableCols | SelectedCols | SelectedExprs

_ALL_TABLE_COLS = AllTableCols()
_SCALAR_SOURCE = ScalarSource()


def _extract_cte_join_col(
    item: Col[Any] | Expr, *, side: str, default_qual: str = ""
) -> tuple[str, str]:
    if isinstance(item, Col):
        return item.qualifier, item.name
    if isinstance(item, Expr) and item._col_ref is not None:
        return item._col_ref[0] or default_qual, item._col_ref[1]
    raise TypeError(f"Unsupported {side} join column: {item!r}")


@dataclass(frozen=True, kw_only=True, slots=True)
class Select[RetT](_FilterableMixin):
    _source: FromSource
    _projection: Projection = _ALL_TABLE_COLS
    _joins: tuple[JoinSpec, ...] = ()
    _filter: Expr | None = None
    _group_by: tuple[GroupBySpec, ...] = ()
    _having: Expr | None = None
    _qualify: Expr | None = None
    _order_by: tuple[OrderSpec, ...] = ()
    _limit: int | None = None
    _for_lock: RowLockSpec | None = None
    _tag: str | None = None
    _timeout_ms: int | None = None
    _unfiltered_reason: str | None = None
    _allow_seq_scan_reason: str | None = None

    def join(
        self,
        target: type[Table],
        *,
        kind: JoinKind = "inner",
        via: Col[Any] | tuple[Col[Any], ...] | None = None,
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
        spec = resolve_join(
            existing,
            target,
            kind=kind,
            via=via,
            require_using=require_using,
        )
        return replace(self, _joins=(*self._joins, spec))

    def join_cte(
        self,
        target: CteTarget,
        left: Col[Any] | Expr,
        right: Col[Any] | Expr,
        *,
        kind: JoinKind = "inner",
    ) -> Select[RetT]:
        """Join a transient `Cte` or recursive `CteRef` (which has no schema FKs)."""
        if not getattr(target, "__pg_is_cte__", False):
            raise TypeError(
                "Select.join_cte(...) only accepts a Cte or CteRef target; "
                "use .join(Table) for foreign-key table joins."
            )
        left_qual, left_name = _extract_cte_join_col(left, side="left")
        right_qual, right_name = _extract_cte_join_col(
            right, side="right", default_qual=target.name
        )
        spec = JoinSpec(
            kind=kind,
            target=CteSource(name=target.name),
            predicate=OnJoin(pairs=((left_qual, left_name, right_qual, right_name),)),
        )
        return replace(self, _joins=(*self._joins, spec))

    @overload
    def columns[T1](self, c1: Col[T1], /) -> Select[tuple[T1]]: ...

    @overload
    def columns[T1, T2](self, c1: Col[T1], c2: Col[T2], /) -> Select[tuple[T1, T2]]: ...

    @overload
    def columns[T1, T2, T3](
        self, c1: Col[T1], c2: Col[T2], c3: Col[T3], /
    ) -> Select[tuple[T1, T2, T3]]: ...

    @overload
    def columns[T1, T2, T3, T4](
        self, c1: Col[T1], c2: Col[T2], c3: Col[T3], c4: Col[T4], /
    ) -> Select[tuple[T1, T2, T3, T4]]: ...

    @overload
    def columns[T1, T2, T3, T4, T5](
        self, c1: Col[T1], c2: Col[T2], c3: Col[T3], c4: Col[T4], c5: Col[T5], /
    ) -> Select[tuple[T1, T2, T3, T4, T5]]: ...

    @overload
    def columns[T1, T2, T3, T4, T5, T6](
        self, c1: Col[T1], c2: Col[T2], c3: Col[T3], c4: Col[T4], c5: Col[T5], c6: Col[T6], /
    ) -> Select[tuple[T1, T2, T3, T4, T5, T6]]: ...

    @overload
    def columns[T1, T2, T3, T4, T5, T6, T7](
        self,
        c1: Col[T1],
        c2: Col[T2],
        c3: Col[T3],
        c4: Col[T4],
        c5: Col[T5],
        c6: Col[T6],
        c7: Col[T7],
        /,
    ) -> Select[tuple[T1, T2, T3, T4, T5, T6, T7]]: ...

    @overload
    def columns[T1, T2, T3, T4, T5, T6, T7, T8](
        self,
        c1: Col[T1],
        c2: Col[T2],
        c3: Col[T3],
        c4: Col[T4],
        c5: Col[T5],
        c6: Col[T6],
        c7: Col[T7],
        c8: Col[T8],
        /,
    ) -> Select[tuple[T1, T2, T3, T4, T5, T6, T7, T8]]: ...

    @overload
    def columns(self, *items: Col[Any] | Expr) -> Select[tuple[Any, ...]]: ...

    def columns(self, *items: Col[Any] | Expr) -> Select[tuple[Any, ...]]:
        if all(isinstance(it, Col) for it in items):
            projected = tuple((c.qualifier, c.name) for c in cast(tuple[Col[Any], ...], items))
            return cast(
                Select[tuple[Any, ...]],
                replace(self, _projection=SelectedCols(cols=projected)),
            )
        expr_items: list[tuple[Any, str | None]] = []
        for it in items:
            match it:
                case Col():
                    expr_items.append((it._rust_col(), None))
                case Expr():
                    expr_items.append((it._rust, it._alias))
                case _:
                    assert_never(it)
        return cast(
            Select[tuple[Any, ...]],
            replace(self, _projection=SelectedExprs(exprs=tuple(expr_items))),
        )

    def group_by(self, *items: Col[Any] | Expr | GroupBySpec) -> Select[RetT]:
        specs: list[GroupBySpec] = []
        for it in items:
            match it:
                case GroupBySpec():
                    specs.append(it)
                case Col():
                    specs.append(GroupBySpec(kind="expr", sets=((it._rust_col(),),)))
                case Expr():
                    specs.append(GroupBySpec(kind="expr", sets=((it._rust,),)))
                case _:
                    assert_never(it)
        return replace(self, _group_by=(*self._group_by, *specs))

    def having(self, predicate: Expr) -> Select[RetT]:
        combined = predicate if self._having is None else (self._having & predicate)
        return replace(self, _having=combined)

    def qualify(self, predicate: Expr) -> Select[RetT]:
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
        self,
        *,
        of: Sequence[type[Table]] = (),
        nowait: bool = False,
        skip_locked: bool = False,
    ) -> Select[RetT]:
        return self._with_lock("update", of=of, nowait=nowait, skip_locked=skip_locked)

    def for_no_key_update(
        self,
        *,
        of: Sequence[type[Table]] = (),
        nowait: bool = False,
        skip_locked: bool = False,
    ) -> Select[RetT]:
        return self._with_lock("no_key_update", of=of, nowait=nowait, skip_locked=skip_locked)

    def for_share(
        self,
        *,
        of: Sequence[type[Table]] = (),
        nowait: bool = False,
        skip_locked: bool = False,
    ) -> Select[RetT]:
        return self._with_lock("share", of=of, nowait=nowait, skip_locked=skip_locked)

    def for_key_share(
        self,
        *,
        of: Sequence[type[Table]] = (),
        nowait: bool = False,
        skip_locked: bool = False,
    ) -> Select[RetT]:
        return self._with_lock("key_share", of=of, nowait=nowait, skip_locked=skip_locked)

    def allow_seq_scan(self, *, reason: str) -> Select[RetT]:
        if not reason.strip():
            raise ValueError("allow_seq_scan requires a non-empty reason")
        return replace(self, _allow_seq_scan_reason=reason)

    def where(self, predicate: Expr) -> Select[RetT]:
        combined = predicate if self._filter is None else (self._filter & predicate)
        return replace(self, _filter=combined)

    def order_by(self, *specs: OrderSpec) -> Select[RetT]:
        return replace(self, _order_by=(*self._order_by, *specs))

    def limit(self, n: int) -> Select[RetT]:
        return replace(self, _limit=n)

    def tag(self, op_name: str) -> Select[RetT]:
        return replace(self, _tag=op_name)


@dataclass(frozen=True, kw_only=True, slots=True)
class OnConflictDoNothing:
    target: tuple[str, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class OnConflictDoUpdate:
    target: tuple[str, ...]
    sets: tuple[tuple[str, Any], ...]
    where: Expr | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class OnConflictDoSelect:
    target: tuple[str, ...]
    lock: LockMode | None = None


type OnConflictSpec = OnConflictDoNothing | OnConflictDoUpdate | OnConflictDoSelect


def _build_on_conflict_do_update(
    table: type[Table],
    target: tuple[Col[Any], ...],
    *,
    update_cols: Sequence[Col[Any]] | None,
    where: Expr | None,
    sets: dict[str, Any],
) -> OnConflictDoUpdate:
    if not target:
        raise QueryBuildError("on_conflict_do_update requires at least one conflict target column")
    target_names = tuple(c.name for c in target)
    merged: dict[str, Any] = {}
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
        if val is not UNSET:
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
class Insert[T: Table, RetT](_TimeoutMixin):
    _table: type[T]
    _instance: T | None = None
    _on_conflict: OnConflictSpec | None = None
    _returning: tuple[ReturningRef, ...] = ()
    _hydrate_table: bool = False
    _tag: str | None = None
    _timeout_ms: int | None = None

    def values(self, instance: T | Create[T]) -> Insert[T, RetT]:
        resolved = instance.to_model() if isinstance(instance, Create) else instance
        return replace(self, _instance=resolved)

    def on_conflict_do_nothing(self, *target: Col[Any]) -> Insert[T, RetT]:
        return replace(self, _on_conflict=OnConflictDoNothing(target=tuple(c.name for c in target)))

    def on_conflict_do_update(
        self,
        *target: Col[Any],
        update_cols: Sequence[Col[Any]] | None = None,
        where: Expr | None = None,
        **sets: Any,
    ) -> Insert[T, RetT]:
        spec = _build_on_conflict_do_update(
            self._table, target, update_cols=update_cols, where=where, sets=sets
        )
        return replace(self, _on_conflict=spec)

    def on_conflict_do_select(
        self,
        *target: Col[Any],
        for_lock: LockMode | None = None,
    ) -> Insert[T, RetT]:
        return replace(
            self,
            _on_conflict=OnConflictDoSelect(target=tuple(c.name for c in target), lock=for_lock),
        )

    @overload
    def returning(self, target: type[T]) -> Insert[T, T]: ...

    @overload
    def returning[T1](self, c1: Col[T1], /) -> Insert[T, tuple[T1]]: ...

    @overload
    def returning[T1, T2](self, c1: Col[T1], c2: Col[T2], /) -> Insert[T, tuple[T1, T2]]: ...

    @overload
    def returning[T1, T2, T3](
        self, c1: Col[T1], c2: Col[T2], c3: Col[T3], /
    ) -> Insert[T, tuple[T1, T2, T3]]: ...

    @overload
    def returning[T1, T2, T3, T4](
        self, c1: Col[T1], c2: Col[T2], c3: Col[T3], c4: Col[T4], /
    ) -> Insert[T, tuple[T1, T2, T3, T4]]: ...

    @overload
    def returning[T1, T2, T3, T4, T5](
        self, c1: Col[T1], c2: Col[T2], c3: Col[T3], c4: Col[T4], c5: Col[T5], /
    ) -> Insert[T, tuple[T1, T2, T3, T4, T5]]: ...

    @overload
    def returning[T1, T2, T3, T4, T5, T6](
        self, c1: Col[T1], c2: Col[T2], c3: Col[T3], c4: Col[T4], c5: Col[T5], c6: Col[T6], /
    ) -> Insert[T, tuple[T1, T2, T3, T4, T5, T6]]: ...

    @overload
    def returning[T1, T2, T3, T4, T5, T6, T7](
        self,
        c1: Col[T1],
        c2: Col[T2],
        c3: Col[T3],
        c4: Col[T4],
        c5: Col[T5],
        c6: Col[T6],
        c7: Col[T7],
        /,
    ) -> Insert[T, tuple[T1, T2, T3, T4, T5, T6, T7]]: ...

    @overload
    def returning[T1, T2, T3, T4, T5, T6, T7, T8](
        self,
        c1: Col[T1],
        c2: Col[T2],
        c3: Col[T3],
        c4: Col[T4],
        c5: Col[T5],
        c6: Col[T6],
        c7: Col[T7],
        c8: Col[T8],
        /,
    ) -> Insert[T, tuple[T1, T2, T3, T4, T5, T6, T7, T8]]: ...

    @overload
    def returning(self, *targets: Col[Any] | ReturningRef) -> Insert[T, tuple[Any, ...]]: ...

    def returning(self, *targets: Any) -> Insert[T, Any]:
        hydrate_table, refs = _normalize_returning(self._table, targets)
        return replace(self, _returning=refs, _hydrate_table=hydrate_table)

    def tag(self, op_name: str) -> Insert[T, RetT]:
        return replace(self, _tag=op_name)


@dataclass(frozen=True, kw_only=True, slots=True)
class InsertMany[T: Table, RetT](_TimeoutMixin):
    _table: type[T]
    _instances: tuple[T, ...]
    _on_conflict: OnConflictSpec | None = None
    _returning: tuple[ReturningRef, ...] = ()
    _hydrate_table: bool = False
    _tag: str | None = None
    _timeout_ms: int | None = None

    def on_conflict_do_nothing(self, *target: Col[Any]) -> InsertMany[T, RetT]:
        return replace(self, _on_conflict=OnConflictDoNothing(target=tuple(c.name for c in target)))

    def on_conflict_do_update(
        self,
        *target: Col[Any],
        update_cols: Sequence[Col[Any]] | None = None,
        where: Expr | None = None,
        **sets: Any,
    ) -> InsertMany[T, RetT]:
        spec = _build_on_conflict_do_update(
            self._table, target, update_cols=update_cols, where=where, sets=sets
        )
        return replace(self, _on_conflict=spec)

    def on_conflict_do_select(
        self,
        *target: Col[Any],
        for_lock: LockMode | None = None,
    ) -> InsertMany[T, RetT]:
        return replace(
            self,
            _on_conflict=OnConflictDoSelect(target=tuple(c.name for c in target), lock=for_lock),
        )

    @overload
    def returning(self, target: type[T]) -> InsertMany[T, T]: ...

    @overload
    def returning[T1](self, c1: Col[T1], /) -> InsertMany[T, tuple[T1]]: ...

    @overload
    def returning[T1, T2](self, c1: Col[T1], c2: Col[T2], /) -> InsertMany[T, tuple[T1, T2]]: ...

    @overload
    def returning[T1, T2, T3](
        self, c1: Col[T1], c2: Col[T2], c3: Col[T3], /
    ) -> InsertMany[T, tuple[T1, T2, T3]]: ...

    @overload
    def returning[T1, T2, T3, T4](
        self, c1: Col[T1], c2: Col[T2], c3: Col[T3], c4: Col[T4], /
    ) -> InsertMany[T, tuple[T1, T2, T3, T4]]: ...

    @overload
    def returning[T1, T2, T3, T4, T5](
        self, c1: Col[T1], c2: Col[T2], c3: Col[T3], c4: Col[T4], c5: Col[T5], /
    ) -> InsertMany[T, tuple[T1, T2, T3, T4, T5]]: ...

    @overload
    def returning[T1, T2, T3, T4, T5, T6](
        self, c1: Col[T1], c2: Col[T2], c3: Col[T3], c4: Col[T4], c5: Col[T5], c6: Col[T6], /
    ) -> InsertMany[T, tuple[T1, T2, T3, T4, T5, T6]]: ...

    @overload
    def returning[T1, T2, T3, T4, T5, T6, T7](
        self,
        c1: Col[T1],
        c2: Col[T2],
        c3: Col[T3],
        c4: Col[T4],
        c5: Col[T5],
        c6: Col[T6],
        c7: Col[T7],
        /,
    ) -> InsertMany[T, tuple[T1, T2, T3, T4, T5, T6, T7]]: ...

    @overload
    def returning[T1, T2, T3, T4, T5, T6, T7, T8](
        self,
        c1: Col[T1],
        c2: Col[T2],
        c3: Col[T3],
        c4: Col[T4],
        c5: Col[T5],
        c6: Col[T6],
        c7: Col[T7],
        c8: Col[T8],
        /,
    ) -> InsertMany[T, tuple[T1, T2, T3, T4, T5, T6, T7, T8]]: ...

    @overload
    def returning(self, *targets: Col[Any] | ReturningRef) -> InsertMany[T, tuple[Any, ...]]: ...

    def returning(self, *targets: Any) -> InsertMany[T, Any]:
        hydrate_table, refs = _normalize_returning(self._table, targets)
        return replace(self, _returning=refs, _hydrate_table=hydrate_table)

    def tag(self, op_name: str) -> InsertMany[T, RetT]:
        return replace(self, _tag=op_name)


@dataclass(frozen=True, kw_only=True, slots=True)
class InsertSubtype[T: Table, RetT](_TimeoutMixin):
    _table: type[T]
    _values: tuple[tuple[str, Any], ...]
    _returning: tuple[ReturningRef, ...] = ()
    _hydrate_table: bool = False
    _tag: str | None = None
    _timeout_ms: int | None = None

    @overload
    def returning(self, target: type[T]) -> InsertSubtype[T, T]: ...

    @overload
    def returning[T1](self, c1: Col[T1], /) -> InsertSubtype[T, tuple[T1]]: ...

    @overload
    def returning[T1, T2](self, c1: Col[T1], c2: Col[T2], /) -> InsertSubtype[T, tuple[T1, T2]]: ...

    @overload
    def returning[T1, T2, T3](
        self, c1: Col[T1], c2: Col[T2], c3: Col[T3], /
    ) -> InsertSubtype[T, tuple[T1, T2, T3]]: ...

    @overload
    def returning[T1, T2, T3, T4](
        self, c1: Col[T1], c2: Col[T2], c3: Col[T3], c4: Col[T4], /
    ) -> InsertSubtype[T, tuple[T1, T2, T3, T4]]: ...

    @overload
    def returning[T1, T2, T3, T4, T5](
        self, c1: Col[T1], c2: Col[T2], c3: Col[T3], c4: Col[T4], c5: Col[T5], /
    ) -> InsertSubtype[T, tuple[T1, T2, T3, T4, T5]]: ...

    @overload
    def returning[T1, T2, T3, T4, T5, T6](
        self, c1: Col[T1], c2: Col[T2], c3: Col[T3], c4: Col[T4], c5: Col[T5], c6: Col[T6], /
    ) -> InsertSubtype[T, tuple[T1, T2, T3, T4, T5, T6]]: ...

    @overload
    def returning[T1, T2, T3, T4, T5, T6, T7](
        self,
        c1: Col[T1],
        c2: Col[T2],
        c3: Col[T3],
        c4: Col[T4],
        c5: Col[T5],
        c6: Col[T6],
        c7: Col[T7],
        /,
    ) -> InsertSubtype[T, tuple[T1, T2, T3, T4, T5, T6, T7]]: ...

    @overload
    def returning[T1, T2, T3, T4, T5, T6, T7, T8](
        self,
        c1: Col[T1],
        c2: Col[T2],
        c3: Col[T3],
        c4: Col[T4],
        c5: Col[T5],
        c6: Col[T6],
        c7: Col[T7],
        c8: Col[T8],
        /,
    ) -> InsertSubtype[T, tuple[T1, T2, T3, T4, T5, T6, T7, T8]]: ...

    @overload
    def returning(self, *targets: Col[Any] | ReturningRef) -> InsertSubtype[T, tuple[Any, ...]]: ...

    def returning(self, *targets: Any) -> InsertSubtype[T, Any]:
        hydrate_table, refs = _normalize_returning(self._table, targets)
        return replace(self, _returning=refs, _hydrate_table=hydrate_table)

    def tag(self, op_name: str) -> InsertSubtype[T, RetT]:
        return replace(self, _tag=op_name)


@dataclass(frozen=True, kw_only=True, slots=True)
class Update[T: Table, RetT](_FilterableMixin):
    _table: type[T]
    _sets: tuple[tuple[str, Any], ...] = ()
    _filter: Expr | None = None
    _returning: tuple[ReturningRef, ...] = ()
    _hydrate_table: bool = False
    _tag: str | None = None
    _timeout_ms: int | None = None
    _unfiltered_reason: str | None = None
    _allow_full_table_reason: str | None = None

    def set(self, **values: Any) -> Update[T, RetT]:
        unknown = set(values) - set(self._table.__pg_columns__)
        if unknown:
            raise AttributeError(f"Unknown columns on {self._table.__name__}: {sorted(unknown)}")
        for col_name in values:
            if self._table.__pg_columns__[col_name].generated is not None:
                raise ValueError(f"Cannot UPDATE generated column {col_name!r}")
        merged = dict(self._sets)
        for col_name, val in values.items():
            if val is not UNSET:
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
    def returning(self, target: type[T]) -> Update[T, T]: ...

    @overload
    def returning[T1](self, c1: Col[T1], /) -> Update[T, tuple[T1]]: ...

    @overload
    def returning[T1, T2](self, c1: Col[T1], c2: Col[T2], /) -> Update[T, tuple[T1, T2]]: ...

    @overload
    def returning[T1, T2, T3](
        self, c1: Col[T1], c2: Col[T2], c3: Col[T3], /
    ) -> Update[T, tuple[T1, T2, T3]]: ...

    @overload
    def returning[T1, T2, T3, T4](
        self, c1: Col[T1], c2: Col[T2], c3: Col[T3], c4: Col[T4], /
    ) -> Update[T, tuple[T1, T2, T3, T4]]: ...

    @overload
    def returning[T1, T2, T3, T4, T5](
        self, c1: Col[T1], c2: Col[T2], c3: Col[T3], c4: Col[T4], c5: Col[T5], /
    ) -> Update[T, tuple[T1, T2, T3, T4, T5]]: ...

    @overload
    def returning[T1, T2, T3, T4, T5, T6](
        self, c1: Col[T1], c2: Col[T2], c3: Col[T3], c4: Col[T4], c5: Col[T5], c6: Col[T6], /
    ) -> Update[T, tuple[T1, T2, T3, T4, T5, T6]]: ...

    @overload
    def returning[T1, T2, T3, T4, T5, T6, T7](
        self,
        c1: Col[T1],
        c2: Col[T2],
        c3: Col[T3],
        c4: Col[T4],
        c5: Col[T5],
        c6: Col[T6],
        c7: Col[T7],
        /,
    ) -> Update[T, tuple[T1, T2, T3, T4, T5, T6, T7]]: ...

    @overload
    def returning[T1, T2, T3, T4, T5, T6, T7, T8](
        self,
        c1: Col[T1],
        c2: Col[T2],
        c3: Col[T3],
        c4: Col[T4],
        c5: Col[T5],
        c6: Col[T6],
        c7: Col[T7],
        c8: Col[T8],
        /,
    ) -> Update[T, tuple[T1, T2, T3, T4, T5, T6, T7, T8]]: ...

    @overload
    def returning(self, *targets: Col[Any] | ReturningRef) -> Update[T, tuple[Any, ...]]: ...

    def returning(self, *targets: Any) -> Update[T, Any]:
        hydrate_table, refs = _normalize_returning(self._table, targets)
        return replace(self, _returning=refs, _hydrate_table=hydrate_table)

    def tag(self, op_name: str) -> Update[T, RetT]:
        return replace(self, _tag=op_name)


@dataclass(frozen=True, kw_only=True, slots=True)
class Delete[T: Table, RetT](_FilterableMixin):
    _table: type[T]
    _filter: Expr | None = None
    _returning: tuple[ReturningRef, ...] = ()
    _hydrate_table: bool = False
    _tag: str | None = None
    _timeout_ms: int | None = None
    _unfiltered_reason: str | None = None
    _allow_full_table_reason: str | None = None

    def allow_full_table(self, *, reason: str) -> Delete[T, RetT]:
        if not reason.strip():
            raise ValueError("allow_full_table requires a non-empty reason")
        return replace(self, _allow_full_table_reason=reason)

    def where(self, predicate: Expr) -> Delete[T, RetT]:
        combined = predicate if self._filter is None else (self._filter & predicate)
        return replace(self, _filter=combined)

    @overload
    def returning(self, target: type[T]) -> Delete[T, T]: ...

    @overload
    def returning[T1](self, c1: Col[T1], /) -> Delete[T, tuple[T1]]: ...

    @overload
    def returning[T1, T2](self, c1: Col[T1], c2: Col[T2], /) -> Delete[T, tuple[T1, T2]]: ...

    @overload
    def returning[T1, T2, T3](
        self, c1: Col[T1], c2: Col[T2], c3: Col[T3], /
    ) -> Delete[T, tuple[T1, T2, T3]]: ...

    @overload
    def returning[T1, T2, T3, T4](
        self, c1: Col[T1], c2: Col[T2], c3: Col[T3], c4: Col[T4], /
    ) -> Delete[T, tuple[T1, T2, T3, T4]]: ...

    @overload
    def returning[T1, T2, T3, T4, T5](
        self, c1: Col[T1], c2: Col[T2], c3: Col[T3], c4: Col[T4], c5: Col[T5], /
    ) -> Delete[T, tuple[T1, T2, T3, T4, T5]]: ...

    @overload
    def returning[T1, T2, T3, T4, T5, T6](
        self, c1: Col[T1], c2: Col[T2], c3: Col[T3], c4: Col[T4], c5: Col[T5], c6: Col[T6], /
    ) -> Delete[T, tuple[T1, T2, T3, T4, T5, T6]]: ...

    @overload
    def returning[T1, T2, T3, T4, T5, T6, T7](
        self,
        c1: Col[T1],
        c2: Col[T2],
        c3: Col[T3],
        c4: Col[T4],
        c5: Col[T5],
        c6: Col[T6],
        c7: Col[T7],
        /,
    ) -> Delete[T, tuple[T1, T2, T3, T4, T5, T6, T7]]: ...

    @overload
    def returning[T1, T2, T3, T4, T5, T6, T7, T8](
        self,
        c1: Col[T1],
        c2: Col[T2],
        c3: Col[T3],
        c4: Col[T4],
        c5: Col[T5],
        c6: Col[T6],
        c7: Col[T7],
        c8: Col[T8],
        /,
    ) -> Delete[T, tuple[T1, T2, T3, T4, T5, T6, T7, T8]]: ...

    @overload
    def returning(self, *targets: Col[Any] | ReturningRef) -> Delete[T, tuple[Any, ...]]: ...

    def returning(self, *targets: Any) -> Delete[T, Any]:
        hydrate_table, refs = _normalize_returning(self._table, targets)
        return replace(self, _returning=refs, _hydrate_table=hydrate_table)

    def tag(self, op_name: str) -> Delete[T, RetT]:
        return replace(self, _tag=op_name)


@dataclass(frozen=True, kw_only=True, slots=True)
class MergeMatchedUpdate:
    sets: tuple[tuple[str, str], ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class MergeMatchedDelete:
    pass


@dataclass(frozen=True, kw_only=True, slots=True)
class MergeNotMatchedInsert:
    columns: tuple[tuple[str, str], ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class MergeNotMatchedDoNothing:
    pass


type MergeClause = (
    MergeMatchedUpdate | MergeMatchedDelete | MergeNotMatchedInsert | MergeNotMatchedDoNothing
)

_MERGE_MATCHED_DELETE = MergeMatchedDelete()
_MERGE_NOT_MATCHED_DO_NOTHING = MergeNotMatchedDoNothing()


@dataclass(frozen=True, kw_only=True, slots=True)
class MergeUnnestSource:
    table: type[Table]
    rows: tuple[Table, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class MergeSelectSource:
    stmt: Select[Any]


type MergeSourceSpec = type[Table] | MergeUnnestSource | MergeSelectSource


def _validate_merge_target_cols(table: type[Table], cols: dict[str, Col[Any]], clause: str) -> None:
    if not cols:
        raise QueryBuildError(f"Merge.{clause} requires at least one column mapping")
    unknown = set(cols) - set(table.__pg_columns__)
    if unknown:
        raise QueryBuildError(
            f"Unknown target column(s) in Merge.{clause} on {table.__name__}: {sorted(unknown)}"
        )
    for col_name in cols:
        if table.__pg_columns__[col_name].generated is not None:
            raise QueryBuildError(
                f"Cannot write generated column {col_name!r} in Merge.{clause} on {table.__name__}"
            )


@dataclass(frozen=True, kw_only=True, slots=True)
class Merge[TargetT: Table, SourceT: Table, RetT](_FilterableMixin):
    _table: type[TargetT]
    _source: MergeSourceSpec | None = None
    _on: tuple[tuple[str, str], ...] = ()
    _clauses: tuple[MergeClause, ...] = ()
    _returning: tuple[ReturningRef, ...] = ()
    _hydrate_table: bool = False
    _tag: str | None = None
    _timeout_ms: int | None = None
    _unfiltered_reason: str | None = None

    @overload
    def using[S: Table](self, source: type[S]) -> Merge[TargetT, S, RetT]: ...

    @overload
    def using(self, source: Select[Any]) -> Merge[TargetT, Any, RetT]: ...

    def using(self, source: type[Table] | Select[Any]) -> Merge[TargetT, Any, RetT]:
        resolved: MergeSourceSpec = (
            MergeSelectSource(stmt=source) if isinstance(source, Select) else source
        )
        return cast(Merge[TargetT, Any, RetT], replace(self, _source=resolved))

    def using_rows[S: Table](self, rows: Sequence[S]) -> Merge[TargetT, S, RetT]:
        """Merge directly from an inline `UNNEST(...)` batch in 1 RTT (zero staging table, O5)."""
        if not rows:
            raise QueryBuildError("Merge.using_rows(...) requires at least 1 row")
        row_tuple = tuple(rows)
        src_cls = type(row_tuple[0])
        return cast(
            Merge[TargetT, S, RetT],
            replace(self, _source=MergeUnnestSource(table=src_cls, rows=row_tuple)),
        )

    def on(self, *keys: Col[Any] | tuple[Col[Any], Col[Any]]) -> Merge[TargetT, SourceT, RetT]:
        pairs: list[tuple[str, str]] = []
        for k in keys:
            match k:
                case tuple():
                    left_col, right_col = k
                    pairs.append((left_col.name, right_col.name))
                case Col():
                    pairs.append((k.name, k.name))
                case _:
                    assert_never(k)
        return replace(self, _on=(*self._on, *pairs))

    def when_matched_update(self, **sets: Col[Any]) -> Merge[TargetT, SourceT, RetT]:
        _validate_merge_target_cols(self._table, sets, "when_matched_update")
        pairs = tuple((tcol, scol.name) for tcol, scol in sets.items())
        return replace(self, _clauses=(*self._clauses, MergeMatchedUpdate(sets=pairs)))

    def when_matched_delete(self) -> Merge[TargetT, SourceT, RetT]:
        return replace(self, _clauses=(*self._clauses, _MERGE_MATCHED_DELETE))

    def when_not_matched_insert(self, **cols: Col[Any]) -> Merge[TargetT, SourceT, RetT]:
        _validate_merge_target_cols(self._table, cols, "when_not_matched_insert")
        pairs = tuple((tcol, scol.name) for tcol, scol in cols.items())
        return replace(self, _clauses=(*self._clauses, MergeNotMatchedInsert(columns=pairs)))

    def when_not_matched_do_nothing(self) -> Merge[TargetT, SourceT, RetT]:
        return replace(self, _clauses=(*self._clauses, _MERGE_NOT_MATCHED_DO_NOTHING))

    @overload
    def returning(self, target: type[TargetT]) -> Merge[TargetT, SourceT, TargetT]: ...

    @overload
    def returning[T1](self, c1: Col[T1], /) -> Merge[TargetT, SourceT, tuple[T1]]: ...

    @overload
    def returning[T1, T2](
        self, c1: Col[T1], c2: Col[T2], /
    ) -> Merge[TargetT, SourceT, tuple[T1, T2]]: ...

    @overload
    def returning[T1, T2, T3](
        self, c1: Col[T1], c2: Col[T2], c3: Col[T3], /
    ) -> Merge[TargetT, SourceT, tuple[T1, T2, T3]]: ...

    @overload
    def returning[T1, T2, T3, T4](
        self, c1: Col[T1], c2: Col[T2], c3: Col[T3], c4: Col[T4], /
    ) -> Merge[TargetT, SourceT, tuple[T1, T2, T3, T4]]: ...

    @overload
    def returning[T1, T2, T3, T4, T5](
        self, c1: Col[T1], c2: Col[T2], c3: Col[T3], c4: Col[T4], c5: Col[T5], /
    ) -> Merge[TargetT, SourceT, tuple[T1, T2, T3, T4, T5]]: ...

    @overload
    def returning[T1, T2, T3, T4, T5, T6](
        self, c1: Col[T1], c2: Col[T2], c3: Col[T3], c4: Col[T4], c5: Col[T5], c6: Col[T6], /
    ) -> Merge[TargetT, SourceT, tuple[T1, T2, T3, T4, T5, T6]]: ...

    @overload
    def returning[T1, T2, T3, T4, T5, T6, T7](
        self,
        c1: Col[T1],
        c2: Col[T2],
        c3: Col[T3],
        c4: Col[T4],
        c5: Col[T5],
        c6: Col[T6],
        c7: Col[T7],
        /,
    ) -> Merge[TargetT, SourceT, tuple[T1, T2, T3, T4, T5, T6, T7]]: ...

    @overload
    def returning[T1, T2, T3, T4, T5, T6, T7, T8](
        self,
        c1: Col[T1],
        c2: Col[T2],
        c3: Col[T3],
        c4: Col[T4],
        c5: Col[T5],
        c6: Col[T6],
        c7: Col[T7],
        c8: Col[T8],
        /,
    ) -> Merge[TargetT, SourceT, tuple[T1, T2, T3, T4, T5, T6, T7, T8]]: ...

    @overload
    def returning(
        self, *targets: Col[Any] | ReturningRef
    ) -> Merge[TargetT, SourceT, tuple[Any, ...]]: ...

    def returning(self, *targets: Any) -> Merge[TargetT, SourceT, Any]:
        hydrate_table, refs = _normalize_returning(self._table, targets)
        return replace(self, _returning=refs, _hydrate_table=hydrate_table)

    def tag(self, op_name: str) -> Merge[TargetT, SourceT, RetT]:
        return replace(self, _tag=op_name)


type Statement[RetT] = (
    Select[RetT]
    | Insert[Any, RetT]
    | InsertMany[Any, RetT]
    | InsertSubtype[Any, RetT]
    | Update[Any, RetT]
    | Delete[Any, RetT]
    | Merge[Any, Any, RetT]
)


@overload
def select[T: Table](table: type[T]) -> Select[T]: ...


@overload
def select(table: CteTarget) -> Select[tuple[Any, ...]]: ...


def select(table: type[Table] | CteTarget) -> Select[Any]:
    if getattr(table, "__pg_is_cte__", False):
        cte_target = cast(CteTarget, table)
        return Select(_source=CteSource(name=cte_target.name))
    table_alias: str | None = getattr(table, "__pg_alias__", None)
    base_table: type[Table] = cast(type[Table], getattr(table, "__pg_alias_target__", table))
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
def select_expr[T1](c1: Col[T1], /) -> Select[tuple[T1]]: ...


@overload
def select_expr[T1, T2](c1: Col[T1], c2: Col[T2], /) -> Select[tuple[T1, T2]]: ...


@overload
def select_expr[T1, T2, T3](
    c1: Col[T1], c2: Col[T2], c3: Col[T3], /
) -> Select[tuple[T1, T2, T3]]: ...


@overload
def select_expr[T1, T2, T3, T4](
    c1: Col[T1], c2: Col[T2], c3: Col[T3], c4: Col[T4], /
) -> Select[tuple[T1, T2, T3, T4]]: ...


@overload
def select_expr[T1, T2, T3, T4, T5](
    c1: Col[T1], c2: Col[T2], c3: Col[T3], c4: Col[T4], c5: Col[T5], /
) -> Select[tuple[T1, T2, T3, T4, T5]]: ...


@overload
def select_expr[T1, T2, T3, T4, T5, T6](
    c1: Col[T1], c2: Col[T2], c3: Col[T3], c4: Col[T4], c5: Col[T5], c6: Col[T6], /
) -> Select[tuple[T1, T2, T3, T4, T5, T6]]: ...


@overload
def select_expr[T1, T2, T3, T4, T5, T6, T7](
    c1: Col[T1],
    c2: Col[T2],
    c3: Col[T3],
    c4: Col[T4],
    c5: Col[T5],
    c6: Col[T6],
    c7: Col[T7],
    /,
) -> Select[tuple[T1, T2, T3, T4, T5, T6, T7]]: ...


@overload
def select_expr[T1, T2, T3, T4, T5, T6, T7, T8](
    c1: Col[T1],
    c2: Col[T2],
    c3: Col[T3],
    c4: Col[T4],
    c5: Col[T5],
    c6: Col[T6],
    c7: Col[T7],
    c8: Col[T8],
    /,
) -> Select[tuple[T1, T2, T3, T4, T5, T6, T7, T8]]: ...


@overload
def select_expr(first: Expr | Col[Any], *rest: Expr | Col[Any]) -> Select[tuple[Any, ...]]: ...


def select_expr(first: Expr | Col[Any], *rest: Expr | Col[Any]) -> Select[tuple[Any, ...]]:
    """Build a table-less scalar `SELECT <expr>, ...` query without raw SQL."""
    expr_items: list[tuple[Any, str | None]] = []
    for it in (first, *rest):
        match it:
            case Col():
                expr_items.append((it._rust_col(), None))
            case Expr():
                expr_items.append((it._rust, it._alias))
            case _:
                assert_never(it)
    return Select(
        _source=_SCALAR_SOURCE,
        _projection=SelectedExprs(exprs=tuple(expr_items)),
    )


class UnsafeDmlError(QueryBuildError):
    """Raised when an UPDATE/DELETE lacks a WHERE clause or targets a `read_only=True` table."""


def _ensure_writable(table: type[Table], op: str) -> None:
    if table.__pg_read_only__:
        raise UnsafeDmlError(
            f"Cannot {op} read_only=True table {table.__name__!r} ({table.__pg_table__!r})"
        )


def insert[T: Table](table: type[T]) -> Insert[T, T]:
    _ensure_writable(table, "INSERT into")
    return Insert(_table=table)


def insert_subtype[T: Table](table: type[T], **values: Any) -> InsertSubtype[T, T]:
    _ensure_writable(table, "INSERT into")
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
    _ensure_writable(table, "INSERT into")
    return InsertMany(_table=table, _instances=tuple(instances))


def update[T: Table](table: type[T]) -> Update[T, T]:
    _ensure_writable(table, "UPDATE")
    return Update(_table=table)


def delete[T: Table](table: type[T]) -> Delete[T, T]:
    _ensure_writable(table, "DELETE from")
    return Delete(_table=table)


def merge[T: Table](target: type[T]) -> Merge[T, Any, T]:
    _ensure_writable(target, "MERGE into")
    return Merge(_table=target)
