"""Immutable `Insert[T]`, `InsertFromSelect[T]`, and `InsertMany[T]` AST builders."""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
from operator import attrgetter
from typing import Literal, Protocol, Self, overload

from pgdorm.enums import RowLockMode
from pgdorm.model import (
    Assign,
    BoolPredicate,
    ColBase,
    Create,
    ExprBase,
    ExprNode,
    QueryBuildError,
    Table,
    UnsetType,
)
from pgdorm.query._ast._dml import (
    _check_not_sti_root,
    _check_writable_table,
    _normalize_exclude,
)
from pgdorm.query._ast._insert_helpers import (
    OnConflictSpec,
    build_on_conflict_update,
    coerce_conflict_target_where,
    infer_from_select_cols,
    normalize_conflict_targets,
    validate_by_name_source_obj,
    validate_from_select_cols,
    validate_from_select_sti_disc,
    validate_homogeneous_supplied_sets,
    validate_insert_many_rows,
    validate_insert_values_args,
)
from pgdorm.query._ast._returning import _ReturningMixin
from pgdorm.query._ast._sources import Executable, ReadQuery, StmtChildren, _SeqScanMixin


@lru_cache(maxsize=256)
def _table_col_getters(cls: type[Table]) -> tuple[Callable[[object], object], ...]:
    return tuple(attrgetter(col) for col in cls.__pg_meta__.columns)


def _row_expr_values(row: object, table: type[Table]) -> list[object]:
    if isinstance(row, Mapping):
        vals: Iterable[object] = row.values()
    elif isinstance(row, Create):
        vals = row._values.values()
    elif isinstance(row, Table):
        vals = (g(row) for g in _table_col_getters(type(row)))
    else:
        vals = (getattr(row, c, None) for c in table.__pg_meta__.columns)
    return [v for v in vals if isinstance(v, (ExprBase, ExprNode))]


def _on_conflict_exprs(oc: OnConflictSpec) -> list[object]:
    out: list[object] = list(oc.target_items)
    if oc.target_where is not None:
        out.append(oc.target_where)
    if oc.update_where is not None:
        out.append(oc.update_where)
    out.extend(v for _, v in oc.update_assignments if isinstance(v, (ExprBase, ExprNode)))
    return out


class _NamedTupleLike(Protocol):
    _fields: tuple[str, ...]


def _is_row_sequence(obj: object) -> bool:
    return (
        isinstance(obj, Sequence)
        and not isinstance(obj, (str, bytes, bytearray, Mapping))
        and not hasattr(type(obj), "_fields")
    )


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class Insert[T](_SeqScanMixin, _ReturningMixin, Executable[T]):
    """Immutable `INSERT INTO ... VALUES (...) | SELECT ...` AST."""

    table: type[Table]
    row_value: object | None = None
    has_values: bool = False
    by_name: bool = False
    exclude_cols: tuple[str, ...] = ()
    overrides: tuple[tuple[str, object], ...] = ()
    from_select_query: ReadQuery[object] | None = None
    from_select_cols: tuple[str, ...] = ()
    on_conflict: OnConflictSpec | None = None
    op_tag: str | None = None
    timeout_ms: int | None = None
    allow_seq_scan_reason: str | None = None
    unprobeable_ack_reason: str | None = None

    def children(self) -> StmtChildren:
        stmts: tuple[Executable[object], ...] = (
            (self.from_select_query,) if self.from_select_query is not None else ()
        )
        exprs: list[object] = [v for _, v in self.overrides if isinstance(v, (ExprBase, ExprNode))]
        if self.row_value is not None:
            exprs.extend(_row_expr_values(self.row_value, self.table))
        if self.on_conflict is not None:
            exprs.extend(_on_conflict_exprs(self.on_conflict))
        return StmtChildren(sources=(self.table,), stmts=stmts, exprs=tuple(exprs))

    @property
    def _on_conflict(self) -> OnConflictSpec | None:
        return self.on_conflict

    @overload
    def values(
        self,
        row: _NamedTupleLike,
        *,
        by_name: Literal[True],
        exclude: Sequence[ColBase | str] | None = None,
        **overrides: object,
    ) -> Insert[T]: ...

    @overload
    def values[U: Table](
        self: Insert[U],
        row: Sequence[U | Create[U]],
        *,
        by_name: Literal[False] = False,
        exclude: None = None,
        **overrides: object,
    ) -> InsertMany[U]: ...

    @overload
    def values(
        self,
        row: Sequence[object],
        *,
        by_name: Literal[True],
        exclude: Sequence[ColBase | str] | None = None,
        **overrides: object,
    ) -> InsertMany[T]: ...

    @overload
    def values[U: Table](
        self: Insert[U],
        row: U | Create[U] | None = None,
        *,
        by_name: Literal[False] = False,
        exclude: None = None,
        **overrides: object,
    ) -> Insert[U]: ...

    @overload
    def values(
        self,
        row: object,
        *,
        by_name: Literal[True],
        exclude: Sequence[ColBase | str] | None = None,
        **overrides: object,
    ) -> Insert[T]: ...

    def values(
        self,
        row: object = None,
        *,
        by_name: bool = False,
        exclude: Sequence[ColBase | str] | None = None,
        **overrides: object,
    ) -> Insert[T] | InsertMany[Table]:
        if self.has_values:
            raise QueryBuildError("Insert.values() has already been called on this statement")
        if self.from_select_query is not None:
            raise QueryBuildError("Cannot combine Insert.values() with Insert.from_select()")
        if _is_row_sequence(row):
            assert isinstance(row, Sequence)
            return self._values_many(row, by_name=by_name, exclude=exclude, overrides=overrides)
        eff_table = self.table
        if (
            row is not None
            and not by_name
            and isinstance(row, Table)
            and issubclass(type(row), self.table)
            and type(row).__pg_meta__.variant is not None
        ):
            eff_table = type(row)
        else:
            _check_not_sti_root(self.table, op="INSERT")
        excl = _normalize_exclude(exclude, by_name=by_name)
        if row is None:
            if by_name:
                raise QueryBuildError(
                    "Insert.values(by_name=True) requires a source instance or mapping"
                )
            if not overrides:
                raise QueryBuildError(
                    "Insert.values() requires a row instance or at least one keyword column value"
                )
            unset_cols = tuple(k for k, v in overrides.items() if isinstance(v, UnsetType))
            row_map = {k: v for k, v in overrides.items() if not isinstance(v, UnsetType)}
            validate_insert_values_args(
                eff_table, None, by_name=False, exclude=excl, overrides=row_map
            )
            res = replace(
                self,
                row_value=row_map,
                has_values=True,
                by_name=False,
                exclude_cols=(*excl, *unset_cols),
                overrides=(),
            )
            self._check_eager_oc_by_name(res)
            return res
        if by_name:
            validate_by_name_source_obj(row)
        else:
            self._validate_typed_row(row)
        clean_ovr = tuple((k, v) for k, v in overrides.items() if not isinstance(v, UnsetType))
        validate_insert_values_args(
            eff_table, row, by_name=by_name, exclude=excl, overrides=dict(clean_ovr)
        )
        res = replace(
            self,
            table=eff_table,
            row_value=row,
            has_values=True,
            by_name=by_name,
            exclude_cols=excl,
            overrides=clean_ovr,
        )
        self._check_eager_oc_by_name(res)
        return res

    def _values_many(
        self,
        rows: Sequence[object],
        *,
        by_name: bool,
        exclude: Sequence[ColBase | str] | None,
        overrides: dict[str, object],
    ) -> InsertMany[Table]:
        eff_table = self.table
        if (
            rows
            and not by_name
            and isinstance(rows[0], Table)
            and issubclass(type(rows[0]), self.table)
            and type(rows[0]).__pg_meta__.variant is not None
        ):
            eff_table = type(rows[0])
        im = build_insert_many(
            eff_table,
            rows,
            by_name=by_name,
            exclude=exclude,
            overrides=overrides,
        )
        if (
            self.on_conflict is not None
            and self.on_conflict.update_by_name
            and not self.on_conflict.update_assignments
        ):
            validate_homogeneous_supplied_sets(eff_table, im.rows)
        return replace(
            im,
            on_conflict=self.on_conflict,
            op_tag=self.op_tag,
            timeout_ms=self.timeout_ms,
            allow_seq_scan_reason=self.allow_seq_scan_reason,
            unprobeable_ack_reason=self.unprobeable_ack_reason,
        )

    def _validate_typed_row(self, row: object) -> None:
        if isinstance(row, Create):
            if row._target is not self.table:
                raise TypeError(
                    f"Insert.values() expects Create[{self.table.__name__}], "
                    f"got Create[{row._target.__name__}]"
                )
            return
        if not isinstance(row, self.table):
            raise TypeError(
                f"Insert.values() expects a {self.table.__name__} or Create instance "
                "(or pass by_name=True)"
            )

    def _check_eager_oc_by_name(self, ins: Insert[T]) -> None:
        oc = ins.on_conflict
        if oc is None or not oc.update_by_name or oc.update_assignments:
            return
        if isinstance(ins.row_value, Mapping) and not ins.row_value and not ins.overrides:
            raise QueryBuildError("on_conflict_do_update(by_name=True) matched 0 columns")

    def from_select(
        self,
        query: ReadQuery[object],
        columns: Sequence[ColBase] | None = None,
    ) -> InsertFromSelect[T]:
        if self.has_values:
            raise QueryBuildError("Cannot combine Insert.values() with Insert.from_select()")
        _check_not_sti_root(self.table, op="INSERT")
        if columns is not None:
            col_names = validate_from_select_cols(self.table, columns)
        else:
            col_names = infer_from_select_cols(self.table, query)
        validate_from_select_sti_disc(self.table, col_names, query)
        return InsertFromSelect(
            table=self.table,
            from_select_query=query,
            from_select_cols=col_names,
            on_conflict=self.on_conflict,
            op_tag=self.op_tag,
            timeout_ms=self.timeout_ms,
            allow_seq_scan_reason=self.allow_seq_scan_reason,
            unprobeable_ack_reason=self.unprobeable_ack_reason,
        )

    def on_conflict_do_nothing(
        self,
        *targets: ColBase | ExprBase,
        target_where: BoolPredicate | None = None,
    ) -> Self:
        target_names, target_items = normalize_conflict_targets(self.table, targets)
        tw = coerce_conflict_target_where(targets, target_where)
        return replace(
            self,
            on_conflict=OnConflictSpec(
                kind="nothing",
                target_cols=target_names,
                target_items=target_items,
                target_where=tw,
            ),
        )

    def on_conflict_do_update(
        self,
        *targets: ColBase | ExprBase,
        update_cols: Sequence[ColBase] = (),
        assignments: Assign[T] | Sequence[Assign[T]] = (),
        by_name: bool = False,
        exclude: Sequence[ColBase | str] | None = None,
        where: BoolPredicate | None = None,
        target_where: BoolPredicate | None = None,
        **kwargs: object,
    ) -> Self:
        spec = build_on_conflict_update(
            self.table,
            targets,
            update_cols=update_cols,
            assignments=assignments,
            by_name=by_name,
            exclude=exclude,
            where=where,
            kwargs=kwargs,
        )
        tw = coerce_conflict_target_where(targets, target_where)
        return replace(self, on_conflict=replace(spec, target_where=tw))

    def on_conflict_do_select(
        self,
        *targets: ColBase | ExprBase,
        for_lock: RowLockMode | None = None,
        target_where: BoolPredicate | None = None,
    ) -> Self:
        if not targets:
            raise QueryBuildError("on_conflict_do_select() requires at least one conflict target")
        if for_lock is not None and not isinstance(for_lock, RowLockMode):
            raise TypeError(f"for_lock expects a RowLockMode enum, got {type(for_lock).__name__}")
        target_names, target_items = normalize_conflict_targets(self.table, targets)
        tw = coerce_conflict_target_where(targets, target_where)
        return replace(
            self,
            on_conflict=OnConflictSpec(
                kind="select",
                target_cols=target_names,
                target_items=target_items,
                target_where=tw,
                for_lock=for_lock,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class InsertFromSelect[T](Insert[T]):
    """Typed `INSERT INTO ... SELECT ...` statement returned by `Insert.from_select(...)`."""


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class InsertMany[T](_ReturningMixin, Executable[T]):
    """Immutable bulk `INSERT INTO ... SELECT FROM unnest(...)` / `VALUES (...)` AST."""

    table: type[Table]
    rows: tuple[object, ...]
    by_name: bool = False
    exclude_cols: tuple[str, ...] = ()
    overrides: tuple[tuple[str, object], ...] = ()
    on_conflict: OnConflictSpec | None = None
    op_tag: str | None = None
    timeout_ms: int | None = None
    allow_seq_scan_reason: str | None = None
    unprobeable_ack_reason: str | None = None

    def children(self) -> StmtChildren:
        if not self.overrides and self.on_conflict is None:
            return StmtChildren(sources=(self.table,))
        exprs: list[object] = [v for _, v in self.overrides if isinstance(v, (ExprBase, ExprNode))]
        if self.on_conflict is not None:
            exprs.extend(_on_conflict_exprs(self.on_conflict))
        return StmtChildren(sources=(self.table,), exprs=tuple(exprs))

    @property
    def _on_conflict(self) -> OnConflictSpec | None:
        return self.on_conflict

    def on_conflict_do_nothing(
        self,
        *targets: ColBase | ExprBase,
        target_where: BoolPredicate | None = None,
    ) -> InsertMany[T]:
        target_names, target_items = normalize_conflict_targets(self.table, targets)
        tw = coerce_conflict_target_where(targets, target_where)
        return replace(
            self,
            on_conflict=OnConflictSpec(
                kind="nothing",
                target_cols=target_names,
                target_items=target_items,
                target_where=tw,
            ),
        )

    def on_conflict_do_update(
        self,
        *targets: ColBase | ExprBase,
        update_cols: Sequence[ColBase] = (),
        assignments: Assign[T] | Sequence[Assign[T]] = (),
        by_name: bool = False,
        exclude: Sequence[ColBase | str] | None = None,
        where: BoolPredicate | None = None,
        target_where: BoolPredicate | None = None,
        **kwargs: object,
    ) -> InsertMany[T]:
        if by_name:
            validate_homogeneous_supplied_sets(self.table, self.rows)
        spec = build_on_conflict_update(
            self.table,
            targets,
            update_cols=update_cols,
            assignments=assignments,
            by_name=by_name,
            exclude=exclude,
            where=where,
            kwargs=kwargs,
        )
        tw = coerce_conflict_target_where(targets, target_where)
        return replace(self, on_conflict=replace(spec, target_where=tw))

    def on_conflict_do_select(
        self,
        *targets: ColBase | ExprBase,
        for_lock: RowLockMode | None = None,
        target_where: BoolPredicate | None = None,
    ) -> InsertMany[T]:
        if not targets:
            raise QueryBuildError("on_conflict_do_select() requires at least one conflict target")
        if for_lock is not None and not isinstance(for_lock, RowLockMode):
            raise TypeError(f"for_lock expects a RowLockMode enum, got {type(for_lock).__name__}")
        target_names, target_items = normalize_conflict_targets(self.table, targets)
        tw = coerce_conflict_target_where(targets, target_where)
        return replace(
            self,
            on_conflict=OnConflictSpec(
                kind="select",
                target_cols=target_names,
                target_items=target_items,
                target_where=tw,
                for_lock=for_lock,
            ),
        )


@overload
def insert[T: Table](table: type[T] | T | Create[T]) -> Insert[T]: ...


@overload
def insert[T: Table](table: Sequence[T | Create[T]]) -> InsertMany[T]: ...


def insert(table: object) -> Insert[object] | InsertMany[object]:
    if isinstance(table, Create):
        tbl = _check_writable_table(table._target, op="INSERT")
        return Insert(table=tbl).values(table)
    if isinstance(table, Table):
        tbl = _check_writable_table(type(table), op="INSERT")
        return Insert(table=tbl).values(table)
    if _is_row_sequence(table):
        assert isinstance(table, Sequence)
        if not table:
            raise QueryBuildError(
                "insert() cannot infer target table from an empty sequence; "
                "use pgd.insert(Table).values(rows)"
            )
        first = table[0]
        if isinstance(first, Create):
            tbl = _check_writable_table(first._target, op="INSERT")
        elif isinstance(first, Table):
            tbl = _check_writable_table(type(first), op="INSERT")
        else:
            raise TypeError(
                f"insert(rows) expects a sequence of Table or Create instances, got {first!r}"
            )
        return build_insert_many(tbl, table)
    tbl = _check_writable_table(table, op="INSERT")
    return Insert(table=tbl)


def build_insert_many[T](
    table: type[T],
    rows: Sequence[object],
    *,
    by_name: bool = False,
    exclude: Sequence[ColBase | str] | None = None,
    overrides: Mapping[str, object] | None = None,
) -> InsertMany[T]:
    tbl = _check_writable_table(table, op="INSERT")
    _check_not_sti_root(tbl, op="INSERT")
    if isinstance(rows, (str, bytes)) or not isinstance(rows, Sequence):
        raise TypeError("insert().values() expects a sequence of rows")
    excl = _normalize_exclude(exclude, by_name=by_name)
    row_tuple = tuple(rows)
    ovr = overrides or {}
    validate_insert_many_rows(tbl, row_tuple, by_name=by_name, overrides=ovr, exclude=excl)
    return InsertMany(
        table=tbl,
        rows=row_tuple,
        by_name=by_name,
        exclude_cols=excl,
        overrides=tuple((k, v) for k, v in ovr.items() if not isinstance(v, UnsetType)),
    )
