from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Literal, Self, assert_never, overload

from pgdorm._pgdorm import RustExpr
from pgdorm.enums import GroupByKind, JoinKind, LateralJoinKind
from pgdorm.model import (
    AnyTable,
    BoolPredicate,
    ColBase,
    Expr,
    ExprBase,
    QueryBuildError,
    Table,
)
from pgdorm.query._clauses import (
    CteJoinCol,
    CteJoinKey,
    CteTarget,
    GroupBySpec,
    IncludeOptions,
    IncludeOrderBy,
    IncludeSpec,
    JoinSpec,
    JoinSugarMixin,
    LateralSubquery,
    Projection,
    SeekCursorVal,
    SelectedCols,
    SelectedExprs,
    SemiJoinSpec,
    TableSource,
    UnnestSource,
    _and_preds,
    build_cte_join,
    build_include_spec,
    build_lateral_join,
    build_non_table_join,
    build_seek_predicate,
    build_semi_join,
    build_table_join,
    opt_bool_pred,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class SelectClausesMixin(JoinSugarMixin):
    _semi_joins: tuple[SemiJoinSpec, ...] = ()
    _includes: tuple[IncludeSpec, ...] = ()
    _group_by: tuple[GroupBySpec, ...] = ()
    _having: Expr[bool] | None = None
    _allow_seq_scan_reason: str | None = None
    _distinct: tuple[RustExpr, ...] | None = None
    _offset: int | None = None
    _offset_reason: str | None = None

    def join(
        self,
        target: AnyTable | UnnestSource | CteTarget,
        *,
        kind: JoinKind = JoinKind.INNER,
        via: ColBase | Sequence[ColBase] | None = None,
        on: BoolPredicate | None = None,
        require_using: bool = False,
    ) -> Self:
        if isinstance(target, UnnestSource) or getattr(target, "__pg_is_cte__", False):
            # typing-boundary: __pg_is_cte__ sentinel narrows CteTarget without Protocol MRO walk
            spec = build_non_table_join(
                self._source,
                self._joins,
                target,  # ty: ignore[invalid-argument-type]
                kind=kind,
                via=via,
                on=on,
                require_using=require_using,
            )
            return replace(self, _joins=(*self._joins, spec))
        spec = build_table_join(
            self._source,
            self._joins,
            target,  # ty: ignore[invalid-argument-type]
            kind=kind,
            via=via,
            on=on,
            require_using=require_using,
        )
        return replace(self, _joins=(*self._joins, spec))

    def left_join(
        self,
        target: AnyTable | UnnestSource | CteTarget,
        *,
        via: ColBase | Sequence[ColBase] | None = None,
        on: BoolPredicate | None = None,
        require_using: bool = False,
    ) -> Self:
        return self.join(target, kind=JoinKind.LEFT, via=via, on=on, require_using=require_using)

    def _add_semi_join(
        self,
        target: AnyTable,
        *,
        negated: bool,
        via: ColBase | Sequence[ColBase] | None,
        on: BoolPredicate | None,
        where: BoolPredicate | None,
    ) -> Self:
        spec = build_semi_join(self._source, self._joins, target, negated=negated, via=via, on=on)
        corr = (
            Expr[bool](spec.predicate._rust.with_origin("semi_join_correlation"))
            if on is None
            else spec.predicate
        )
        where_expr = opt_bool_pred(where, context="Select.semi_join(where=...)")
        pred = corr & where_expr if where_expr is not None else corr
        return replace(self, _semi_joins=(*self._semi_joins, replace(spec, predicate=pred)))

    def semi_join(
        self,
        target: AnyTable,
        *,
        via: ColBase | Sequence[ColBase] | None = None,
        on: BoolPredicate | None = None,
        where: BoolPredicate | None = None,
    ) -> Self:
        return self._add_semi_join(target, negated=False, via=via, on=on, where=where)

    def anti_join(
        self,
        target: AnyTable,
        *,
        via: ColBase | Sequence[ColBase] | None = None,
        on: BoolPredicate | None = None,
        where: BoolPredicate | None = None,
    ) -> Self:
        return self._add_semi_join(target, negated=True, via=via, on=on, where=where)

    def every_join(
        self,
        target: AnyTable,
        *,
        where: BoolPredicate,
        via: ColBase | Sequence[ColBase] | None = None,
        on: BoolPredicate | None = None,
        require_non_empty: bool = False,
    ) -> Self:
        """NULL-safe universal quantifier over related `target` rows matching `where`.

        Vacuously true for rows with zero related `target` rows unless `require_non_empty=True`.
        """
        where_expr = opt_bool_pred(where, context="Select.every_join(where=...)")
        if where_expr is None:
            raise QueryBuildError("Select.every_join(...) requires a non-None where= predicate")
        result = self._add_semi_join(
            target, negated=True, via=via, on=on, where=where_expr.is_not_true()
        )
        if require_non_empty:
            return result._add_semi_join(target, negated=False, via=via, on=on, where=None)
        return result

    def join_lateral(
        self,
        target: LateralSubquery,
        *,
        kind: LateralJoinKind = LateralJoinKind.LEFT,
        on: BoolPredicate | None = None,
    ) -> Self:
        spec = build_lateral_join(self._source, self._joins, target, kind=kind, on=on)
        return replace(self, _joins=(*self._joins, spec))

    def include(
        self,
        child_table: AnyTable,
        *,
        alias: str | None = None,
        through: type[Table] | None = None,
        on: BoolPredicate | None = None,
        where: BoolPredicate | None = None,
        order_by: IncludeOrderBy = None,
        limit: int | None = None,
    ) -> Self:
        spec = build_include_spec(
            self._source,
            self._joins,
            self._includes,
            child_table,
            IncludeOptions(
                alias=alias,
                through=through,
                on=on,
                where=where,
                order_by=order_by,
                limit=limit,
            ),
        )
        return replace(self, _includes=(*self._includes, spec))

    @overload
    def join_cte(
        self,
        target: CteTarget,
        *,
        on: BoolPredicate,
        kind: JoinKind = JoinKind.INNER,
    ) -> Self: ...

    @overload
    def join_cte(
        self,
        target: CteTarget,
        *,
        kind: Literal[JoinKind.CROSS],
    ) -> Self: ...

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
        on: BoolPredicate | Sequence[tuple[CteJoinCol, CteJoinCol]] | None = None,
        kind: JoinKind = JoinKind.INNER,
    ) -> Self:
        """Join a transient `Cte` or recursive `CteRef` on a predicate, key pair, or CROSS."""
        spec = build_cte_join(self._source, self._joins, target, left, right, on=on, kind=kind)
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

    def having(self, *predicates: BoolPredicate | None) -> Self:
        nxt = _and_preds(self._having, predicates, context="Select.having(...)")
        return self if nxt is self._having else replace(self, _having=nxt)

    def allow_seq_scan(self, *, reason: str) -> Self:
        if not reason.strip():
            raise QueryBuildError("allow_seq_scan requires a non-empty reason")
        return replace(self, _allow_seq_scan_reason=reason)

    def offset(self, n: int, *, reason: str | None = None) -> Self:
        if isinstance(n, bool) or not isinstance(n, int) or n < 0:
            raise QueryBuildError(f"Select.offset(n) requires a non-negative integer, got {n!r}")
        if n > 9_223_372_036_854_775_807:
            raise QueryBuildError(
                f"Select.offset(n) exceeds PostgreSQL BIGINT max (9223372036854775807), got {n!r}"
            )
        if reason is not None and not reason.strip():
            raise QueryBuildError("Select.offset(...) requires a non-empty reason when provided")
        return replace(self, _offset=n, _offset_reason=reason)

    def seek_after(
        self, *cursor_vals: SeekCursorVal, allow_non_unique_reason: str | None = None
    ) -> Self:
        pred = build_seek_predicate(
            self._source,
            self._joins,
            self._order_by,
            cursor_vals,
            forward=True,
            group_by=self._group_by,
            allow_non_unique_reason=allow_non_unique_reason,
        )
        return self.where(pred)

    def seek_before(
        self, *cursor_vals: SeekCursorVal, allow_non_unique_reason: str | None = None
    ) -> Self:
        pred = build_seek_predicate(
            self._source,
            self._joins,
            self._order_by,
            cursor_vals,
            forward=False,
            group_by=self._group_by,
            allow_non_unique_reason=allow_non_unique_reason,
        )
        return self.where(pred)


def select_tables_map(
    source: object, joins: Sequence[JoinSpec], tbl: AnyTable | None
) -> dict[str, AnyTable]:
    by_tbl: dict[str, AnyTable] = {}
    if tbl is not None:
        by_tbl[tbl.__pg_table__] = tbl
        if isinstance(source, TableSource) and source.alias is not None:
            by_tbl[source.alias] = tbl
    for j in joins:
        if isinstance(j.target, TableSource):
            by_tbl[j.target.alias or j.target.table.__pg_table__] = j.target.table
            by_tbl[j.target.table.__pg_table__] = j.target.table
    return by_tbl


def resolve_expr_col_ref(
    by_tbl: dict[str, AnyTable], tbl: AnyTable | None, ref: tuple[str | None, str] | None
) -> ColBase | None:
    if ref is None:
        return None
    ref_tbl = by_tbl.get(ref[0]) if ref[0] is not None else tbl
    return ref_tbl.__pg_columns__.get(ref[1]) if ref_tbl is not None else None


def exprs_projected_col_pairs(
    source: object, joins: Sequence[JoinSpec], tbl: AnyTable | None, proj: SelectedExprs
) -> list[tuple[str | None, ColBase | None]]:
    by_tbl = select_tables_map(source, joins, tbl)
    return [
        (
            cname,
            col_desc if col_desc is not None else resolve_expr_col_ref(by_tbl, tbl, col_ref),
        )
        for (cname, _), col_desc, col_ref in zip(
            proj.meta, proj.col_descs, proj.col_refs, strict=True
        )
    ]


def _extract_projected_items(
    source: TableSource, joins: tuple[JoinSpec, ...], projection: SelectedCols | SelectedExprs
) -> list[tuple[str | None, ColBase | None]]:
    if isinstance(projection, SelectedCols):
        return [
            (cname, col)
            for (_, cname), col in zip(projection.cols, projection.col_descs, strict=True)
        ]
    return exprs_projected_col_pairs(source, joins, source.table, projection)


def _append_include_projection(
    projection: SelectedCols | SelectedExprs,
    appended_cols: tuple[tuple[str, str], ...],
) -> Projection:
    inc_nones = (None,) * len(appended_cols)
    if isinstance(projection, SelectedCols):
        return SelectedCols(
            cols=(*projection.cols, *appended_cols),
            pg_types=(*projection.pg_types, *("jsonb" for _ in appended_cols)),
            col_descs=(*projection.col_descs, *inc_nones),
        )
    inc_exprs = tuple((RustExpr.column(cname, qual), None) for qual, cname in appended_cols)
    inc_meta = tuple((None, "jsonb") for _ in appended_cols)
    inc_raw = tuple(
        Expr(RustExpr.column(cname, qual), pg_type="jsonb") for qual, cname in appended_cols
    )
    return SelectedExprs(
        exprs=(*projection.exprs, *inc_exprs),
        meta=(*projection.meta, *inc_meta),
        subqueries=projection.subqueries,
        raw_items=(*projection.raw_items, *inc_raw),
        col_descs=(*projection.col_descs, *inc_nones),
        col_refs=(*projection.col_refs, *inc_nones),
    )
