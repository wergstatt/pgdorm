from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import assert_never, cast, overload

from pgdorm.model import UNSET, Assign, ColBase, PgValue, QueryBuildError, Table, unwrap_table_alias
from pgdorm.query._select import (
    AllTableCols,
    Executable,
    QueryRow,
    Select,
    SelectedCols,
    SelectedExprs,
    TableSource,
    _FilterableReturningMixin,
    ensure_writable,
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

_PG_TYPE_FAMILY: frozendict[str, str] = frozendict(
    {
        alias: fam
        for fam, names in (
            ("string", "text|varchar|character varying|char|character|bpchar"),
            ("int", "int2|smallint|int4|int|integer|int8|bigint"),
            ("number", "float4|real|float8|double precision|numeric|decimal"),
            ("timestamp", "timestamp|timestamptz"),
            ("timestamp", "timestamp without time zone|timestamp with time zone"),
            ("bool", "bool|boolean"),
        )
        for alias in names.split("|")
    }
)


def is_col_omitted(inst: Table, col_idx: int, c: ColBase, val: PgValue) -> bool:
    return bool((inst._pg_omitted_mask >> col_idx) & 1) or (
        val is None
        and not c.nullable
        and (c.identity or c.default_sql is not None or c.server_managed)
    )


def _pg_type_family(pg_type: str) -> str:
    norm = pg_type.strip().lower()
    if norm.startswith("custom:"):
        return norm
    if norm.endswith("[]"):
        return f"{_pg_type_family(norm[:-2])}[]"
    base = norm.split("(", 1)[0].strip()
    return _PG_TYPE_FAMILY.get(base, base)


def _collect_merge_col_map(
    table: type[Table],
    assignments: Sequence[Assign],
    kwargs: dict[str, ColBase],
    clause: str,
    *,
    require_non_empty: bool = True,
) -> dict[str, ColBase]:
    merged: dict[str, ColBase] = {}
    for item in assignments:
        col = item.column
        if table.__pg_columns__.get(col.name) is not col:
            msg = f"Column {col.owner.__name__}.{col.name} does not belong to {table.__name__}"
            raise QueryBuildError(f"{msg} in Merge.{clause}")
        if not isinstance(item.value, ColBase):
            raise QueryBuildError(
                f"Merge.{clause} requires a source column on the right-hand side of "
                f"{col.owner.__name__}.{col.name}.to(...)"
            )
        merged[col.name] = item.value
    merged.update(kwargs)
    if require_non_empty and not merged:
        raise QueryBuildError(f"Merge.{clause} requires at least one column mapping")
    if unknown := sorted(set(merged) - set(table.__pg_columns__)):
        raise QueryBuildError(
            f"Unknown target column(s) in Merge.{clause} on {table.__name__}: {unknown}"
        )
    if gen := [n for n in merged if table.__pg_columns__[n].generated is not None]:
        raise QueryBuildError(
            f"Cannot write generated column {gen[0]!r} in Merge.{clause} on {table.__name__}"
        )
    return merged


def _table_source_cols(src: type[Table], target: type[Table]) -> dict[str, str | None]:
    self_merge = unwrap_table_alias(src)[0] is target
    return {
        name: c.pg_type
        for name in src.__pg_column_order__
        if (c := src.__pg_columns__[name]).generated is None
        and not (self_merge and (c.identity or c.server_managed))
    }


def _collect_projected(
    items: Sequence[tuple[str | None, str | None]], clause: str
) -> dict[str, str | None]:
    cols: dict[str, str | None] = {}
    for name, pg_ty in items:
        if name is None:
            raise QueryBuildError(
                f"Merge.{clause}(by_name=True) requires .alias(...) on projected expressions"
            )
        if name in cols:
            raise QueryBuildError(f"Duplicate source column {name!r} in Merge.{clause}")
        cols[name] = pg_ty
    return cols


def _resolve_source_cols(
    source: MergeSourceSpec, target: type[Table], clause: str
) -> dict[str, str | None]:
    match source:
        case MergeUnnestSource(table=src_tbl, rows=rows):
            return {
                name: c.pg_type
                for col_idx, name in enumerate(src_tbl.__pg_column_order__)
                if (c := src_tbl.__pg_columns__[name]).generated is None
                and not all(is_col_omitted(r, col_idx, c, getattr(r, c.slot_name)) for r in rows)
            }
        case MergeSelectSource(stmt=sub_sel):
            match sub_sel._projection:
                case AllTableCols():
                    if not isinstance(sub_sel._source, TableSource):
                        raise QueryBuildError(
                            f"Merge.{clause}(by_name=True) needs .columns(...) on CTE/scalar Select"
                        )
                    return _table_source_cols(sub_sel._source.table, target)
                case SelectedCols(cols=pcols, pg_types=ptypes):
                    return _collect_projected(
                        [(n, ty) for (_, n), ty in zip(pcols, ptypes, strict=True)], clause
                    )
                case SelectedExprs(meta=meta):
                    return _collect_projected(meta, clause)
                case _:
                    assert_never(sub_sel._projection)
        case src_tbl:
            return _table_source_cols(src_tbl, target)


def _extract_excluded(
    exclude: Sequence[ColBase | str], src_cols: dict[str, str | None], clause: str
) -> set[str]:
    if isinstance(exclude, str):
        raise QueryBuildError(f"Merge.{clause}(exclude=...) expects a sequence, not a bare str")
    excl = {item.name if isinstance(item, ColBase) else item for item in exclude}
    if unknown_excl := sorted(excl - set(src_cols)):
        raise QueryBuildError(f"Unknown exclude column(s) in Merge.{clause}: {unknown_excl}")
    return excl


def _check_auto_target(
    target: type[Table], name: str, src_ty: str | None, skip_cols: set[str], clause: str
) -> bool:
    tcol = target.__pg_columns__.get(name)
    if tcol is None or tcol.generated is not None:
        raise QueryBuildError(
            f"Source column {name!r} does not match a writable column on {target.__name__} "
            f"in Merge.{clause}(by_name=True); exclude it or map explicitly"
        )
    if clause == "when_matched_update" and (
        name in skip_cols or tcol.primary_key or tcol.identity or tcol.server_managed
    ):
        return False
    if src_ty is not None and _pg_type_family(src_ty) != _pg_type_family(tcol.pg_type):
        raise QueryBuildError(
            f"Incompatible column type in Merge.{clause}(by_name=True) on {target.__name__}: "
            f"source {name!r} ({src_ty}) vs target {tcol.name!r} ({tcol.pg_type})"
        )
    return True


def _validate_resolved_pairs(target: type[Table], pairs: dict[str, str], clause: str) -> None:
    if not pairs:
        raise QueryBuildError(
            f"Merge.{clause}(by_name=True) matched 0 columns on {target.__name__}"
        )
    if clause != "when_not_matched_insert":
        return
    missing = [
        n
        for n in target.__pg_column_order__
        if n not in pairs
        and not (c := target.__pg_columns__[n]).nullable
        and c.default is UNSET
        and (c.default_factory, c.default_sql, c.generated) == (None, None, None)
        and not (c.identity or c.server_managed)
    ]
    if missing:
        raise QueryBuildError(
            f"Merge.{clause}(by_name=True) on {target.__name__} missing required cols: {missing}"
        )


def _resolve_by_name[TargetT: Table, SourceT: Table](
    stmt: Merge[TargetT, SourceT],
    explicit: dict[str, ColBase],
    exclude: Sequence[ColBase | str],
    clause: str,
) -> tuple[tuple[str, str], ...]:
    is_update = clause == "when_matched_update"
    if stmt._source is None:
        raise QueryBuildError(f"Merge.{clause}(by_name=True) requires .using(...) first")
    if is_update and not stmt._on:
        raise QueryBuildError(f"Merge.{clause}(by_name=True) requires .on(...) first")
    src_cols = _resolve_source_cols(stmt._source, stmt._table, clause)
    skip_src = _extract_excluded(exclude, src_cols, clause) | {s.name for s in explicit.values()}
    if is_update:
        skip_src |= {right for _, right in stmt._on}
    on_target = {left for left, _ in stmt._on} if is_update else set[str]()
    pairs = {
        n: n
        for n, ty in src_cols.items()
        if n not in skip_src
        and n not in explicit
        and _check_auto_target(stmt._table, n, ty, on_target, clause)
    }
    pairs.update((tname, scol.name) for tname, scol in explicit.items())
    _validate_resolved_pairs(stmt._table, pairs, clause)
    return tuple(pairs.items())


@dataclass(frozen=True, kw_only=True, slots=True)
class Merge[TargetT: Table, SourceT: Table](
    _FilterableReturningMixin[TargetT], Executable[TargetT]
):
    _source: MergeSourceSpec | None = None
    _on: tuple[tuple[str, str], ...] = ()
    _clauses: tuple[MergeClause, ...] = ()

    def _with_source[S: Table](self, source: MergeSourceSpec) -> Merge[TargetT, S]:
        # typing-boundary: dataclasses.replace preserves SourceT; retype phantom SourceT -> S
        return cast(Merge[TargetT, S], replace(self, _source=source))

    @overload
    def using[S: Table](self, source: type[S]) -> Merge[TargetT, S]: ...

    @overload
    def using(self, source: Select[QueryRow]) -> Merge[TargetT, Table]: ...

    def using(self, source: type[Table] | Select[QueryRow]) -> Merge[TargetT, Table]:
        return self._with_source(
            MergeSelectSource(stmt=source) if isinstance(source, Select) else source
        )

    def using_rows[S: Table](self, rows: Sequence[S]) -> Merge[TargetT, S]:
        """Merge directly from an inline `UNNEST(...)` batch in 1 RTT (zero staging table, O5)."""
        if not rows:
            raise QueryBuildError("Merge.using_rows(...) requires at least 1 row")
        row_tuple = tuple(rows)
        return self._with_source(MergeUnnestSource(table=type(row_tuple[0]), rows=row_tuple))

    def on(self, *keys: ColBase | tuple[ColBase, ColBase]) -> Merge[TargetT, SourceT]:
        pairs = [(k[0].name, k[1].name) if isinstance(k, tuple) else (k.name, k.name) for k in keys]
        return replace(self, _on=(*self._on, *pairs))

    def _resolve_pairs(
        self,
        assignments: Sequence[Assign],
        kwargs: dict[str, ColBase],
        by_name: bool,
        exclude: Sequence[ColBase | str],
        clause: str,
    ) -> tuple[tuple[str, str], ...]:
        if not by_name:
            if exclude:
                raise QueryBuildError(f"Merge.{clause}(exclude=...) requires by_name=True")
            col_map = _collect_merge_col_map(self._table, assignments, kwargs, clause)
            return tuple((tcol, scol.name) for tcol, scol in col_map.items())
        explicit = _collect_merge_col_map(
            self._table, assignments, kwargs, clause, require_non_empty=False
        )
        return _resolve_by_name(self, explicit, exclude, clause)

    def when_matched_update(
        self,
        *assignments: Assign,
        by_name: bool = False,
        exclude: Sequence[ColBase | str] = (),
        **sets: ColBase,
    ) -> Merge[TargetT, SourceT]:
        pairs = self._resolve_pairs(assignments, sets, by_name, exclude, "when_matched_update")
        return replace(self, _clauses=(*self._clauses, MergeMatchedUpdate(sets=pairs)))

    def when_matched_delete(self) -> Merge[TargetT, SourceT]:
        return replace(self, _clauses=(*self._clauses, _MERGE_MATCHED_DELETE))

    def when_not_matched_insert(
        self,
        *assignments: Assign,
        by_name: bool = False,
        exclude: Sequence[ColBase | str] = (),
        **cols: ColBase,
    ) -> Merge[TargetT, SourceT]:
        pairs = self._resolve_pairs(assignments, cols, by_name, exclude, "when_not_matched_insert")
        return replace(self, _clauses=(*self._clauses, MergeNotMatchedInsert(columns=pairs)))

    def when_not_matched_do_nothing(self) -> Merge[TargetT, SourceT]:
        return replace(self, _clauses=(*self._clauses, _MERGE_NOT_MATCHED_DO_NOTHING))


def merge[T: Table](target: type[T]) -> Merge[T, Table]:
    ensure_writable(target, "MERGE into")
    return Merge(_table=target)
