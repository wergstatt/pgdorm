from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal, cast, overload

from pgdorm.query._joins import JoinKind, JoinSpec, resolve_join
from pgdorm.schema import UNSET, Col, Expr, OrderSpec, Table, TableRef

LockMode = Literal["update", "no_key_update", "share", "key_share"]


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
        return True, tuple(
            ReturningRef(kind="col", column=name) for name in table.__pg_column_order__
        )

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
class Select[RetT]:
    _table: type[Table]
    _columns: tuple[tuple[str | None, str], ...] | None = None
    _hydrate_table: bool = True
    _joins: tuple[JoinSpec, ...] = ()
    _filter: Expr | None = None
    _order_by: tuple[OrderSpec, ...] = ()
    _limit: int | None = None
    _tag: str | None = None
    _allow_seq_scan_reason: str | None = None

    def join(
        self,
        target: type[Table],
        *,
        kind: JoinKind = "inner",
        on: Col[Any] | tuple[Col[Any], ...] | None = None,
        require_using: bool = False,
    ) -> Select[RetT]:
        existing = (self._table, *(j.target for j in self._joins))
        spec = resolve_join(existing, target, kind=kind, on=on, require_using=require_using)
        return replace(self, _joins=(*self._joins, spec))

    def columns(self, *cols: Col[Any]) -> Select[tuple[Any, ...]]:
        projected = tuple((c.owner.__pg_table__, c.name) for c in cols)
        return cast(
            Select[tuple[Any, ...]],
            replace(self, _columns=projected, _hydrate_table=False),
        )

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
class Insert[T: Table, RetT]:
    _table: type[T]
    _instance: T | None = None
    _on_conflict: tuple[str, tuple[str, ...], str | None] | None = None
    _returning: tuple[ReturningRef, ...] = ()
    _hydrate_table: bool = False
    _tag: str | None = None

    def values(self, instance: T) -> Insert[T, RetT]:
        return replace(self, _instance=instance)

    def on_conflict_do_nothing(self, *target: Col[Any]) -> Insert[T, RetT]:
        return replace(self, _on_conflict=("do_nothing", tuple(c.name for c in target), None))

    def on_conflict_do_select(
        self,
        *target: Col[Any],
        for_lock: LockMode | None = None,
    ) -> Insert[T, RetT]:
        return replace(self, _on_conflict=("do_select", tuple(c.name for c in target), for_lock))

    @overload
    def returning(self, target: type[T]) -> Insert[T, T]: ...

    @overload
    def returning(self, *targets: Col[Any] | ReturningRef) -> Insert[T, tuple[Any, ...]]: ...

    def returning(self, *targets: Any) -> Insert[T, Any]:
        hydrate_table, refs = _normalize_returning(self._table, targets)
        return replace(self, _returning=refs, _hydrate_table=hydrate_table)

    def tag(self, op_name: str) -> Insert[T, RetT]:
        return replace(self, _tag=op_name)


@dataclass(frozen=True, kw_only=True, slots=True)
class InsertMany[T: Table, RetT]:
    _table: type[T]
    _instances: tuple[T, ...]
    _returning: tuple[ReturningRef, ...] = ()
    _hydrate_table: bool = False
    _tag: str | None = None

    @overload
    def returning(self, target: type[T]) -> InsertMany[T, T]: ...

    @overload
    def returning(self, *targets: Col[Any] | ReturningRef) -> InsertMany[T, tuple[Any, ...]]: ...

    def returning(self, *targets: Any) -> InsertMany[T, Any]:
        hydrate_table, refs = _normalize_returning(self._table, targets)
        return replace(self, _returning=refs, _hydrate_table=hydrate_table)

    def tag(self, op_name: str) -> InsertMany[T, RetT]:
        return replace(self, _tag=op_name)


@dataclass(frozen=True, kw_only=True, slots=True)
class InsertSubtype[T: Table, RetT]:
    _table: type[T]
    _values: tuple[tuple[str, Any], ...]
    _returning: tuple[ReturningRef, ...] = ()
    _hydrate_table: bool = False
    _tag: str | None = None

    @overload
    def returning(self, target: type[T]) -> InsertSubtype[T, T]: ...

    @overload
    def returning(self, *targets: Col[Any] | ReturningRef) -> InsertSubtype[T, tuple[Any, ...]]: ...

    def returning(self, *targets: Any) -> InsertSubtype[T, Any]:
        hydrate_table, refs = _normalize_returning(self._table, targets)
        return replace(self, _returning=refs, _hydrate_table=hydrate_table)

    def tag(self, op_name: str) -> InsertSubtype[T, RetT]:
        return replace(self, _tag=op_name)


@dataclass(frozen=True, kw_only=True, slots=True)
class Update[T: Table, RetT]:
    _table: type[T]
    _sets: tuple[tuple[str, Any], ...] = ()
    _filter: Expr | None = None
    _returning: tuple[ReturningRef, ...] = ()
    _hydrate_table: bool = False
    _tag: str | None = None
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
    def returning(self, *targets: Col[Any] | ReturningRef) -> Update[T, tuple[Any, ...]]: ...

    def returning(self, *targets: Any) -> Update[T, Any]:
        hydrate_table, refs = _normalize_returning(self._table, targets)
        return replace(self, _returning=refs, _hydrate_table=hydrate_table)

    def tag(self, op_name: str) -> Update[T, RetT]:
        return replace(self, _tag=op_name)


@dataclass(frozen=True, kw_only=True, slots=True)
class Delete[T: Table, RetT]:
    _table: type[T]
    _filter: Expr | None = None
    _returning: tuple[ReturningRef, ...] = ()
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
    def returning(self, target: type[T]) -> Delete[T, T]: ...

    @overload
    def returning(self, *targets: Col[Any] | ReturningRef) -> Delete[T, tuple[Any, ...]]: ...

    def returning(self, *targets: Any) -> Delete[T, Any]:
        hydrate_table, refs = _normalize_returning(self._table, targets)
        return replace(self, _returning=refs, _hydrate_table=hydrate_table)

    def tag(self, op_name: str) -> Delete[T, RetT]:
        return replace(self, _tag=op_name)


@dataclass(frozen=True, kw_only=True, slots=True)
class Merge[TargetT: Table, SourceT: Table, RetT]:
    _table: type[TargetT]
    _source: type[SourceT] | None = None
    _on: tuple[tuple[str, str], ...] = ()
    _clauses: tuple[tuple[bool, str, tuple[tuple[str, str], ...]], ...] = ()
    _returning: tuple[ReturningRef, ...] = ()
    _hydrate_table: bool = False
    _tag: str | None = None

    def using[S: Table](self, source: type[S]) -> Merge[TargetT, S, RetT]:
        return cast(Merge[TargetT, S, RetT], replace(self, _source=cast(Any, source)))

    def on(self, *keys: Col[Any] | tuple[Col[Any], Col[Any]]) -> Merge[TargetT, SourceT, RetT]:
        pairs: list[tuple[str, str]] = []
        for k in keys:
            match k:
                case (Col() as left_col, Col() as right_col):
                    pairs.append((left_col.name, right_col.name))
                case Col():
                    pairs.append((k.name, k.name))
        return replace(self, _on=(*self._on, *pairs))

    def when_matched_update(self, **sets: Col[Any]) -> Merge[TargetT, SourceT, RetT]:
        pairs = tuple((tcol, scol.name) for tcol, scol in sets.items())
        return replace(self, _clauses=(*self._clauses, (True, "update", pairs)))

    def when_matched_delete(self) -> Merge[TargetT, SourceT, RetT]:
        return replace(self, _clauses=(*self._clauses, (True, "delete", ())))

    def when_not_matched_insert(self, **cols: Col[Any]) -> Merge[TargetT, SourceT, RetT]:
        pairs = tuple((tcol, scol.name) for tcol, scol in cols.items())
        return replace(self, _clauses=(*self._clauses, (False, "insert", pairs)))

    def when_not_matched_do_nothing(self) -> Merge[TargetT, SourceT, RetT]:
        return replace(self, _clauses=(*self._clauses, (False, "do_nothing", ())))

    @overload
    def returning(self, target: type[TargetT]) -> Merge[TargetT, SourceT, TargetT]: ...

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


def select[T: Table](table: type[T]) -> Select[T]:
    joins: list[JoinSpec] = []
    cur: type[Table] = table
    while cur.__pg_cti_parent__ is not None:
        parent = cur.__pg_cti_parent__
        pk_name = cur.__pg_cti_pk__
        assert pk_name is not None
        joins.append(JoinSpec(kind="inner", target=parent, using_cols=(pk_name,)))
        cur = parent
    return Select(_table=table, _joins=tuple(joins))


def insert[T: Table](table: type[T]) -> Insert[T, T]:
    return Insert(_table=table)


def insert_subtype[T: Table](table: type[T], **values: Any) -> InsertSubtype[T, T]:
    if table.__pg_cti_parent__ is None:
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
    return InsertMany(_table=table, _instances=tuple(instances))


def update[T: Table](table: type[T]) -> Update[T, T]:
    return Update(_table=table)


def delete[T: Table](table: type[T]) -> Delete[T, T]:
    return Delete(_table=table)


def merge[T: Table](target: type[T]) -> Merge[T, Any, T]:
    return Merge(_table=target)
