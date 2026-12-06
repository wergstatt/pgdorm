from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Literal, Self

from pgdorm._pgdorm import RustExpr
from pgdorm.enums import AsofDirection, JoinKind, LateralJoinKind, _require_enum
from pgdorm.model import (
    AnyTable,
    ColBase,
    Expr,
    ExprBase,
    PgValue,
    QueryBuildError,
    StiVariantInfo,
    unwrap_table_alias,
)
from pgdorm.query._cti_scope import cti_scope, lateral_cti_joins, physical_table
from pgdorm.query._joins import (
    AsofLateralSpec,
    CrossJoin,
    FromSource,
    JoinSpec,
    LateralSource,
    NearestLateralSpec,
    OnJoin,
    ScalarSource,
    TableSource,
    has_fk_relation,
    resolve_join,
)
from pgdorm.query._lateral import RowLockMixin, _existing_table_qualifiers

type TemporalByPair = tuple[ColBase, ColBase]
type TemporalBy = TemporalByPair | Sequence[TemporalByPair]

_ASOF_OPS: frozendict[
    AsofDirection, tuple[Literal["<=", "<", ">=", ">"], bool, Literal["+", "-"]]
] = frozendict(
    {
        AsofDirection.BACKWARD: ("<=", True, "-"),
        AsofDirection.BACKWARD_STRICT: ("<", True, "-"),
        AsofDirection.FORWARD: (">=", False, "+"),
        AsofDirection.FORWARD_STRICT: (">", False, "+"),
    }
)


def is_composite_order_indexed(table: AnyTable, eq_cols: tuple[str, ...], order_col: str) -> bool:
    """True iff `table` has a non-partial B-tree index/unique/PK on `(*eq_cols, order_col)`."""
    eq_set = set(eq_cols)
    need = len(eq_set)

    def _covers(cols: tuple[str, ...]) -> bool:
        return len(cols) > need and set(cols[:need]) == eq_set and cols[need] == order_col

    pk_cols = tuple(n for n in table.__pg_column_order__ if table.__pg_columns__[n].primary_key)
    return (
        _covers(pk_cols)
        or any(_covers(uq.columns) for uq in table.__pg_resolved_uniques__)
        or any(
            idx.where_sql is None and _covers(idx.columns) for idx in table.__pg_resolved_indexes__
        )
        or (need == 0 and table.__pg_columns__[order_col].unique)
    )


def _normalize_by(
    by: TemporalBy, target_qual: str, scope: frozenset[str]
) -> tuple[tuple[tuple[str, str, str, str], ...], tuple[str, ...]]:
    pairs: tuple[TemporalByPair, ...] = (
        (by,)
        if isinstance(by, tuple) and len(by) == 2 and isinstance(by[0], ColBase)
        else tuple(by)
    )
    if not pairs:
        raise QueryBuildError("asof_join/knn_join(by=...) must not be empty")
    out: list[tuple[str, str, str, str]] = []
    eq_cols: list[str] = []
    for lcol, rcol in pairs:
        if rcol.qualifier not in scope:
            raise QueryBuildError(
                f"by= right column {rcol.qualifier}.{rcol.name} must belong to {target_qual!r}"
            )
        out.append((lcol.qualifier, lcol.name, rcol.qualifier, rcol.name))
        eq_cols.append(rcol.name)
    return tuple(out), tuple(eq_cols)


def _resolve_fk_eq_pairs(
    source: TableSource,
    joins: tuple[JoinSpec, ...],
    target: AnyTable,
    via: ColBase | tuple[ColBase, ...] | None,
) -> tuple[tuple[tuple[str, str, str, str], ...], tuple[str, ...]]:
    root_tbl = source.table if source.alias is None else source.table.alias(source.alias)
    existing = (
        root_tbl,
        *(
            j.target.table if j.target.alias is None else j.target.table.alias(j.target.alias)
            for j in joins
            if isinstance(j.target, TableSource)
        ),
    )
    if via is None and not has_fk_relation(existing, target):
        return (), ()
    # Ambiguous FKs must surface (`via=` disambiguates) instead of silently dropping the keys.
    spec = resolve_join(
        existing,
        target,
        kind=JoinKind.INNER,
        via=via,
        require_using=False,
        prefer_using=False,
    )
    assert isinstance(spec.predicate, OnJoin)
    return spec.predicate.pairs, tuple(rc for _, _, _, rc in spec.predicate.pairs)


def resolve_temporal_join(
    source: FromSource,
    joins: tuple[JoinSpec, ...],
    target: AnyTable,
    *,
    on_at: tuple[ColBase | ExprBase, ColBase],
    by: TemporalBy | None,
    via: ColBase | tuple[ColBase, ...] | None,
    kind: LateralJoinKind,
) -> tuple[TableSource, str, tuple[tuple[str, str, str, str], ...], tuple[str, ...], str | None]:
    if getattr(target, "__pg_is_cte__", False):
        raise TypeError("asof_join/knn_join only joins schema Tables")
    if isinstance(source, ScalarSource):
        raise TypeError("Cannot temporal-join a Table onto a table-less Select")
    _require_enum(kind, LateralJoinKind, param="kind")
    if kind is LateralJoinKind.CROSS:
        raise QueryBuildError("asof_join/knn_join requires LateralJoinKind.LEFT or INNER")
    if by is not None and via is not None:
        raise QueryBuildError("Cannot combine by= with via=")

    base, alias = unwrap_table_alias(target)
    target_qual = alias or base.__pg_table__
    scope = cti_scope(base, target_qual)
    if target_qual in _existing_table_qualifiers(source, joins):
        raise QueryBuildError(
            f"Self asof_join/knn_join on {target_qual!r} requires Table.alias(...)"
        )
    _, right_col = on_at
    if right_col.qualifier not in scope:
        raise QueryBuildError(
            f"on_at right column {right_col.qualifier}.{right_col.name} "
            f"must belong to {target_qual!r}"
        )

    if by is not None:
        eq_pairs, eq_cols = _normalize_by(by, target_qual, scope)
    elif isinstance(source, TableSource):
        eq_pairs, eq_cols = _resolve_fk_eq_pairs(source, joins, target, via)
    else:
        eq_pairs, eq_cols = (), ()

    lint_msg: str | None = None
    # Single-table variants share their root's physical indexes.
    physical = (
        base.__pg_inheritance__.root
        if isinstance(base.__pg_inheritance__, StiVariantInfo)
        else physical_table(base, (*eq_cols, right_col.name))
    )
    if physical is None or not is_composite_order_indexed(physical, eq_cols, right_col.name):
        idx_cols = ", ".join(f"cls.{c}" for c in (*eq_cols, right_col.name))
        lint_msg = (
            f"JoinLint: asof_join/knn_join on {target_qual!r} lacks a composite B-tree index "
            f"covering ({', '.join((*eq_cols, right_col.name))}). Add pg.Index({idx_cols}) "
            "or call .allow_seq_scan(reason=...)."
        )
    return TableSource(table=base, alias=target_qual), target_qual, eq_pairs, eq_cols, lint_msg


def _eq_pairs_expr(pairs: tuple[tuple[str, str, str, str], ...]) -> Expr[bool] | None:
    acc: Expr[bool] | None = None
    for lt, lc, rt, rc in pairs:
        eq = Expr[bool](RustExpr.binary(RustExpr.column(rc, rt), "=", RustExpr.column(lc, lt)))
        acc = eq if acc is None else (acc & eq)
    return acc


@dataclass(frozen=True, kw_only=True, slots=True)
class _TemporalJoinArgs:
    on_at: tuple[ColBase | ExprBase, ColBase]
    by: TemporalBy | None = None
    via: ColBase | tuple[ColBase, ...] | None = None
    where: Expr[bool] | None = None
    kind: LateralJoinKind = LateralJoinKind.LEFT


def build_asof_join(
    source: FromSource,
    joins: tuple[JoinSpec, ...],
    target: AnyTable,
    args: _TemporalJoinArgs,
    *,
    direction: AsofDirection,
    tolerance: PgValue | None,
) -> JoinSpec:
    _require_enum(direction, AsofDirection, param="direction")
    tbl_src, target_qual, eq_pairs, _, lint_msg = resolve_temporal_join(
        source, joins, target, on_at=args.on_at, by=args.by, via=args.via, kind=args.kind
    )
    left_at, right_at = args.on_at
    op, descending, tol_op = _ASOF_OPS[direction]
    left_rust = left_at._rust_col() if isinstance(left_at, ColBase) else left_at._rust
    right_rust = right_at._rust_col()
    pred = Expr[bool](RustExpr.binary(right_rust, op, left_rust))
    eq_expr = _eq_pairs_expr(eq_pairs)
    if eq_expr is not None:
        pred = eq_expr & pred
    if tolerance is not None:
        left_pg_type = left_at.pg_type if isinstance(left_at, ColBase) else left_at._pg_type
        bound_expr = Expr(left_rust, pg_type=left_pg_type)._arith_expr(tol_op, tolerance)
        bound_op = ">=" if descending else "<="
        pred = pred & Expr[bool](RustExpr.binary(right_rust, bound_op, bound_expr._rust))
    if args.where is not None:
        pred = pred & args.where
    spec = AsofLateralSpec(
        target=tbl_src, predicate=pred, order_col=right_at.name, descending=descending
    )
    return JoinSpec(
        kind=JoinKind(args.kind.value),
        target=LateralSource(subquery=spec, alias=target_qual),
        predicate=CrossJoin(),
        lint_warning=lint_msg,
    )


def build_knn_join(
    source: FromSource,
    joins: tuple[JoinSpec, ...],
    target: AnyTable,
    args: _TemporalJoinArgs,
    *,
    k: int,
    max_distance: PgValue | None,
) -> JoinSpec:
    if isinstance(k, bool) or not isinstance(k, int) or k < 1:
        raise QueryBuildError(f"knn_join(k=...) requires an integer >= 1, got {k!r}")
    tbl_src, target_qual, eq_pairs, _, lint_msg = resolve_temporal_join(
        source, joins, target, on_at=args.on_at, by=args.by, via=args.via, kind=args.kind
    )
    left_at, right_at = args.on_at
    left_rust = left_at._rust_col() if isinstance(left_at, ColBase) else left_at._rust
    right_rust = right_at._rust_col()
    eq_expr = _eq_pairs_expr(eq_pairs)

    le_pred = Expr[bool](RustExpr.binary(right_rust, "<=", left_rust))
    gt_pred = Expr[bool](RustExpr.binary(right_rust, ">", left_rust))
    if eq_expr is not None:
        le_pred = eq_expr & le_pred
        gt_pred = eq_expr & gt_pred
    if max_distance is not None:
        left_pg_type = left_at.pg_type if isinstance(left_at, ColBase) else left_at._pg_type
        left_expr = Expr(left_rust, pg_type=left_pg_type)
        lo = left_expr._arith_expr("-", max_distance)._rust
        hi = left_expr._arith_expr("+", max_distance)._rust
        le_pred = le_pred & Expr[bool](RustExpr.binary(right_rust, ">=", lo))
        gt_pred = gt_pred & Expr[bool](RustExpr.binary(right_rust, "<=", hi))
    if args.where is not None:
        le_pred = le_pred & args.where
        gt_pred = gt_pred & args.where

    spec = NearestLateralSpec(
        target=tbl_src,
        le_predicate=le_pred,
        gt_predicate=gt_pred,
        le_dist=RustExpr.binary(left_rust, "-", right_rust),
        gt_dist=RustExpr.binary(right_rust, "-", left_rust),
        order_col=right_at.name,
        k=k,
    )
    return JoinSpec(
        kind=JoinKind(args.kind.value),
        target=LateralSource(subquery=spec, alias=target_qual),
        predicate=CrossJoin(),
        lint_warning=lint_msg,
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class JoinSugarMixin(RowLockMixin):
    _source: FromSource
    _joins: tuple[JoinSpec, ...] = ()

    def _cti_rejoin(self, spec: JoinSpec, target: AnyTable) -> tuple[JoinSpec, ...]:
        present = frozenset(_existing_table_qualifiers(self._source, self._joins))
        return lateral_cti_joins(spec, target, present)

    def asof_join(
        self,
        target: AnyTable,
        *,
        on_at: tuple[ColBase | ExprBase, ColBase],
        by: TemporalBy | None = None,
        via: ColBase | tuple[ColBase, ...] | None = None,
        direction: AsofDirection = AsofDirection.BACKWARD,
        tolerance: PgValue | None = None,
        where: Expr[bool] | None = None,
        kind: LateralJoinKind = LateralJoinKind.LEFT,
    ) -> Self:
        args = _TemporalJoinArgs(on_at=on_at, by=by, via=via, where=where, kind=kind)
        spec = build_asof_join(
            self._source,
            self._joins,
            target,
            args,
            direction=direction,
            tolerance=tolerance,
        )
        return replace(self, _joins=(*self._joins, spec, *self._cti_rejoin(spec, target)))

    def knn_join(
        self,
        target: AnyTable,
        *,
        on_at: tuple[ColBase | ExprBase, ColBase],
        k: int = 1,
        by: TemporalBy | None = None,
        via: ColBase | tuple[ColBase, ...] | None = None,
        max_distance: PgValue | None = None,
        where: Expr[bool] | None = None,
        kind: LateralJoinKind = LateralJoinKind.LEFT,
    ) -> Self:
        args = _TemporalJoinArgs(on_at=on_at, by=by, via=via, where=where, kind=kind)
        spec = build_knn_join(
            self._source,
            self._joins,
            target,
            args,
            k=k,
            max_distance=max_distance,
        )
        return replace(self, _joins=(*self._joins, spec, *self._cti_rejoin(spec, target)))
