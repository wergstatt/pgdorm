from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import assert_never, overload

from pgdorm.model import Assign, ColBase, QueryBuildError, Table
from pgdorm.query._select import (
    Executable,
    QueryRow,
    Select,
    _FilterableReturningMixin,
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


def _collect_merge_col_map(
    table: type[Table],
    assignments: Sequence[Assign],
    kwargs: dict[str, ColBase],
    clause: str,
) -> dict[str, ColBase]:
    merged: dict[str, ColBase] = {}
    for item in assignments:
        col = item.column
        if table.__pg_columns__.get(col.name) is not col:
            raise QueryBuildError(
                f"Column {col.owner.__name__}.{col.name} does not belong to {table.__name__} "
                f"in Merge.{clause}"
            )
        if not isinstance(item.value, ColBase):
            raise QueryBuildError(
                f"Merge.{clause} requires a source column on the right-hand side of "
                f"{col.owner.__name__}.{col.name}.to(...)"
            )
        merged[col.name] = item.value
    merged.update(kwargs)
    _validate_merge_target_cols(table, merged, clause)
    return merged


@dataclass(frozen=True, kw_only=True, slots=True)
class Merge[TargetT: Table, SourceT: Table](
    _FilterableReturningMixin[TargetT], Executable[TargetT]
):
    _source: MergeSourceSpec | None = None
    _on: tuple[tuple[str, str], ...] = ()
    _clauses: tuple[MergeClause, ...] = ()

    def _with_source[S: Table](self, source: MergeSourceSpec) -> Merge[TargetT, S]:
        return Merge(
            _timeout_ms=self._timeout_ms,
            _tag=self._tag,
            _table=self._table,
            _returning=self._returning,
            _hydrate_table=self._hydrate_table,
            _unfiltered_reason=self._unfiltered_reason,
            _source=source,
            _on=self._on,
            _clauses=self._clauses,
        )

    @overload
    def using[S: Table](self, source: type[S]) -> Merge[TargetT, S]: ...

    @overload
    def using(self, source: Select[QueryRow]) -> Merge[TargetT, Table]: ...

    def using(self, source: type[Table] | Select[QueryRow]) -> Merge[TargetT, Table]:
        resolved: MergeSourceSpec = (
            MergeSelectSource(stmt=source) if isinstance(source, Select) else source
        )
        return self._with_source(resolved)

    def using_rows[S: Table](self, rows: Sequence[S]) -> Merge[TargetT, S]:
        """Merge directly from an inline `UNNEST(...)` batch in 1 RTT (zero staging table, O5)."""
        if not rows:
            raise QueryBuildError("Merge.using_rows(...) requires at least 1 row")
        row_tuple = tuple(rows)
        src_cls = type(row_tuple[0])
        return self._with_source(MergeUnnestSource(table=src_cls, rows=row_tuple))

    def on(self, *keys: ColBase | tuple[ColBase, ColBase]) -> Merge[TargetT, SourceT]:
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

    def when_matched_update(self, *assignments: Assign, **sets: ColBase) -> Merge[TargetT, SourceT]:
        col_map = _collect_merge_col_map(self._table, assignments, sets, "when_matched_update")
        pairs = tuple((tcol, scol.name) for tcol, scol in col_map.items())
        return replace(self, _clauses=(*self._clauses, MergeMatchedUpdate(sets=pairs)))

    def when_matched_delete(self) -> Merge[TargetT, SourceT]:
        return replace(self, _clauses=(*self._clauses, _MERGE_MATCHED_DELETE))

    def when_not_matched_insert(
        self, *assignments: Assign, **cols: ColBase
    ) -> Merge[TargetT, SourceT]:
        col_map = _collect_merge_col_map(self._table, assignments, cols, "when_not_matched_insert")
        pairs = tuple((tcol, scol.name) for tcol, scol in col_map.items())
        return replace(self, _clauses=(*self._clauses, MergeNotMatchedInsert(columns=pairs)))

    def when_not_matched_do_nothing(self) -> Merge[TargetT, SourceT]:
        return replace(self, _clauses=(*self._clauses, _MERGE_NOT_MATCHED_DO_NOTHING))


def merge[T: Table](target: type[T]) -> Merge[T, Table]:
    ensure_writable(target, "MERGE into")
    return Merge(_table=target)
