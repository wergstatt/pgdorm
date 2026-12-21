from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import cast, overload

from pgdorm.model import (
    AnyTable,
    Assign,
    BoolPredicate,
    ColBase,
    NamedExprBase,
    QueryBuildError,
    Table,
)
from pgdorm.query._ast._dml_insert_update import (
    _AllowFullTableMixin,
    _FilteredDmlMixin,
)
from pgdorm.query._ast._dml_merge_resolve import (
    _MERGE_MATCHED_DELETE,
    _MERGE_MATCHED_DO_NOTHING,
    _MERGE_NOT_MATCHED_BY_SOURCE_DELETE,
    _MERGE_NOT_MATCHED_BY_SOURCE_DO_NOTHING,
    _MERGE_NOT_MATCHED_DO_NOTHING,
    MergeAssignValue,
    MergeClause,
    MergeCompiledValue,
    MergeCteSource,
    MergeSelectSource,
    MergeSourceSpec,
    MergeUnnestSource,
    _check_auto_target,
    _collect_merge_col_map,
    _merge_compiled_val,
    _merge_source_cte_name,
    _merge_source_table_for_returning,
    _resolve_source_cols,
    _validate_merge_on_key,
)
from pgdorm.query._ast._select import QueryRow, Select
from pgdorm.query._clauses import (
    CteTarget,
    Executable,
    ReturningRefBase,
    ReturningTarget,
    UnnestSource,
    _TaggableMixin,
    ensure_writable,
    extract_excluded,
    normalize_returning,
    opt_bool_pred,
    validate_required_target_cols,
)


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
    cte_name = _merge_source_cte_name(stmt._source)
    skip_src = extract_excluded(exclude, src_cols, f"Merge.{clause}") | {
        resolved
        for s in explicit.values()
        if isinstance(resolved := _merge_compiled_val(s, cte_name), str)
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
    pairs.update((tname, _merge_compiled_val(val, cte_name)) for tname, val in explicit.items())
    if not pairs:
        raise QueryBuildError(
            f"Merge.{clause}(by_name=True) matched 0 columns on {stmt._table.__name__}"
        )
    if not is_update:
        validate_required_target_cols(stmt._table, pairs, f"Merge.{clause}")
    return tuple(pairs.items())


@dataclass(frozen=True, kw_only=True, slots=True)
class Merge[TargetT: Table, SourceT: Table](_AllowFullTableMixin[TargetT], Executable[TargetT]):
    _source: MergeSourceSpec | None = None
    _on: tuple[tuple[str, str], ...] = ()
    _on_never: bool = False
    _clauses: tuple[MergeClause, ...] = ()

    def _with_source[S: Table](self, source: MergeSourceSpec) -> Merge[TargetT, S]:
        # typing-boundary: dataclasses.replace preserves SourceT; retype phantom SourceT -> S
        return cast(Merge[TargetT, S], replace(self, _source=source))

    @overload
    def using[S: Table](self, source: type[S]) -> Merge[TargetT, S]: ...

    @overload
    def using(self, source: Select[QueryRow] | CteTarget) -> Merge[TargetT, Table]: ...

    def using(self, source: type[Table] | Select[QueryRow] | CteTarget) -> Merge[TargetT, Table]:
        if isinstance(source, Select):
            return self._with_source(MergeSelectSource(stmt=source))
        if (
            isinstance(source, type)
            and issubclass(source, Table)
            and source is not Table
            and not source.__pg_abstract__
        ):
            return self._with_source(source)
        if isinstance(source, CteTarget):
            return self._with_source(MergeCteSource(cte=source))
        raise QueryBuildError(
            f"Merge.using(...) expects a pg.Table subclass, Select, or CTE, got "
            f"{type(source).__name__}; use Merge.using_rows(...) for inline row batches "
            "or wrap pg.unnest(...) in pg.select(...)"
        )

    def using_rows[S: Table](self, rows: Sequence[S]) -> Merge[TargetT, S]:
        """Merge directly from an inline `UNNEST(...)` batch in 1 RTT (zero staging table, O5)."""
        if not rows:
            raise QueryBuildError("Merge.using_rows(...) requires at least 1 row")
        row_tuple = tuple(rows)
        src_tbl = type(row_tuple[0])
        for item in row_tuple[1:]:
            if not isinstance(item, src_tbl):
                raise TypeError(
                    f"Merge.using_rows(...) expected homogeneous {src_tbl.__name__} rows, "
                    f"got {type(item).__name__}"
                )
        return self._with_source(MergeUnnestSource(table=src_tbl, rows=row_tuple))

    def on(
        self, *keys: ColBase | tuple[ColBase, ColBase | NamedExprBase]
    ) -> Merge[TargetT, SourceT]:
        if self._on_never:
            raise QueryBuildError("Merge.on(...) cannot be combined with Merge.on_never()")
        if not keys:
            raise QueryBuildError("Merge.on(...) requires at least one join key")
        pairs = [_validate_merge_on_key(self._table, self._source, k) for k in keys]
        return replace(self, _on=(*self._on, *pairs))

    def on_never(self) -> Merge[TargetT, SourceT]:
        """Emit `ON FALSE` so every source row enters `WHEN NOT MATCHED` (1-RTT parent+child)."""
        if self._on:
            raise QueryBuildError("Merge.on_never() cannot be combined with Merge.on(...)")
        return replace(self, _on_never=True)

    def _normalize_returning(
        self, targets: tuple[ReturningTarget, ...]
    ) -> tuple[bool, tuple[ReturningRefBase, ...], tuple[ColBase | None, ...]]:
        return normalize_returning(
            self._table,
            targets,
            source_table=_merge_source_table_for_returning(self._source),
            source_cte_name=_merge_source_cte_name(self._source),
        )

    def _resolve_pairs(
        self,
        assignments: Sequence[Assign],
        kwargs: dict[str, MergeAssignValue],
        by_name: bool,
        exclude: Sequence[ColBase | str],
        clause: str,
    ) -> tuple[tuple[str, MergeCompiledValue], ...]:
        explicit = _collect_merge_col_map(
            self._table, assignments, kwargs, clause, require_non_empty=not by_name
        )
        if by_name:
            return _resolve_by_name(self, explicit, exclude, clause)
        if exclude:
            raise QueryBuildError(f"Merge.{clause}(exclude=...) requires by_name=True")
        cte_name = _merge_source_cte_name(self._source)
        return tuple((tc, _merge_compiled_val(v, cte_name)) for tc, v in explicit.items())

    def when_matched_update(
        self,
        *assignments: Assign[TargetT],
        by_name: bool = False,
        exclude: Sequence[ColBase | str] = (),
        where: BoolPredicate | None = None,
        **sets: MergeAssignValue,
    ) -> Merge[TargetT, SourceT]:
        pairs = self._resolve_pairs(assignments, sets, by_name, exclude, "when_matched_update")
        cond = opt_bool_pred(where, context="Merge.when_matched_update(where=...)")
        return replace(
            self,
            _clauses=(
                *self._clauses,
                MergeClause(kind="matched", action="update", condition=cond, pairs=pairs),
            ),
        )

    def _add_simple_clause(
        self, default: MergeClause, where: BoolPredicate | None, method: str
    ) -> Merge[TargetT, SourceT]:
        cond = opt_bool_pred(where, context=f"Merge.{method}(where=...)")
        clause = (
            default
            if cond is None
            else MergeClause(kind=default.kind, action=default.action, condition=cond)
        )
        return replace(self, _clauses=(*self._clauses, clause))

    def when_matched_delete(self, where: BoolPredicate | None = None) -> Merge[TargetT, SourceT]:
        return self._add_simple_clause(_MERGE_MATCHED_DELETE, where, "when_matched_delete")

    def when_matched_do_nothing(
        self, where: BoolPredicate | None = None
    ) -> Merge[TargetT, SourceT]:
        return self._add_simple_clause(_MERGE_MATCHED_DO_NOTHING, where, "when_matched_do_nothing")

    def when_not_matched_insert(
        self,
        *assignments: Assign[TargetT],
        by_name: bool = False,
        exclude: Sequence[ColBase | str] = (),
        where: BoolPredicate | None = None,
        **cols: MergeAssignValue,
    ) -> Merge[TargetT, SourceT]:
        pairs = self._resolve_pairs(assignments, cols, by_name, exclude, "when_not_matched_insert")
        cond = opt_bool_pred(where, context="Merge.when_not_matched_insert(where=...)")
        return replace(
            self,
            _clauses=(
                *self._clauses,
                MergeClause(kind="not_matched", action="insert", condition=cond, pairs=pairs),
            ),
        )

    def when_not_matched_do_nothing(
        self, where: BoolPredicate | None = None
    ) -> Merge[TargetT, SourceT]:
        return self._add_simple_clause(
            _MERGE_NOT_MATCHED_DO_NOTHING, where, "when_not_matched_do_nothing"
        )

    def when_not_matched_by_source_delete(
        self, where: BoolPredicate | None = None
    ) -> Merge[TargetT, SourceT]:
        return self._add_simple_clause(
            _MERGE_NOT_MATCHED_BY_SOURCE_DELETE, where, "when_not_matched_by_source_delete"
        )

    def when_not_matched_by_source_update(
        self,
        *assignments: Assign[TargetT],
        where: BoolPredicate | None = None,
        **sets: MergeAssignValue,
    ) -> Merge[TargetT, SourceT]:
        explicit = _collect_merge_col_map(
            self._table, assignments, sets, "when_not_matched_by_source_update"
        )
        cond = opt_bool_pred(where, context="Merge.when_not_matched_by_source_update(where=...)")
        cte_name = _merge_source_cte_name(self._source)
        pairs: list[tuple[str, MergeCompiledValue]] = []
        for tc, val in explicit.items():
            if isinstance(val, ColBase):
                if self._table.__pg_columns__.get(val.name) is not val:
                    raise QueryBuildError(
                        "Merge.when_not_matched_by_source_update cannot reference source column "
                        f"{val.owner.__name__}.{val.name}"
                    )
                pairs.append((tc, val._rust_col()))
            elif (
                cte_name is not None
                and isinstance(val, NamedExprBase)
                and val._col_ref is not None
                and val._col_ref[0] == cte_name
            ):
                raise QueryBuildError(
                    "Merge.when_not_matched_by_source_update cannot reference source column "
                    f"{cte_name}.{val._col_ref[1]}"
                )
            else:
                pairs.append((tc, val))
        return replace(
            self,
            _clauses=(
                *self._clauses,
                MergeClause(
                    kind="not_matched_by_source",
                    action="update",
                    condition=cond,
                    pairs=tuple(pairs),
                ),
            ),
        )

    def when_not_matched_by_source_do_nothing(
        self, where: BoolPredicate | None = None
    ) -> Merge[TargetT, SourceT]:
        return self._add_simple_clause(
            _MERGE_NOT_MATCHED_BY_SOURCE_DO_NOTHING,
            where,
            "when_not_matched_by_source_do_nothing",
        )


def merge[T: Table](target: type[T]) -> Merge[T, Table]:
    ensure_writable(target, "MERGE into")
    return Merge(_table=target)


@dataclass(frozen=True, kw_only=True, slots=True)
class Delete[T: Table](_FilteredDmlMixin[T], Executable[T]):
    _using_tables: tuple[AnyTable | CteTarget | UnnestSource, ...] = ()

    def using(self, *sources: AnyTable | CteTarget | UnnestSource) -> Delete[T]:
        if not sources:
            raise QueryBuildError(
                "Delete.using(...) requires at least one source table, CTE, or unnest source"
            )
        return replace(self, _using_tables=(*self._using_tables, *sources))


@dataclass(frozen=True, kw_only=True, slots=True)
class Truncate[T: Table](_TaggableMixin, Executable[T]):
    """Compile-time temp-only `TRUNCATE TABLE pg_temp.<table>` statement."""

    _table: type[T]


def truncate[T: Table](table: type[T]) -> Truncate[T]:
    """Build a `TRUNCATE TABLE` statement restricted strictly to `temp=OnCommit.*` tables."""
    if (
        not (isinstance(table, type) and issubclass(table, Table))
        or table is Table
        or table.__pg_abstract__
    ):
        raise QueryBuildError("pg.truncate(...) requires a concrete pg.Table subclass")
    if table.__pg_temp_mode__ is None:
        raise QueryBuildError(
            f"{table.__name__} must be declared with `temp=OnCommit.*` to use pg.truncate(...)"
        )
    ensure_writable(table, "TRUNCATE")
    return Truncate(_table=table)


def delete[T: Table](table: type[T]) -> Delete[T]:
    ensure_writable(table, "DELETE from")
    return Delete(_table=table)
