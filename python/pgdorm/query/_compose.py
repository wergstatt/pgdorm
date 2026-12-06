from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import ClassVar, cast, overload

from pgdorm._pgdorm import RustExpr
from pgdorm.enums import SearchOrder, SetOpKind, _require_enum
from pgdorm.model import ColBase, Expr, OrderSpec, PgValue, QueryBuildError, Table
from pgdorm.query._select import ReadQuery, ResultRow, Select, row_model_fields
from pgdorm.query._select_cols import (
    Executable,
    Returning,
    _OrderLimitMixin,
    _ReturningMixin,
    _TaggableMixin,
    _WhereOrderLimitMixin,
)


class _CteColMixin:
    __slots__ = ()
    __pg_is_cte__: ClassVar[bool] = True
    name: str

    @overload
    def col[R: PgValue](self, col_name: str, py_type: type[R]) -> Expr[R]: ...

    @overload
    def col(self, col_name: str, py_type: None = None) -> Expr[PgValue]: ...

    def col[R: PgValue](
        self, col_name: str, py_type: type[R] | None = None
    ) -> Expr[R] | Expr[PgValue]:
        _ = py_type
        return Expr(RustExpr.column(col_name, self.name), col_ref=(self.name, col_name))


@dataclass(frozen=True, kw_only=True, slots=True)
class CteRef(_CteColMixin):
    """Typed column handle for referencing a CTE inside its recursive step or outer SELECT."""

    name: str


@dataclass(frozen=True, kw_only=True, slots=True)
class Cte(_CteColMixin):
    name: str
    columns: tuple[str, ...] = ()
    recursive: bool = False
    materialized: bool | None = None
    base: Select[object] | SetOpBase
    recursive_step: tuple[bool, Select[object]] | None = None
    search: tuple[SearchOrder, tuple[str, ...], str] | None = None
    cycle: tuple[tuple[str, ...], str, str] | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class WriteCte(_CteColMixin):
    """Writable Common Table Expression wrapping an INSERT/UPDATE/DELETE with RETURNING."""

    name: str
    columns: tuple[str, ...] = ()
    materialized: bool | None = None
    base: Executable[object]


_WRITABLE_CTE_KINDS = frozenset({"Insert", "InsertFromSelect", "Update", "Delete"})


def _ensure_select_only[RetT](query: Select[RetT], fn_name: str) -> Select[RetT]:
    if isinstance(query, Select):
        return query
    raise TypeError(  # pragma: no cover - runtime guard for untyped callers
        f"{fn_name} only supports SELECT queries (got {type(query).__name__})"
    )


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
    """Declare a Common Table Expression (`WITH ... AS (...)`) for SELECT, SetOp, or DML."""
    if isinstance(query, (Select, SetOpBase)):
        return Cte(
            name=name,
            columns=tuple(columns),
            recursive=False,
            materialized=materialized,
            base=query,
        )
    inner = query._stmt if isinstance(query, Returning) else query
    if not isinstance(inner, _ReturningMixin) or type(inner).__name__ not in _WRITABLE_CTE_KINDS:
        raise QueryBuildError(f"pg.cte() does not support {type(query).__name__} queries")
    if not inner._returning:
        raise QueryBuildError(
            f"Writable CTE {name!r} ({type(inner).__name__}) must include a non-empty "
            ".returning(...) clause"
        )
    return WriteCte(
        name=name,
        columns=tuple(columns),
        materialized=materialized,
        base=query,
    )


def recursive_cte(
    name: str,
    base: Select[object],
    step: Callable[[CteRef], Select[object]],
    *,
    union_all: bool = True,
    columns: Sequence[str] = (),
    search: tuple[SearchOrder, Sequence[str], str] | None = None,
    cycle: tuple[Sequence[str], str, str] | None = None,
) -> Cte:
    """Declare a SELECT-only `WITH RECURSIVE` CTE with optional `SEARCH` / `CYCLE`."""
    checked_base = _ensure_select_only(base, "pg.recursive_cte(base=...)")
    ref = CteRef(name=name)
    checked_step = _ensure_select_only(step(ref), "pg.recursive_cte(step=...)")
    norm_search = (
        (_require_enum(search[0], SearchOrder, param="search[0]"), tuple(search[1]), search[2])
        if search is not None
        else None
    )
    norm_cycle = (tuple(cycle[0]), cycle[1], cycle[2]) if cycle is not None else None
    return Cte(
        name=name,
        columns=tuple(columns),
        recursive=True,
        base=checked_base,
        recursive_step=(union_all, checked_step),
        search=norm_search,
        cycle=norm_cycle,
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class SetOpBase(_OrderLimitMixin):
    _op: SetOpKind
    _left: Select[object] | SetOpBase
    _right: Select[object] | SetOpBase
    _into: type[object] | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class SetOp[RetT = ResultRow](SetOpBase, ReadQuery[RetT]):
    def into[M](self, model: type[M]) -> SetOp[M]:
        row_model_fields(model)
        # typing-boundary: dataclasses.replace preserves SetOp[RetT]; retype phantom RetT -> M
        return cast(SetOp[M], replace(self, _into=model))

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
        # typing-boundary: dataclasses.replace preserves WithQuery[RetT]; retype phantom RetT -> M
        return cast(WithQuery[M], replace(self, _into=model))


@dataclass(frozen=True, kw_only=True, slots=True)
class WriteWithQuery[RetT = ResultRow](_TaggableMixin, Executable[RetT]):
    """`WITH ...` statement containing at least one writable CTE or DML main body."""

    _ctes: tuple[Cte | WriteCte, ...]
    _main: Executable[object]
    _into: type[object] | None = None

    def into[M](self, model: type[M]) -> WriteWithQuery[M]:
        row_model_fields(model)
        base: WriteWithQuery[M] = WriteWithQuery(_ctes=self._ctes, _main=self._main, _into=model)
        return replace(base, _tag=self._tag, _timeout_ms=self._timeout_ms)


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
    if all(isinstance(c, Cte) for c in ctes) and isinstance(query, (Select, SetOp)):
        read_ctes = tuple(c for c in ctes if isinstance(c, Cte))
        return WithQuery(_ctes=read_ctes, _main=query)
    return WriteWithQuery(_ctes=ctes, _main=query)


@dataclass(frozen=True, kw_only=True, slots=True)
class LateralJsonb(_WhereOrderLimitMixin, ReadQuery[ResultRow]):
    """1-query `LEFT JOIN LATERAL` JSONB aggregation with 50-field chunking (`||`)."""

    _parent: type[Table]
    _child: type[Table]
    _parent_key: ColBase
    _child_fk: ColBase
    _parent_cols: tuple[ColBase, ...]
    _json_fields: tuple[tuple[str, str], ...]
    _alias: str
    _child_order_by: tuple[OrderSpec, ...] = ()
    _use_json: bool = False


def _build_lateral_json(
    parent: type[Table],
    child: type[Table],
    *,
    on: tuple[ColBase, ColBase],
    fields: Sequence[ColBase | tuple[str, str]],
    alias: str,
    parent_cols: Sequence[ColBase] | None = None,
    child_order_by: Sequence[OrderSpec] = (),
    use_json: bool,
) -> LateralJsonb:
    parent_key, child_fk = on
    pcols = (
        tuple(parent_cols)
        if parent_cols is not None
        else tuple(parent.__pg_columns__[n] for n in parent.__pg_column_order__)
    )
    field_pairs: list[tuple[str, str]] = []
    for item in fields:
        match item:
            case ColBase():
                field_pairs.append((item.name, item.name))
            case (str() as key, str() as col_name):
                field_pairs.append((key, col_name))
            case _:
                raise TypeError(f"Invalid lateral_jsonb field spec: {item!r}")
    return LateralJsonb(
        _parent=parent,
        _child=child,
        _parent_key=parent_key,
        _child_fk=child_fk,
        _parent_cols=pcols,
        _json_fields=tuple(field_pairs),
        _alias=alias,
        _child_order_by=tuple(child_order_by),
        _use_json=use_json,
    )


def lateral_jsonb(
    parent: type[Table],
    child: type[Table],
    *,
    on: tuple[ColBase, ColBase],
    fields: Sequence[ColBase | tuple[str, str]],
    alias: str,
    parent_cols: Sequence[ColBase] | None = None,
    child_order_by: Sequence[OrderSpec] = (),
) -> LateralJsonb:
    """Build a 1-query `LEFT JOIN LATERAL` JSONB array load (auto-chunked at 50 fields)."""
    return _build_lateral_json(
        parent,
        child,
        on=on,
        fields=fields,
        alias=alias,
        parent_cols=parent_cols,
        child_order_by=child_order_by,
        use_json=False,
    )


def lateral_json(
    parent: type[Table],
    child: type[Table],
    *,
    on: tuple[ColBase, ColBase],
    fields: Sequence[ColBase | tuple[str, str]],
    alias: str,
    parent_cols: Sequence[ColBase] | None = None,
    child_order_by: Sequence[OrderSpec] = (),
) -> LateralJsonb:
    """Build a 1-query `LEFT JOIN LATERAL` plain JSON array load (`json_agg`)."""
    return _build_lateral_json(
        parent,
        child,
        on=on,
        fields=fields,
        alias=alias,
        parent_cols=parent_cols,
        child_order_by=child_order_by,
        use_json=True,
    )
