from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Self, assert_never, overload

from pgdorm._pgdorm import RustExpr
from pgdorm.enums import GroupByKind, JoinKind, LateralJoinKind
from pgdorm.model import AnyTable, ColBase, Expr, ExprBase, QueryBuildError
from pgdorm.query._agg import GroupBySpec
from pgdorm.query._joins import (
    CrossJoin,
    CteTarget,
    JoinSpec,
    OnExprJoin,
    SemiJoinSpec,
)
from pgdorm.query._lateral import (
    LateralSubquery,
    build_cte_join,
    build_lateral_join,
    build_semi_join,
    build_table_joins,
)
from pgdorm.query._select_cols import CteJoinCol, CteJoinKey
from pgdorm.query._temporal_joins import JoinSugarMixin
from pgdorm.query._unnest import UnnestSource


@dataclass(frozen=True, kw_only=True, slots=True)
class SelectClausesMixin(JoinSugarMixin):
    _semi_joins: tuple[SemiJoinSpec, ...] = ()
    _group_by: tuple[GroupBySpec, ...] = ()
    _having: Expr[bool] | None = None
    _qualify: Expr[bool] | None = None
    _allow_seq_scan_reason: str | None = None
    _distinct: tuple[RustExpr, ...] | None = None
    _offset: int | None = None
    _offset_reason: str | None = None

    def join(
        self,
        target: AnyTable | UnnestSource,
        *,
        kind: JoinKind = JoinKind.INNER,
        via: ColBase | tuple[ColBase, ...] | None = None,
        on: Expr[bool] | None = None,
        require_using: bool = False,
    ) -> Self:
        if isinstance(target, UnnestSource):
            if via is not None or require_using:
                raise QueryBuildError(
                    "Joining an UnnestSource does not support via= or require_using="
                )
            if on is None and kind is not JoinKind.CROSS:
                raise QueryBuildError(
                    "Joining an UnnestSource requires on=<predicate> or kind=JoinKind.CROSS"
                )
            pred = OnExprJoin(expr=on) if on is not None else CrossJoin()
            spec = JoinSpec(kind=kind, target=target, predicate=pred)
            return replace(self, _joins=(*self._joins, spec))
        specs = build_table_joins(
            self._source,
            self._joins,
            target,
            kind=kind,
            via=via,
            on=on,
            require_using=require_using,
        )
        return replace(self, _joins=(*self._joins, *specs))

    def left_join(
        self,
        target: AnyTable | UnnestSource,
        *,
        via: ColBase | tuple[ColBase, ...] | None = None,
        on: Expr[bool] | None = None,
        require_using: bool = False,
    ) -> Self:
        return self.join(target, kind=JoinKind.LEFT, via=via, on=on, require_using=require_using)

    def semi_join(
        self,
        target: AnyTable,
        *,
        via: ColBase | tuple[ColBase, ...] | None = None,
        on: Expr[bool] | None = None,
        where: Expr[bool] | None = None,
    ) -> Self:
        spec = build_semi_join(
            self._source, self._joins, target, negated=False, via=via, on=on, where=where
        )
        return replace(self, _semi_joins=(*self._semi_joins, spec))

    def anti_join(
        self,
        target: AnyTable,
        *,
        via: ColBase | tuple[ColBase, ...] | None = None,
        on: Expr[bool] | None = None,
        where: Expr[bool] | None = None,
    ) -> Self:
        spec = build_semi_join(
            self._source, self._joins, target, negated=True, via=via, on=on, where=where
        )
        return replace(self, _semi_joins=(*self._semi_joins, spec))

    def join_lateral(
        self,
        target: LateralSubquery,
        *,
        kind: LateralJoinKind = LateralJoinKind.LEFT,
        on: Expr[bool] | None = None,
    ) -> Self:
        spec = build_lateral_join(target, kind=kind, on=on)
        return replace(self, _joins=(*self._joins, spec))

    @overload
    def join_cte(
        self,
        target: CteTarget,
        left: CteJoinKey,
        right: CteJoinKey,
        *,
        kind: JoinKind = JoinKind.INNER,
    ) -> Self: ...

    @overload
    def join_cte(
        self,
        target: CteTarget,
        *,
        on: Sequence[tuple[CteJoinCol, CteJoinCol]],
        kind: JoinKind = JoinKind.INNER,
    ) -> Self: ...

    def join_cte(
        self,
        target: CteTarget,
        left: CteJoinKey | None = None,
        right: CteJoinKey | None = None,
        *,
        on: Sequence[tuple[CteJoinCol, CteJoinCol]] | None = None,
        kind: JoinKind = JoinKind.INNER,
    ) -> Self:
        """Join a transient `Cte` or recursive `CteRef` on one or more column pairs."""
        spec = build_cte_join(target, left, right, on=on, kind=kind)
        return replace(self, _joins=(*self._joins, spec))

    def distinct(self, *on: ColBase | ExprBase) -> Self:
        exprs = tuple(it._rust_col() if isinstance(it, ColBase) else it._rust for it in on)
        return replace(self, _distinct=exprs)

    def group_by(self, *items: ColBase | ExprBase | GroupBySpec) -> Self:
        specs: list[GroupBySpec] = []
        for it in items:
            match it:
                case GroupBySpec():
                    specs.append(it)
                case ColBase():
                    specs.append(GroupBySpec(kind=GroupByKind.EXPR, sets=((it._rust_col(),),)))
                case ExprBase():
                    specs.append(GroupBySpec(kind=GroupByKind.EXPR, sets=((it._rust,),)))
                case _:
                    assert_never(it)
        return replace(self, _group_by=(*self._group_by, *specs))

    def having(self, predicate: Expr[bool]) -> Self:
        combined = predicate if self._having is None else (self._having & predicate)
        return replace(self, _having=combined)

    def qualify(self, predicate: Expr[bool]) -> Self:
        combined = predicate if self._qualify is None else (self._qualify & predicate)
        return replace(self, _qualify=combined)

    def allow_seq_scan(self, *, reason: str) -> Self:
        if not reason.strip():
            raise ValueError("allow_seq_scan requires a non-empty reason")
        return replace(self, _allow_seq_scan_reason=reason)

    def offset(self, n: int, *, reason: str) -> Self:
        if isinstance(n, bool) or not isinstance(n, int) or n < 0:
            raise QueryBuildError(f"Select.offset(n) requires a non-negative integer, got {n!r}")
        if not reason.strip():
            raise QueryBuildError("Select.offset(...) requires a non-empty reason")
        return replace(self, _offset=n, _offset_reason=reason)
