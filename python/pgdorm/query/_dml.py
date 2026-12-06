from collections.abc import Container, Sequence
from dataclasses import dataclass, replace
from typing import Literal, Self, assert_never, cast, overload

from pgdorm._pgdorm import RustExpr
from pgdorm.model import (
    AnyTable,
    Assign,
    ColBase,
    Create,
    CtiSubtypeInfo,
    Expr,
    ExprBase,
    Patch,
    PgValue,
    QueryBuildError,
    Table,
    UnsetType,
    unwrap_table_alias,
)
from pgdorm.query._by_name import (
    ByNameInsertPlan,
    InsertOverrideValue,
    build_insert_by_name,
    build_insert_many_plan,
    extract_excluded,
    is_col_omitted,
    merge_assignments,
    pg_type_family,
    resolve_typed_insert,
    resolve_typed_insert_many,
    table_present_cols,
    validate_required_target_cols,
)
from pgdorm.query._insert_select import (
    InsertFromSelect,
    InsertSourceQuery,
    _OnConflictMixin,
    _refine_on_conflict,
    resolve_insert_select_columns,
)
from pgdorm.query._joins import CteTarget
from pgdorm.query._select import AllTableCols, QueryRow, Select, SelectedCols, TableSource
from pgdorm.query._select_cols import (
    Executable,
    SelectedExprs,
    UpdateValue,
    _FilterableReturningMixin,
    _ReturningMixin,
    ensure_writable,
)

type MergeAssignValue = ColBase | ExprBase

type MergeCompiledValue = str | RustExpr


@dataclass(frozen=True, kw_only=True, slots=True)
class MergeMatchedUpdate:
    sets: tuple[tuple[str, MergeCompiledValue], ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class MergeMatchedDelete:
    pass


@dataclass(frozen=True, kw_only=True, slots=True)
class MergeNotMatchedInsert:
    columns: tuple[tuple[str, MergeCompiledValue], ...]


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


def _collect_merge_col_map(
    table: type[Table],
    assignments: Sequence[Assign],
    kwargs: dict[str, MergeAssignValue],
    clause: str,
    *,
    require_non_empty: bool = True,
) -> dict[str, MergeAssignValue]:
    merged: dict[str, MergeAssignValue] = {}
    for item in assignments:
        col = item.column
        if table.__pg_columns__.get(col.name) is not col:
            msg = f"Column {col.owner.__name__}.{col.name} does not belong to {table.__name__}"
            raise QueryBuildError(f"{msg} in Merge.{clause}")
        if not isinstance(item.value, (ColBase, ExprBase)):
            raise QueryBuildError(
                f"Merge.{clause} requires a source column or SQL Expr on the right-hand side of "
                f"{col.owner.__name__}.{col.name}.to(...)"
            )
        merged[col.name] = item.value
    for k, v in kwargs.items():
        if not isinstance(v, (ColBase, ExprBase)):
            raise QueryBuildError(
                f"Merge.{clause} requires a source column or SQL Expr for {k!r}, "
                f"got {type(v).__name__}"
            )
        merged[k] = v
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


def _table_source_cols(src: AnyTable, target: type[Table]) -> dict[str, str | None]:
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
    if src_ty is not None and pg_type_family(src_ty) != pg_type_family(tcol.pg_type):
        raise QueryBuildError(
            f"Incompatible column type in Merge.{clause}(by_name=True) on {target.__name__}: "
            f"source {name!r} ({src_ty}) vs target {tcol.name!r} ({tcol.pg_type})"
        )
    return True


def _validate_resolved_pairs(
    target: type[Table], pairs: dict[str, MergeCompiledValue], clause: str
) -> None:
    if not pairs:
        raise QueryBuildError(
            f"Merge.{clause}(by_name=True) matched 0 columns on {target.__name__}"
        )
    if clause == "when_not_matched_insert":
        validate_required_target_cols(target, pairs, f"Merge.{clause}")


def _resolve_by_name[TargetT: Table, SourceT: Table](
    stmt: Merge[TargetT, SourceT],
    explicit: dict[str, MergeAssignValue],
    exclude: Sequence[ColBase | str],
    clause: str,
) -> tuple[tuple[str, MergeCompiledValue], ...]:
    is_update = clause == "when_matched_update"
    if stmt._source is None:
        raise QueryBuildError(f"Merge.{clause}(by_name=True) requires .using(...) first")
    if is_update and not stmt._on:
        raise QueryBuildError(f"Merge.{clause}(by_name=True) requires .on(...) first")
    src_cols = _resolve_source_cols(stmt._source, stmt._table, clause)
    skip_src = extract_excluded(exclude, src_cols, f"Merge.{clause}") | {
        s.name for s in explicit.values() if isinstance(s, ColBase)
    }
    if is_update:
        skip_src |= {right for _, right in stmt._on}
    on_target = {left for left, _ in stmt._on} if is_update else set[str]()
    pairs: dict[str, MergeCompiledValue] = {
        n: n
        for n, ty in src_cols.items()
        if n not in skip_src
        and n not in explicit
        and _check_auto_target(stmt._table, n, ty, on_target, clause)
    }
    pairs.update(
        (tname, val.name if isinstance(val, ColBase) else val._rust)
        for tname, val in explicit.items()
    )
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
        pairs: list[tuple[str, str]] = []
        for k in keys:
            if isinstance(k, ColBase):
                pairs.append((k.name, k.name))
            elif (
                isinstance(k, tuple)
                and len(k) == 2
                and isinstance(k[0], ColBase)
                and isinstance(k[1], ColBase)
            ):
                pairs.append((k[0].name, k[1].name))
            else:
                raise QueryBuildError(
                    f"Merge.on(...) expects Col or (TargetCol, SourceCol) pairs, got "
                    f"{type(k).__name__}; use .on(Target.col) or .on((Target.col, Source.col))"
                )
        return replace(self, _on=(*self._on, *pairs))

    def _resolve_pairs(
        self,
        assignments: Sequence[Assign],
        kwargs: dict[str, MergeAssignValue],
        by_name: bool,
        exclude: Sequence[ColBase | str],
        clause: str,
    ) -> tuple[tuple[str, MergeCompiledValue], ...]:
        if not by_name:
            if exclude:
                raise QueryBuildError(f"Merge.{clause}(exclude=...) requires by_name=True")
            col_map = _collect_merge_col_map(self._table, assignments, kwargs, clause)
            return tuple(
                (tcol, val.name if isinstance(val, ColBase) else val._rust)
                for tcol, val in col_map.items()
            )
        explicit = _collect_merge_col_map(
            self._table, assignments, kwargs, clause, require_non_empty=False
        )
        return _resolve_by_name(self, explicit, exclude, clause)

    def when_matched_update(
        self,
        *assignments: Assign,
        by_name: bool = False,
        exclude: Sequence[ColBase | str] = (),
        **sets: MergeAssignValue,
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
        **cols: MergeAssignValue,
    ) -> Merge[TargetT, SourceT]:
        pairs = self._resolve_pairs(assignments, cols, by_name, exclude, "when_not_matched_insert")
        return replace(self, _clauses=(*self._clauses, MergeNotMatchedInsert(columns=pairs)))

    def when_not_matched_do_nothing(self) -> Merge[TargetT, SourceT]:
        return replace(self, _clauses=(*self._clauses, _MERGE_NOT_MATCHED_DO_NOTHING))


def merge[T: Table](target: type[T]) -> Merge[T, Table]:
    ensure_writable(target, "MERGE into")
    return Merge(_table=target)


@dataclass(frozen=True, kw_only=True, slots=True)
class Insert[T: Table](_OnConflictMixin[T], Executable[T]):
    _instance: T | None = None
    _supplied_cols: frozenset[str] | None = None

    def _insert_present_cols(self) -> frozenset[str] | None:
        if self._instance is None:
            return None
        if self._supplied_cols is not None:
            return self._supplied_cols
        return table_present_cols(self._table, (self._instance,))

    @overload
    def values(
        self,
        instance: T | Create[T],
        *,
        by_name: Literal[False] = False,
        **overrides: InsertOverrideValue,
    ) -> Insert[T]: ...

    @overload
    def values(
        self,
        instance: object,
        *,
        by_name: Literal[True],
        exclude: Sequence[ColBase | str] = (),
        **overrides: InsertOverrideValue,
    ) -> Insert[T]: ...

    def values(
        self,
        instance: object,
        *,
        by_name: bool = False,
        exclude: Sequence[ColBase | str] = (),
        **overrides: InsertOverrideValue,
    ) -> Insert[T]:
        supplied: frozenset[str] | None
        if by_name:
            resolved, supplied = build_insert_by_name(
                self._table, instance, exclude=exclude, overrides=overrides
            )
        else:
            if exclude:
                raise QueryBuildError("Insert.values(exclude=...) requires by_name=True")
            resolved, supplied = resolve_typed_insert(self._table, instance, overrides=overrides)
        present = supplied if supplied is not None else table_present_cols(self._table, (resolved,))
        refined = _refine_on_conflict(self._table, self._on_conflict, present)
        return replace(self, _instance=resolved, _supplied_cols=supplied, _on_conflict=refined)

    def from_select(
        self,
        query: InsertSourceQuery,
        columns: Sequence[ColBase] | None = None,
    ) -> InsertFromSelect[T]:
        if self._instance is not None:
            raise QueryBuildError("Cannot combine Insert.values(...) with Insert.from_select(...)")
        cols = resolve_insert_select_columns(self._table, columns)
        refined = _refine_on_conflict(self._table, self._on_conflict, frozenset(cols))
        return InsertFromSelect(
            _table=self._table,
            _source=query,
            _columns=cols,
            _on_conflict=refined,
            _returning=self._returning,
            _hydrate_table=self._hydrate_table,
            _tag=self._tag,
            _timeout_ms=self._timeout_ms,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class InsertMany[T: Table](_OnConflictMixin[T], Executable[T]):
    _instances: tuple[Table, ...] = ()
    _by_name_plan: ByNameInsertPlan | None = None

    def _insert_present_cols(self) -> frozenset[str] | None:
        if self._by_name_plan is not None:
            return self._by_name_plan.source_cols
        return table_present_cols(self._table, self._instances) if self._instances else None


@dataclass(frozen=True, kw_only=True, slots=True)
class InsertSubtype[T: Table](_ReturningMixin[T], Executable[T]):
    _values: tuple[tuple[str, PgValue | UnsetType], ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class _FilteredDmlMixin[T: Table](_FilterableReturningMixin[T]):
    _filter: Expr[bool] | None = None
    _allow_full_table_reason: str | None = None

    def allow_full_table(self, *, reason: str) -> Self:
        if not reason.strip():
            raise ValueError("allow_full_table requires a non-empty reason")
        return replace(self, _allow_full_table_reason=reason)

    def where(self, predicate: Expr[bool] | None) -> Self:
        if predicate is None:
            return self
        combined = predicate if self._filter is None else (self._filter & predicate)
        return replace(self, _filter=combined)


@dataclass(frozen=True, kw_only=True, slots=True)
class Update[T: Table](_FilteredDmlMixin[T], Executable[T]):
    _sets: tuple[tuple[str, UpdateValue], ...] = ()
    _from_tables: tuple[type[Table] | CteTarget, ...] = ()

    def from_(self, *sources: type[Table] | CteTarget) -> Update[T]:
        if not sources:
            raise QueryBuildError("Update.from_(...) requires at least one source table or CTE")
        return replace(self, _from_tables=(*self._from_tables, *sources))

    def set(self, *assignments: Assign, **values: UpdateValue | UnsetType) -> Update[T]:
        if unknown := sorted(set(values) - set(self._table.__pg_columns__)):
            raise QueryBuildError(f"Unknown columns on {self._table.__name__}: {unknown}")
        merged = dict(self._sets)
        merge_assignments(self._table, assignments, merged)
        merged.update(
            {col_name: val for col_name, val in values.items() if not isinstance(val, UnsetType)}
        )
        if gen := [n for n in merged if self._table.__pg_columns__[n].generated is not None]:
            raise QueryBuildError(f"Cannot UPDATE generated column {gen[0]!r}")
        if stamped := [n for n in merged if self._table.__pg_columns__[n].stamp is not None]:
            raise QueryBuildError(
                f"Cannot UPDATE {stamped[0]!r}: pgdorm maintains created_at/updated_at stamps"
            )
        ordered = tuple(
            (name, merged[name]) for name in self._table.__pg_column_order__ if name in merged
        )
        return replace(self, _sets=ordered)

    def patch(self, patch: Patch[T]) -> Update[T]:
        if patch.target is not self._table:
            raise TypeError(
                f"Cannot apply Patch[{patch.target.__name__}] to update({self._table.__name__})"
            )
        if not patch:
            raise QueryBuildError(
                f"Cannot apply empty Patch[{self._table.__name__}] with no dirty fields"
            )
        return self.set(**patch.to_values())


@dataclass(frozen=True, kw_only=True, slots=True)
class Delete[T: Table](_FilteredDmlMixin[T], Executable[T]):
    _using_tables: tuple[type[Table] | CteTarget, ...] = ()

    def using(self, *sources: type[Table] | CteTarget) -> Delete[T]:
        if not sources:
            raise QueryBuildError("Delete.using(...) requires at least one source table or CTE")
        return replace(self, _using_tables=(*self._using_tables, *sources))


def insert[T: Table](table: type[T]) -> Insert[T]:
    ensure_writable(table, "INSERT into")
    return Insert(_table=table)


def insert_subtype[T: Table](table: type[T], **values: PgValue | UnsetType) -> InsertSubtype[T]:
    ensure_writable(table, "INSERT into")
    if not isinstance(table.__pg_inheritance__, CtiSubtypeInfo):
        raise QueryBuildError(f"{table.__name__} is not a joined=True CTI subtype")
    if unknown := sorted(set(values) - set(table.__pg_own_columns__)):
        raise QueryBuildError(
            f"Unknown or parent-owned columns for insert_subtype({table.__name__}): {unknown}"
        )
    return InsertSubtype(_table=table, _values=tuple(values.items()))


def _build_insert_many[T: Table](
    table: type[T], instances: Sequence[object], *, by_name: bool, exclude: Sequence[ColBase | str]
) -> InsertMany[T]:
    ensure_writable(table, "INSERT into")
    if by_name:
        if isinstance(exclude, str):
            raise QueryBuildError("insert_many(exclude=...) expects a sequence, not a bare str")
        rows = tuple(instances)
        plan = build_insert_many_plan(table, rows, exclude=exclude) if rows else None
        return InsertMany(_table=table, _by_name_plan=plan)
    if exclude:
        raise QueryBuildError("insert_many(exclude=...) requires by_name=True")
    return InsertMany(_table=table, _instances=resolve_typed_insert_many(table, instances))


@overload
def insert_many[T: Table](
    table: type[T], instances: Sequence[T], *, by_name: Literal[False] = False
) -> InsertMany[T]: ...


@overload
def insert_many[T: Table](
    table: type[T],
    instances: Sequence[object],
    *,
    by_name: Literal[True],
    exclude: Sequence[ColBase | str] = (),
) -> InsertMany[T]: ...


def insert_many[T: Table](
    table: type[T],
    instances: Sequence[object],
    *,
    by_name: bool = False,
    exclude: Sequence[ColBase | str] = (),
) -> InsertMany[T]:
    return _build_insert_many(table, instances, by_name=by_name, exclude=exclude)


def update[T: Table](table: type[T]) -> Update[T]:
    ensure_writable(table, "UPDATE")
    return Update(_table=table)


def delete[T: Table](table: type[T]) -> Delete[T]:
    ensure_writable(table, "DELETE from")
    return Delete(_table=table)


def touched_stamp_columns(tbl: type[Table], *, skip: Container[str] = ()) -> tuple[str, ...]:
    """`pg.updated_at()` columns an UPDATE of `tbl` re-stamps with `now()`.

    Joined subtypes only touch their own columns; `skip` holds columns a MERGE arm maps itself.
    """
    own = (
        set(tbl.__pg_own_columns__)
        if isinstance(tbl.__pg_inheritance__, CtiSubtypeInfo)
        else set(tbl.__pg_column_order__)
    )
    return tuple(
        n
        for n in tbl.__pg_column_order__
        if n in own and n not in skip and tbl.__pg_columns__[n].stamp == "updated"
    )
