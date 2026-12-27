"""Immutable `Select[T]` and `FuncSelect[T]` query AST builders."""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any

from pgdorm.enums import (
    RowLockMode,
    RowLockWait,
    SetOpKind,
)
from pgdorm.model import (
    AliasedExpr,
    BoolPredicate,
    ColBase,
    ColNode,
    ExprBase,
    NamedExpr,
    OrderSpec,
    ParamRef,
    QueryBuildError,
    Setting,
    TableAlias,
    TypeTableAlias,
    UntypedParamRef,
    coerce_bool_predicate,
)
from pgdorm.query._ast._into_resolver import resolve_select_into
from pgdorm.query._ast._joins import (
    AsofJoinSpec,
    IncludeSpec,
    JoinSpec,
    KnnJoinSpec,
    LateralJoinSpec,
    SemiAntiJoinSpec,
)
from pgdorm.query._ast._select_helpers import (
    normalize_order_items,
    validate_seek_uniqueness,
)
from pgdorm.query._ast._select_joins import _SelectJoinsMixin
from pgdorm.query._ast._select_ops import (
    CteTarget,
    HydrationTarget,
    LateralSubquery,
    QueryRow,
    ResultRow,
    TableRef,
    exists,
    func_select_col,
    in_subquery,
    lateral,
    multi_arg_select_error,
    not_exists,
    not_in_subquery,
    subquery,
    validate_select_from_func_args,
)
from pgdorm.query._ast._setop_cte import SetOp
from pgdorm.query._ast._sources import (
    AnyCte,
    AnyTableLike,
    Cte,
    CteRef,
    FuncSource,
    ReadQuery,
    RecursiveCte,
    UnnestSource,
    WriteCte,
    is_concrete_table,
    source_alias_name,
    unwrap_table_cls,
)
from pgdorm.query._clauses import (
    GroupByItem,
    NestedIncludeSlot,
    RowLock,
    extract_row_model_fields,
    validate_into_model_cls,
    validate_non_negative_bigint,
    validate_reason,
    validate_timeout_ms,
    wrap_flat_into_target,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class SeekSpec:
    """Keyset cursor predicate attached by `.seek_after(...)` / `.seek_before(...)`."""

    values: tuple[object, ...]
    before: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class Select[T](_SelectJoinsMixin, ReadQuery[T]):
    """Immutable typed PostgreSQL `SELECT` query AST."""

    source: AnyTableLike | AnyCte | UnnestSource | FuncSource | None = None
    explicit_columns: tuple[object, ...] = ()
    distinct_flag: bool = False
    distinct_on: tuple[ExprBase, ...] = ()
    joins: tuple[JoinSpec, ...] = ()
    laterals: tuple[LateralJoinSpec, ...] = ()
    semi_anti_joins: tuple[SemiAntiJoinSpec, ...] = ()
    asof_joins: tuple[AsofJoinSpec, ...] = ()
    knn_joins: tuple[KnnJoinSpec, ...] = ()
    includes: tuple[IncludeSpec, ...] = ()
    where_preds: tuple[ExprBase, ...] = ()
    group_by_items: tuple[GroupByItem | ExprBase, ...] = ()
    having_preds: tuple[ExprBase, ...] = ()
    order_by_specs: tuple[OrderSpec, ...] = ()
    limit_val: int | None = None
    offset_val: int | None = None
    offset_reason: str | None = None
    seek_spec: SeekSpec | None = None
    row_lock: RowLock | None = None
    into_target: object | None = None
    include_slots: tuple[tuple[IncludeSpec, NestedIncludeSlot], ...] = ()
    op_tag: str | None = None
    timeout_ms: int | None = None
    unfiltered_reason: str | None = None
    allow_seq_scan_reason: str | None = None
    unprobeable_ack_reason: str | None = None

    def _existing_aliases(self) -> set[str]:
        aliases: set[str] = set()
        if self.source is not None:
            aliases.add(source_alias_name(self.source))
        aliases.update(source_alias_name(j.target) for j in self.joins)
        aliases.update(lat.source.alias_name for lat in self.laterals)
        aliases.update(source_alias_name(af.target) for af in self.asof_joins)
        aliases.update(source_alias_name(kn.target) for kn in self.knn_joins)
        return aliases

    def _existing_tables(self) -> list[tuple[str, AnyTableLike]]:
        out: list[tuple[str, AnyTableLike]] = []
        if self.source is not None and is_concrete_table(self.source):
            out.append((source_alias_name(self.source), self.source))  # ty: ignore[invalid-argument-type]
        for j in self.joins:
            if is_concrete_table(j.target):
                out.append((source_alias_name(j.target), j.target))  # ty: ignore[invalid-argument-type]
        for af in self.asof_joins:
            out.append((source_alias_name(af.target), af.target))
        for kn in self.knn_joins:
            out.append((source_alias_name(kn.target), kn.target))
        return out

    def columns(self, *cols: object) -> Select[Any]:  # typing-boundary: dynamic projection tuple
        if not cols:
            raise QueryBuildError("Select.columns() requires at least one column or expression")
        return replace(self, explicit_columns=tuple(cols), into_target=None)

    def select_except(self, *cols: object) -> Select[Any]:  # typing-boundary: dynamic projection
        if self.source is None or not is_concrete_table(self.source):
            raise QueryBuildError("select_except() requires a Table or TypeTable source")
        src_tbl = unwrap_table_cls(self.source)
        all_cols = getattr(src_tbl, "__pg_columns__", {})
        excluded_names: set[str] = set()
        for c in cols:
            if not isinstance(c, ColBase):
                raise QueryBuildError(
                    f"select_except() expects column references, got {type(c).__name__}"
                )
            c_tbl = getattr(c, "owner", None)
            if c_tbl is None or not issubclass(src_tbl, c_tbl):
                raise QueryBuildError(f"Column '{c.name}' does not belong to {src_tbl.__name__}")
            excluded_names.add(c.name)
        remaining = tuple(
            getattr(self.source, name) for name in all_cols if name not in excluded_names
        )
        if not remaining:
            raise QueryBuildError(f"select_except() excluded all columns of {src_tbl.__name__}")
        return replace(self, explicit_columns=remaining, into_target=None)

    def distinct(self, *on_exprs: ExprBase) -> Select[T]:
        return replace(self, distinct_flag=True, distinct_on=tuple(on_exprs))

    def where(self, *predicates: BoolPredicate | None) -> Select[T]:
        kept = [
            coerce_bool_predicate(p, context="Select.where()") for p in predicates if p is not None
        ]
        return replace(self, where_preds=(*self.where_preds, *kept)) if kept else self

    def apply_if[V](self, value: V | None, fn: Callable[[Select[T], V], Select[T]]) -> Select[T]:
        return fn(self, value) if value is not None else self

    def when(self, cond: bool, fn: Callable[[Select[T]], Select[T]]) -> Select[T]:
        return fn(self) if cond else self

    def fold[ItemT](
        self, items: Iterable[ItemT], fn: Callable[[Select[T], ItemT], Select[T]]
    ) -> Select[T]:
        cur = self
        for item in items:
            cur = fn(cur, item)
        return cur

    def pipe[R](self, fn: Callable[..., R], *args: object, **kwargs: object) -> R:
        return fn(self, *args, **kwargs)

    def group_by(self, *items: GroupByItem | ExprBase) -> Select[T]:
        if not items:
            raise QueryBuildError(
                "group_by() requires at least one column, expression, or grouping set"
            )
        return replace(self, group_by_items=(*self.group_by_items, *items))

    def having(self, *predicates: BoolPredicate | None) -> Select[T]:
        kept = [
            coerce_bool_predicate(p, context="Select.having()") for p in predicates if p is not None
        ]
        return replace(self, having_preds=(*self.having_preds, *kept)) if kept else self

    def order_by(self, *items: OrderSpec | ExprBase) -> Select[T]:
        if not items:
            raise QueryBuildError("order_by() requires at least one OrderSpec or Expr")
        return replace(self, order_by_specs=(*self.order_by_specs, *normalize_order_items(items)))

    def limit(self, count: int) -> Select[T]:
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise QueryBuildError(f"limit() requires a non-negative integer, got {count!r}")
        return replace(self, limit_val=validate_non_negative_bigint(count, label="limit()"))

    def offset(self, count: int, *, reason: str | None = None) -> Select[T]:
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise QueryBuildError(f"offset() requires a non-negative integer, got {count!r}")
        off = validate_non_negative_bigint(count, label="offset()")
        clean_reason = (
            validate_reason(reason, exc_type=QueryBuildError) if reason is not None else None
        )
        return replace(self, offset_val=off, offset_reason=clean_reason)

    def _seek(
        self, values: tuple[object, ...], *, before: bool, allow_non_unique_reason: str | None
    ) -> Select[T]:
        validate_seek_uniqueness(
            self.source,
            self.order_by_specs,
            self.group_by_items,
            joins=self.joins,
            values=values,
            before=before,
            allow_non_unique_reason=allow_non_unique_reason,
        )
        return replace(self, seek_spec=SeekSpec(values=values, before=before))

    def seek_after(self, *values: object, allow_non_unique_reason: str | None = None) -> Select[T]:
        return self._seek(values, before=False, allow_non_unique_reason=allow_non_unique_reason)

    def seek_before(self, *values: object, allow_non_unique_reason: str | None = None) -> Select[T]:
        return self._seek(values, before=True, allow_non_unique_reason=allow_non_unique_reason)

    def _with_lock(
        self,
        mode: RowLockMode,
        *,
        of: Sequence[AnyTableLike] = (),
        nowait: bool = False,
        skip_locked: bool = False,
    ) -> Select[T]:
        if nowait and skip_locked:
            raise QueryBuildError("Cannot combine nowait=True and skip_locked=True")
        wait = (
            RowLockWait.NOWAIT
            if nowait
            else (RowLockWait.SKIP_LOCKED if skip_locked else RowLockWait.WAIT)
        )
        return replace(self, row_lock=RowLock(mode=mode, wait=wait, of=tuple(of)))

    def for_update(
        self, *, of: Sequence[AnyTableLike] = (), nowait: bool = False, skip_locked: bool = False
    ) -> Select[T]:
        return self._with_lock(RowLockMode.UPDATE, of=of, nowait=nowait, skip_locked=skip_locked)

    def for_no_key_update(
        self, *, of: Sequence[AnyTableLike] = (), nowait: bool = False, skip_locked: bool = False
    ) -> Select[T]:
        return self._with_lock(
            RowLockMode.NO_KEY_UPDATE, of=of, nowait=nowait, skip_locked=skip_locked
        )

    def for_share(
        self, *, of: Sequence[AnyTableLike] = (), nowait: bool = False, skip_locked: bool = False
    ) -> Select[T]:
        return self._with_lock(RowLockMode.SHARE, of=of, nowait=nowait, skip_locked=skip_locked)

    def for_key_share(
        self, *, of: Sequence[AnyTableLike] = (), nowait: bool = False, skip_locked: bool = False
    ) -> Select[T]:
        return self._with_lock(RowLockMode.KEY_SHARE, of=of, nowait=nowait, skip_locked=skip_locked)

    def into[M](self, model_cls: type[M]) -> Select[M]:
        if isinstance(self.source, FuncSource) and not self.explicit_columns:
            cls = validate_into_model_cls(model_cls)
            fields = extract_row_model_fields(cls)
            alias = self.source.alias_name
            cols = tuple(
                NamedExpr(ColNode(table=alias, name=fn, pg_type="text"), name=fn, pg_type="text")
                for fn, _ in fields
            )
            return replace(
                self,
                explicit_columns=cols,
                into_target=wrap_flat_into_target(cls, dict.fromkeys(fn for fn, _ in fields)),
            )  # ty: ignore[invalid-explicit-return]
        target, proj_cols, inc_slots = resolve_select_into(
            model_cls,
            self.source,
            self.joins,
            self.laterals,
            self.asof_joins,
            self.knn_joins,
            self.includes,
            self.explicit_columns,
        )
        return replace(
            self, explicit_columns=proj_cols, into_target=target, include_slots=inc_slots
        )  # ty: ignore[invalid-explicit-return]

    @property
    def _into(self) -> object | None:
        return self.into_target

    def tag(self, op_tag: str) -> Select[T]:
        if not isinstance(op_tag, str) or not op_tag.strip():
            raise QueryBuildError("tag() requires a non-empty operation name")
        return replace(self, op_tag=op_tag.strip())

    def timeout(self, duration: float | timedelta) -> Select[T]:
        return replace(self, timeout_ms=validate_timeout_ms(duration))

    def unfiltered(self, *, reason: str) -> Select[T]:
        return replace(self, unfiltered_reason=validate_reason(reason, exc_type=QueryBuildError))

    def allow_seq_scan(self, *, reason: str) -> Select[T]:
        return replace(
            self, allow_seq_scan_reason=validate_reason(reason, exc_type=QueryBuildError)
        )

    def allow_unprobeable(self, *, reason: str) -> Select[T]:
        return replace(
            self, unprobeable_ack_reason=validate_reason(reason, exc_type=QueryBuildError)
        )

    def _set_op(self, kind: SetOpKind, other: ReadQuery[object]) -> SetOp[T]:
        return SetOp(op=kind, left=self, right=other)

    def union(self, other: ReadQuery[object]) -> SetOp[T]:
        return self._set_op(SetOpKind.UNION, other)

    def union_all(self, other: ReadQuery[object]) -> SetOp[T]:
        return self._set_op(SetOpKind.UNION_ALL, other)

    def intersect(self, other: ReadQuery[object]) -> SetOp[T]:
        return self._set_op(SetOpKind.INTERSECT, other)

    def intersect_all(self, other: ReadQuery[object]) -> SetOp[T]:
        return self._set_op(SetOpKind.INTERSECT_ALL, other)

    def except_(self, other: ReadQuery[object]) -> SetOp[T]:
        return self._set_op(SetOpKind.EXCEPT, other)

    def except_all(self, other: ReadQuery[object]) -> SetOp[T]:
        return self._set_op(SetOpKind.EXCEPT_ALL, other)


@dataclass(frozen=True, kw_only=True, slots=True)
class FuncSelect[T](Select[T]):
    """`SELECT` rooted at a set-returning function (`select_from_func(...)`) with `.col()`."""

    def col[C](self, name: str, py_type: type[C] | object = object) -> NamedExpr[C]:
        assert isinstance(self.source, FuncSource)
        return func_select_col(self.source, name, py_type)


def select[T](
    source: type[T] | TableAlias | TypeTableAlias | AnyCte | UnnestSource | FuncSource,
    *extra: object,
) -> Select[T]:
    """Start a typed `SELECT` query from a Table, TypeTable, alias, CTE, or table function."""
    if extra:
        raise multi_arg_select_error(source, extra)
    if isinstance(
        source,
        (TableAlias, TypeTableAlias, Cte, WriteCte, RecursiveCte, CteRef, UnnestSource, FuncSource),
    ):
        return Select(source=source)
    if is_concrete_table(source):
        return Select(source=source)  # ty: ignore[invalid-argument-type]
    raise QueryBuildError(f"select() expects a Table, Cte, or UnnestSource, got {source!r}")


def select_expr(*exprs: object) -> Select[Any]:  # typing-boundary: dynamic expression tuple
    """Start a table-less scalar `SELECT <expr1>, ...` query."""
    if not exprs:
        raise QueryBuildError("select_expr() requires at least one expression")
    for e in exprs:
        if isinstance(e, Setting):
            raise TypeError("Use setting.current() inside SQL expressions")
        if not isinstance(
            e, (ExprBase, ColBase, AliasedExpr, NamedExpr, ParamRef, UntypedParamRef)
        ):
            raise TypeError(
                f"select_expr() expects typed Expr/Col arguments, got {type(e).__name__}"
            )
    return Select(source=None, explicit_columns=tuple(exprs))


def select_from_func(
    func_expr: ExprBase,
    *,
    alias: str = "f",
    columns: Sequence[tuple[str, type[object] | str]] = (),
    with_ordinality: bool = False,
) -> FuncSelect[ResultRow]:
    """Start a `SELECT ... FROM func(...) AS alias` set-returning function query."""
    src = validate_select_from_func_args(func_expr, alias, columns, with_ordinality)
    return FuncSelect(source=src)


__all__ = [
    "CteTarget",
    "FuncSelect",
    "HydrationTarget",
    "LateralSubquery",
    "QueryRow",
    "ResultRow",
    "SeekSpec",
    "Select",
    "TableRef",
    "exists",
    "in_subquery",
    "lateral",
    "not_exists",
    "not_in_subquery",
    "select",
    "select_expr",
    "select_from_func",
    "subquery",
]
