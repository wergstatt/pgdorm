import dataclasses
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Literal, Self, assert_never, cast, overload

from pgdorm._pgdorm import RustExpr
from pgdorm.model import (
    UNSET,
    Col,
    ColBase,
    CtiSubtypeInfo,
    Expr,
    ExprBase,
    OrderSpec,
    ParamRefBase,
    PgValue,
    QueryBuildError,
    Table,
    TableRef,
    UnsetType,
    unwrap_table_alias,
)
from pgdorm.query._agg import GroupBySpec, RowLockWait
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

LockMode = Literal["update", "no_key_update", "share", "key_share"]
type ResultRow = tuple[PgValue, ...]


class UnsafeDmlError(QueryBuildError):
    """Raised when an UPDATE/DELETE lacks a WHERE clause or targets a `read_only=True` table."""


def ensure_writable(table: type[Table], op: str) -> None:
    if table.__pg_read_only__:
        raise UnsafeDmlError(
            f"Cannot {op} read_only=True table {table.__name__!r} ({table.__pg_table__!r})"
        )


type QueryRow = Table | ResultRow
type UpdateValue = PgValue | ExprBase | ColBase | ParamRefBase


class Executable[RetT]:
    """Covariant base for any compilable pgdorm statement yielding rows of type `RetT`."""

    __slots__ = ()

    def _row_type(self) -> RetT:
        raise NotImplementedError  # pragma: no cover


class ReadQuery[RetT](Executable[RetT]):
    """Covariant base for read-only queries allowed on `ReadPool` and `ReadTransaction`."""

    __slots__ = ()


def _parse_timeout_ms(timeout: float | int | timedelta) -> int:
    secs = timeout.total_seconds() if isinstance(timeout, timedelta) else float(timeout)
    if not math.isfinite(secs) or secs <= 0:
        raise ValueError(f"statement timeout must be a positive finite duration, got {timeout!r}")
    return max(1, round(secs * 1000))


@dataclass(frozen=True, kw_only=True, slots=True)
class _TimeoutMixin:
    _timeout_ms: int | None = None

    def timeout(self, duration: float | int | timedelta) -> Self:
        """Apply a per-statement PostgreSQL `statement_timeout` fused at 0 extra RTT."""
        return replace(self, _timeout_ms=_parse_timeout_ms(duration))


def _require_unfiltered_reason(reason: str) -> str:
    if not reason.strip():
        raise ValueError("unfiltered requires a non-empty reason")
    return reason


@dataclass(frozen=True, kw_only=True, slots=True)
class _FilterableMixin(_TimeoutMixin):
    _unfiltered_reason: str | None = None

    def unfiltered(self, *, reason: str) -> Self:
        """Bypass declarative table `default_filter`s (never bypasses STI discriminator scope)."""
        return replace(self, _unfiltered_reason=_require_unfiltered_reason(reason))


@dataclass(frozen=True, kw_only=True, slots=True)
class _TaggableMixin(_TimeoutMixin):
    _tag: str | None = None

    def tag(self, op_name: str) -> Self:
        return replace(self, _tag=op_name)


def row_model_fields(model: type[object]) -> tuple[str, ...]:
    """Validate a `.into(RowModel)` target and return its ordered field names (ER4)."""
    if issubclass(model, Table):
        raise TypeError(
            f"{model.__name__} is a pg.Table; select it directly with pg.select({model.__name__}) "
            "instead of .into(...)"
        )
    if dataclasses.is_dataclass(model):
        return tuple(f.name for f in dataclasses.fields(model))
    nt_fields: object = getattr(model, "_fields", None)
    if issubclass(model, tuple) and isinstance(nt_fields, tuple):
        return tuple(str(f) for f in nt_fields)
    model_fields: object = getattr(model, "model_fields", None)
    if isinstance(model_fields, Mapping):
        return tuple(str(k) for k in model_fields)
    raise TypeError(
        f".into(...) requires a @dataclass, NamedTuple, or Pydantic BaseModel, got {model!r}"
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class Returning[RetT](_TimeoutMixin, Executable[RetT]):
    """Terminal DML statement with a `RETURNING` clause yielding rows of type `RetT`."""

    _stmt: _TaggableMixin
    _into: type[object] | None = None

    def into[M](self, model: type[M]) -> Returning[M]:
        """Hydrate returned columns by name into a `@dataclass`, `NamedTuple`, or `BaseModel`."""
        row_model_fields(model)
        return Returning(_stmt=self._stmt, _timeout_ms=self._timeout_ms, _into=model)

    def tag(self, op_name: str) -> Returning[RetT]:
        return replace(self, _stmt=self._stmt.tag(op_name))


@dataclass(frozen=True, kw_only=True, slots=True)
class _ReturningMixin[T: Table](_TaggableMixin):
    _table: type[T]
    _returning: tuple[ReturningRefBase, ...] = ()
    _hydrate_table: bool = False

    @overload
    def returning(self, target: type[T], /) -> Returning[T]: ...

    @overload
    def returning[T1: PgValue](self, c1: ReturningExpr[T1], /) -> Returning[tuple[T1]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], /
    ) -> Returning[tuple[T1, T2]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], c3: ReturningExpr[T3], /
    ) -> Returning[tuple[T1, T2, T3]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4]]: ...

    @overload
    def returning(self, *targets: ColBase | ReturningRefBase) -> Returning[ResultRow]: ...

    def returning(self, *targets: ReturningTarget) -> Returning[T | ResultRow]:
        hydrate_table, refs = normalize_returning(self._table, targets)
        return Returning(
            _stmt=replace(self, _returning=refs, _hydrate_table=hydrate_table),
            _timeout_ms=self._timeout_ms,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class _FilterableReturningMixin[T: Table](_ReturningMixin[T]):
    _unfiltered_reason: str | None = None

    def unfiltered(self, *, reason: str) -> Self:
        """Bypass declarative table `default_filter`s (never bypasses STI discriminator scope)."""
        return replace(self, _unfiltered_reason=_require_unfiltered_reason(reason))


def quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


@dataclass(frozen=True, kw_only=True, slots=True)
class ReturningRefBase:
    kind: Literal["col", "old", "new", "merge_action"]
    column: str


class ReturningRef[T = PgValue](ReturningRefBase):
    __slots__ = ()


def old[T: PgValue](col: Col[T]) -> ReturningRef[T]:
    return ReturningRef(kind="old", column=col.name)


def new[T: PgValue](col: Col[T]) -> ReturningRef[T]:
    return ReturningRef(kind="new", column=col.name)


def merge_action() -> ReturningRef[str]:
    return ReturningRef(kind="merge_action", column="")


@dataclass(frozen=True, kw_only=True, slots=True)
class CurrvalRef:
    table: TableRef
    column: str


def currval(col: Col[int]) -> int:
    # typing-boundary: CurrvalRef sentinel typed as int for inline Table(fk=pg.currval(...))
    return cast(int, CurrvalRef(table=col.owner, column=col.name))


type ReturningExpr[T: PgValue] = Col[T] | ReturningRef[T]
type ProjectableExpr[T: PgValue] = Col[T] | Expr[T]
type ReturningTarget = type[Table] | ColBase | ReturningRefBase


def normalize_returning(
    table: type[Table],
    targets: tuple[ReturningTarget, ...],
) -> tuple[bool, tuple[ReturningRefBase, ...]]:
    if len(targets) == 1 and targets[0] is table:
        cols: list[ReturningRefBase] = [
            ReturningRef(kind="col", column=name) for name in table.__pg_column_order__
        ]
        if table.__pg_optimistic_lock__:
            cols.append(ReturningRef(kind="col", column="xmin"))
        return True, tuple(cols)

    refs: list[ReturningRefBase] = []
    for item in targets:
        match item:
            case ReturningRefBase():
                refs.append(item)
            case ColBase():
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
    exprs: tuple[tuple[RustExpr, str | None], ...]


type Projection = AllTableCols | SelectedCols | SelectedExprs

_ALL_TABLE_COLS = AllTableCols()
_SCALAR_SOURCE = ScalarSource()


def _extract_cte_join_col(
    item: ColBase | ExprBase, *, side: str, default_qual: str = ""
) -> tuple[str, str]:
    raw: object = item  # typing-boundary: runtime guard for untyped callers
    if isinstance(raw, ColBase):
        return raw.qualifier, raw.name
    if isinstance(raw, ExprBase) and raw._col_ref is not None:
        return raw._col_ref[0] or default_qual, raw._col_ref[1]
    raise TypeError(f"Unsupported {side} join column: {item!r}")


@dataclass(frozen=True, kw_only=True, slots=True)
class Select[RetT](_FilterableMixin, ReadQuery[RetT]):
    _source: FromSource
    _projection: Projection = _ALL_TABLE_COLS
    _joins: tuple[JoinSpec, ...] = ()
    _filter: Expr[bool] | None = None
    _group_by: tuple[GroupBySpec, ...] = ()
    _having: Expr[bool] | None = None
    _qualify: Expr[bool] | None = None
    _order_by: tuple[OrderSpec, ...] = ()
    _limit: int | None = None
    _for_lock: RowLockSpec | None = None
    _tag: str | None = None
    _allow_seq_scan_reason: str | None = None
    _into: type[object] | None = None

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
        left: ColBase | ExprBase,
        right: ColBase | ExprBase,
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

    def _retype[NewRetT](
        self,
        *,
        projection: Projection | UnsetType = UNSET,
        into: type[object] | UnsetType | None = UNSET,
    ) -> Select[NewRetT]:
        return Select(
            _timeout_ms=self._timeout_ms,
            _unfiltered_reason=self._unfiltered_reason,
            _source=self._source,
            _projection=self._projection if isinstance(projection, UnsetType) else projection,
            _joins=self._joins,
            _filter=self._filter,
            _group_by=self._group_by,
            _having=self._having,
            _qualify=self._qualify,
            _order_by=self._order_by,
            _limit=self._limit,
            _for_lock=self._for_lock,
            _tag=self._tag,
            _allow_seq_scan_reason=self._allow_seq_scan_reason,
            _into=self._into if isinstance(into, UnsetType) else into,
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
    def columns(self, *items: ColBase | ExprBase) -> Select[ResultRow]: ...

    def columns(self, *items: ColBase | ExprBase) -> Select[ResultRow]:
        col_items = [it for it in items if isinstance(it, ColBase)]
        if len(col_items) == len(items):
            projected = tuple((c.qualifier, c.name) for c in col_items)
            return self._retype(projection=SelectedCols(cols=projected))
        expr_items: list[tuple[RustExpr, str | None]] = []
        for it in items:
            match it:
                case ColBase():
                    expr_items.append((it._rust_col(), None))
                case ExprBase():
                    expr_items.append((it._rust, it._alias))
                case _:
                    assert_never(it)
        return self._retype(projection=SelectedExprs(exprs=tuple(expr_items)))

    def into[M](self, model: type[M]) -> Select[M]:
        """Hydrate rows by column name into a `@dataclass`, `NamedTuple`, or `BaseModel` (ER4).

        When called on a single-table `Select` without `.columns(...)`, auto-projects only the
        fields declared on `model` and validates each field exists on the table.
        """
        fields = row_model_fields(model)
        if isinstance(self._projection, AllTableCols) and isinstance(self._source, TableSource):
            tbl = self._source.table
            missing = [f for f in fields if f not in tbl.__pg_columns__]
            if missing:
                raise QueryBuildError(
                    f"Row model {model.__name__} field(s) {missing} do not exist on "
                    f"{tbl.__name__}; call .columns(...) with explicit aliases before .into(...)"
                )
            qual = self._source.alias
            projected = tuple((qual or tbl.__pg_columns__[f].owner.__pg_table__, f) for f in fields)
            return self._retype(projection=SelectedCols(cols=projected), into=model)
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

    def where(self, predicate: Expr[bool]) -> Select[RetT]:
        combined = predicate if self._filter is None else (self._filter & predicate)
        return replace(self, _filter=combined)

    def order_by(self, *specs: OrderSpec) -> Select[RetT]:
        return replace(self, _order_by=(*self._order_by, *specs))

    def limit(self, n: int) -> Select[RetT]:
        return replace(self, _limit=n)

    def tag(self, op_name: str) -> Select[RetT]:
        return replace(self, _tag=op_name)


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
    expr_items: list[tuple[RustExpr, str | None]] = []
    for it in (first, *rest):
        match it:
            case ColBase():
                expr_items.append((it._rust_col(), None))
            case ExprBase():
                expr_items.append((it._rust, it._alias))
            case _:
                assert_never(it)
    return Select(
        _source=_SCALAR_SOURCE,
        _projection=SelectedExprs(exprs=tuple(expr_items)),
    )
