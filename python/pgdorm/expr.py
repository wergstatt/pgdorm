from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, cast, overload

from pgdorm._pgdorm import RustExpr

if TYPE_CHECKING:
    from pgdorm.table import Col, Table

LockMode = Literal["update", "no_key_update", "share", "key_share"]
JoinKind = Literal["inner", "left"]


class JoinLintError(ValueError):
    """Raised when a join violates `JoinLint` (unindexed FK or non-symmetric `require_using`)."""


@dataclass(frozen=True, slots=True)
class OrderSpec:
    column: str
    descending: bool = False
    nulls_last: bool = False
    table: str | None = None


@dataclass(frozen=True, slots=True)
class JoinSpec:
    kind: JoinKind
    target: type[Table]
    using_cols: tuple[str, ...] | None
    on_pairs: tuple[tuple[str, str, str, str], ...] | None
    lint_warning: str | None = None


@dataclass(frozen=True, slots=True)
class ReturningRef:
    kind: Literal["col", "old", "new", "merge_action"]
    column: str


def old(col: Col[Any]) -> ReturningRef:
    return ReturningRef("old", col.name)


def new(col: Col[Any]) -> ReturningRef:
    return ReturningRef("new", col.name)


def merge_action() -> ReturningRef:
    return ReturningRef("merge_action", "")


@dataclass(frozen=True, slots=True)
class CurrvalRef:
    """1-RTT `currval(pg_get_serial_sequence(...))` ref for parent->child inserts."""

    table: type[Table]
    column: str


def currval(col: Col[int]) -> int:
    """Reference the most recently generated IDENTITY/SERIAL PK on this connection in 1 RTT."""
    return cast(int, CurrvalRef(col.owner, col.name))


def _normalize_returning(
    table: type[Table],
    targets: tuple[Any, ...],
) -> tuple[bool, tuple[ReturningRef, ...]]:
    """Return `(hydrate_as_table, returning_refs)`."""
    from pgdorm.table import Col as ColCls

    if len(targets) == 1 and targets[0] is table:
        return True, tuple(ReturningRef("col", name) for name in table.__pg_column_order__)

    refs: list[ReturningRef] = []
    for item in targets:
        if isinstance(item, ReturningRef):
            refs.append(item)
        elif isinstance(item, ColCls):
            refs.append(ReturningRef("col", item.name))
        else:
            raise TypeError(f"Invalid RETURNING target: {item!r}")
    return False, tuple(refs)


class Expr:
    """Immutable PostgreSQL expression backed by Rust's `pgdorm_compiler::Expr`."""

    __slots__ = ("_rust",)

    def __init__(self, rust_expr: RustExpr) -> None:
        self._rust = rust_expr

    def __and__(self, other: Expr) -> Expr:
        return Expr(RustExpr.binary(self._rust, "AND", other._rust))

    def __or__(self, other: Expr) -> Expr:
        return Expr(RustExpr.binary(self._rust, "OR", other._rust))

    def __invert__(self) -> Expr:
        return Expr(RustExpr.not_(self._rust))


def _coerce_rhs(col: Col[Any], other: Any) -> RustExpr:
    from pgdorm.table import Col as ColCls

    if isinstance(other, ColCls):
        return RustExpr.column(other.name, other.owner.__pg_table__)
    if isinstance(other, Expr):
        return other._rust
    return RustExpr.param(other, col.pg_type)


def _is_fk_indexed(table: type[Table], fk: dict[str, Any]) -> bool:
    if fk.get("auto_index", True):
        return True
    fk_cols = fk["columns"]
    pk_cols = [n for n in table.__pg_column_order__ if table.__pg_columns__[n].primary_key]
    if len(fk_cols) <= len(pk_cols) and pk_cols[: len(fk_cols)] == fk_cols:
        return True
    return len(fk_cols) == 1 and table.__pg_columns__[fk_cols[0]].unique


def _resolve_join(
    existing_tables: tuple[type[Table], ...],
    target: type[Table],
    *,
    kind: JoinKind,
    require_using: bool,
) -> JoinSpec:
    # Search FKs in either direction between `existing_tables` and `target`
    for left in existing_tables:
        # Case 1: target has FK pointing to left (joining child onto parent)
        for fk in target.__pg_resolved_fks__:
            if fk["ref_table"] == left.__pg_table__:
                t_cols: list[str] = fk["columns"]
                l_cols: list[str] = fk["ref_columns"]
                lint_msg = (
                    None
                    if _is_fk_indexed(target, fk)
                    else (
                        f"JoinLint: joining {left.__pg_table__!r} -> {target.__pg_table__!r} "
                        f"on unindexed FK ({', '.join(t_cols)}). Enable auto_index=True or call "
                        ".allow_seq_scan(reason=...)."
                    )
                )
                if t_cols == l_cols:
                    return JoinSpec(kind, target, tuple(t_cols), None, lint_msg)
                if require_using:
                    raise JoinLintError(
                        f"JoinLint(require_using=True): cannot use USING between "
                        f"{left.__pg_table__}({', '.join(l_cols)}) and "
                        f"{target.__pg_table__}({', '.join(t_cols)}) — column names differ"
                    )
                pairs = tuple(
                    (left.__pg_table__, lc, target.__pg_table__, tc)
                    for lc, tc in zip(l_cols, t_cols, strict=True)
                )
                return JoinSpec(kind, target, None, pairs, lint_msg)

        # Case 2: left has FK pointing to target (joining parent onto child)
        for fk in left.__pg_resolved_fks__:
            if fk["ref_table"] == target.__pg_table__:
                l_cols = fk["columns"]
                t_cols = fk["ref_columns"]
                if l_cols == t_cols:
                    return JoinSpec(kind, target, tuple(l_cols), None, None)
                if require_using:
                    raise JoinLintError(
                        f"JoinLint(require_using=True): cannot use USING between "
                        f"{left.__pg_table__}({', '.join(l_cols)}) and "
                        f"{target.__pg_table__}({', '.join(t_cols)}) — column names differ"
                    )
                pairs = tuple(
                    (left.__pg_table__, lc, target.__pg_table__, tc)
                    for lc, tc in zip(l_cols, t_cols, strict=True)
                )
                return JoinSpec(kind, target, None, pairs, None)

    raise JoinLintError(
        f"No foreign key relationship found between "
        f"{[t.__pg_table__ for t in existing_tables]} and {target.__pg_table__!r}"
    )


class Select[RetT]:
    __slots__ = (
        "_allow_seq_scan_reason",
        "_columns",
        "_filter",
        "_hydrate_table",
        "_joins",
        "_limit",
        "_order_by",
        "_table",
        "_tag",
    )

    def __init__(
        self,
        table: type[Table],
        *,
        columns: tuple[tuple[str | None, str], ...] | None = None,
        hydrate_table: bool = True,
        joins: tuple[JoinSpec, ...] = (),
        filter: Expr | None = None,
        order_by: tuple[OrderSpec, ...] = (),
        limit: int | None = None,
        tag: str | None = None,
        allow_seq_scan_reason: str | None = None,
    ) -> None:
        self._table = table
        self._columns = columns
        self._hydrate_table = hydrate_table
        self._joins = joins
        self._filter = filter
        self._order_by = order_by
        self._limit = limit
        self._tag = tag
        self._allow_seq_scan_reason = allow_seq_scan_reason

    def join(
        self,
        target: type[Table],
        *,
        kind: JoinKind = "inner",
        require_using: bool = False,
    ) -> Select[RetT]:
        existing = (self._table, *(j.target for j in self._joins))
        spec = _resolve_join(existing, target, kind=kind, require_using=require_using)
        return Select(
            self._table,
            columns=self._columns,
            hydrate_table=self._hydrate_table,
            joins=(*self._joins, spec),
            filter=self._filter,
            order_by=self._order_by,
            limit=self._limit,
            tag=self._tag,
            allow_seq_scan_reason=self._allow_seq_scan_reason,
        )

    def columns(self, *cols: Col[Any]) -> Select[tuple[Any, ...]]:
        projected = tuple((c.owner.__pg_table__, c.name) for c in cols)
        return Select(
            self._table,
            columns=projected,
            hydrate_table=False,
            joins=self._joins,
            filter=self._filter,
            order_by=self._order_by,
            limit=self._limit,
            tag=self._tag,
            allow_seq_scan_reason=self._allow_seq_scan_reason,
        )

    def allow_seq_scan(self, *, reason: str) -> Select[RetT]:
        if not reason.strip():
            raise ValueError("allow_seq_scan requires a non-empty reason")
        return Select(
            self._table,
            columns=self._columns,
            hydrate_table=self._hydrate_table,
            joins=self._joins,
            filter=self._filter,
            order_by=self._order_by,
            limit=self._limit,
            tag=self._tag,
            allow_seq_scan_reason=reason,
        )

    def where(self, predicate: Expr) -> Select[RetT]:
        combined = predicate if self._filter is None else (self._filter & predicate)
        return Select(
            self._table,
            columns=self._columns,
            hydrate_table=self._hydrate_table,
            joins=self._joins,
            filter=combined,
            order_by=self._order_by,
            limit=self._limit,
            tag=self._tag,
            allow_seq_scan_reason=self._allow_seq_scan_reason,
        )

    def order_by(self, *specs: OrderSpec) -> Select[RetT]:
        return Select(
            self._table,
            columns=self._columns,
            hydrate_table=self._hydrate_table,
            joins=self._joins,
            filter=self._filter,
            order_by=(*self._order_by, *specs),
            limit=self._limit,
            tag=self._tag,
            allow_seq_scan_reason=self._allow_seq_scan_reason,
        )

    def limit(self, n: int) -> Select[RetT]:
        return Select(
            self._table,
            columns=self._columns,
            hydrate_table=self._hydrate_table,
            joins=self._joins,
            filter=self._filter,
            order_by=self._order_by,
            limit=n,
            tag=self._tag,
            allow_seq_scan_reason=self._allow_seq_scan_reason,
        )

    def tag(self, op_name: str) -> Select[RetT]:
        return Select(
            self._table,
            columns=self._columns,
            hydrate_table=self._hydrate_table,
            joins=self._joins,
            filter=self._filter,
            order_by=self._order_by,
            limit=self._limit,
            tag=op_name,
            allow_seq_scan_reason=self._allow_seq_scan_reason,
        )


class Insert[T: "Table", RetT]:
    """Immutable `INSERT ... [ON CONFLICT ...] [RETURNING ...]` builder."""

    __slots__ = (
        "_hydrate_table",
        "_instance",
        "_on_conflict",
        "_returning",
        "_table",
        "_tag",
    )

    def __init__(
        self,
        table: type[T],
        instance: T | None = None,
        *,
        on_conflict: tuple[str, tuple[str, ...], str | None] | None = None,
        returning: tuple[ReturningRef, ...] = (),
        hydrate_table: bool = False,
        tag: str | None = None,
    ) -> None:
        self._table = table
        self._instance = instance
        self._on_conflict = on_conflict
        self._returning = returning
        self._hydrate_table = hydrate_table
        self._tag = tag

    def values(self, instance: T) -> Insert[T, RetT]:
        return Insert(
            self._table,
            instance,
            on_conflict=self._on_conflict,
            returning=self._returning,
            hydrate_table=self._hydrate_table,
            tag=self._tag,
        )

    def on_conflict_do_nothing(self, *target: Col[Any]) -> Insert[T, RetT]:
        return Insert(
            self._table,
            self._instance,
            on_conflict=("do_nothing", tuple(c.name for c in target), None),
            returning=self._returning,
            hydrate_table=self._hydrate_table,
            tag=self._tag,
        )

    def on_conflict_do_select(
        self,
        *target: Col[Any],
        for_lock: LockMode | None = None,
    ) -> Insert[T, RetT]:
        """PostgreSQL 19+: `ON CONFLICT (...) DO SELECT [FOR UPDATE|...]` atomic get-or-create!"""
        return Insert(
            self._table,
            self._instance,
            on_conflict=("do_select", tuple(c.name for c in target), for_lock),
            returning=self._returning,
            hydrate_table=self._hydrate_table,
            tag=self._tag,
        )

    @overload
    def returning(self, target: type[T]) -> Insert[T, T]: ...

    @overload
    def returning(self, *targets: Col[Any] | ReturningRef) -> Insert[T, tuple[Any, ...]]: ...

    def returning(self, *targets: Any) -> Insert[T, Any]:
        hydrate_table, refs = _normalize_returning(self._table, targets)
        return Insert(
            self._table,
            self._instance,
            on_conflict=self._on_conflict,
            returning=refs,
            hydrate_table=hydrate_table,
            tag=self._tag,
        )

    def tag(self, op_name: str) -> Insert[T, RetT]:
        return Insert(
            self._table,
            self._instance,
            on_conflict=self._on_conflict,
            returning=self._returning,
            hydrate_table=self._hydrate_table,
            tag=op_name,
        )


class InsertMany[T: "Table", RetT]:
    """Bulk `INSERT ... SELECT FROM unnest(...) WITH ORDINALITY` builder."""

    __slots__ = ("_hydrate_table", "_instances", "_returning", "_table", "_tag")

    def __init__(
        self,
        table: type[T],
        instances: Sequence[T],
        *,
        returning: tuple[ReturningRef, ...] = (),
        hydrate_table: bool = False,
        tag: str | None = None,
    ) -> None:
        self._table = table
        self._instances = tuple(instances)
        self._returning = returning
        self._hydrate_table = hydrate_table
        self._tag = tag

    @overload
    def returning(self, target: type[T]) -> InsertMany[T, T]: ...

    @overload
    def returning(self, *targets: Col[Any] | ReturningRef) -> InsertMany[T, tuple[Any, ...]]: ...

    def returning(self, *targets: Any) -> InsertMany[T, Any]:
        hydrate_table, refs = _normalize_returning(self._table, targets)
        return InsertMany(
            self._table,
            self._instances,
            returning=refs,
            hydrate_table=hydrate_table,
            tag=self._tag,
        )

    def tag(self, op_name: str) -> InsertMany[T, RetT]:
        return InsertMany(
            self._table,
            self._instances,
            returning=self._returning,
            hydrate_table=self._hydrate_table,
            tag=op_name,
        )


class Update[T: "Table", RetT]:
    """Immutable `UPDATE ... SET ... WHERE ... RETURNING` builder."""

    __slots__ = ("_filter", "_hydrate_table", "_returning", "_sets", "_table", "_tag")

    def __init__(
        self,
        table: type[T],
        *,
        sets: tuple[tuple[str, Any], ...] = (),
        filter: Expr | None = None,
        returning: tuple[ReturningRef, ...] = (),
        hydrate_table: bool = False,
        tag: str | None = None,
    ) -> None:
        self._table = table
        self._sets = sets
        self._filter = filter
        self._returning = returning
        self._hydrate_table = hydrate_table
        self._tag = tag

    def set(self, **values: Any) -> Update[T, RetT]:
        merged = dict(self._sets)
        merged.update(values)
        unknown = set(merged) - set(self._table.__pg_columns__)
        if unknown:
            raise AttributeError(f"Unknown columns on {self._table.__name__}: {sorted(unknown)}")
        for col_name in merged:
            if self._table.__pg_columns__[col_name].generated is not None:
                raise ValueError(f"Cannot UPDATE generated column {col_name!r}")
        ordered = tuple(
            (name, merged[name]) for name in self._table.__pg_column_order__ if name in merged
        )
        return Update(
            self._table,
            sets=ordered,
            filter=self._filter,
            returning=self._returning,
            hydrate_table=self._hydrate_table,
            tag=self._tag,
        )

    def where(self, predicate: Expr) -> Update[T, RetT]:
        combined = predicate if self._filter is None else (self._filter & predicate)
        return Update(
            self._table,
            sets=self._sets,
            filter=combined,
            returning=self._returning,
            hydrate_table=self._hydrate_table,
            tag=self._tag,
        )

    @overload
    def returning(self, target: type[T]) -> Update[T, T]: ...

    @overload
    def returning(self, *targets: Col[Any] | ReturningRef) -> Update[T, tuple[Any, ...]]: ...

    def returning(self, *targets: Any) -> Update[T, Any]:
        hydrate_table, refs = _normalize_returning(self._table, targets)
        return Update(
            self._table,
            sets=self._sets,
            filter=self._filter,
            returning=refs,
            hydrate_table=hydrate_table,
            tag=self._tag,
        )

    def tag(self, op_name: str) -> Update[T, RetT]:
        return Update(
            self._table,
            sets=self._sets,
            filter=self._filter,
            returning=self._returning,
            hydrate_table=self._hydrate_table,
            tag=op_name,
        )


class Delete[T: "Table", RetT]:
    """Immutable `DELETE FROM ... WHERE ... RETURNING` builder."""

    __slots__ = ("_filter", "_hydrate_table", "_returning", "_table", "_tag")

    def __init__(
        self,
        table: type[T],
        *,
        filter: Expr | None = None,
        returning: tuple[ReturningRef, ...] = (),
        hydrate_table: bool = False,
        tag: str | None = None,
    ) -> None:
        self._table = table
        self._filter = filter
        self._returning = returning
        self._hydrate_table = hydrate_table
        self._tag = tag

    def where(self, predicate: Expr) -> Delete[T, RetT]:
        combined = predicate if self._filter is None else (self._filter & predicate)
        return Delete(
            self._table,
            filter=combined,
            returning=self._returning,
            hydrate_table=self._hydrate_table,
            tag=self._tag,
        )

    @overload
    def returning(self, target: type[T]) -> Delete[T, T]: ...

    @overload
    def returning(self, *targets: Col[Any] | ReturningRef) -> Delete[T, tuple[Any, ...]]: ...

    def returning(self, *targets: Any) -> Delete[T, Any]:
        hydrate_table, refs = _normalize_returning(self._table, targets)
        return Delete(
            self._table,
            filter=self._filter,
            returning=refs,
            hydrate_table=hydrate_table,
            tag=self._tag,
        )

    def tag(self, op_name: str) -> Delete[T, RetT]:
        return Delete(
            self._table,
            filter=self._filter,
            returning=self._returning,
            hydrate_table=self._hydrate_table,
            tag=op_name,
        )


class Merge[TargetT: "Table", SourceT: "Table", RetT]:
    __slots__ = (
        "_clauses",
        "_hydrate_table",
        "_on",
        "_returning",
        "_source",
        "_table",
        "_tag",
    )

    def __init__(
        self,
        target: type[TargetT],
        *,
        source: type[SourceT] | None = None,
        on: tuple[tuple[str, str], ...] = (),
        clauses: tuple[tuple[bool, str, tuple[tuple[str, str], ...]], ...] = (),
        returning: tuple[ReturningRef, ...] = (),
        hydrate_table: bool = False,
        tag: str | None = None,
    ) -> None:
        self._table = target
        self._source = source
        self._on = on
        self._clauses = clauses
        self._returning = returning
        self._hydrate_table = hydrate_table
        self._tag = tag

    def using[S: "Table"](self, source: type[S]) -> Merge[TargetT, S, RetT]:
        return Merge(
            self._table,
            source=source,
            on=self._on,
            clauses=self._clauses,
            returning=self._returning,
            hydrate_table=self._hydrate_table,
            tag=self._tag,
        )

    def on(self, *keys: Col[Any] | tuple[Col[Any], Col[Any]]) -> Merge[TargetT, SourceT, RetT]:
        pairs: list[tuple[str, str]] = []
        for k in keys:
            if isinstance(k, tuple):
                pairs.append((k[0].name, k[1].name))
            else:
                pairs.append((k.name, k.name))
        return Merge(
            self._table,
            source=self._source,
            on=(*self._on, *pairs),
            clauses=self._clauses,
            returning=self._returning,
            hydrate_table=self._hydrate_table,
            tag=self._tag,
        )

    def when_matched_update(self, **sets: Col[Any]) -> Merge[TargetT, SourceT, RetT]:
        pairs = tuple((tcol, scol.name) for tcol, scol in sets.items())
        return Merge(
            self._table,
            source=self._source,
            on=self._on,
            clauses=(*self._clauses, (True, "update", pairs)),
            returning=self._returning,
            hydrate_table=self._hydrate_table,
            tag=self._tag,
        )

    def when_matched_delete(self) -> Merge[TargetT, SourceT, RetT]:
        return Merge(
            self._table,
            source=self._source,
            on=self._on,
            clauses=(*self._clauses, (True, "delete", ())),
            returning=self._returning,
            hydrate_table=self._hydrate_table,
            tag=self._tag,
        )

    def when_not_matched_insert(self, **cols: Col[Any]) -> Merge[TargetT, SourceT, RetT]:
        pairs = tuple((tcol, scol.name) for tcol, scol in cols.items())
        return Merge(
            self._table,
            source=self._source,
            on=self._on,
            clauses=(*self._clauses, (False, "insert", pairs)),
            returning=self._returning,
            hydrate_table=self._hydrate_table,
            tag=self._tag,
        )

    def when_not_matched_do_nothing(self) -> Merge[TargetT, SourceT, RetT]:
        return Merge(
            self._table,
            source=self._source,
            on=self._on,
            clauses=(*self._clauses, (False, "do_nothing", ())),
            returning=self._returning,
            hydrate_table=self._hydrate_table,
            tag=self._tag,
        )

    @overload
    def returning(self, target: type[TargetT]) -> Merge[TargetT, SourceT, TargetT]: ...

    @overload
    def returning(
        self, *targets: Col[Any] | ReturningRef
    ) -> Merge[TargetT, SourceT, tuple[Any, ...]]: ...

    def returning(self, *targets: Any) -> Merge[TargetT, SourceT, Any]:
        hydrate_table, refs = _normalize_returning(self._table, targets)
        return Merge(
            self._table,
            source=self._source,
            on=self._on,
            clauses=self._clauses,
            returning=refs,
            hydrate_table=hydrate_table,
            tag=self._tag,
        )

    def tag(self, op_name: str) -> Merge[TargetT, SourceT, RetT]:
        return Merge(
            self._table,
            source=self._source,
            on=self._on,
            clauses=self._clauses,
            returning=self._returning,
            hydrate_table=self._hydrate_table,
            tag=op_name,
        )


type Statement[RetT] = (
    Select[Any]
    | Insert[Any, RetT]
    | InsertMany[Any, RetT]
    | Update[Any, RetT]
    | Delete[Any, RetT]
    | Merge[Any, Any, RetT]
)


def select[T: "Table"](table: type[T]) -> Select[T]:
    return Select(table)


def insert[T: "Table"](table: type[T]) -> Insert[T, T]:
    return Insert(table)


def insert_many[T: "Table"](table: type[T], instances: Sequence[T]) -> InsertMany[T, T]:
    return InsertMany(table, instances)


def update[T: "Table"](table: type[T]) -> Update[T, T]:
    return Update(table)


def delete[T: "Table"](table: type[T]) -> Delete[T, T]:
    return Delete(table)


def merge[T: "Table"](target: type[T]) -> Merge[T, Any, T]:
    return Merge(target)
