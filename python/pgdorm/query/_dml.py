from collections.abc import Container, Sequence
from dataclasses import dataclass, replace
from typing import Literal, Self, assert_never, cast, overload

from pgdorm._pgdorm import RustExpr
from pgdorm.model import (
    UNSET,
    AnyTable,
    Assign,
    BoolPredicate,
    ColBase,
    Create,
    Expr,
    ExprBase,
    NamedExprBase,
    Patch,
    QueryBuildError,
    Table,
    UnsetType,
    unwrap_table_alias,
)
from pgdorm.query._by_name import (
    ByNameInsertPlan,
    InsertOverrideValue,
    build_insert_by_name,
    build_insert_from_kwargs,
    build_insert_many_plan,
    check_writable_target,
    col_belongs_to_table,
    extract_excluded,
    is_col_omitted,
    merge_assignments,
    reject_str_exclude,
    resolve_typed_insert,
    resolve_typed_insert_many,
    table_present_cols,
    validate_required_target_cols,
    validate_writable_columns,
)
from pgdorm.query._insert_select import (
    InsertFromSelect,
    InsertSourceQuery,
    _OnConflictMixin,
    _refine_on_conflict,
    resolve_insert_select_columns,
)
from pgdorm.query._joins import CteTarget, opt_bool_pred
from pgdorm.query._select import AllTableCols, QueryRow, Select, SelectedCols, TableSource
from pgdorm.query._select_cols import (
    CurrvalRef,
    Executable,
    ReturningRefBase,
    ReturningTarget,
    SelectedExprs,
    UpdateValue,
    _and_preds,
    _FilterableReturningMixin,
    _TaggableMixin,
    ensure_writable,
    normalize_returning,
)

type MergeAssignValue = ColBase | ExprBase | CurrvalRef

type MergeCompiledValue = str | ExprBase | RustExpr | CurrvalRef


type MergeClauseKind = Literal["matched", "not_matched", "not_matched_by_source"]


@dataclass(frozen=True, kw_only=True, slots=True)
class MergeClause:
    kind: MergeClauseKind
    action: Literal["update", "insert", "delete", "do_nothing"]
    condition: Expr[bool] | None = None
    pairs: tuple[tuple[str, MergeCompiledValue], ...] = ()


_MERGE_MATCHED_DELETE = MergeClause(kind="matched", action="delete")
_MERGE_MATCHED_DO_NOTHING = MergeClause(kind="matched", action="do_nothing")
_MERGE_NOT_MATCHED_DO_NOTHING = MergeClause(kind="not_matched", action="do_nothing")
_MERGE_NOT_MATCHED_BY_SOURCE_DELETE = MergeClause(kind="not_matched_by_source", action="delete")
_MERGE_NOT_MATCHED_BY_SOURCE_DO_NOTHING = MergeClause(
    kind="not_matched_by_source", action="do_nothing"
)


@dataclass(frozen=True, kw_only=True, slots=True)
class MergeUnnestSource:
    table: type[Table]
    rows: tuple[Table, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class MergeSelectSource:
    stmt: Select[QueryRow]


@dataclass(frozen=True, kw_only=True, slots=True)
class MergeCteSource:
    cte: CteTarget


type MergeSourceSpec = type[Table] | MergeUnnestSource | MergeSelectSource | MergeCteSource


def _merge_source_cte_name(source: MergeSourceSpec | None) -> str | None:
    return source.cte.name if isinstance(source, MergeCteSource) else None


def _merge_source_table_for_returning(source: MergeSourceSpec | None) -> AnyTable | None:
    match source:
        case MergeUnnestSource(table=src_tbl):
            return src_tbl
        case MergeSelectSource(stmt=sub_sel) if isinstance(sub_sel._source, TableSource):
            return unwrap_table_alias(sub_sel._source.table)[0]
        case type() as src_tbl:
            return src_tbl
        case _:
            return None


def _merge_compiled_val(val: MergeAssignValue, cte_name: str | None) -> MergeCompiledValue:
    if isinstance(val, ColBase):
        return val.name
    if (
        cte_name is not None
        and isinstance(val, NamedExprBase)
        and val._alias is None
        and val._func is None
        and val._col_ref is not None
        and val._col_ref[0] == cte_name
    ):
        return val._col_ref[1]
    return val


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
        if not col_belongs_to_table(table, col):
            msg = f"Column {col.owner.__name__}.{col.name} does not belong to {table.__name__}"
            raise QueryBuildError(f"{msg} in Merge.{clause}")
        if not isinstance(item.value, (ColBase, ExprBase, CurrvalRef)):
            raise QueryBuildError(
                f"Merge.{clause} requires a source column or SQL Expr on the right-hand side of "
                f"{col.owner.__name__}.{col.name}.to(...)"
            )
        merged[col.name] = item.value
    for k, v in kwargs.items():
        if not isinstance(v, (ColBase, ExprBase, CurrvalRef)):
            raise QueryBuildError(
                f"Merge.{clause} requires a source column or SQL Expr for {k!r}, "
                f"got {type(v).__name__}"
            )
        merged[k] = v
    if require_non_empty and not merged:
        raise QueryBuildError(f"Merge.{clause} requires at least one column mapping")
    validate_writable_columns(
        table,
        merged,
        f"Merge.{clause}",
        allow_created_stamp=(clause == "when_not_matched_insert"),
        allow_immutable=(clause == "when_not_matched_insert"),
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
        case MergeCteSource(cte=cte_tgt):
            proj: dict[str, str | None] | None = getattr(cte_tgt, "_projected_cols", None)
            if not proj:
                raise QueryBuildError(
                    f"Merge.{clause}(by_name=True) requires CTE {cte_tgt.name!r} "
                    "to project named columns"
                )
            return dict(proj)
        case src_tbl:
            return _table_source_cols(src_tbl, target)


def _check_auto_target(
    target: type[Table], name: str, src_ty: str | None, skip_cols: set[str], clause: str
) -> bool:
    tcol = target.__pg_columns__.get(name)
    if (
        tcol is not None
        and clause == "when_matched_update"
        and (
            name in skip_cols
            or tcol.primary_key
            or tcol.identity
            or tcol.server_managed
            or tcol.immutable
        )
    ):
        return False
    check_writable_target(target, name, src_ty, f"Merge.{clause}")
    return True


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
class _AllowFullTableMixin[T: Table](_FilterableReturningMixin[T]):
    _allow_full_table_reason: str | None = None

    def allow_full_table(self, *, reason: str) -> Self:
        if not reason.strip():
            raise QueryBuildError("allow_full_table requires a non-empty reason")
        return replace(self, _allow_full_table_reason=reason)


def _merge_source_table(source: MergeSourceSpec | None) -> type[Table] | None:
    if isinstance(source, MergeUnnestSource):
        return source.table
    if isinstance(source, type):
        return source
    return None


def _validate_merge_on_target_col(target: type[Table], col: ColBase, *, label: str) -> None:
    if target.__pg_columns__.get(col.name) is not col:
        raise QueryBuildError(
            f"Merge.on(...) {label} {col.owner.__name__}.{col.name} does not belong to "
            f"{target.__name__}"
        )


def _validate_merge_on_key(
    target: type[Table],
    source: MergeSourceSpec | None,
    key: ColBase | tuple[ColBase, ColBase | NamedExprBase],
) -> tuple[str, str]:
    src_tbl = _merge_source_table(source)
    match key:
        case ColBase():
            _validate_merge_on_target_col(target, key, label="column")
            if src_tbl is not None and key.name not in src_tbl.__pg_columns__:
                raise QueryBuildError(
                    f"Merge.on(...) column {key.name!r} does not exist on source table "
                    f"{src_tbl.__name__}; pass a (TargetCol, SourceCol) pair"
                )
            if (
                isinstance(source, MergeCteSource)
                and (proj := getattr(source.cte, "_projected_cols", None))
                and key.name not in proj
            ):
                raise QueryBuildError(
                    f"Merge.on(...) column {key.name!r} is not projected by CTE "
                    f"{source.cte.name!r}; pass a (TargetCol, cte[col]) pair"
                )
            return (key.name, key.name)
        case (ColBase() as left, ColBase() as right):
            _validate_merge_on_target_col(target, left, label="left column")
            if src_tbl is not None and src_tbl.__pg_columns__.get(right.name) is not right:
                raise QueryBuildError(
                    f"Merge.on(...) right column {right.owner.__name__}.{right.name} does not "
                    f"belong to source table {src_tbl.__name__}"
                )
            return (left.name, right.name)
        case (ColBase() as left, NamedExprBase() as right):
            _validate_merge_on_target_col(target, left, label="left column")
            cte_name = _merge_source_cte_name(source)
            if (
                right._col_ref is None
                or src_tbl is not None
                or (cte_name is not None and right._col_ref[0] != cte_name)
            ):
                raise QueryBuildError(
                    f"Merge.on(...) right column {right.name!r} does not belong to source CTE "
                    f"{cte_name!r}"
                )
            return (left.name, right._col_ref[1])
        case _:
            raise QueryBuildError(
                f"Merge.on(...) expects Col or (TargetCol, SourceCol) pairs, got "
                f"{type(key).__name__}; use .on(Target.col) or .on((Target.col, Source.col))"
            )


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
        if isinstance(source, type) and issubclass(source, Table):
            return self._with_source(source)
        return self._with_source(MergeCteSource(cte=source))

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
        /,
        *,
        by_name: Literal[False] = False,
        **overrides: InsertOverrideValue,
    ) -> Insert[T]: ...

    @overload
    def values(
        self,
        instance: object,
        /,
        *,
        by_name: Literal[True],
        exclude: Sequence[ColBase | str] = (),
        **overrides: InsertOverrideValue,
    ) -> Insert[T]: ...

    @overload
    def values(
        self,
        **overrides: InsertOverrideValue,
    ) -> Insert[T]: ...

    def values(
        self,
        instance: object = UNSET,
        /,
        *,
        by_name: bool = False,
        exclude: Sequence[ColBase | str] = (),
        **overrides: InsertOverrideValue,
    ) -> Insert[T]:
        if self._instance is not None:
            raise QueryBuildError(
                "Insert.values(...) has already been called on this Insert statement"
            )
        if isinstance(instance, list) or (
            isinstance(instance, tuple)
            and not isinstance(getattr(type(instance), "_fields", None), tuple)
        ):
            tname = self._table.__name__
            raise TypeError(
                f"Insert({tname}).values(...) expects a single row, got "
                f"{type(instance).__name__}; use pg.insert_many({tname}, rows) for bulk inserts"
            )
        supplied: frozenset[str] | None
        if isinstance(instance, UnsetType):
            if by_name:
                raise QueryBuildError("Insert.values(by_name=True) requires a source instance")
            if exclude:
                raise QueryBuildError("Insert.values(exclude=...) requires by_name=True")
            resolved, supplied = build_insert_from_kwargs(self._table, overrides)
        elif by_name:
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
        return self._copy_tags(
            InsertFromSelect(
                _table=self._table,
                _source=query,
                _columns=cols,
                _on_conflict=refined,
                _returning=self._returning,
                _hydrate_table=self._hydrate_table,
            )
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
class _FilteredDmlMixin[T: Table](_AllowFullTableMixin[T]):
    _filter: Expr[bool] | None = None

    def where(self, *predicates: BoolPredicate | None) -> Self:
        nxt = _and_preds(self._filter, predicates, context=f"{type(self).__name__}.where(...)")
        return self if nxt is self._filter else replace(self, _filter=nxt)


@dataclass(frozen=True, kw_only=True, slots=True)
class Update[T: Table](_FilteredDmlMixin[T], Executable[T]):
    _sets: tuple[tuple[str, UpdateValue], ...] = ()
    _from_tables: tuple[AnyTable | CteTarget, ...] = ()
    _origin: Literal["shortcut_update_by_pk", "optimistic_lock_update"] | None = None

    def from_(self, *sources: AnyTable | CteTarget) -> Update[T]:
        if not sources:
            raise QueryBuildError("Update.from_(...) requires at least one source table or CTE")
        return replace(self, _from_tables=(*self._from_tables, *sources))

    def set(self, *assignments: Assign[T], **values: UpdateValue | UnsetType) -> Update[T]:
        for item in assignments:
            if isinstance(item, Patch):
                raise QueryBuildError("Pass pg.Patch[T] to `.patch(body)` instead of `.set(...)`")
            if not isinstance(item, Assign):
                raise QueryBuildError(
                    "Update.set(...) positional arguments must be Col.to(value) assignments, "
                    f"got {type(item).__name__}"
                )
        if unknown := sorted(set(values) - set(self._table.__pg_columns__)):
            raise QueryBuildError(f"Unknown columns on {self._table.__name__}: {unknown}")
        merged = dict(self._sets)
        merge_assignments(self._table, assignments, merged)
        merged.update(
            {col_name: val for col_name, val in values.items() if not isinstance(val, UnsetType)}
        )
        validate_writable_columns(self._table, merged, "Update.set", allow_updated_stamp=False)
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
    _using_tables: tuple[AnyTable | CteTarget, ...] = ()

    def using(self, *sources: AnyTable | CteTarget) -> Delete[T]:
        if not sources:
            raise QueryBuildError("Delete.using(...) requires at least one source table or CTE")
        return replace(self, _using_tables=(*self._using_tables, *sources))


@overload
def insert[T: Table](target: type[T]) -> Insert[T]: ...


@overload
def insert[T: Table](target: T | Create[T]) -> Insert[T]: ...


def insert[T: Table](target: type[T] | T | Create[T]) -> Insert[T]:
    if isinstance(target, Create):
        tbl: type[T] = target.target
        ensure_writable(tbl, "INSERT into")
        return Insert(_table=tbl).values(target)
    if isinstance(target, Table):
        tbl = type(target)
        ensure_writable(tbl, "INSERT into")
        return Insert(_table=tbl).values(target)
    ensure_writable(target, "INSERT into")
    return Insert(_table=target)


def _build_insert_many[T: Table](
    table: type[T], instances: Sequence[object], *, by_name: bool, exclude: Sequence[ColBase | str]
) -> InsertMany[T]:
    ensure_writable(table, "INSERT into")
    if by_name:
        reject_str_exclude(exclude, "insert_many")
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


@overload
def update[T: Table](target: type[T]) -> Update[T]: ...


@overload
def update[T: Table](target: Patch[T]) -> Update[T]: ...


def update[T: Table](target: type[T] | Patch[T]) -> Update[T]:
    if isinstance(target, Patch):
        tbl: type[T] = target.target
        ensure_writable(tbl, "UPDATE")
        return Update(_table=tbl).patch(target)
    ensure_writable(target, "UPDATE")
    return Update(_table=target)


@dataclass(frozen=True, kw_only=True, slots=True)
class Truncate[T: Table](_TaggableMixin, Executable[T]):
    """Compile-time temp-only `TRUNCATE TABLE pg_temp.<table>` statement."""

    _table: type[T]


def truncate[T: Table](table: type[T]) -> Truncate[T]:
    """Build a `TRUNCATE TABLE` statement restricted strictly to `temp=True` tables."""
    if (
        not (isinstance(table, type) and issubclass(table, Table))
        or table is Table
        or table.__pg_abstract__
    ):
        raise QueryBuildError("pg.truncate(...) requires a concrete pg.Table subclass")
    if table.__pg_temp_mode__ is None:
        raise QueryBuildError(
            f"{table.__name__} must be declared with `temp=True` to use pg.truncate(...)"
        )
    ensure_writable(table, "TRUNCATE")
    return Truncate(_table=table)


def delete[T: Table](table: type[T]) -> Delete[T]:
    ensure_writable(table, "DELETE from")
    return Delete(_table=table)


def touched_stamp_columns(tbl: type[Table], *, skip: Container[str] = ()) -> tuple[str, ...]:
    """`pg.updated_at()` columns an UPDATE of `tbl` re-stamps with `now()`."""
    return tuple(
        n
        for n in tbl.__pg_column_order__
        if n not in skip and tbl.__pg_columns__[n].stamp == "updated"
    )
