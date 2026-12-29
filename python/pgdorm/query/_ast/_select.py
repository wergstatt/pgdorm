"""Immutable `Select[T]` and `FuncSelect[T]` query AST builders."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any, Generic, Self, TypeVar, overload

from pgdorm.enums import (
    RowLockMode,
    RowLockWait,
    SetOpKind,
)
from pgdorm.model import (
    UNSET,
    AliasedExpr,
    AnyShape,
    BoolPredicate,
    ColBase,
    ColNode,
    CompareNode,
    ExistsNode,
    Expr,
    ExprBase,
    IsBoolNode,
    NamedExpr,
    OrderSpec,
    ParamRef,
    QueryBuildError,
    Setting,
    ShapeAlias,
    ShapeMeta,
    TableAlias,
    TypeTableAlias,
    UnsetType,
    UntypedParamRef,
    ValueExpr,
    coerce_bool_predicate,
)
from pgdorm.query._ast._into_resolver import resolve_select_into
from pgdorm.query._ast._joins import (
    AsofJoinSpec,
    IncludeSpec,
    JoinSpec,
    KnnJoinSpec,
    LateralJoinSpec,
    ResolvedJoinPair,
    SemiAntiJoinSpec,
    resolve_fk_join,
)
from pgdorm.query._ast._select_helpers import (
    collect_select_join_children,
    normalize_order_items,
    outer_join_nullified_aliases,
    validate_seek_uniqueness,
)
from pgdorm.query._ast._select_joins import _SelectJoinsMixin
from pgdorm.query._ast._select_ops import (
    ResultRow,
    func_select_col,
    multi_arg_select_error,
    resolve_func_source_into,
    resolve_select_except_cols,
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
    SelectSource,
    StmtChildren,
    UnnestSource,
    WriteCte,
    _SeqScanMixin,
    _T_co,
    is_concrete_table,
    retype_replace,
    source_alias_name,
)
from pgdorm.query._clauses import (
    GroupByItem,
    LimitArg,
    NestedIncludeSlot,
    RowLock,
    validate_limit_args,
    validate_offset_arg,
    validate_reason,
)


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class SeekSpec:
    """Keyset cursor predicate attached by `.seek_after(...)` / `.seek_before(...)`."""

    values: tuple[object, ...]
    before: bool = False


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class Select(_SeqScanMixin, _SelectJoinsMixin, ReadQuery[_T_co], Generic[_T_co]):  # noqa: UP046
    """Immutable typed PostgreSQL `SELECT` query AST."""

    source: SelectSource | None = None
    explicit_columns: tuple[object, ...] = ()
    distinct_flag: bool = False
    distinct_on: tuple[ExprBase, ...] = ()
    joins: tuple[JoinSpec, ...] = ()
    laterals: tuple[LateralJoinSpec, ...] = ()
    semi_anti_joins: tuple[SemiAntiJoinSpec, ...] = ()
    asof_joins: tuple[AsofJoinSpec, ...] = ()
    knn_joins: tuple[KnnJoinSpec, ...] = ()
    includes: tuple[IncludeSpec, ...] = ()
    corr_preds: tuple[ExprBase, ...] = ()
    corr_fk_pair: ResolvedJoinPair | None = None
    inherit_outer_scope: bool = False
    where_preds: tuple[ExprBase, ...] = ()
    group_by_items: tuple[GroupByItem | ExprBase, ...] = ()
    having_preds: tuple[ExprBase, ...] = ()
    order_by_specs: tuple[OrderSpec, ...] = ()
    limit_val: LimitArg | None = None
    limit_unordered_reason: str | None = None
    offset_val: LimitArg | None = None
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

    def children(self) -> StmtChildren:
        base_sources: tuple[object, ...] = (self.source,) if self.source is not None else ()
        if not (
            self.joins
            or self.laterals
            or self.semi_anti_joins
            or self.asof_joins
            or self.knn_joins
            or self.includes
        ):
            if not (
                self.explicit_columns
                or self.distinct_on
                or self.corr_preds
                or self.group_by_items
                or self.having_preds
                or self.order_by_specs
            ):
                return StmtChildren(sources=base_sources, exprs=self.where_preds)
            return StmtChildren(
                sources=base_sources,
                exprs=(
                    *self.explicit_columns,
                    *self.distinct_on,
                    *self.corr_preds,
                    *self.where_preds,
                    *self.group_by_items,
                    *self.having_preds,
                    *self.order_by_specs,
                ),
            )
        jc = collect_select_join_children(
            self.joins,
            self.laterals,
            self.semi_anti_joins,
            self.asof_joins,
            self.knn_joins,
            self.includes,
        )
        return StmtChildren(
            sources=(*base_sources, *jc.sources),
            stmts=jc.stmts,
            exprs=(
                *self.explicit_columns,
                *self.distinct_on,
                *jc.exprs,
                *self.corr_preds,
                *self.where_preds,
                *self.group_by_items,
                *self.having_preds,
                *self.order_by_specs,
            ),
        )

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
            out.append((source_alias_name(self.source), self.source))
        for j in self.joins:
            if is_concrete_table(j.target):
                out.append((source_alias_name(j.target), j.target))
        for af in self.asof_joins:
            out.append((source_alias_name(af.target), af.target))
        for kn in self.knn_joins:
            out.append((source_alias_name(kn.target), kn.target))
        return out

    @overload
    def columns[C1](self, c1: Expr[C1], /) -> Select[tuple[C1]]: ...

    @overload
    def columns[C1, C2](self, c1: Expr[C1], c2: Expr[C2], /) -> Select[tuple[C1, C2]]: ...

    @overload
    def columns[C1, C2, C3](
        self, c1: Expr[C1], c2: Expr[C2], c3: Expr[C3], /
    ) -> Select[tuple[C1, C2, C3]]: ...

    @overload
    def columns[C1, C2, C3, C4](
        self, c1: Expr[C1], c2: Expr[C2], c3: Expr[C3], c4: Expr[C4], /
    ) -> Select[tuple[C1, C2, C3, C4]]: ...

    @overload
    def columns[C1, C2, C3, C4, C5](
        self, c1: Expr[C1], c2: Expr[C2], c3: Expr[C3], c4: Expr[C4], c5: Expr[C5], /
    ) -> Select[tuple[C1, C2, C3, C4, C5]]: ...

    @overload
    def columns[C1, C2, C3, C4, C5, C6](
        self,
        c1: Expr[C1],
        c2: Expr[C2],
        c3: Expr[C3],
        c4: Expr[C4],
        c5: Expr[C5],
        c6: Expr[C6],
        /,
    ) -> Select[tuple[C1, C2, C3, C4, C5, C6]]: ...

    @overload
    def columns[C1, C2, C3, C4, C5, C6, C7](
        self,
        c1: Expr[C1],
        c2: Expr[C2],
        c3: Expr[C3],
        c4: Expr[C4],
        c5: Expr[C5],
        c6: Expr[C6],
        c7: Expr[C7],
        /,
    ) -> Select[tuple[C1, C2, C3, C4, C5, C6, C7]]: ...

    @overload
    def columns[C1, C2, C3, C4, C5, C6, C7, C8](
        self,
        c1: Expr[C1],
        c2: Expr[C2],
        c3: Expr[C3],
        c4: Expr[C4],
        c5: Expr[C5],
        c6: Expr[C6],
        c7: Expr[C7],
        c8: Expr[C8],
        /,
    ) -> Select[tuple[C1, C2, C3, C4, C5, C6, C7, C8]]: ...

    @overload
    def columns[C1, C2, C3, C4, C5, C6, C7, C8, C9](
        self,
        c1: Expr[C1],
        c2: Expr[C2],
        c3: Expr[C3],
        c4: Expr[C4],
        c5: Expr[C5],
        c6: Expr[C6],
        c7: Expr[C7],
        c8: Expr[C8],
        c9: Expr[C9],
        /,
    ) -> Select[tuple[C1, C2, C3, C4, C5, C6, C7, C8, C9]]: ...

    @overload
    def columns[C1, C2, C3, C4, C5, C6, C7, C8, C9, C10](
        self,
        c1: Expr[C1],
        c2: Expr[C2],
        c3: Expr[C3],
        c4: Expr[C4],
        c5: Expr[C5],
        c6: Expr[C6],
        c7: Expr[C7],
        c8: Expr[C8],
        c9: Expr[C9],
        c10: Expr[C10],
        /,
    ) -> Select[tuple[C1, C2, C3, C4, C5, C6, C7, C8, C9, C10]]: ...

    @overload
    def columns[C1, C2, C3, C4, C5, C6, C7, C8, C9, C10, C11](
        self,
        c1: Expr[C1],
        c2: Expr[C2],
        c3: Expr[C3],
        c4: Expr[C4],
        c5: Expr[C5],
        c6: Expr[C6],
        c7: Expr[C7],
        c8: Expr[C8],
        c9: Expr[C9],
        c10: Expr[C10],
        c11: Expr[C11],
        /,
    ) -> Select[tuple[C1, C2, C3, C4, C5, C6, C7, C8, C9, C10, C11]]: ...

    @overload
    def columns[C1, C2, C3, C4, C5, C6, C7, C8, C9, C10, C11, C12](
        self,
        c1: Expr[C1],
        c2: Expr[C2],
        c3: Expr[C3],
        c4: Expr[C4],
        c5: Expr[C5],
        c6: Expr[C6],
        c7: Expr[C7],
        c8: Expr[C8],
        c9: Expr[C9],
        c10: Expr[C10],
        c11: Expr[C11],
        c12: Expr[C12],
        /,
    ) -> Select[tuple[C1, C2, C3, C4, C5, C6, C7, C8, C9, C10, C11, C12]]: ...

    @overload
    def columns[C1, C2, C3, C4, C5, C6, C7, C8, C9, C10, C11, C12, C13](
        self,
        c1: Expr[C1],
        c2: Expr[C2],
        c3: Expr[C3],
        c4: Expr[C4],
        c5: Expr[C5],
        c6: Expr[C6],
        c7: Expr[C7],
        c8: Expr[C8],
        c9: Expr[C9],
        c10: Expr[C10],
        c11: Expr[C11],
        c12: Expr[C12],
        c13: Expr[C13],
        /,
    ) -> Select[tuple[C1, C2, C3, C4, C5, C6, C7, C8, C9, C10, C11, C12, C13]]: ...

    @overload
    def columns[C1, C2, C3, C4, C5, C6, C7, C8, C9, C10, C11, C12, C13, C14](
        self,
        c1: Expr[C1],
        c2: Expr[C2],
        c3: Expr[C3],
        c4: Expr[C4],
        c5: Expr[C5],
        c6: Expr[C6],
        c7: Expr[C7],
        c8: Expr[C8],
        c9: Expr[C9],
        c10: Expr[C10],
        c11: Expr[C11],
        c12: Expr[C12],
        c13: Expr[C13],
        c14: Expr[C14],
        /,
    ) -> Select[tuple[C1, C2, C3, C4, C5, C6, C7, C8, C9, C10, C11, C12, C13, C14]]: ...

    @overload
    def columns(self, *cols: ExprBase) -> Select[tuple[object, ...]]: ...

    def columns(self, *cols: object) -> Select[Any]:  # typing-boundary: dynamic projection tuple
        if not cols:
            raise QueryBuildError("Select.columns() requires at least one column or expression")
        for c in cols:
            if is_concrete_table(c):
                raise QueryBuildError(
                    f"Select.columns() expects column or expression arguments, got table {c!r}; "
                    "to combine whole rows with computed columns, pass only the computed "
                    "expression(s) in .columns(...) and declare the table field(s) on your "
                    ".into(Model) class"
                )
        return replace(self, explicit_columns=tuple(cols), into_target=None)

    def select_except(
        self, *cols: ColBase | str
    ) -> Select[Any]:  # typing-boundary: dynamic projection
        remaining = resolve_select_except_cols(self.source, cols)
        return replace(self, explicit_columns=remaining, into_target=None)

    def distinct(self, *on_exprs: ExprBase) -> Self:
        return replace(self, distinct_flag=True, distinct_on=tuple(on_exprs))

    def where(self, *predicates: BoolPredicate | None) -> Self:
        kept = [
            coerce_bool_predicate(p, context="Select.where()") for p in predicates if p is not None
        ]
        return replace(self, where_preds=(*self.where_preds, *kept)) if kept else self

    def group_by(self, *items: GroupByItem | ExprBase) -> Self:
        if not items:
            raise QueryBuildError(
                "group_by() requires at least one column, expression, or grouping set"
            )
        return replace(self, group_by_items=(*self.group_by_items, *items))

    def having(self, *predicates: BoolPredicate | None) -> Self:
        kept = [
            coerce_bool_predicate(p, context="Select.having()") for p in predicates if p is not None
        ]
        return replace(self, having_preds=(*self.having_preds, *kept)) if kept else self

    def order_by(self, *items: OrderSpec | ExprBase) -> Self:
        if not items:
            raise QueryBuildError("order_by() requires at least one OrderSpec or Expr")
        return replace(self, order_by_specs=(*self.order_by_specs, *normalize_order_items(items)))

    def limit(
        self,
        count: LimitArg,
        *,
        allow_unordered: bool = False,
        reason: str | None = None,
    ) -> Self:
        lim, unordered_reason = validate_limit_args(
            count, allow_unordered=allow_unordered, reason=reason
        )
        return replace(self, limit_val=lim, limit_unordered_reason=unordered_reason)

    def offset(self, count: LimitArg, *, reason: str | None = None) -> Self:
        off = validate_offset_arg(count)
        clean_reason = (
            validate_reason(reason, exc_type=QueryBuildError) if reason is not None else None
        )
        return replace(self, offset_val=off, offset_reason=clean_reason)

    def _seek(
        self, values: tuple[object, ...], *, before: bool, allow_non_unique_reason: str | None
    ) -> Self:
        nullified = outer_join_nullified_aliases(
            self.source, self.joins, self.laterals, self.asof_joins, self.knn_joins
        )
        validate_seek_uniqueness(
            self.source,
            self.order_by_specs,
            self.group_by_items,
            joins=self.joins,
            values=values,
            before=before,
            allow_non_unique_reason=allow_non_unique_reason,
            nullified_aliases=nullified,
        )
        return replace(self, seek_spec=SeekSpec(values=values, before=before))

    def seek_after(self, *values: object, allow_non_unique_reason: str | None = None) -> Self:
        return self._seek(values, before=False, allow_non_unique_reason=allow_non_unique_reason)

    def seek_before(self, *values: object, allow_non_unique_reason: str | None = None) -> Self:
        return self._seek(values, before=True, allow_non_unique_reason=allow_non_unique_reason)

    def _with_lock(
        self,
        mode: RowLockMode,
        *,
        of: Sequence[AnyTableLike] = (),
        nowait: bool = False,
        skip_locked: bool = False,
    ) -> Self:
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
    ) -> Self:
        return self._with_lock(RowLockMode.UPDATE, of=of, nowait=nowait, skip_locked=skip_locked)

    def for_no_key_update(
        self, *, of: Sequence[AnyTableLike] = (), nowait: bool = False, skip_locked: bool = False
    ) -> Self:
        return self._with_lock(
            RowLockMode.NO_KEY_UPDATE, of=of, nowait=nowait, skip_locked=skip_locked
        )

    def for_share(
        self, *, of: Sequence[AnyTableLike] = (), nowait: bool = False, skip_locked: bool = False
    ) -> Self:
        return self._with_lock(RowLockMode.SHARE, of=of, nowait=nowait, skip_locked=skip_locked)

    def for_key_share(
        self, *, of: Sequence[AnyTableLike] = (), nowait: bool = False, skip_locked: bool = False
    ) -> Self:
        return self._with_lock(RowLockMode.KEY_SHARE, of=of, nowait=nowait, skip_locked=skip_locked)

    def into[M](self, model_cls: type[M]) -> Select[M]:
        if isinstance(self.source, FuncSource) and not self.explicit_columns:
            cols, flat_target = resolve_func_source_into(self.source, model_cls)
            return retype_replace(self, explicit_columns=cols, into_target=flat_target)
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
        return retype_replace(
            self, explicit_columns=proj_cols, into_target=target, include_slots=inc_slots
        )

    @property
    def _into(self) -> object | None:
        return self.into_target

    def unfiltered(self, *, reason: str) -> Self:
        return replace(self, unfiltered_reason=validate_reason(reason, exc_type=QueryBuildError))

    def _set_op(self, kind: SetOpKind, other: ReadQuery[object]) -> SetOp[_T_co]:
        return SetOp(op=kind, left=self, right=other)

    def union(self, other: ReadQuery[object]) -> SetOp[_T_co]:
        return self._set_op(SetOpKind.UNION, other)

    def union_all(self, other: ReadQuery[object]) -> SetOp[_T_co]:
        return self._set_op(SetOpKind.UNION_ALL, other)

    def intersect(self, other: ReadQuery[object]) -> SetOp[_T_co]:
        return self._set_op(SetOpKind.INTERSECT, other)

    def intersect_all(self, other: ReadQuery[object]) -> SetOp[_T_co]:
        return self._set_op(SetOpKind.INTERSECT_ALL, other)

    def except_(self, other: ReadQuery[object]) -> SetOp[_T_co]:
        return self._set_op(SetOpKind.EXCEPT, other)

    def except_all(self, other: ReadQuery[object]) -> SetOp[_T_co]:
        return self._set_op(SetOpKind.EXCEPT_ALL, other)


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class FuncSelect(Select[_T_co], Generic[_T_co]):  # noqa: UP046
    """`SELECT` rooted at a set-returning function (`select_from_func(...)`) with `.col()`."""

    @overload
    def col[C](self, name: str, py_type: type[C]) -> NamedExpr[C]: ...

    @overload
    def col(self, name: str, py_type: None = None) -> NamedExpr[object]: ...

    def col[C](self, name: str, py_type: type[C] | None = None) -> NamedExpr[C]:
        assert isinstance(self.source, FuncSource)
        return func_select_col(self.source, name, object if py_type is None else py_type)


_SelT = TypeVar("_SelT")


def select(  # noqa: UP047
    source: type[_SelT] | AnyCte | UnnestSource | FuncSource,
    *extra: object,
) -> Select[_SelT]:
    """Start a typed `SELECT` query from a Table, TypeTable, alias, CTE, or table function."""
    if extra:
        raise multi_arg_select_error(source, extra)
    if isinstance(
        source,
        (TableAlias, TypeTableAlias, Cte, WriteCte, RecursiveCte, CteRef, UnnestSource, FuncSource),
    ):
        return Select(source=source)
    if is_concrete_table(source):
        return Select(source=source)
    if isinstance(source, (ShapeMeta, ShapeAlias)):
        sname = source.__name__
        raise QueryBuildError(
            f"select() cannot query pgd.Shape '{sname}' directly; bind it to a query with "
            f"pgd.cte({sname}, ...), pgd.lateral(..., {sname}), or "
            f"pgd.select_from_func(..., {sname})"
        )
    raise QueryBuildError(f"select() expects a Table, Cte, or UnnestSource, got {source!r}")


@overload
def select_expr[C1](e1: ValueExpr[C1], /) -> Select[tuple[C1]]: ...


@overload
def select_expr[C1, C2](e1: ValueExpr[C1], e2: ValueExpr[C2], /) -> Select[tuple[C1, C2]]: ...


@overload
def select_expr[C1, C2, C3](
    e1: ValueExpr[C1], e2: ValueExpr[C2], e3: ValueExpr[C3], /
) -> Select[tuple[C1, C2, C3]]: ...


@overload
def select_expr[C1, C2, C3, C4](
    e1: ValueExpr[C1], e2: ValueExpr[C2], e3: ValueExpr[C3], e4: ValueExpr[C4], /
) -> Select[tuple[C1, C2, C3, C4]]: ...


@overload
def select_expr[C1, C2, C3, C4, C5](
    e1: ValueExpr[C1],
    e2: ValueExpr[C2],
    e3: ValueExpr[C3],
    e4: ValueExpr[C4],
    e5: ValueExpr[C5],
    /,
) -> Select[tuple[C1, C2, C3, C4, C5]]: ...


@overload
def select_expr(
    *exprs: ExprBase | ParamRef[object] | UntypedParamRef,
) -> Select[tuple[object, ...]]: ...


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


@overload
def select_from_func(
    func_expr: ExprBase,
    shape: AnyShape,
    *,
    with_ordinality: bool = False,
) -> FuncSelect[ResultRow]: ...


@overload
def select_from_func(
    func_expr: ExprBase,
    *,
    alias: str = "f",
    columns: Sequence[tuple[str, type[object] | str]] = (),
    with_ordinality: bool = False,
) -> FuncSelect[ResultRow]: ...


def select_from_func(
    func_expr: ExprBase,
    shape: AnyShape | None = None,
    *,
    alias: str | UnsetType = UNSET,
    columns: Sequence[tuple[str, type[object] | str]] = (),
    with_ordinality: bool = False,
) -> FuncSelect[ResultRow]:
    """Start a `SELECT ... FROM func(...) AS alias` set-returning function query.

    Pass a `pgd.Shape` subclass (or `Shape.alias(...)`) to derive the function alias and
    typed column definitions automatically, or pass `alias=` / `columns=`. When
    `with_ordinality=True`, PostgreSQL appends a 1-based `int8` position column named `ord`
    (included in default projections and accessible via `.col("ord")` or a trailing `ord`
    column on the `Shape`).
    """
    src = validate_select_from_func_args(func_expr, alias, columns, with_ordinality, shape=shape)
    return FuncSelect(source=src)


def _pair_correlation_preds(pair: ResolvedJoinPair) -> tuple[ExprBase, ...]:
    return tuple(
        Expr(
            CompareNode(
                op="=",
                left=ColNode(table=pair.right_alias, name=rc),
                right=ColNode(table=pair.left_alias, name=lc),
            ),
            pg_type="bool",
        )
        for rc, lc in zip(pair.right_cols, pair.left_cols, strict=True)
    )


def lower_semi_anti_spec(spec: SemiAntiJoinSpec) -> tuple[Expr[bool], ...]:
    """Lower `semi_join` / `anti_join` / `every_join` into unified `ExistsNode` predicates."""
    corr: tuple[ExprBase, ...] = (
        (spec.on_expr,)
        if spec.on_expr is not None
        else (_pair_correlation_preds(spec.resolved_pair) if spec.resolved_pair else ())
    )
    if spec.universal:
        assert spec.where_expr is not None
        neg_cond = Expr(
            IsBoolNode(expr=spec.where_expr.node, value=True, negated=True), pg_type="bool"
        )
        not_ex = Select(
            source=spec.target,
            corr_preds=corr,
            where_preds=(neg_cond,),
            corr_fk_pair=spec.resolved_pair,
            inherit_outer_scope=True,
        )
        out: list[Expr[bool]] = [Expr(ExistsNode(payload=not_ex, negated=True), pg_type="bool")]
        if spec.require_non_empty:
            non_empty = Select(
                source=spec.target,
                corr_preds=corr,
                corr_fk_pair=spec.resolved_pair,
                inherit_outer_scope=True,
            )
            out.append(Expr(ExistsNode(payload=non_empty, negated=False), pg_type="bool"))
        return tuple(out)
    inner = Select(
        source=spec.target,
        corr_preds=corr,
        where_preds=(spec.where_expr,) if spec.where_expr is not None else (),
        corr_fk_pair=spec.resolved_pair,
        inherit_outer_scope=True,
    )
    return (Expr(ExistsNode(payload=inner, negated=spec.negated), pg_type="bool"),)


def has(
    parent: AnyTableLike,
    child: AnyTableLike,
    *,
    where: BoolPredicate | None = None,
    via: ColBase | Sequence[ColBase] | None = None,
) -> Expr[bool]:
    """Build a correlated FK-resolved `EXISTS (SELECT 1 FROM child WHERE ...)` expression."""
    if not is_concrete_table(parent):
        raise TypeError(f"has() expects a concrete parent Table, got {type(parent).__name__}")
    if not is_concrete_table(child):
        raise TypeError(f"has() expects a concrete child Table, got {type(child).__name__}")
    p_alias, c_alias = source_alias_name(parent), source_alias_name(child)
    if p_alias == c_alias:
        raise QueryBuildError(
            f"has(): '{c_alias}' matches parent alias; self-references require Table.alias(...)"
        )
    pair = resolve_fk_join([(p_alias, parent)], child, via=via)
    where_expr = (
        coerce_bool_predicate(where, context="has(where=...)") if where is not None else None
    )
    inner = Select(
        source=child,
        corr_preds=_pair_correlation_preds(pair),
        where_preds=(where_expr,) if where_expr is not None else (),
        corr_fk_pair=pair,
        inherit_outer_scope=True,
    )
    return Expr(ExistsNode(payload=inner, negated=False), pg_type="bool")
