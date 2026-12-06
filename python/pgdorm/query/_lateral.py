from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Self, overload

from pgdorm._pgdorm import RustExpr
from pgdorm.enums import JoinKind, LateralJoinKind, RowLockMode, RowLockWait, _require_enum
from pgdorm.model import (
    AnyTable,
    ColBase,
    Expr,
    ExprBase,
    PgValue,
    QueryBuildError,
    Table,
    unwrap_table_alias,
)
from pgdorm.query._compile_specs import FromTableCompileSpec
from pgdorm.query._cti_scope import cti_parent_joins, expand_cti_join
from pgdorm.query._joins import (
    CrossJoin,
    CteSource,
    CteTarget,
    FromSource,
    JoinPredicate,
    JoinSpec,
    LateralSource,
    OnExprJoin,
    OnJoin,
    ScalarSource,
    SelectSubquery,
    SemiJoinSpec,
    TableSource,
    UsingJoin,
    resolve_join,
)
from pgdorm.query._select_cols import (
    CteJoinCol,
    CteJoinKey,
    RowLockSpec,
    SelectedExprs,
    _WhereOrderLimitMixin,
    normalize_cte_join_pairs,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class RowLockMixin(_WhereOrderLimitMixin):
    _for_lock: RowLockSpec | None = None

    def _with_lock(
        self,
        mode: RowLockMode,
        *,
        of: Sequence[type[Table]] = (),
        nowait: bool = False,
        skip_locked: bool = False,
    ) -> Self:
        if nowait and skip_locked:
            raise ValueError("Cannot combine nowait=True and skip_locked=True")
        rlw = RowLockWait
        wait = rlw.NOWAIT if nowait else (rlw.SKIP_LOCKED if skip_locked else rlw.WAIT)
        of_names = tuple(getattr(t, "__pg_alias__", None) or t.__pg_table__ for t in of)
        return replace(self, _for_lock=RowLockSpec(mode=mode, of_tables=of_names, wait=wait))

    def for_update(
        self, *, of: Sequence[type[Table]] = (), nowait: bool = False, skip_locked: bool = False
    ) -> Self:
        return self._with_lock(RowLockMode.UPDATE, of=of, nowait=nowait, skip_locked=skip_locked)

    def for_no_key_update(
        self, *, of: Sequence[type[Table]] = (), nowait: bool = False, skip_locked: bool = False
    ) -> Self:
        m = RowLockMode.NO_KEY_UPDATE
        return self._with_lock(m, of=of, nowait=nowait, skip_locked=skip_locked)

    def for_share(
        self, *, of: Sequence[type[Table]] = (), nowait: bool = False, skip_locked: bool = False
    ) -> Self:
        return self._with_lock(RowLockMode.SHARE, of=of, nowait=nowait, skip_locked=skip_locked)

    def for_key_share(
        self, *, of: Sequence[type[Table]] = (), nowait: bool = False, skip_locked: bool = False
    ) -> Self:
        return self._with_lock(RowLockMode.KEY_SHARE, of=of, nowait=nowait, skip_locked=skip_locked)


def encode_from_tables(
    sources: tuple[AnyTable | CteTarget, ...],
    *,
    resolve_schema_fn: Callable[[AnyTable], str | None],
) -> list[FromTableCompileSpec] | None:
    if not sources:
        return None
    return [
        FromTableCompileSpec(table=s.name, is_cte_ref=True)
        if isinstance(s, CteTarget)
        else FromTableCompileSpec(
            schema=resolve_schema_fn(s),
            table=s.__pg_table__,
            alias=getattr(s, "__pg_alias__", None),
        )
        for s in sources
    ]


@dataclass(frozen=True, kw_only=True, slots=True)
class LateralSubquery:
    """Correlated `LATERAL (SELECT ...) AS alias` subquery usable in `Select.join_lateral`."""

    subquery: SelectSubquery
    alias: str

    @overload
    def col[R: PgValue](self, col_name: str, py_type: type[R]) -> Expr[R]: ...

    @overload
    def col(self, col_name: str, py_type: None = None) -> Expr[PgValue]: ...

    def col[R: PgValue](
        self, col_name: str, py_type: type[R] | None = None
    ) -> Expr[R] | Expr[PgValue]:
        _ = py_type
        return Expr(RustExpr.column(col_name, self.alias), col_ref=(self.alias, col_name))


def lateral(subquery: SelectSubquery, *, alias: str) -> LateralSubquery:
    """Wrap a `Select` as a correlated `LATERAL` subquery with column accessors."""
    if not alias.strip():
        raise QueryBuildError("pg.lateral(..., alias=...) requires a non-empty alias")
    return LateralSubquery(subquery=subquery, alias=alias)


def build_table_join(
    source: FromSource,
    joins: tuple[JoinSpec, ...],
    target: AnyTable,
    *,
    kind: JoinKind,
    via: ColBase | tuple[ColBase, ...] | None,
    on: Expr[bool] | None,
    require_using: bool,
    prefer_using: bool = True,
) -> JoinSpec:
    if getattr(target, "__pg_is_cte__", False):
        raise TypeError(
            "Select.join(...) only joins schema Tables; "
            "use .join_cte(cte, left_col, right_col) for CTE targets."
        )
    if isinstance(source, ScalarSource):
        raise TypeError("Cannot join a Table onto a table-less Select")
    _require_enum(kind, JoinKind, param="kind")
    target_base, target_alias = unwrap_table_alias(target)
    target_qual = target_alias or target_base.__pg_table__
    if target_qual in _existing_table_qualifiers(source, joins):
        raise QueryBuildError(
            f"{target_qual!r} is already part of this query; join it again via Table.alias(...)"
        )
    if kind is JoinKind.CROSS:
        if on is not None or via is not None:
            raise QueryBuildError("CROSS JOIN cannot specify on= or via=")
        base, alias = unwrap_table_alias(target)
        return JoinSpec(
            kind=JoinKind.CROSS, target=TableSource(table=base, alias=alias), predicate=CrossJoin()
        )
    if on is not None:
        if via is not None:
            raise QueryBuildError("Cannot combine join(on=...) with join(via=...)")
        base, alias = unwrap_table_alias(target)
        return JoinSpec(
            kind=kind, target=TableSource(table=base, alias=alias), predicate=OnExprJoin(expr=on)
        )
    if not isinstance(source, TableSource):
        raise TypeError("Cannot join a Table onto a CTE-rooted Select without explicit on=...")
    root_tbl = source.table if source.alias is None else source.table.alias(source.alias)
    existing = (
        root_tbl,
        *(
            j.target.table if j.target.alias is None else j.target.table.alias(j.target.alias)
            for j in joins
            if isinstance(j.target, TableSource)
        ),
    )
    coalesced_using_cols = tuple(
        c for j in joins if isinstance(j.predicate, UsingJoin) for c in j.predicate.cols
    )
    return resolve_join(
        existing,
        target,
        kind=kind,
        via=via,
        require_using=require_using,
        prefer_using=prefer_using,
        coalesced_using_cols=coalesced_using_cols,
    )


def build_table_joins(
    source: FromSource,
    joins: tuple[JoinSpec, ...],
    target: AnyTable,
    *,
    kind: JoinKind,
    via: ColBase | tuple[ColBase, ...] | None,
    on: Expr[bool] | None,
    require_using: bool,
) -> tuple[JoinSpec, ...]:
    """`build_table_join` plus the ancestor joins a joined-table subtype target needs."""
    spec = build_table_join(
        source, joins, target, kind=kind, via=via, on=on, require_using=require_using
    )
    return expand_cti_join(spec, frozenset(_existing_table_qualifiers(source, joins)))


def _existing_table_qualifiers(source: FromSource, joins: tuple[JoinSpec, ...]) -> set[str]:
    quals: set[str] = set()
    if isinstance(source, TableSource):
        quals.add(source.alias or source.table.__pg_table__)
    for j in joins:
        if isinstance(j.target, TableSource):
            quals.add(j.target.alias or j.target.table.__pg_table__)
        elif isinstance(j.target, LateralSource):
            quals.add(j.target.alias)
    return quals


def build_semi_join(
    source: FromSource,
    joins: tuple[JoinSpec, ...],
    target: AnyTable,
    *,
    negated: bool,
    via: ColBase | tuple[ColBase, ...] | None,
    on: Expr[bool] | None,
    where: Expr[bool] | None,
) -> SemiJoinSpec:
    if not getattr(target, "__pg_is_cte__", False):
        base, alias = unwrap_table_alias(target)
        target_qual = alias or base.__pg_table__
        if target_qual in _existing_table_qualifiers(source, joins):
            raise QueryBuildError(
                f"Self semi_join/anti_join on {target_qual!r} requires Table.alias(...)"
            )
    spec = build_table_join(
        source,
        joins,
        target,
        kind=JoinKind.INNER,
        via=via,
        on=on,
        require_using=False,
        prefer_using=False,
    )
    assert isinstance(spec.target, TableSource)
    if isinstance(spec.predicate, OnExprJoin):
        pred: Expr[bool] = spec.predicate.expr
    else:
        assert isinstance(spec.predicate, OnJoin)
        pred_acc: Expr[bool] | None = None
        for lt, lc, rt, rc in spec.predicate.pairs:
            eq = Expr[bool](RustExpr.binary(RustExpr.column(rc, rt), "=", RustExpr.column(lc, lt)))
            pred_acc = eq if pred_acc is None else (pred_acc & eq)
        assert pred_acc is not None
        pred = pred_acc
    if where is not None:
        pred = pred & where
    return SemiJoinSpec(
        negated=negated, target=spec.target, predicate=pred, lint_warning=spec.lint_warning
    )


def build_cte_join(
    target: CteTarget,
    left: CteJoinKey | None,
    right: CteJoinKey | None,
    *,
    on: Sequence[tuple[CteJoinCol, CteJoinCol]] | None,
    kind: JoinKind,
) -> JoinSpec:
    _require_enum(kind, JoinKind, param="kind")
    if not getattr(target, "__pg_is_cte__", False):
        raise TypeError(
            "Select.join_cte(...) only accepts a Cte or CteRef target; "
            "use .join(Table) for foreign-key table joins."
        )
    pairs = normalize_cte_join_pairs(target, left, right, on)
    return JoinSpec(
        kind=kind, target=CteSource(name=target.name, target=target), predicate=OnJoin(pairs=pairs)
    )


def build_selected_exprs(items: Sequence[ColBase | ExprBase]) -> SelectedExprs:
    exprs: list[tuple[RustExpr, str | None]] = []
    meta: list[tuple[str | None, str | None]] = []
    for it in items:
        if isinstance(it, ColBase):
            exprs.append((it._rust_col(), None))
            meta.append((it.name, it.pg_type))
        else:
            exprs.append((it._rust, it._alias))
            col_name = it._alias or (it._col_ref[1] if it._col_ref is not None else None)
            meta.append((col_name, it._pg_type))
    return SelectedExprs(exprs=tuple(exprs), meta=tuple(meta))


def build_cti_joins(base_table: AnyTable, alias: str | None = None) -> tuple[JoinSpec, ...]:
    return cti_parent_joins(base_table, alias, using=True)


def build_lateral_join(
    target: LateralSubquery,
    *,
    kind: LateralJoinKind = LateralJoinKind.LEFT,
    on: Expr[bool] | None = None,
) -> JoinSpec:
    _require_enum(kind, LateralJoinKind, param="kind")
    if kind is LateralJoinKind.CROSS:
        if on is not None:
            raise QueryBuildError("CROSS JOIN LATERAL cannot specify on=")
        pred: JoinPredicate = CrossJoin()
    else:
        # No predicate renders as a literal `ON TRUE`, never as a bound `ON $n` parameter.
        pred = OnExprJoin(expr=on) if on is not None else CrossJoin()
    return JoinSpec(
        kind=JoinKind(kind.value),
        target=LateralSource(subquery=target.subquery, alias=target.alias),
        predicate=pred,
    )
