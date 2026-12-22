from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import ClassVar, overload

from pgdorm._pgdorm import RustExpr
from pgdorm.enums import SetOpKind
from pgdorm.model import (
    SYSTEM_XID_COLS,
    Col,
    NamedExpr,
    PgValue,
    QueryBuildError,
    Table,
)
from pgdorm.query._ast._select import Select
from pgdorm.query._clauses import (
    CycleClause,
    Executable,
    ReadQuery,
    ResultRow,
    Returning,
    ReturningRefBase,
    SearchClause,
    _OrderLimitMixin,
    _ReturningMixin,
    _TaggableMixin,
    build_projected_cols_map,
    extract_select_projected_cols,
    resolve_projected_col_ref,
    row_model_fields,
)


class _CteColMixin:
    __slots__ = ()
    __pg_is_cte__: ClassVar[bool] = True
    name: str
    _projected_cols: frozendict[str, str | None]

    def __getitem__[T](self, key: Col[T] | NamedExpr[T]) -> NamedExpr[T]:
        return resolve_projected_col_ref(f"CTE {self.name!r}", self.name, self._projected_cols, key)

    @overload
    def col[R: PgValue](self, col_name: str, py_type: type[R]) -> NamedExpr[R]: ...

    @overload
    def col(self, col_name: str, py_type: None = None) -> NamedExpr[PgValue]: ...

    def col[R: PgValue](
        self, col_name: str, py_type: type[R] | None = None
    ) -> NamedExpr[R] | NamedExpr[PgValue]:
        """Reference a projected CTE column by string name (with optional static return type)."""
        del py_type
        if not isinstance(col_name, str) or not col_name.strip():
            raise QueryBuildError(f"CTE {self.name!r}.col(...) requires a non-empty column name")
        if self._projected_cols and col_name not in self._projected_cols:
            raise QueryBuildError(
                f"CTE {self.name!r} does not project column {col_name!r}; "
                f"available columns: {sorted(self._projected_cols)}"
            )
        pg_ty = self._projected_cols.get(col_name)
        return NamedExpr(
            RustExpr.column(col_name, self.name), pg_type=pg_ty, col_ref=(self.name, col_name)
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class CteRef(_CteColMixin):
    """Typed column handle for referencing a CTE inside its recursive step or outer SELECT."""

    name: str
    _projected_cols: frozendict[str, str | None] = frozendict()


@dataclass(frozen=True, kw_only=True, slots=True)
class Cte(_CteColMixin):
    name: str
    columns: tuple[str, ...] = ()
    recursive: bool = False
    materialized: bool | None = None
    base: Select[object] | SetOpBase
    recursive_step: tuple[bool, Select[object]] | None = None
    search: SearchClause | None = None
    cycle: CycleClause | None = None
    _projected_cols: frozendict[str, str | None] = frozendict()

    @property
    def search_col(self) -> NamedExpr[PgValue]:
        if self.search is None:
            raise QueryBuildError(f"CTE {self.name!r} has no SEARCH clause")
        col_name = self.search.set_col
        return NamedExpr(RustExpr.column(col_name, self.name), col_ref=(self.name, col_name))

    @property
    def cycle_flag(self) -> NamedExpr[bool]:
        if self.cycle is None:
            raise QueryBuildError(f"CTE {self.name!r} has no CYCLE clause")
        col_name = self.cycle.set_col
        return NamedExpr(
            RustExpr.column(col_name, self.name), pg_type="bool", col_ref=(self.name, col_name)
        )

    @property
    def cycle_path(self) -> NamedExpr[PgValue]:
        if self.cycle is None:
            raise QueryBuildError(f"CTE {self.name!r} has no CYCLE clause")
        col_name = self.cycle.using_col
        return NamedExpr(RustExpr.column(col_name, self.name), col_ref=(self.name, col_name))


@dataclass(frozen=True, kw_only=True, slots=True)
class WriteCte(_CteColMixin):
    """Writable Common Table Expression wrapping an INSERT/UPDATE/DELETE with RETURNING."""

    name: str
    columns: tuple[str, ...] = ()
    materialized: bool | None = None
    base: Executable[object]
    _projected_cols: frozendict[str, str | None] = frozendict()


_WRITABLE_CTE_KINDS = frozenset(
    {"Insert", "InsertFromSelect", "InsertMany", "Update", "Delete", "Merge"}
)


def _ensure_select_only[RetT](query: Select[RetT], fn_name: str) -> Select[RetT]:
    if isinstance(query, Select):
        return query
    raise TypeError(  # pragma: no cover - runtime guard for untyped callers
        f"{fn_name} only supports SELECT queries (got {type(query).__name__})"
    )


def _extract_read_projected_cols(
    query: Select[object] | SetOpBase,
) -> list[tuple[str | None, str | None]]:
    if isinstance(query, SetOpBase):
        return _extract_read_projected_cols(query._left)
    return extract_select_projected_cols(query._source, query._projection)


def _returning_ref_col_type(
    tbl: type[Table], ref: ReturningRefBase
) -> tuple[str | None, str | None]:
    if ref.kind == "expr":
        return (ref.output_alias, ref.pg_type)
    if ref.kind == "merge_action":
        return (ref.output_alias or "merge_action", "text")
    if ref.kind == "source_col":
        return (ref.output_alias or ref.column, ref.pg_type)
    col_desc = tbl.__pg_columns__.get(ref.column)
    pg_ty = (
        col_desc.pg_type
        if col_desc is not None
        else ("xid" if ref.column in SYSTEM_XID_COLS else None)
    )
    return (ref.output_alias or ref.column, pg_ty)


def _extract_write_projected_cols(
    inner: _ReturningMixin[Table],
) -> list[tuple[str | None, str | None]]:
    tbl = inner._table
    if inner._hydrate_table:
        cols: list[tuple[str | None, str | None]] = [
            (n, tbl.__pg_columns__[n].pg_type) for n in tbl.__pg_column_order__
        ]
        if tbl.__pg_optimistic_lock__:
            cols.append(("xmin", "xid"))
        return cols
    return [_returning_ref_col_type(tbl, ref) for ref in inner._returning]


def _validate_projected_key_names(
    cte_name: str,
    clause: str,
    names: tuple[str, ...],
    projected: frozendict[str, str | None],
) -> tuple[str, ...]:
    for cname in names:
        if projected and cname not in projected:
            raise QueryBuildError(
                f"pg.recursive_cte({cte_name!r}, {clause}=...) column {cname!r} is not "
                f"projected by base query (available: {sorted(projected)})"
            )
    return names


def _register_extra_cte_col(
    cte_name: str, clause: str, col_name: str, pg_type: str | None, cols: dict[str, str | None]
) -> str:
    if col_name in cols:
        raise QueryBuildError(
            f"pg.recursive_cte({cte_name!r}, {clause}=...) output column {col_name!r} "
            "collides with an existing projected column"
        )
    cols[col_name] = pg_type
    return col_name


@overload
def cte(
    name: str,
    query: ReadQuery[object],
    *,
    materialized: bool | None = None,
    columns: Sequence[str] = (),
) -> Cte: ...


@overload
def cte(
    name: str,
    query: Executable[object],
    *,
    materialized: bool | None = None,
    columns: Sequence[str] = (),
) -> WriteCte: ...


def cte(
    name: str,
    query: Executable[object],
    *,
    materialized: bool | None = None,
    columns: Sequence[str] = (),
) -> Cte | WriteCte:
    if not name.strip():
        raise QueryBuildError("pg.cte(name, ...) requires a non-empty CTE name")
    col_tuple = tuple(columns)
    if isinstance(query, (Select, SetOpBase)):
        projected = build_projected_cols_map(
            f"CTE {name!r}",
            _extract_read_projected_cols(query),
            explicit_columns=col_tuple,
        )
        return Cte(
            name=name,
            columns=col_tuple,
            materialized=materialized,
            base=query,
            _projected_cols=projected,
        )
    inner = query._stmt if isinstance(query, Returning) else query
    if not isinstance(inner, _ReturningMixin) or type(inner).__name__ not in _WRITABLE_CTE_KINDS:
        raise QueryBuildError(f"pg.cte() does not support {type(query).__name__} queries")
    if not inner._returning:
        raise QueryBuildError(
            f"Writable CTE {name!r} ({type(inner).__name__}) must include a non-empty "
            ".returning(...) clause"
        )
    projected = build_projected_cols_map(
        f"CTE {name!r}",
        _extract_write_projected_cols(inner),
        explicit_columns=col_tuple,
    )
    return WriteCte(
        name=name,
        columns=col_tuple,
        materialized=materialized,
        base=query,
        _projected_cols=projected,
    )


def recursive_cte(
    name: str,
    base: Select[object],
    step: Callable[[CteRef], Select[object]],
    *,
    union_all: bool = True,
    columns: Sequence[str] = (),
    search: SearchClause | None = None,
    cycle: CycleClause | None = None,
) -> Cte:
    if not name.strip():
        raise QueryBuildError("pg.recursive_cte(name, ...) requires a non-empty CTE name")
    col_tuple = tuple(columns)
    checked_base = _ensure_select_only(base, "pg.recursive_cte(base=...)")
    base_projected = build_projected_cols_map(
        f"CTE {name!r}",
        _extract_read_projected_cols(checked_base),
        explicit_columns=col_tuple,
    )
    checked_step = _ensure_select_only(
        step(CteRef(name=name, _projected_cols=base_projected)),
        "pg.recursive_cte(step=...)",
    )
    full_cols: dict[str, str | None] = dict(base_projected)
    norm_search: SearchClause | None = None
    if search is not None:
        if not isinstance(search, SearchClause):
            raise TypeError(
                "pg.recursive_cte(..., search=...) requires a pg.SearchClause instance, "
                f"got {type(search).__name__}"
            )
        by_cols = _validate_projected_key_names(name, "search", search._key_names(), base_projected)
        set_col = _register_extra_cte_col(name, "search", search.set_col, None, full_cols)
        norm_search = SearchClause(order=search.order, by=by_cols, set_col=set_col)
    norm_cycle: CycleClause | None = None
    if cycle is not None:
        if not isinstance(cycle, CycleClause):
            raise TypeError(
                "pg.recursive_cte(..., cycle=...) requires a pg.CycleClause instance, "
                f"got {type(cycle).__name__}"
            )
        cyc_cols = _validate_projected_key_names(name, "cycle", cycle._key_names(), base_projected)
        flag_col = _register_extra_cte_col(name, "cycle", cycle.set_col, "bool", full_cols)
        path_col = _register_extra_cte_col(name, "cycle", cycle.using_col, None, full_cols)
        norm_cycle = CycleClause(columns=cyc_cols, set_col=flag_col, using_col=path_col)
    return Cte(
        name=name,
        columns=col_tuple,
        recursive=True,
        base=checked_base,
        recursive_step=(union_all, checked_step),
        search=norm_search,
        cycle=norm_cycle,
        _projected_cols=frozendict(full_cols),
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class SetOpBase(_OrderLimitMixin):
    _op: SetOpKind
    _left: Select[object] | SetOpBase
    _right: Select[object] | SetOpBase
    _into: type[object] | None = None


def set_op_has_row_lock(arm: Select[object] | SetOpBase) -> bool:
    """Return True if any arm in a SetOp tree carries a row-level lock (`FOR UPDATE/SHARE`)."""
    if isinstance(arm, SetOpBase):
        return set_op_has_row_lock(arm._left) or set_op_has_row_lock(arm._right)
    return arm._for_lock is not None


@dataclass(frozen=True, kw_only=True, slots=True)
class SetOp[RetT = ResultRow](SetOpBase, ReadQuery[RetT]):
    def into[M](self, model: type[M]) -> SetOp[M]:
        row_model_fields(model)
        base: SetOp[M] = SetOp(_op=self._op, _left=self._left, _right=self._right, _into=model)
        return self._copy_order_limit(base)

    def union(self, other: Select[RetT] | SetOp[RetT]) -> SetOp[RetT]:
        return SetOp(_op=SetOpKind.UNION, _left=self, _right=other)

    def union_all(self, other: Select[RetT] | SetOp[RetT]) -> SetOp[RetT]:
        return SetOp(_op=SetOpKind.UNION_ALL, _left=self, _right=other)

    def intersect(self, other: Select[RetT] | SetOp[RetT]) -> SetOp[RetT]:
        return SetOp(_op=SetOpKind.INTERSECT, _left=self, _right=other)

    def except_(self, other: Select[RetT] | SetOp[RetT]) -> SetOp[RetT]:
        return SetOp(_op=SetOpKind.EXCEPT, _left=self, _right=other)


def union[RetT](left: Select[RetT] | SetOp[RetT], right: Select[RetT] | SetOp[RetT]) -> SetOp[RetT]:
    return SetOp(_op=SetOpKind.UNION, _left=left, _right=right)


def union_all[RetT](
    left: Select[RetT] | SetOp[RetT], right: Select[RetT] | SetOp[RetT]
) -> SetOp[RetT]:
    return SetOp(_op=SetOpKind.UNION_ALL, _left=left, _right=right)


def intersect[RetT](
    left: Select[RetT] | SetOp[RetT], right: Select[RetT] | SetOp[RetT]
) -> SetOp[RetT]:
    return SetOp(_op=SetOpKind.INTERSECT, _left=left, _right=right)


def except_[RetT](
    left: Select[RetT] | SetOp[RetT], right: Select[RetT] | SetOp[RetT]
) -> SetOp[RetT]:
    return SetOp(_op=SetOpKind.EXCEPT, _left=left, _right=right)


@dataclass(frozen=True, kw_only=True, slots=True)
class WithQuery[RetT = ResultRow](_TaggableMixin, ReadQuery[RetT]):
    _ctes: tuple[Cte, ...]
    _main: Select[object] | SetOpBase
    _into: type[object] | None = None

    def into[M](self, model: type[M]) -> WithQuery[M]:
        row_model_fields(model)
        base: WithQuery[M] = WithQuery(_ctes=self._ctes, _main=self._main, _into=model)
        return self._copy_tags(base)


@dataclass(frozen=True, kw_only=True, slots=True)
class WriteWithQuery[RetT = ResultRow](_TaggableMixin, Executable[RetT]):
    """`WITH ...` statement containing at least one writable CTE or DML main body."""

    _ctes: tuple[Cte | WriteCte, ...]
    _main: Executable[object]
    _into: type[object] | None = None

    def into[M](self, model: type[M]) -> WriteWithQuery[M]:
        row_model_fields(model)
        base: WriteWithQuery[M] = WriteWithQuery(_ctes=self._ctes, _main=self._main, _into=model)
        return self._copy_tags(base)


@overload
def with_[RetT](first: Cte, *rest: Cte, query: Select[RetT] | SetOp[RetT]) -> WithQuery[RetT]: ...


@overload
def with_[RetT](
    first: Cte | WriteCte, *rest: Cte | WriteCte, query: Executable[RetT]
) -> WriteWithQuery[RetT]: ...


def with_[RetT](
    first: Cte | WriteCte, *rest: Cte | WriteCte, query: Executable[RetT]
) -> WithQuery[RetT] | WriteWithQuery[RetT]:
    """Attach one or more CTEs to a SELECT, SetOp, or DML main query."""
    ctes = (first, *rest)
    read_ctes = tuple(c for c in ctes if isinstance(c, Cte))
    if len(read_ctes) == len(ctes) and isinstance(query, (Select, SetOp)):
        return WithQuery(_ctes=read_ctes, _main=query)
    return WriteWithQuery(_ctes=ctes, _main=query)
