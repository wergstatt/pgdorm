"""Immutable DML AST builders (`Update`, `Delete`, `Truncate`, `Returning`) and shared guards."""

from collections.abc import Sequence
from dataclasses import dataclass, replace

from pgdorm.model import (
    Assign,
    BoolPredicate,
    ColBase,
    EmptyPatchError,
    ExprBase,
    ExprNode,
    Patch,
    QueryBuildError,
    Table,
    TableMeta,
    TypeTableMeta,
    UnsetType,
    coerce_bool_predicate,
)
from pgdorm.query._ast._returning import _ReturningMixin
from pgdorm.query._ast._sources import (
    AnyCte,
    AnyTableLike,
    Cte,
    CteRef,
    Executable,
    RecursiveCte,
    StmtChildren,
    UnnestSource,
    WriteCte,
    _SeqScanMixin,
    is_concrete_table,
)
from pgdorm.query._clauses import (
    UnsafeDmlError,
    validate_reason,
)


def _check_writable_table(table: object, *, op: str) -> type[Table]:
    if isinstance(table, TypeTableMeta):
        raise UnsafeDmlError(
            f"Cannot {op} into read-only TypeTable '{table.__name__}' (lookup tables are read-only)"
        )
    if (
        not (isinstance(table, type) and issubclass(table, Table))
        or table is Table
        or table.__pg_meta__.abstract
    ):
        raise QueryBuildError(f"{op}() requires a concrete pg.Table subclass, got {table!r}")
    meta = table.__pg_meta__
    if meta.read_only:
        raise UnsafeDmlError(f"Cannot {op} read-only table '{table.__name__}' (read_only=True)")
    if meta.append_only and op in ("UPDATE", "DELETE", "TRUNCATE"):
        raise UnsafeDmlError(f"Cannot {op} append-only table '{table.__name__}' (append_only=True)")
    return table


def _check_not_sti_root(table: type[Table], *, op: str) -> None:
    meta = table.__pg_meta__
    if meta.inheritance is not None and meta.variant is None:
        raise QueryBuildError(
            f"Cannot {op} STI root '{table.__name__}'; use a concrete variant subclass"
        )


def _validate_dml_sources(
    sources: Sequence[object], *, method_name: str
) -> tuple[AnyTableLike | AnyCte | UnnestSource, ...]:
    if not sources:
        raise QueryBuildError(f"{method_name} requires at least one source")
    out: list[AnyTableLike | AnyCte | UnnestSource] = []
    for src in sources:
        if isinstance(
            src, (Cte, WriteCte, RecursiveCte, CteRef, UnnestSource)
        ) or is_concrete_table(src):
            out.append(src)
        else:
            raise QueryBuildError(
                f"{method_name} expects a concrete Table/TypeTable, CTE, or UnnestSource, "
                f"got {type(src).__name__}"
            )
    return tuple(out)


def _check_assign_column(
    table: type[Table],
    col_name: str,
    *,
    context: str,
    allow_stamps: bool = False,
) -> ColBase:
    t_cols = table.__pg_meta__.columns
    if col_name not in t_cols:
        raise QueryBuildError(f"Unknown columns on {table.__name__}: {col_name!r}")
    col = t_cols[col_name]
    if col.generated is not None:
        raise QueryBuildError(f"Cannot assign generated column '{col_name}' on {table.__name__}")
    if not allow_stamps and (col.is_created_at or col.is_updated_at):
        raise QueryBuildError(
            f"pgdorm maintains created_at/updated_at stamps automatically on {table.__name__}"
        )
    if col.immutable:
        raise QueryBuildError(
            f"Cannot UPDATE immutable column '{col_name}' in {context} on {table.__name__}"
        )
    return col


def _normalize_exclude(exclude: Sequence[object] | None, *, by_name: bool) -> tuple[str, ...]:
    if exclude is None:
        return ()
    if not by_name:
        raise QueryBuildError("exclude= requires by_name=True")
    if isinstance(exclude, (str, bytes)):
        raise QueryBuildError("exclude= must be a sequence of column names/Cols, not a bare str")
    out: list[str] = []
    for item in exclude:
        if isinstance(item, ColBase):
            out.append(item.name)
        elif isinstance(item, str):
            out.append(item)
        else:
            raise TypeError(f"exclude= item must be str or Col, got {type(item).__name__}")
    return tuple(out)


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class Update[T](_SeqScanMixin, _ReturningMixin, Executable[T]):
    """Immutable `UPDATE ... SET ... [FROM ...] [WHERE ...]` AST."""

    table: type[Table]
    assignments: tuple[tuple[str, object], ...] = ()
    from_sources: tuple[AnyTableLike | AnyCte | UnnestSource, ...] = ()
    where_preds: tuple[ExprBase, ...] = ()
    allow_full_table_reason: str | None = None
    unfiltered_reason: str | None = None
    op_tag: str | None = None
    timeout_ms: int | None = None
    allow_seq_scan_reason: str | None = None
    unprobeable_ack_reason: str | None = None

    def children(self) -> StmtChildren:
        sources: tuple[object, ...] = (
            (self.table, *self.from_sources) if self.from_sources else (self.table,)
        )
        assign_exprs = tuple(v for _, v in self.assignments if isinstance(v, (ExprBase, ExprNode)))
        exprs: tuple[object, ...] = (
            (*assign_exprs, *self.where_preds) if assign_exprs else self.where_preds
        )
        return StmtChildren(sources=sources, exprs=exprs)

    def set(self, *assigns: Assign[T], **kwargs: object) -> Update[T]:
        merged = dict(self.assignments)
        for item in assigns:
            if isinstance(item, Patch):
                raise QueryBuildError("Pass pg.Patch[T] to `.patch(body)` instead of `.set(...)`")
            if not isinstance(item, Assign):
                raise QueryBuildError(
                    f"Update.set() positional arguments must be Col.to(value) assignments, "
                    f"got {type(item).__name__}"
                )
            col = item.col
            assert isinstance(col, ColBase)
            if col.owner is not None and not issubclass(self.table, col.owner):
                raise QueryBuildError(
                    f"Column '{col.name}' does not belong to {self.table.__name__}"
                )
            if isinstance(item.value, UnsetType):
                continue
            _check_assign_column(self.table, col.name, context="Update.set")
            merged[col.name] = item.value
        for k, v in kwargs.items():
            if isinstance(v, UnsetType):
                continue
            _check_assign_column(self.table, k, context="Update.set")
            merged[k] = v
        return replace(self, assignments=tuple(merged.items()))

    def patch[P: Table](self, patch_obj: Patch[P]) -> Update[T]:
        if not isinstance(patch_obj, Patch):
            raise TypeError(
                f"Update.patch() expects a pg.Patch instance, got {type(patch_obj).__name__}"
            )
        p_table = patch_obj._target
        if not issubclass(self.table, p_table):
            raise TypeError(f"Cannot apply Patch for {p_table.__name__} to {self.table.__name__}")
        vals = patch_obj._values
        if not vals:
            raise EmptyPatchError("Cannot apply empty Patch in Update.patch()")
        return self.set(**vals)

    def from_(self, *sources: AnyTableLike | AnyCte | UnnestSource) -> Update[T]:
        validated = _validate_dml_sources(sources, method_name="Update.from_(...)")
        return replace(self, from_sources=(*self.from_sources, *validated))

    def where(self, *predicates: BoolPredicate | None) -> Update[T]:
        kept = [
            coerce_bool_predicate(p, context="Update.where()") for p in predicates if p is not None
        ]
        if not kept:
            return self
        return replace(self, where_preds=(*self.where_preds, *kept))

    def allow_full_table(self, *, reason: str) -> Update[T]:
        return replace(
            self, allow_full_table_reason=validate_reason(reason, exc_type=QueryBuildError)
        )

    def unfiltered(self, *, reason: str) -> Update[T]:
        return replace(self, unfiltered_reason=validate_reason(reason, exc_type=QueryBuildError))


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class Delete[T](_SeqScanMixin, _ReturningMixin, Executable[T]):
    """Immutable `DELETE FROM ... [USING ...] [WHERE ...]` AST."""

    table: type[Table]
    using_sources: tuple[AnyTableLike | AnyCte | UnnestSource, ...] = ()
    where_preds: tuple[ExprBase, ...] = ()
    allow_full_table_reason: str | None = None
    unfiltered_reason: str | None = None
    op_tag: str | None = None
    timeout_ms: int | None = None
    allow_seq_scan_reason: str | None = None
    unprobeable_ack_reason: str | None = None

    def children(self) -> StmtChildren:
        sources: tuple[object, ...] = (
            (self.table, *self.using_sources) if self.using_sources else (self.table,)
        )
        return StmtChildren(sources=sources, exprs=self.where_preds)

    def using(self, *sources: AnyTableLike | AnyCte | UnnestSource) -> Delete[T]:
        validated = _validate_dml_sources(sources, method_name="Delete.using(...)")
        return replace(self, using_sources=(*self.using_sources, *validated))

    def where(self, *predicates: BoolPredicate | None) -> Delete[T]:
        kept = [
            coerce_bool_predicate(p, context="Delete.where()") for p in predicates if p is not None
        ]
        if not kept:
            return self
        return replace(self, where_preds=(*self.where_preds, *kept))

    def allow_full_table(self, *, reason: str) -> Delete[T]:
        return replace(
            self, allow_full_table_reason=validate_reason(reason, exc_type=QueryBuildError)
        )

    def unfiltered(self, *, reason: str) -> Delete[T]:
        return replace(self, unfiltered_reason=validate_reason(reason, exc_type=QueryBuildError))


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class Truncate[T](Executable[T]):
    """Immutable `TRUNCATE TABLE pg_temp.<temp_table>` AST (temp tables only)."""

    table: type[Table]
    op_tag: str | None = None
    timeout_ms: int | None = None
    unprobeable_ack_reason: str | None = None


def update[T: Table](table: type[T] | Patch[T]) -> Update[T]:
    if isinstance(table, Patch):
        tbl = _check_writable_table(table._target, op="UPDATE")
        return Update(table=tbl).patch(table)
    tbl = _check_writable_table(table, op="UPDATE")
    return Update(table=tbl)


def delete[T: Table](table: type[T]) -> Delete[T]:
    tbl = _check_writable_table(table, op="DELETE")
    return Delete(table=tbl)


def truncate[T: Table](table: type[T]) -> Truncate[T]:
    if not isinstance(table, TableMeta) or table is Table or table.__pg_meta__.abstract:
        raise QueryBuildError(f"truncate() requires a concrete pg.Table subclass, got {table!r}")
    if table.__pg_meta__.append_only:
        raise UnsafeDmlError(
            f"Cannot TRUNCATE append-only table '{table.__name__}' (append_only=True)"
        )
    if table.__pg_meta__.temp_mode is None:
        raise QueryBuildError(
            f"truncate() only allows temp tables (temp=OnCommit.*); '{table.__name__}' is permanent"
        )
    return Truncate(table=table)
