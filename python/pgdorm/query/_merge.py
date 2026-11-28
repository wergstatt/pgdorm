from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import assert_never, cast, overload

from pgdorm.model import ColBase, PgValue, QueryBuildError, Table
from pgdorm.query._select import (
    Executable,
    QueryRow,
    ResultRow,
    ReturningExpr,
    ReturningRefBase,
    ReturningTarget,
    Select,
    _FilterableMixin,
    normalize_returning,
)


class UnsafeDmlError(QueryBuildError):
    """Raised when an UPDATE/DELETE lacks a WHERE clause or targets a `read_only=True` table."""


def ensure_writable(table: type[Table], op: str) -> None:
    if table.__pg_read_only__:
        raise UnsafeDmlError(
            f"Cannot {op} read_only=True table {table.__name__!r} ({table.__pg_table__!r})"
        )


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
    stmt: Select[QueryRow]


type MergeSourceSpec = type[Table] | MergeUnnestSource | MergeSelectSource


def _validate_merge_target_cols(table: type[Table], cols: dict[str, ColBase], clause: str) -> None:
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
class Merge[TargetT: Table, SourceT: Table, RetT](_FilterableMixin, Executable[RetT]):
    _table: type[TargetT]
    _source: MergeSourceSpec | None = None
    _on: tuple[tuple[str, str], ...] = ()
    _clauses: tuple[MergeClause, ...] = ()
    _returning: tuple[ReturningRefBase, ...] = ()
    _hydrate_table: bool = False
    _tag: str | None = None

    @overload
    def using[S: Table](self, source: type[S]) -> Merge[TargetT, S, RetT]: ...

    @overload
    def using(self, source: Select[QueryRow]) -> Merge[TargetT, Table, RetT]: ...

    def using(self, source: type[Table] | Select[QueryRow]) -> Merge[TargetT, Table, RetT]:
        resolved: MergeSourceSpec = (
            MergeSelectSource(stmt=source) if isinstance(source, Select) else source
        )
        return cast(Merge[TargetT, Table, RetT], replace(self, _source=resolved))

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

    def on(self, *keys: ColBase | tuple[ColBase, ColBase]) -> Merge[TargetT, SourceT, RetT]:
        pairs: list[tuple[str, str]] = []
        for k in keys:
            match k:
                case tuple():
                    left_col, right_col = k
                    pairs.append((left_col.name, right_col.name))
                case ColBase():
                    pairs.append((k.name, k.name))
                case _:
                    assert_never(k)
        return replace(self, _on=(*self._on, *pairs))

    def when_matched_update(self, **sets: ColBase) -> Merge[TargetT, SourceT, RetT]:
        _validate_merge_target_cols(self._table, sets, "when_matched_update")
        pairs = tuple((tcol, scol.name) for tcol, scol in sets.items())
        return replace(self, _clauses=(*self._clauses, MergeMatchedUpdate(sets=pairs)))

    def when_matched_delete(self) -> Merge[TargetT, SourceT, RetT]:
        return replace(self, _clauses=(*self._clauses, _MERGE_MATCHED_DELETE))

    def when_not_matched_insert(self, **cols: ColBase) -> Merge[TargetT, SourceT, RetT]:
        _validate_merge_target_cols(self._table, cols, "when_not_matched_insert")
        pairs = tuple((tcol, scol.name) for tcol, scol in cols.items())
        return replace(self, _clauses=(*self._clauses, MergeNotMatchedInsert(columns=pairs)))

    def when_not_matched_do_nothing(self) -> Merge[TargetT, SourceT, RetT]:
        return replace(self, _clauses=(*self._clauses, _MERGE_NOT_MATCHED_DO_NOTHING))

    @overload
    def returning(self, target: type[TargetT], /) -> Merge[TargetT, SourceT, TargetT]: ...

    @overload
    def returning[T1: PgValue](
        self, c1: ReturningExpr[T1], /
    ) -> Merge[TargetT, SourceT, tuple[T1]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], /
    ) -> Merge[TargetT, SourceT, tuple[T1, T2]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], c3: ReturningExpr[T3], /
    ) -> Merge[TargetT, SourceT, tuple[T1, T2, T3]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        /,
    ) -> Merge[TargetT, SourceT, tuple[T1, T2, T3, T4]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        /,
    ) -> Merge[TargetT, SourceT, tuple[T1, T2, T3, T4, T5]]: ...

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
    ) -> Merge[TargetT, SourceT, tuple[T1, T2, T3, T4, T5, T6]]: ...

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
    ) -> Merge[TargetT, SourceT, tuple[T1, T2, T3, T4, T5, T6, T7]]: ...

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
    ) -> Merge[TargetT, SourceT, tuple[T1, T2, T3, T4, T5, T6, T7, T8]]: ...

    @overload
    def returning(
        self, *targets: ColBase | ReturningRefBase
    ) -> Merge[TargetT, SourceT, ResultRow]: ...

    def returning(self, *targets: ReturningTarget) -> Merge[TargetT, SourceT, TargetT | ResultRow]:
        hydrate_table, refs = normalize_returning(self._table, targets)
        return cast(
            Merge[TargetT, SourceT, TargetT | ResultRow],
            replace(self, _returning=refs, _hydrate_table=hydrate_table),
        )

    def tag(self, op_name: str) -> Merge[TargetT, SourceT, RetT]:
        return replace(self, _tag=op_name)


def merge[T: Table](target: type[T]) -> Merge[T, Table, T]:
    ensure_writable(target, "MERGE into")
    return Merge(_table=target)
