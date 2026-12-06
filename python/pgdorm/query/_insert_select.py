from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Literal, Self

from pgdorm._pgdorm import RustCompiledQuery, RustExpr, RustPgType
from pgdorm.enums import RowLockMode, _require_opt_enum
from pgdorm.model import (
    Assign,
    ColBase,
    Expr,
    PgValue,
    QueryBuildError,
    Table,
    UnsetType,
)
from pgdorm.query._by_name import (
    apply_explicit_conflict_sets,
    auto_conflict_sets,
)
from pgdorm.query._compile_specs import InsertFromSelectCompileSpec
from pgdorm.query._compose import SetOpBase, WithQuery
from pgdorm.query._select import (
    Executable,
    Select,
    UpdateValue,
    _ReturningMixin,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class OnConflictDoNothing:
    target: tuple[str, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class OnConflictDoUpdate:
    target: tuple[str, ...]
    sets: tuple[tuple[str, UpdateValue], ...]
    where: Expr[bool] | None = None
    auto_cols: frozenset[str] = frozenset()


@dataclass(frozen=True, kw_only=True, slots=True)
class OnConflictDoSelect:
    target: tuple[str, ...]
    lock: RowLockMode | None = None


type OnConflictSpec = OnConflictDoNothing | OnConflictDoUpdate | OnConflictDoSelect
type InsertSourceQuery = Select[object] | SetOpBase | WithQuery[object]


def _build_on_conflict_do_update(
    table: type[Table],
    target: tuple[ColBase, ...],
    *,
    by_name: bool,
    exclude: Sequence[ColBase | str],
    present_cols: frozenset[str] | None,
    update_cols: Sequence[ColBase] | None,
    preserve: Sequence[ColBase] | None,
    assignments: Sequence[Assign],
    where: Expr[bool] | None,
    sets: dict[str, UpdateValue | UnsetType],
) -> OnConflictDoUpdate:
    if not target:
        raise QueryBuildError("on_conflict_do_update requires at least one conflict target column")
    seen_targets: set[str] = set()
    for c in target:
        if not isinstance(c, ColBase):
            raise QueryBuildError(
                f"on_conflict_do_update target must be a Table column, got {type(c).__name__}"
            )
        if table.__pg_columns__.get(c.name) is not c:
            raise QueryBuildError(
                f"Conflict target {c.owner.__name__}.{c.name} does not belong to {table.__name__}"
            )
        if c.name in seen_targets:
            raise QueryBuildError(
                f"Duplicate conflict target column {c.name!r} in on_conflict_do_update"
            )
        seen_targets.add(c.name)
    if not by_name and exclude:
        raise QueryBuildError("on_conflict_do_update(exclude=...) requires by_name=True")
    target_names = tuple(c.name for c in target)
    merged = auto_conflict_sets(table, target_names, exclude, present_cols) if by_name else {}
    auto_cols = set(merged) - apply_explicit_conflict_sets(
        table,
        merged,
        update_cols=update_cols,
        preserve=preserve,
        assignments=assignments,
        sets=sets,
    )
    if gen := [n for n in merged if table.__pg_columns__[n].generated is not None]:
        raise QueryBuildError(f"Cannot UPDATE generated column {gen[0]!r} in on_conflict_do_update")
    if not merged:
        raise QueryBuildError(
            "on_conflict_do_update requires update_cols=... or at least one column assignment"
        )
    ordered = tuple((name, merged[name]) for name in table.__pg_column_order__ if name in merged)
    return OnConflictDoUpdate(
        target=target_names, sets=ordered, where=where, auto_cols=frozenset(auto_cols)
    )


def _refine_on_conflict(
    table: type[Table], spec: OnConflictSpec | None, present_cols: frozenset[str]
) -> OnConflictSpec | None:
    if not isinstance(spec, OnConflictDoUpdate) or not spec.auto_cols:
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
        return replace(self, _on_conflict=OnConflictDoNothing(target=tuple(c.name for c in target)))

    def on_conflict_do_update(
        self,
        *target: ColBase,
        by_name: bool = False,
        exclude: Sequence[ColBase | str] = (),
        update_cols: Sequence[ColBase] | None = None,
        preserve: Sequence[ColBase] | None = None,
        assignments: Sequence[Assign] = (),
        where: Expr[bool] | None = None,
        **sets: UpdateValue | UnsetType,
    ) -> Self:
        spec = _build_on_conflict_do_update(
            self._table,
            target,
            by_name=by_name,
            exclude=exclude,
            present_cols=self._insert_present_cols(),
            update_cols=update_cols,
            preserve=preserve,
            assignments=assignments,
            where=where,
            sets=sets,
        )
        return replace(self, _on_conflict=spec)

    def on_conflict_do_select(self, *target: ColBase, for_lock: RowLockMode | None = None) -> Self:
        _require_opt_enum(for_lock, RowLockMode, param="for_lock")
        spec = OnConflictDoSelect(target=tuple(c.name for c in target), lock=for_lock)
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


type _UpdateWireParam = PgValue | RustExpr
type _OnConflictWire = (
    tuple[Literal["do_nothing"], list[str], None]
    | tuple[
        Literal["do_update"],
        list[str],
        tuple[list[str], list[_UpdateWireParam], list[RustPgType | str], RustExpr | None],
    ]
    | tuple[Literal["do_select"], list[str], str | None]
)


def compile_insert_from_select[T: Table](
    stmt: InsertFromSelect[T],
    *,
    schema: str | None,
    compile_source: Callable[[InsertSourceQuery], RustCompiledQuery],
    compile_on_conflict: Callable[[type[Table], OnConflictSpec | None], _OnConflictWire | None],
) -> RustCompiledQuery:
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
