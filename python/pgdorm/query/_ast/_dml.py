"""Immutable DML AST builders (`Update`, `Delete`, `Truncate`, `Returning`) and shared guards."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any, Self

from pgdorm.model import (
    AliasedExpr,
    Assign,
    BoolPredicate,
    ColBase,
    ExprBase,
    NamedExpr,
    Patch,
    QueryBuildError,
    Table,
    TableMeta,
    TypeTable,
    TypeTableMeta,
    UnsetType,
    coerce_bool_predicate,
)
from pgdorm.query._ast._sources import (
    AnyCte,
    AnyTableLike,
    Cte,
    CteRef,
    Executable,
    RecursiveCte,
    UnnestSource,
    WriteCte,
    is_concrete_table,
)
from pgdorm.query._clauses import (
    MergeActionRef,
    NestedIntoPlan,
    NestedScalarSlot,
    NewRef,
    OldRef,
    UnsafeDmlError,
    extract_row_model_fields,
    unwrap_optional_inner,
    validate_into_model_cls,
    validate_reason,
    validate_timeout_ms,
    wrap_flat_into_target,
    wrap_nested_into_target,
)


def _check_writable_table(table: object, *, op: str) -> type[Table]:
    if isinstance(table, TypeTableMeta):
        raise UnsafeDmlError(
            f"Cannot {op} into read-only TypeTable '{table.__name__}' (lookup tables are read-only)"
        )
    if (
        not isinstance(table, TableMeta)
        or table is Table
        or getattr(table, "__pg_abstract__", False)
    ):
        raise QueryBuildError(f"{op}() requires a concrete pg.Table subclass, got {table!r}")
    if getattr(table, "__pg_read_only__", False):
        raise UnsafeDmlError(f"Cannot {op} read-only table '{table.__name__}' (read_only=True)")
    if getattr(table, "__pg_append_only__", False) and op in ("UPDATE", "DELETE", "TRUNCATE"):
        raise UnsafeDmlError(f"Cannot {op} append-only table '{table.__name__}' (append_only=True)")
    return table  # ty: ignore[invalid-explicit-return]


def _check_not_sti_root(table: type[Table], *, op: str) -> None:
    if (
        getattr(table, "__pg_inheritance__", None) is not None
        and getattr(table, "__pg_variant__", None) is None
    ):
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
        if isinstance(src, (Cte, WriteCte, RecursiveCte, CteRef, UnnestSource)):
            out.append(src)
        elif is_concrete_table(src):
            out.append(src)  # ty: ignore[invalid-argument-type]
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
    t_cols: Mapping[str, ColBase] = getattr(table, "__pg_columns__", {})
    if col_name not in t_cols:
        raise QueryBuildError(f"Unknown columns on {table.__name__}: {col_name!r}")
    col = t_cols[col_name]
    if getattr(col, "generated", None) is not None:
        raise QueryBuildError(f"Cannot assign generated column '{col_name}' on {table.__name__}")
    if not allow_stamps and (
        getattr(col, "is_created_at", False) or getattr(col, "is_updated_at", False)
    ):
        raise QueryBuildError(
            f"pgdorm maintains created_at/updated_at stamps automatically on {table.__name__}"
        )
    if getattr(col, "immutable", False):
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


def _returning_nested_table_plan(
    cls: type[object],
    fields: tuple[tuple[str, object], ...],
    target_table: type[Table | TypeTable],
) -> object | None:
    if len(fields) != 1:
        return None
    fname, ann = fields[0]
    inner = unwrap_optional_inner(ann)
    if not isinstance(inner, (TableMeta, TypeTableMeta)) or not issubclass(target_table, inner):
        return None
    t_cols: dict[str, ColBase] = dict(getattr(target_table, "__pg_columns__", {}))
    pk_set = set(getattr(target_table, "__pg_pk_order__", ()))
    scalars = tuple(NestedScalarSlot(field_name=c, col_index=i) for i, c in enumerate(t_cols))
    pres = tuple(i for i, c in enumerate(t_cols) if c in pk_set) or (0,)
    child = NestedIntoPlan(
        model_cls=target_table,
        is_table=True,
        optional=False,
        presence_indices=pres,
        scalars=scalars,
        children=(),
    )
    plan = NestedIntoPlan(
        model_cls=cls,
        is_table=False,
        optional=False,
        presence_indices=pres,
        scalars=(),
        children=((fname, child),),
        field_order=(fname,),
    )
    return wrap_nested_into_target(plan)


def _returning_col_from_item(item: object) -> tuple[str | None, ColBase | None]:
    if isinstance(item, ColBase):
        return item.name, item
    if isinstance(item, (OldRef, NewRef)):
        return item.name, item.col
    if isinstance(item, MergeActionRef):
        return item.name, None
    if isinstance(item, AliasedExpr):
        return item.name, item._col_ref if isinstance(item._col_ref, ColBase) else None
    if isinstance(item, NamedExpr):
        return item.name, None
    return None, None


def validate_returning_into_model(
    model_cls_obj: object,
    target_table: type[Table | TypeTable],
    returning_items: tuple[object, ...],
) -> tuple[object, tuple[object, ...]]:
    """Validate `.into(RowModel)` on `Returning`, narrowing whole-table RETURNING projections."""
    cls = validate_into_model_cls(model_cls_obj)
    fields = extract_row_model_fields(cls)
    t_cols: dict[str, ColBase] = dict(getattr(target_table, "__pg_columns__", {}))
    if len(returning_items) == 1 and is_concrete_table(returning_items[0]):
        if (nested := _returning_nested_table_plan(cls, fields, target_table)) is not None:
            return nested, returning_items
        if missing := [fn for fn, _ in fields if fn not in t_cols]:
            raise QueryBuildError(
                f"Fields {missing} on {cls.__name__} do not exist on {target_table.__name__}"
            )
        col_map: dict[str, ColBase | None] = {fn: t_cols[fn] for fn, _ in fields}
        narrowed = tuple(getattr(target_table, fn) for fn, _ in fields)
        return wrap_flat_into_target(cls, col_map), narrowed
    by_name: dict[str, ColBase | None] = {}
    for item in returning_items:
        iname, icol = _returning_col_from_item(item)
        if iname is not None:
            by_name[iname] = icol
    return wrap_flat_into_target(cls, {fn: by_name.get(fn) for fn, _ in fields}), returning_items


class _DmlMetaMixin:
    __slots__ = ()

    def tag(self, op_tag: str) -> Self:
        if not isinstance(op_tag, str) or not op_tag.strip():
            raise QueryBuildError("tag() requires a non-empty operation name")
        return replace(self, op_tag=op_tag.strip())  # ty: ignore[invalid-argument-type]

    def timeout(self, duration: float | timedelta) -> Self:
        return replace(self, timeout_ms=validate_timeout_ms(duration))  # ty: ignore[invalid-argument-type]

    def allow_unprobeable(self, *, reason: str) -> Self:
        return replace(
            self,  # ty: ignore[invalid-argument-type]
            unprobeable_ack_reason=validate_reason(reason, exc_type=QueryBuildError),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class Returning[T](_DmlMetaMixin, Executable[T]):
    """DML statement wrapped with a `RETURNING ...` projection."""

    stmt: Executable[object]
    returning_items: tuple[object, ...]
    into_target: object | None = None
    op_tag: str | None = None
    timeout_ms: int | None = None
    allow_seq_scan_reason: str | None = None
    unprobeable_ack_reason: str | None = None

    def into[M](self, model_cls: type[M]) -> Returning[M]:
        tbl = getattr(self.stmt, "table", None)
        if tbl is None:
            raise QueryBuildError("Returning statement has no target table")
        target, items = validate_returning_into_model(model_cls, tbl, self.returning_items)
        return replace(self, returning_items=items, into_target=target)  # ty: ignore[invalid-explicit-return]

    def allow_seq_scan(self, *, reason: str) -> Returning[T]:
        return replace(
            self, allow_seq_scan_reason=validate_reason(reason, exc_type=QueryBuildError)
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class Update[T](_DmlMetaMixin, Executable[T]):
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

    def set(self, *assigns: Assign[object], **kwargs: object) -> Update[T]:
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
            owner = getattr(col, "owner", None)
            if owner is not None and not issubclass(self.table, owner):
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
        p_table = getattr(patch_obj, "_target", None)
        if p_table is None or not issubclass(self.table, p_table):
            raise TypeError(
                f"Cannot apply Patch for {getattr(p_table, '__name__', p_table)} "
                f"to {self.table.__name__}"
            )
        vals: Mapping[str, object] = getattr(patch_obj, "_values", {})
        if not vals:
            raise QueryBuildError("Cannot apply empty Patch in Update.patch()")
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

    def returning(self, *items: object) -> Returning[Any]:  # typing-boundary: dynamic projection
        if not items:
            raise QueryBuildError(
                "returning() requires a Table or at least one column or expression"
            )
        return Returning(
            stmt=self,
            returning_items=tuple(items),
            op_tag=self.op_tag,
            timeout_ms=self.timeout_ms,
            allow_seq_scan_reason=self.allow_seq_scan_reason,
            unprobeable_ack_reason=self.unprobeable_ack_reason,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class Delete[T](_DmlMetaMixin, Executable[T]):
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

    def returning(self, *items: object) -> Returning[Any]:  # typing-boundary: dynamic projection
        if not items:
            raise QueryBuildError(
                "returning() requires a Table or at least one column or expression"
            )
        return Returning(
            stmt=self,
            returning_items=tuple(items),
            op_tag=self.op_tag,
            timeout_ms=self.timeout_ms,
            allow_seq_scan_reason=self.allow_seq_scan_reason,
            unprobeable_ack_reason=self.unprobeable_ack_reason,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class Truncate[T](Executable[T]):
    """Immutable `TRUNCATE TABLE pg_temp.<temp_table>` AST (temp tables only)."""

    table: type[Table]
    op_tag: str | None = None
    timeout_ms: int | None = None

    def tag(self, op_tag: str) -> Truncate[T]:
        if not isinstance(op_tag, str) or not op_tag.strip():
            raise QueryBuildError("tag() requires a non-empty operation name")
        return replace(self, op_tag=op_tag.strip())

    def timeout(self, duration: float | timedelta) -> Truncate[T]:
        return replace(self, timeout_ms=validate_timeout_ms(duration))


def update[T: Table](table: type[T] | Patch[T]) -> Update[T]:
    if isinstance(table, Patch):
        tbl = _check_writable_table(table._target, op="UPDATE")
        return Update(table=tbl).patch(table)
    tbl = _check_writable_table(table, op="UPDATE")
    return Update(table=tbl)


def delete[T](table: type[T]) -> Delete[T]:
    tbl = _check_writable_table(table, op="DELETE")
    return Delete(table=tbl)


def truncate[T: Table](table: type[T]) -> Truncate[T]:
    if (
        not isinstance(table, TableMeta)
        or table is Table
        or getattr(table, "__pg_abstract__", False)
    ):
        raise QueryBuildError(f"truncate() requires a concrete pg.Table subclass, got {table!r}")
    if not getattr(table, "__pg_temp_mode__", None):
        raise QueryBuildError(
            f"truncate() only allows temp tables (temp=OnCommit.*); '{table.__name__}' is permanent"
        )
    return Truncate(table=table)
