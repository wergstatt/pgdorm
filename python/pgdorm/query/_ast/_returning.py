"""Shared `Returning[T]` wrapper and overloaded `.returning(...)` / metadata mixins for DML."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any, Protocol, Self, overload, runtime_checkable

from pgdorm.model import (
    AliasedExpr,
    ColBase,
    NamedExpr,
    QueryBuildError,
    Table,
    TableMeta,
    TypeTable,
    TypeTableMeta,
    ValueExpr,
)
from pgdorm.query._ast._sources import Executable, dc_replace, is_concrete_table, retype_replace
from pgdorm.query._clauses import (
    MergeActionRef,
    NestedIntoPlan,
    NestedScalarSlot,
    NewRef,
    OldRef,
    RowModelField,
    extract_row_model_field_specs,
    resolve_model_field_key,
    resolve_required_model_fields,
    unwrap_optional_inner,
    validate_into_model_cls,
    validate_reason,
    validate_timeout_ms,
    wrap_flat_into_target,
    wrap_nested_into_target,
)

type _RetExpr[R] = ValueExpr[R] | OldRef[R] | NewRef[R]


@runtime_checkable
class _HasTable(Protocol):
    @property
    def table(self) -> type[Table | TypeTable]: ...


def _as_has_table(obj: object) -> _HasTable | None:
    return obj if isinstance(obj, _HasTable) else None


@runtime_checkable
class _HasSeqScanReason(Protocol):
    @property
    def allow_seq_scan_reason(self) -> str | None: ...


def _returning_nested_table_plan(
    cls: type[object],
    field_specs: Sequence[RowModelField],
    target_table: type[Table | TypeTable],
) -> object | None:
    if len(field_specs) != 1:
        return None
    fspec = field_specs[0]
    inner = unwrap_optional_inner(fspec.annotation)
    if not isinstance(inner, (TableMeta, TypeTableMeta)) or not issubclass(target_table, inner):
        return None
    meta = target_table.__pg_meta__
    t_cols = meta.columns
    pk_set = set(meta.pk_order)
    scalars = tuple(NestedScalarSlot(field_name=cn, col_index=i) for i, cn in enumerate(t_cols))
    pres = tuple(i for i, cn in enumerate(t_cols) if cn in pk_set) or (0,)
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
        children=((fspec.py_name, child),),
        field_order=(fspec.py_name,),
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
    field_specs = extract_row_model_field_specs(cls)
    t_cols = target_table.__pg_meta__.columns
    if len(returning_items) == 1 and is_concrete_table(returning_items[0]):
        if (nested := _returning_nested_table_plan(cls, field_specs, target_table)) is not None:
            return nested, returning_items
        resolved = resolve_required_model_fields(
            cls, field_specs, t_cols, target_name=target_table.__name__
        )
        col_map: dict[str, ColBase | None] = {fn: t_cols[fn] for fn, _ in resolved}
        narrowed = tuple(t_cols[fn] for fn, _ in resolved)
        return wrap_flat_into_target(cls, col_map), narrowed
    by_name: dict[str, ColBase | None] = {}
    for item in returning_items:
        iname, icol = _returning_col_from_item(item)
        if iname is not None:
            by_name[iname] = icol
    mapped: dict[str, ColBase | None] = {}
    for fs in field_specs:
        key = resolve_model_field_key(fs, by_name) or fs.primary_key
        mapped[key] = by_name.get(key)
    return wrap_flat_into_target(cls, mapped), returning_items


class _DmlMetaMixin:
    __slots__ = ()

    def tag(self, op_tag: str) -> Self:
        if not isinstance(op_tag, str) or not op_tag.strip():
            raise QueryBuildError("tag() requires a non-empty operation name")
        return dc_replace(self, op_tag=op_tag.strip())

    def timeout(self, duration: float | timedelta) -> Self:
        return dc_replace(self, timeout_ms=validate_timeout_ms(duration))

    def allow_unprobeable(self, *, reason: str) -> Self:
        return dc_replace(
            self,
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

    def _resolve_into(self, model_cls: object) -> tuple[object, tuple[object, ...]]:
        tbl_stmt = _as_has_table(self.stmt)
        if tbl_stmt is None:
            raise QueryBuildError("Returning statement has no target table")
        return validate_returning_into_model(model_cls, tbl_stmt.table, self.returning_items)

    def _into_dynamic(self, model_cls: object) -> Returning[object]:
        target, items = self._resolve_into(model_cls)
        return retype_replace(self, returning_items=items, into_target=target)

    def into[M](self, model_cls: type[M]) -> Returning[M]:
        target, items = self._resolve_into(model_cls)
        return retype_replace(self, returning_items=items, into_target=target)

    def allow_seq_scan(self, *, reason: str) -> Returning[T]:
        return replace(
            self, allow_seq_scan_reason=validate_reason(reason, exc_type=QueryBuildError)
        )


class _ReturningMixin:
    __slots__ = ()
    op_tag: str | None
    timeout_ms: int | None
    unprobeable_ack_reason: str | None

    @overload
    def returning[R](self, item: type[R], /) -> Returning[R]: ...

    @overload
    def returning[R1](self, c1: _RetExpr[R1], /) -> Returning[tuple[R1]]: ...

    @overload
    def returning[R1, R2](
        self, c1: _RetExpr[R1], c2: _RetExpr[R2], /
    ) -> Returning[tuple[R1, R2]]: ...

    @overload
    def returning[R1, R2, R3](
        self, c1: _RetExpr[R1], c2: _RetExpr[R2], c3: _RetExpr[R3], /
    ) -> Returning[tuple[R1, R2, R3]]: ...

    @overload
    def returning[R1, R2, R3, R4](
        self, c1: _RetExpr[R1], c2: _RetExpr[R2], c3: _RetExpr[R3], c4: _RetExpr[R4], /
    ) -> Returning[tuple[R1, R2, R3, R4]]: ...

    @overload
    def returning(
        self, *items: object
    ) -> Returning[Any]: ...  # typing-boundary: dynamic projection

    def returning(self, *items: object) -> Returning[Any]:  # typing-boundary: dynamic projection
        if not items:
            raise QueryBuildError(
                "returning() requires a Table or at least one column or expression"
            )
        self_obj: object = self
        seq_reason = (
            self_obj.allow_seq_scan_reason if isinstance(self_obj, _HasSeqScanReason) else None
        )
        op_tag = self.op_tag
        timeout_ms = self.timeout_ms
        unprobeable_ack_reason = self.unprobeable_ack_reason
        assert isinstance(self, Executable)
        return Returning(
            stmt=self,
            returning_items=tuple(items),
            op_tag=op_tag,
            timeout_ms=timeout_ms,
            allow_seq_scan_reason=seq_reason,
            unprobeable_ack_reason=unprobeable_ack_reason,
        )
