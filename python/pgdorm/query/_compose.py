from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import ClassVar, Literal, cast, overload

from pgdorm._pgdorm import RustExpr
from pgdorm.model import ColBase, Expr, OrderSpec, PgValue, Table
from pgdorm.query._select import (
    ReadQuery,
    ResultRow,
    Select,
    _OrderLimitMixin,
    _TaggableMixin,
    _WhereOrderLimitMixin,
    row_model_fields,
)

type SetOpKind = Literal["union", "union_all", "intersect", "intersect_all", "except", "except_all"]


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
    base: Select[object]
    recursive_step: tuple[bool, Select[object]] | None = None
    search: tuple[Literal["depth", "breadth"], tuple[str, ...], str] | None = None
    cycle: tuple[tuple[str, ...], str, str] | None = None


def _ensure_select_only[RetT](query: Select[RetT], fn_name: str) -> Select[RetT]:
    if isinstance(query, Select):
        return query
    raise TypeError(  # pragma: no cover - runtime guard for untyped callers
        f"{fn_name} only supports SELECT queries (got {type(query).__name__}); "
        "use tx.pipeline() + pg_temp staging tables for multi-statement writes so every "
        "DML keeps its own pg_stat_statements shape and avoids writable-CTE snapshot surprises."
    )


def cte(
    name: str,
    query: Select[object],
    *,
    materialized: bool | None = None,
    columns: Sequence[str] = (),
) -> Cte:
    """Declare a SELECT-only Common Table Expression (`WITH ... AS (...)`)."""
    checked = _ensure_select_only(query, "pg.cte()")
    return Cte(
        name=name,
        columns=tuple(columns),
        recursive=False,
        materialized=materialized,
        base=checked,
    )


def recursive_cte(
    name: str,
    base: Select[object],
    step: Callable[[CteRef], Select[object]],
    *,
    union_all: bool = True,
    columns: Sequence[str] = (),
    search: tuple[Literal["depth", "breadth"], Sequence[str], str] | None = None,
    cycle: tuple[Sequence[str], str, str] | None = None,
) -> Cte:
    """Declare a SELECT-only `WITH RECURSIVE` CTE with optional PG 14 `SEARCH` / `CYCLE`."""
    checked_base = _ensure_select_only(base, "pg.recursive_cte(base=...)")
    ref = CteRef(name=name)
    checked_step = _ensure_select_only(step(ref), "pg.recursive_cte(step=...)")
    norm_search = (search[0], tuple(search[1]), search[2]) if search is not None else None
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
        return SetOp(_op="union", _left=self, _right=other)

    def union_all(self, other: Select[RetT] | SetOp[RetT]) -> SetOp[RetT]:
        return SetOp(_op="union_all", _left=self, _right=other)

    def intersect(self, other: Select[RetT] | SetOp[RetT]) -> SetOp[RetT]:
        return SetOp(_op="intersect", _left=self, _right=other)

    def except_(self, other: Select[RetT] | SetOp[RetT]) -> SetOp[RetT]:
        return SetOp(_op="except", _left=self, _right=other)


def union[RetT](left: Select[RetT] | SetOp[RetT], right: Select[RetT] | SetOp[RetT]) -> SetOp[RetT]:
    return SetOp(_op="union", _left=left, _right=right)


def union_all[RetT](
    left: Select[RetT] | SetOp[RetT], right: Select[RetT] | SetOp[RetT]
) -> SetOp[RetT]:
    return SetOp(_op="union_all", _left=left, _right=right)


def intersect[RetT](
    left: Select[RetT] | SetOp[RetT], right: Select[RetT] | SetOp[RetT]
) -> SetOp[RetT]:
    return SetOp(_op="intersect", _left=left, _right=right)


def except_[RetT](
    left: Select[RetT] | SetOp[RetT], right: Select[RetT] | SetOp[RetT]
) -> SetOp[RetT]:
    return SetOp(_op="except", _left=left, _right=right)


@dataclass(frozen=True, kw_only=True, slots=True)
class WithQuery[RetT = ResultRow](_TaggableMixin, ReadQuery[RetT]):
    _ctes: tuple[Cte, ...]
    _main: Select[object] | SetOpBase
    _into: type[object] | None = None

    def into[M](self, model: type[M]) -> WithQuery[M]:
        row_model_fields(model)
        # typing-boundary: dataclasses.replace preserves WithQuery[RetT]; retype phantom RetT -> M
        return cast(WithQuery[M], replace(self, _into=model))


def with_[RetT](first: Cte, *rest: Cte, query: Select[RetT] | SetOp[RetT]) -> WithQuery[RetT]:
    """Attach one or more SELECT-only CTEs to a main SELECT or SetOp query."""
    if not isinstance(query, (Select, SetOp)):
        raise TypeError("pg.with_(..., query=...) only accepts SELECT or SetOp queries")
    return WithQuery(_ctes=(first, *rest), _main=query)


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
    )
