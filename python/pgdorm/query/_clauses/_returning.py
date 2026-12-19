from dataclasses import dataclass, replace
from typing import Literal, Self, overload

from pgdorm._pgdorm import RustExpr
from pgdorm.model import (
    AnyTable,
    Col,
    ColBase,
    Expr,
    ExprBase,
    PgValue,
    QueryBuildError,
    Table,
)
from pgdorm.query._clauses._into import resolve_into
from pgdorm.query._clauses._joins import TableSource
from pgdorm.query._clauses._select_cols import (
    Executable,
    ResultRow,
    _require_unfiltered_reason,
    _TaggableMixin,
    _TimeoutMixin,
    row_model_fields,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class _ReturningStmtBase(_TaggableMixin):
    _returning: tuple[ReturningRefBase, ...] = ()
    _hydrate_table: bool = False
    _returning_cols: tuple[ColBase | None, ...] = ()

    def _narrow_into(
        self, model: type[object], fields: tuple[str, ...]
    ) -> tuple[Self, type[object]]:
        raise NotImplementedError  # pragma: no cover


@dataclass(frozen=True, kw_only=True, slots=True)
class Returning[RetT](_TimeoutMixin, Executable[RetT]):
    """Terminal DML statement with a `RETURNING` clause yielding rows of type `RetT`."""

    _stmt: _ReturningStmtBase
    _into: type[object] | None = None

    def into[M](self, model: type[M]) -> Returning[M]:
        """Hydrate returned columns by name into a `@dataclass`, `NamedTuple`, or `BaseModel`."""
        fields = row_model_fields(model)
        if self._stmt._hydrate_table:
            narrowed, target = self._stmt._narrow_into(model, fields)
            return Returning(_stmt=narrowed, _timeout_ms=self._timeout_ms, _into=target)
        return Returning(_stmt=self._stmt, _timeout_ms=self._timeout_ms, _into=model)

    def tag(self, op_name: str) -> Returning[RetT]:
        return replace(self, _stmt=self._stmt.tag(op_name))

    def allow_unprobeable(self, *, reason: str) -> Returning[RetT]:
        """Explicitly acknowledge that this statement uses the Non-Verifiable SQL coverage arm."""
        return replace(self, _stmt=self._stmt.allow_unprobeable(reason=reason))


@dataclass(frozen=True, kw_only=True, slots=True)
class _ReturningMixin[T: Table](_ReturningStmtBase):
    _table: type[T]

    def _narrow_into(
        self, model: type[object], fields: tuple[str, ...]
    ) -> tuple[Self, type[object]]:
        projected, _, target = resolve_into(
            model,
            fields,
            TableSource(table=self._table, alias=None),
            (),
            row_model_fields,
        )
        refs = tuple(ReturningRef(kind="col", column=col_name) for _, col_name in projected)
        col_descs: tuple[ColBase | None, ...] = tuple(
            self._table.__pg_columns__.get(col_name) for _, col_name in projected
        )
        return replace(
            self, _returning=refs, _hydrate_table=False, _returning_cols=col_descs
        ), target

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
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5]]: ...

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
    ) -> Returning[tuple[T1, T2, T3, T4, T5, T6]]: ...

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
    ) -> Returning[tuple[T1, T2, T3, T4, T5, T6, T7]]: ...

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
    ) -> Returning[tuple[T1, T2, T3, T4, T5, T6, T7, T8]]: ...

    @overload
    def returning(
        self, *targets: ColBase | ReturningRefBase | ExprBase
    ) -> Returning[ResultRow]: ...

    def _normalize_returning(
        self, targets: tuple[ReturningTarget, ...]
    ) -> tuple[bool, tuple[ReturningRefBase, ...], tuple[ColBase | None, ...]]:
        return normalize_returning(self._table, targets)

    def returning(self, *targets: ReturningTarget) -> Returning[T | ResultRow]:
        hydrate_table, refs, col_descs = self._normalize_returning(targets)
        return Returning(
            _stmt=replace(
                self,
                _returning=refs,
                _hydrate_table=hydrate_table,
                _returning_cols=col_descs,
            ),
            _timeout_ms=self._timeout_ms,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class _FilterableReturningMixin[T: Table](_ReturningMixin[T]):
    _unfiltered_reason: str | None = None

    def unfiltered(self, *, reason: str) -> Self:
        """Bypass declarative table `default_filter`s (never bypasses STI discriminator scope)."""
        return replace(self, _unfiltered_reason=_require_unfiltered_reason(reason))


@dataclass(frozen=True, kw_only=True, slots=True)
class ReturningRefBase:
    kind: Literal["col", "source_col", "old", "new", "merge_action", "expr"]
    column: str = ""
    table: str | None = None
    expr: RustExpr | None = None
    output_alias: str | None = None
    pg_type: str | None = None


class ReturningRef[T = PgValue](ReturningRefBase):
    __slots__ = ()

    def alias(self, name: str) -> ReturningRef[T]:
        if not isinstance(name, str) or not name.strip():
            raise QueryBuildError("ReturningRef .alias(...) requires a non-empty alias name")
        return replace(self, output_alias=name)


def old[T: PgValue](col: Col[T]) -> ReturningRef[T]:
    return ReturningRef(kind="old", column=col.name)


def new[T: PgValue](col: Col[T]) -> ReturningRef[T]:
    return ReturningRef(kind="new", column=col.name)


def merge_action() -> ReturningRef[str]:
    return ReturningRef(kind="merge_action", column="")


type ReturningExpr[T: PgValue] = Col[T] | ReturningRef[T] | Expr[T]
type ProjectableExpr[T: PgValue] = Col[T] | Expr[T]
type ReturningTarget = type[Table] | ColBase | ReturningRefBase | ExprBase


def _is_source_col_on(table: type[Table], source_table: AnyTable, col: ColBase) -> bool:
    if table.__pg_columns__.get(col.name) is col:
        return False
    orig = source_table.__pg_columns__.get(col.name)
    return orig is not None and (orig is col or col.owner is orig.owner)


def _normalize_returning_item(
    table: type[Table],
    item: ReturningTarget,
    *,
    source_table: AnyTable | None,
    source_cte_name: str | None,
) -> tuple[ReturningRefBase, ColBase | None]:
    match item:
        case ReturningRefBase():
            desc = (
                table.__pg_columns__.get(item.column)
                if item.kind in ("col", "old", "new")
                else None
            )
            return item, desc
        case ColBase():
            if source_table is not None and _is_source_col_on(table, source_table, item):
                return ReturningRef(kind="source_col", column=item.name, pg_type=item.pg_type), item
            return ReturningRef(kind="col", column=item.name), item
        case ExprBase():
            if (
                source_cte_name is not None
                and item._alias is None
                and item._func is None
                and item._col_ref is not None
                and item._col_ref[0] == source_cte_name
            ):
                return (
                    ReturningRef(kind="source_col", column=item._col_ref[1], pg_type=item._pg_type),
                    None,
                )
            ref = ReturningRef(
                kind="expr", expr=item._rust, output_alias=item._alias, pg_type=item._pg_type
            )
            desc = (
                table.__pg_columns__.get(item._col_ref[1])
                if item._col_ref is not None and item._col_ref[0] == table.__pg_table__
                else None
            )
            return ref, desc
        case _:
            raise TypeError(f"Invalid RETURNING target: {item!r}")


def normalize_returning(
    table: type[Table],
    targets: tuple[ReturningTarget, ...],
    *,
    source_table: AnyTable | None = None,
    source_cte_name: str | None = None,
) -> tuple[bool, tuple[ReturningRefBase, ...], tuple[ColBase | None, ...]]:
    if not targets:
        raise QueryBuildError("returning(...) requires a Table or at least one column/expression")
    if len(targets) == 1 and targets[0] is table:
        cols: list[ReturningRefBase] = [
            ReturningRef(kind="col", column=name) for name in table.__pg_column_order__
        ]
        if table.__pg_optimistic_lock__:
            cols.append(ReturningRef(kind="col", column="xmin"))
        return True, tuple(cols), ()

    refs: list[ReturningRefBase] = []
    col_descs: list[ColBase | None] = []
    for item in targets:
        ref, desc = _normalize_returning_item(
            table, item, source_table=source_table, source_cte_name=source_cte_name
        )
        refs.append(ref)
        col_descs.append(desc)
    return False, tuple(refs), tuple(col_descs)
