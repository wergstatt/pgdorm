"""Join, lateral, semi/anti/every, temporal, and include builder methods for `Select`."""

from collections.abc import Mapping, Sequence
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
    TableAlias,
    TypeTableAlias,
    ValueExpr,
    coerce_bool_predicate,
)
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
    check_duplicate_alias,
    check_target_not_duplicate_table,
    normalize_order_items,
    resolve_cte_join_on,
    resolve_temporal_by_pairs,
)
from pgdorm.query._ast._select_ops import JoinBuildState, build_join_spec
from pgdorm.query._ast._sources import (
    AnyCte,
    AnyTableLike,
    FuncSource,
    LateralSource,
    UnnestSource,
    dc_replace,
    is_concrete_table,
    source_alias_name,
)
from pgdorm.query._clauses import JoinLintError

type _CteJoinCol = ColBase | ExprBase | str
type _SpanArg = timedelta | float | Decimal | ValueExpr[timedelta | int | float | Decimal]


def _resolve_include_parent_pair(
    existing_tables: Sequence[tuple[str, AnyTableLike]],
    target: AnyTableLike,
    *,
    via: ColBase | None,
) -> ResolvedJoinPair:
    if via is None and len(existing_tables) > 1:
        try:
            return resolve_fk_join(existing_tables[:1], target)
        except JoinLintError:
            pass
    return resolve_fk_join(existing_tables, target, via=via)


def resolve_include_spec(
    existing_tables: Sequence[tuple[str, AnyTableLike]],
    existing_aliases: set[str],
    existing_includes: Sequence[IncludeSpec],
    target: AnyTableLike,
    *,
    opts: Mapping[str, object],
) -> IncludeSpec:
    """Validate and resolve a `Select.include(...)` 1:N or M:N specification."""
    if not is_concrete_table(target):
        raise TypeError(
            f"include() expects a pg.Table or pg.TypeTable, got {type(target).__name__}"
        )
    alias = opts.get("alias")
    through = opts.get("through")
    raw_via = opts.get("via")
    via: ColBase | None = raw_via if isinstance(raw_via, ColBase) else None
    on = opts.get("on")
    where = opts.get("where")
    order_by = opts.get("order_by")
    limit_raw = opts.get("limit")
    limit = limit_raw if isinstance(limit_raw, int) else None
    target_tbl_like: AnyTableLike = target
    inc_alias = _validate_include_alias(
        target_tbl_like, alias if isinstance(alias, str) else None, existing_includes
    )
    through_like = _validate_include_args(
        target_tbl_like,
        existing_aliases,
        through=through,
        on=on,
        order_by=order_by,
        limit=limit_raw,
    )
    where_expr = (
        coerce_bool_predicate(where, context="include(where=...)") if where is not None else None
    )
    order_specs = _normalize_include_order(order_by)
    if on is not None:
        return IncludeSpec(
            target=target_tbl_like,
            alias=inc_alias,
            on_expr=coerce_bool_predicate(on, context="include(on=...)"),
            where_expr=where_expr,
            order_by=order_specs,
            limit=limit,
        )
    if through_like is not None:
        p_pair = _resolve_include_parent_pair(existing_tables, through_like, via=via)
        t_pair = resolve_fk_join([(source_alias_name(through_like), through_like)], target_tbl_like)
        return IncludeSpec(
            target=target_tbl_like,
            alias=inc_alias,
            through=through_like,
            where_expr=where_expr,
            order_by=order_specs,
            limit=limit,
            parent_alias=p_pair.left_alias,
            parent_cols=p_pair.left_cols,
            through_parent_cols=p_pair.right_cols,
            through_child_cols=t_pair.left_cols,
            through_target_cols=t_pair.right_cols,
            fk_table=p_pair.fk_table,
            fk_cols=p_pair.fk_cols,
            fk_auto_index=p_pair.fk_auto_index,
        )
    pair = resolve_fk_join(existing_tables, target_tbl_like, via=via)
    return IncludeSpec(
        target=target_tbl_like,
        alias=inc_alias,
        where_expr=where_expr,
        order_by=order_specs,
        limit=limit,
        parent_alias=pair.left_alias,
        parent_cols=pair.left_cols,
        child_cols=pair.right_cols,
        fk_table=pair.fk_table,
        fk_cols=pair.fk_cols,
        fk_auto_index=pair.fk_auto_index,
    )


def _validate_include_alias(
    target: AnyTableLike,
    alias: str | None,
    existing_includes: Sequence[IncludeSpec],
) -> str:
    if alias is not None:
        if not isinstance(alias, str) or not alias.strip():
            raise QueryBuildError("Select.include() requires a non-empty alias")
        inc_alias = alias.strip()
    else:
        inc_alias = source_alias_name(target)
    if any(inc.alias == inc_alias for inc in existing_includes):
        raise QueryBuildError(f"Duplicate Select.include() alias {inc_alias!r}")
    return inc_alias


def _validate_include_args(
    target: AnyTableLike,
    existing_aliases: set[str],
    *,
    through: object | None,
    on: object | None,
    order_by: object | None,
    limit: object | None,
) -> AnyTableLike | None:
    if limit is not None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise QueryBuildError("Select.include(limit=...) requires a non-negative integer")
        if order_by is None:
            raise QueryBuildError("Select.include(limit=...) requires explicit order_by=")
    if through is not None and on is not None:
        raise QueryBuildError("Select.include() cannot combine through= with on=")
    if source_alias_name(target) in existing_aliases and not isinstance(
        target, (TableAlias, TypeTableAlias)
    ):
        raise QueryBuildError(
            f"Self-include on '{source_alias_name(target)}' requires Table.alias(...)"
        )
    if through is not None:
        if not is_concrete_table(through):
            raise TypeError(
                f"include(through=...) expects a pg.Table, got {type(through).__name__}"
            )
        if source_alias_name(through) in existing_aliases:
            raise QueryBuildError(
                f"through={source_alias_name(through)!r} is already part of the outer query"
            )
        return through
    return None


def _normalize_include_order(order_by: object | None) -> tuple[OrderSpec, ...]:
    if order_by is None:
        return ()
    if isinstance(order_by, (OrderSpec, ExprBase)):
        return normalize_order_items((order_by,), label="include(order_by=...)")
    if isinstance(order_by, Sequence) and not isinstance(order_by, (str, bytes)):
        return normalize_order_items(order_by, label="include(order_by=...)")
    raise QueryBuildError(
        f"include(order_by=...) expects OrderSpec/Expr or sequence, got {type(order_by).__name__}"
    )


class _SelectJoinsMixin:
    """Slotted mixin providing join/lateral/semi/anti/asof/knn/include fluent builders."""

    __slots__ = ()
    joins: tuple[JoinSpec, ...]
    laterals: tuple[LateralJoinSpec, ...]
    semi_anti_joins: tuple[SemiAntiJoinSpec, ...]
    asof_joins: tuple[AsofJoinSpec, ...]
    knn_joins: tuple[KnnJoinSpec, ...]
    includes: tuple[IncludeSpec, ...]

    @property
    def source(self) -> AnyTableLike | AnyCte | UnnestSource | FuncSource | None:
        raise NotImplementedError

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
        return dc_replace(self, joins=(*self.joins, spec))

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
        left_col: _CteJoinCol | Sequence[_CteJoinCol] | None = None,
        right_col: _CteJoinCol | Sequence[_CteJoinCol] | None = None,
        *,
        on: BoolPredicate | Sequence[tuple[_CteJoinCol, _CteJoinCol]] | None = None,
        kind: JoinKind = JoinKind.INNER,
    ) -> Self:
        if self.source is None:
            raise TypeError("Cannot call .join_cte() on a table-less Select")
        pred = resolve_cte_join_on(cte_obj, left_col, right_col, on, kind)
        check_duplicate_alias(self._existing_aliases(), cte_obj.name)
        return dc_replace(
            self,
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
        return dc_replace(self, laterals=(*self.laterals, spec))

    def _add_semi_anti(
        self,
        target: AnyTableLike,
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
        target_like: AnyTableLike = target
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
        return dc_replace(self, semi_anti_joins=(*self.semi_anti_joins, spec))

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
        tolerance: _SpanArg | None = None,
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
        return dc_replace(self, asof_joins=(*self.asof_joins, spec))

    def knn_join(
        self,
        target: AnyTableLike,
        *,
        on_at: tuple[ExprBase, ColBase],
        k: int = 1,
        by: tuple[ExprBase, ColBase] | Sequence[tuple[ExprBase, ColBase]] | None = None,
        via: ColBase | Sequence[ColBase] | None = None,
        max_distance: _SpanArg | None = None,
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
        return dc_replace(self, knn_joins=(*self.knn_joins, spec))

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
        return dc_replace(self, includes=(*self.includes, spec))


def _validate_non_negative_span(val: object, *, label: str) -> None:
    if val is None:
        return
    if isinstance(val, timedelta):
        if val < timedelta(0):
            raise QueryBuildError(f"{label} must be non-negative, got {val!r}")
        return
    if isinstance(val, (int, float, Decimal)) and not isinstance(val, bool) and val < 0:
        raise QueryBuildError(f"{label} must be non-negative, got {val!r}")
