"""Join, lateral, semi/anti/every, temporal, and include builder methods for `Select`."""

from collections.abc import Sequence
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Self

from pgdorm.enums import AsofDirection, JoinKind, LateralJoinKind
from pgdorm.model import (
    BoolPredicate,
    ColBase,
    ExprBase,
    OrderSpec,
    QueryBuildError,
    coerce_bool_predicate,
)
from pgdorm.query._ast._joins import (
    AsofJoinSpec,
    IncludeSpec,
    JoinSpec,
    KnnJoinSpec,
    LateralJoinSpec,
    SemiAntiJoinSpec,
    resolve_fk_join,
)
from pgdorm.query._ast._select_helpers import (
    check_duplicate_alias,
    check_target_not_duplicate_table,
    resolve_cte_join_on,
    resolve_temporal_by_pairs,
)
from pgdorm.query._ast._select_include import resolve_include_spec
from pgdorm.query._ast._select_ops import JoinBuildState, build_join_spec
from pgdorm.query._ast._sources import (
    AnyCte,
    AnyTableLike,
    LateralSource,
    UnnestSource,
    is_concrete_table,
)


class _SelectJoinsMixin:
    """Slotted mixin providing join/lateral/semi/anti/asof/knn/include fluent builders."""

    __slots__ = ()
    source: object
    joins: tuple[JoinSpec, ...]
    laterals: tuple[LateralJoinSpec, ...]
    semi_anti_joins: tuple[SemiAntiJoinSpec, ...]
    asof_joins: tuple[AsofJoinSpec, ...]
    knn_joins: tuple[KnnJoinSpec, ...]
    includes: tuple[IncludeSpec, ...]

    def _existing_aliases(self) -> set[str]:
        raise NotImplementedError

    def _existing_tables(self) -> list[tuple[str, AnyTableLike]]:
        raise NotImplementedError

    def join(
        self,
        target: AnyTableLike | AnyCte | UnnestSource,
        *,
        kind: JoinKind = JoinKind.INNER,
        via: ColBase | Sequence[ColBase] | None = None,
        on: BoolPredicate | None = None,
        require_using: bool = False,
    ) -> Self:
        state = JoinBuildState(
            source=self.source,
            joins=self.joins,
            aliases=self._existing_aliases(),
            tables=self._existing_tables(),
        )
        spec = build_join_spec(
            state, target, kind=kind, via=via, on=on, require_using=require_using
        )
        return replace(self, joins=(*self.joins, spec))  # ty: ignore[invalid-argument-type]

    def left_join(
        self,
        target: AnyTableLike | AnyCte | UnnestSource,
        *,
        via: ColBase | Sequence[ColBase] | None = None,
        on: BoolPredicate | None = None,
        require_using: bool = False,
    ) -> Self:
        return self.join(target, kind=JoinKind.LEFT, via=via, on=on, require_using=require_using)

    def right_join(
        self,
        target: AnyTableLike | AnyCte | UnnestSource,
        *,
        via: ColBase | Sequence[ColBase] | None = None,
        on: BoolPredicate | None = None,
        require_using: bool = False,
    ) -> Self:
        return self.join(target, kind=JoinKind.RIGHT, via=via, on=on, require_using=require_using)

    def full_join(
        self,
        target: AnyTableLike | AnyCte | UnnestSource,
        *,
        via: ColBase | Sequence[ColBase] | None = None,
        on: BoolPredicate | None = None,
        require_using: bool = False,
    ) -> Self:
        return self.join(target, kind=JoinKind.FULL, via=via, on=on, require_using=require_using)

    def cross_join(self, target: AnyTableLike | AnyCte | UnnestSource) -> Self:
        return self.join(target, kind=JoinKind.CROSS)

    def join_cte(
        self,
        cte_obj: AnyCte,
        left_col: object = None,
        right_col: object = None,
        *,
        on: object = None,
        kind: JoinKind = JoinKind.INNER,
    ) -> Self:
        if self.source is None:
            raise TypeError("Cannot call .join_cte() on a table-less Select")
        pred = resolve_cte_join_on(cte_obj, left_col, right_col, on, kind)
        check_duplicate_alias(self._existing_aliases(), cte_obj.name)
        return replace(
            self,  # ty: ignore[invalid-argument-type]
            joins=(*self.joins, JoinSpec(target=cte_obj, kind=kind, on_expr=pred)),
        )

    def join_lateral(
        self,
        source: LateralSource,
        *,
        kind: LateralJoinKind = LateralJoinKind.LEFT,
        on: BoolPredicate | None = None,
    ) -> Self:
        if not isinstance(kind, LateralJoinKind):
            raise TypeError(f"join_lateral(kind=...) expects a LateralJoinKind enum, got {kind!r}")
        if not isinstance(source, LateralSource):
            raise TypeError(f"join_lateral() expects a LateralSource, got {type(source).__name__}")
        check_duplicate_alias(
            self._existing_aliases(),
            source.alias_name,
            hint="pass a unique pg.lateral(..., alias=...)",
        )
        if kind is LateralJoinKind.CROSS and on is not None:
            raise QueryBuildError("CROSS JOIN LATERAL cannot specify on=")
        pred = coerce_bool_predicate(on, context="join_lateral(on=...)") if on is not None else None
        spec = LateralJoinSpec(source=source, kind=kind, on_expr=pred)
        return replace(self, laterals=(*self.laterals, spec))  # ty: ignore[invalid-argument-type]

    def _add_semi_anti(
        self,
        target: object,
        *,
        negated: bool,
        universal: bool = False,
        require_non_empty: bool = False,
        via: ColBase | Sequence[ColBase] | None = None,
        on: BoolPredicate | None = None,
        where: BoolPredicate | None = None,
    ) -> Self:
        if self.source is None:
            raise TypeError("Cannot call semi_join/anti_join on a table-less Select")
        if not is_concrete_table(target):
            raise TypeError(
                f"semi_join/anti_join only joins schema Tables, got {type(target).__name__}"
            )
        target_like: AnyTableLike = target  # ty: ignore[invalid-assignment]
        check_target_not_duplicate_table(self._existing_aliases(), target_like, context="semi_join")
        where_expr = (
            coerce_bool_predicate(where, context="semi_join(where=...)")
            if where is not None
            else None
        )
        on_expr = coerce_bool_predicate(on, context="semi_join(on=...)") if on is not None else None
        pair = (
            None
            if on_expr is not None
            else resolve_fk_join(self._existing_tables(), target_like, via=via)
        )
        spec = SemiAntiJoinSpec(
            target=target_like,
            negated=negated,
            universal=universal,
            require_non_empty=require_non_empty,
            where_expr=where_expr,
            on_expr=on_expr,
            resolved_pair=pair,
        )
        return replace(self, semi_anti_joins=(*self.semi_anti_joins, spec))  # ty: ignore[invalid-argument-type]

    def semi_join(
        self,
        target: AnyTableLike,
        *,
        via: ColBase | Sequence[ColBase] | None = None,
        on: BoolPredicate | None = None,
        where: BoolPredicate | None = None,
    ) -> Self:
        return self._add_semi_anti(target, negated=False, via=via, on=on, where=where)

    def anti_join(
        self,
        target: AnyTableLike,
        *,
        via: ColBase | Sequence[ColBase] | None = None,
        on: BoolPredicate | None = None,
        where: BoolPredicate | None = None,
    ) -> Self:
        return self._add_semi_anti(target, negated=True, via=via, on=on, where=where)

    def every_join(
        self,
        target: AnyTableLike,
        *,
        where: BoolPredicate,
        via: ColBase | Sequence[ColBase] | None = None,
        on: BoolPredicate | None = None,
        require_non_empty: bool = False,
    ) -> Self:
        if where is None:
            raise QueryBuildError("every_join() requires a non-None where= predicate")
        return self._add_semi_anti(
            target,
            negated=True,
            universal=True,
            require_non_empty=require_non_empty,
            via=via,
            on=on,
            where=where,
        )

    def asof_join(
        self,
        target: AnyTableLike,
        *,
        on_at: tuple[ExprBase, ColBase],
        by: tuple[ExprBase, ColBase] | Sequence[tuple[ExprBase, ColBase]] | None = None,
        via: ColBase | Sequence[ColBase] | None = None,
        direction: AsofDirection = AsofDirection.BACKWARD,
        tolerance: object | None = None,
        where: BoolPredicate | None = None,
        kind: LateralJoinKind = LateralJoinKind.LEFT,
    ) -> Self:
        if self.source is None:
            raise TypeError("Cannot call asof_join() on a table-less Select")
        if not is_concrete_table(target):
            raise TypeError(f"asof_join() only joins schema Tables, got {type(target).__name__}")
        if kind not in (LateralJoinKind.LEFT, LateralJoinKind.INNER):
            raise QueryBuildError("asof_join(kind=...) only supports LEFT or INNER")
        _validate_non_negative_span(tolerance, label="tolerance")
        check_target_not_duplicate_table(self._existing_aliases(), target, context="asof_join()")
        by_pairs = resolve_temporal_by_pairs(
            self._existing_tables(), target, by=by, via=via, on_at=on_at
        )
        where_expr = (
            coerce_bool_predicate(where, context="asof_join(where=...)")
            if where is not None
            else None
        )
        spec = AsofJoinSpec(
            target=target,
            by_pairs=by_pairs,
            on_at_left=on_at[0],
            on_at_right=on_at[1],
            direction=direction,
            tolerance=tolerance,
            where_expr=where_expr,
            kind=kind,
        )
        return replace(self, asof_joins=(*self.asof_joins, spec))  # ty: ignore[invalid-argument-type]

    def knn_join(
        self,
        target: AnyTableLike,
        *,
        on_at: tuple[ExprBase, ColBase],
        k: int = 1,
        by: tuple[ExprBase, ColBase] | Sequence[tuple[ExprBase, ColBase]] | None = None,
        via: ColBase | Sequence[ColBase] | None = None,
        max_distance: object | None = None,
        where: BoolPredicate | None = None,
        kind: LateralJoinKind = LateralJoinKind.LEFT,
    ) -> Self:
        if self.source is None:
            raise TypeError("Cannot call knn_join() on a table-less Select")
        if not is_concrete_table(target):
            raise TypeError(f"knn_join() only joins schema Tables, got {type(target).__name__}")
        if isinstance(k, bool) or not isinstance(k, int) or k < 1:
            raise QueryBuildError(f"knn_join(k=...) requires an integer >= 1, got {k!r}")
        if kind not in (LateralJoinKind.LEFT, LateralJoinKind.INNER):
            raise QueryBuildError("knn_join(kind=...) only supports LEFT or INNER")
        _validate_non_negative_span(max_distance, label="max_distance")
        check_target_not_duplicate_table(self._existing_aliases(), target, context="knn_join()")
        by_pairs = resolve_temporal_by_pairs(
            self._existing_tables(), target, by=by, via=via, on_at=on_at
        )
        where_expr = (
            coerce_bool_predicate(where, context="knn_join(where=...)")
            if where is not None
            else None
        )
        spec = KnnJoinSpec(
            target=target,
            by_pairs=by_pairs,
            on_at_left=on_at[0],
            on_at_right=on_at[1],
            k=k,
            max_distance=max_distance,
            where_expr=where_expr,
            kind=kind,
        )
        return replace(self, knn_joins=(*self.knn_joins, spec))  # ty: ignore[invalid-argument-type]

    def include(
        self,
        target: AnyTableLike,
        *,
        alias: str | None = None,
        through: AnyTableLike | None = None,
        via: ColBase | Sequence[ColBase] | None = None,
        on: BoolPredicate | None = None,
        where: BoolPredicate | None = None,
        order_by: OrderSpec | ExprBase | Sequence[OrderSpec | ExprBase] | None = None,
        limit: int | None = None,
    ) -> Self:
        if self.source is None or not is_concrete_table(self.source):
            raise QueryBuildError("Select.include() requires a Table-rooted Select")
        opts: dict[str, object] = {
            "alias": alias,
            "through": through,
            "via": via,
            "on": on,
            "where": where,
            "order_by": order_by,
            "limit": limit,
        }
        spec = resolve_include_spec(
            self._existing_tables(),
            self._existing_aliases(),
            self.includes,
            target,
            opts=opts,
        )
        return replace(self, includes=(*self.includes, spec))  # ty: ignore[invalid-argument-type]


def _validate_non_negative_span(val: object, *, label: str) -> None:
    if val is None:
        return
    if isinstance(val, timedelta):
        if val < timedelta(0):
            raise QueryBuildError(f"{label} must be non-negative, got {val!r}")
        return
    if isinstance(val, (int, float, Decimal)) and not isinstance(val, bool) and val < 0:
        raise QueryBuildError(f"{label} must be non-negative, got {val!r}")
