from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Literal, Self

from pgdorm._pgdorm import RustCompiledQuery
from pgdorm.enums import RowLockMode, _require_opt_enum
from pgdorm.model import (
    Assign,
    BoolPredicate,
    ColBase,
    Expr,
    QueryBuildError,
    Table,
    UnsetType,
    coerce_bool_predicate,
)
from pgdorm.query._ast._compose import (
    SetOpBase,
    WithQuery,
)
from pgdorm.query._ast._select import Select
from pgdorm.query._clauses import (
    Executable,
    InsertFromSelectCompileSpec,
    OnConflictCompileSpec,
    UpdateValue,
    _ReturningMixin,
    apply_explicit_conflict_sets,
    auto_conflict_sets,
    validate_writable_columns,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class OnConflictSpec:
    action: Literal["do_nothing", "do_update", "do_select"]
    target: tuple[str, ...]
    sets: tuple[tuple[str, UpdateValue], ...] = ()
    where: Expr[bool] | None = None
    lock: RowLockMode | None = None
    auto_cols: frozenset[str] = frozenset()


type InsertSourceQuery = Select[object] | SetOpBase | WithQuery[object]


@dataclass(frozen=True, kw_only=True, slots=True)
class _ConflictUpdateOpts:
    by_name: bool
    exclude: Sequence[ColBase | str]
    present_cols: frozenset[str] | None
    update_cols: Sequence[ColBase] | None
    assignments: Sequence[Assign]
    where: Expr[bool] | None
    sets: dict[str, UpdateValue | UnsetType]


def _validate_conflict_target(
    table: type[Table], target: tuple[ColBase, ...], *, method: str
) -> tuple[str, ...]:
    if not target:
        raise QueryBuildError(f"{method} requires at least one conflict target column")
    seen_targets: set[str] = set()
    for c in target:
        if not isinstance(c, ColBase):
            raise QueryBuildError(f"{method} target must be a Table column, got {type(c).__name__}")
        if table.__pg_columns__.get(c.name) is not c:
            raise QueryBuildError(
                f"Conflict target {c.owner.__name__}.{c.name} does not belong to {table.__name__}"
            )
        if c.name in seen_targets:
            raise QueryBuildError(f"Duplicate conflict target column {c.name!r} in {method}")
        seen_targets.add(c.name)
    return tuple(c.name for c in target)


def _build_on_conflict_do_update(
    table: type[Table],
    target: tuple[ColBase, ...],
    opts: _ConflictUpdateOpts,
) -> OnConflictSpec:
    target_names = _validate_conflict_target(table, target, method="on_conflict_do_update")
    if not opts.by_name and opts.exclude:
        raise QueryBuildError("on_conflict_do_update(exclude=...) requires by_name=True")
    merged = (
        auto_conflict_sets(table, target_names, opts.exclude, opts.present_cols)
        if opts.by_name
        else {}
    )
    auto_cols = set(merged) - apply_explicit_conflict_sets(
        table,
        merged,
        update_cols=opts.update_cols,
        assignments=opts.assignments,
        sets=opts.sets,
    )
    validate_writable_columns(table, merged, "on_conflict_do_update")
    if not merged:
        raise QueryBuildError(
            "on_conflict_do_update requires update_cols=... or at least one column assignment"
        )
    ordered = tuple((name, merged[name]) for name in table.__pg_column_order__ if name in merged)
    return OnConflictSpec(
        action="do_update",
        target=target_names,
        sets=ordered,
        where=opts.where,
        auto_cols=frozenset(auto_cols),
    )


def _refine_on_conflict(
    table: type[Table], spec: OnConflictSpec | None, present_cols: frozenset[str]
) -> OnConflictSpec | None:
    if spec is None or not spec.auto_cols:
        return spec
    kept = tuple((k, v) for k, v in spec.sets if k not in spec.auto_cols or k in present_cols)
    if not kept:
        raise QueryBuildError(
            f"on_conflict_do_update(by_name=True) on {table.__name__} matched 0 columns"
        )
    return replace(spec, sets=kept, auto_cols=spec.auto_cols & present_cols)


@dataclass(frozen=True, kw_only=True, slots=True)
class _OnConflictMixin[T: Table](_ReturningMixin[T]):
    _on_conflict: OnConflictSpec | None = None

    def _insert_present_cols(self) -> frozenset[str] | None:
        return None  # pragma: no cover

    def on_conflict_do_nothing(self, *target: ColBase) -> Self:
        return replace(
            self,
            _on_conflict=OnConflictSpec(action="do_nothing", target=tuple(c.name for c in target)),
        )

    def on_conflict_do_update(
        self,
        *target: ColBase,
        by_name: bool = False,
        exclude: Sequence[ColBase | str] = (),
        update_cols: Sequence[ColBase] | None = None,
        assignments: Assign[T] | Sequence[Assign[T]] = (),
        where: BoolPredicate | None = None,
        **sets: UpdateValue | UnsetType,
    ) -> Self:
        norm_assignments: Sequence[Assign[T]] = (
            (assignments,) if isinstance(assignments, Assign) else assignments
        )
        spec = _build_on_conflict_do_update(
            self._table,
            target,
            _ConflictUpdateOpts(
                by_name=by_name,
                exclude=exclude,
                present_cols=self._insert_present_cols(),
                update_cols=update_cols,
                assignments=norm_assignments,
                where=None
                if where is None
                else coerce_bool_predicate(where, context="on_conflict_do_update(where=...)"),
                sets=sets,
            ),
        )
        return replace(self, _on_conflict=spec)

    def on_conflict_do_select(self, *target: ColBase, for_lock: RowLockMode | None = None) -> Self:
        _require_opt_enum(for_lock, RowLockMode, param="for_lock")
        target_names = _validate_conflict_target(
            self._table, target, method="on_conflict_do_select"
        )
        spec = OnConflictSpec(action="do_select", target=target_names, lock=for_lock)
        return replace(self, _on_conflict=spec)


@dataclass(frozen=True, kw_only=True, slots=True)
class InsertFromSelect[T: Table](_OnConflictMixin[T], Executable[T]):
    _source: InsertSourceQuery
    _columns: tuple[str, ...]

    def _insert_present_cols(self) -> frozenset[str]:
        return frozenset(self._columns)


def resolve_insert_select_columns(
    table: type[Table], columns: Sequence[ColBase] | None
) -> tuple[str, ...]:
    if columns is None:
        resolved = tuple(
            name
            for name in table.__pg_column_order__
            if table.__pg_columns__[name].generated is None
            and not table.__pg_columns__[name].identity
        )
        if not resolved:
            raise QueryBuildError(
                f"Insert.from_select() found no writable columns on {table.__name__}"
            )
        return resolved
    if not columns:
        raise QueryBuildError("Insert.from_select(..., columns=...) requires at least one column")
    names: list[str] = []
    seen: set[str] = set()
    for c in columns:
        if table.__pg_columns__.get(c.name) is not c:
            raise QueryBuildError(
                f"Column {c.owner.__name__}.{c.name} does not belong to {table.__name__}"
            )
        if c.generated is not None:
            raise QueryBuildError(f"Cannot INSERT into generated column {c.name!r}")
        if c.name in seen:
            raise QueryBuildError(f"Duplicate target column {c.name!r} in Insert.from_select()")
        seen.add(c.name)
        names.append(c.name)
    return tuple(names)


def validate_do_select_returning(
    spec: OnConflictSpec | None, returning: tuple[object, ...]
) -> None:
    if spec is not None and spec.action == "do_select" and not returning:
        raise QueryBuildError("on_conflict_do_select() requires a .returning(...) clause")


def compile_insert_from_select[T: Table](
    stmt: InsertFromSelect[T],
    *,
    schema: str | None,
    compile_source: Callable[[InsertSourceQuery], RustCompiledQuery],
    compile_on_conflict: Callable[
        [type[Table], OnConflictSpec | None], OnConflictCompileSpec | None
    ],
) -> RustCompiledQuery:
    validate_do_select_returning(stmt._on_conflict, stmt._returning)
    compiled_source = compile_source(stmt._source)
    return RustCompiledQuery.compile_insert_from_select(
        InsertFromSelectCompileSpec(
            schema=schema,
            table=stmt._table.__pg_table__,
            columns=list(stmt._columns),
            source=compiled_source,
            returning=stmt._returning,
            on_conflict=compile_on_conflict(stmt._table, stmt._on_conflict),
            tag=stmt._tag,
        )
    )
