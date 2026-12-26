from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Protocol, Self

from pgdorm._compat import frozendict
from pgdorm._pgdorm import RustExpr
from pgdorm.enums import JoinKind, LateralJoinKind, RowLockMode, RowLockWait, _require_enum
from pgdorm.model import (
    AnyTable,
    BoolPredicate,
    Col,
    ColBase,
    Expr,
    ExprBase,
    NamedExpr,
    QueryBuildError,
    Table,
    unwrap_table_alias,
)
from pgdorm.query._clauses._compile_specs import FromTableCompileSpec
from pgdorm.query._clauses._join_resolve import resolve_join
from pgdorm.query._clauses._joins import (
    CrossJoin,
    CteSource,
    CteTarget,
    FromSource,
    FuncSource,
    JoinLintError,
    JoinPredicate,
    JoinSpec,
    LateralSource,
    OnExprJoin,
    OnJoin,
    ScalarSource,
    SelectSubquery,
    SemiJoinSpec,
    TableSource,
    UnnestSource,
    UsingJoin,
    opt_bool_pred,
    pairs_expr,
)
from pgdorm.query._clauses._projection import (
    CteJoinCol,
    CteJoinKey,
    Projection,
    SelectedExprs,
    build_projected_cols_map,
    extract_select_projected_cols,
    normalize_cte_join_pairs,
    resolve_projected_col_ref,
)
from pgdorm.query._clauses._select_cols import (
    RowLockSpec,
    _WhereOrderLimitMixin,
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
            raise QueryBuildError("Cannot combine nowait=True and skip_locked=True")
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


class _RowLockCheckable(Protocol):
    @property
    def _for_lock(self) -> RowLockSpec | None: ...
    @property
    def _distinct(self) -> tuple[RustExpr, ...] | None: ...
    @property
    def _group_by(self) -> Sequence[object]: ...
    @property
    def _having(self) -> Expr[bool] | None: ...
    @property
    def _source(self) -> FromSource: ...
    @property
    def _projection(self) -> Projection: ...


def _row_lock_projection_error(projection: Projection) -> str | None:
    if not isinstance(projection, SelectedExprs):
        return None
    for expr, _ in projection.exprs:
        if expr.contains_aggregate():
            return "aggregate functions"
        if expr.contains_window():
            return "window functions"
    return None


def check_row_lock_compatibility(stmt: _RowLockCheckable) -> None:
    """Reject PostgreSQL-illegal combinations of row locks with non-lockable SELECT clauses."""
    if stmt._for_lock is None:
        return
    reason: str | None = None
    if isinstance(stmt._source, ScalarSource):
        reason = "a scalar SELECT without FROM"
    elif stmt._distinct is not None:
        reason = "DISTINCT / DISTINCT ON"
    elif stmt._group_by:
        reason = "GROUP BY"
    elif stmt._having is not None:
        reason = "HAVING"
    else:
        reason = _row_lock_projection_error(stmt._projection)
    if reason is not None:
        raise QueryBuildError(
            f"Row-level locking ({stmt._for_lock.mode}) is not allowed with {reason}."
        )


def encode_from_tables(
    sources: tuple[AnyTable | CteTarget | UnnestSource, ...],
    *,
    resolve_schema_fn: Callable[[AnyTable], str | None],
    target_table: str,
) -> list[FromTableCompileSpec] | None:
    if not sources:
        return None
    seen: set[str] = {target_table}
    specs: list[FromTableCompileSpec] = []
    for s in sources:
        if isinstance(s, UnnestSource):
            qual, hint = s.alias, 'UnnestSource.as_("...")'
            spec = FromTableCompileSpec(table=s.alias, unnest=s._to_compile_spec())
        elif isinstance(s, CteTarget):
            qual, hint = s.name, "a distinct CTE name"
            spec = FromTableCompileSpec(table=s.name, is_cte_ref=True)
        else:
            base, alias = unwrap_table_alias(s)
            qual, hint = alias or base.__pg_table__, 'Table.alias("...")'
            spec = FromTableCompileSpec(
                schema=resolve_schema_fn(base), table=base.__pg_table__, alias=alias
            )
        if qual in seen:
            raise QueryBuildError(f"Duplicate FROM/USING alias {qual!r}; disambiguate with {hint}")
        seen.add(qual)
        specs.append(spec)
    return specs


@dataclass(frozen=True, kw_only=True, slots=True)
class LateralSubquery:
    """Correlated `LATERAL (SELECT ...) AS alias` subquery usable in `Select.join_lateral`."""

    subquery: SelectSubquery
    alias: str
    _projected_cols: frozendict[str, str | None] = frozendict()

    def __getitem__[T](self, key: Col[T] | NamedExpr[T]) -> NamedExpr[T]:
        return resolve_projected_col_ref(
            f"LATERAL {self.alias!r}", self.alias, self._projected_cols, key
        )


def lateral(subquery: SelectSubquery, *, alias: str) -> LateralSubquery:
    """Wrap a `Select` as a correlated `LATERAL` subquery with typed column handles."""
    if not alias.strip():
        raise QueryBuildError("pg.lateral(..., alias=...) requires a non-empty alias")
    raw_cols = (
        extract_select_projected_cols(subquery._source, subquery._projection)
        if hasattr(subquery, "_source") and hasattr(subquery, "_projection")
        else []
    )
    projected = build_projected_cols_map(f"LATERAL {alias!r}", raw_cols)
    return LateralSubquery(subquery=subquery, alias=alias, _projected_cols=projected)


def existing_tables(source: TableSource, joins: tuple[JoinSpec, ...]) -> tuple[AnyTable, ...]:
    return tuple(
        s.table if s.alias is None else s.table.alias(s.alias)
        for s in (source, *(j.target for j in joins))
        if isinstance(s, TableSource)
    )


def build_table_join(
    source: FromSource,
    joins: tuple[JoinSpec, ...],
    target: AnyTable,
    *,
    kind: JoinKind,
    via: ColBase | Sequence[ColBase] | None,
    on: BoolPredicate | None,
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
    on_expr = opt_bool_pred(on, context="Select.join(on=...)")
    base, alias = unwrap_table_alias(target)
    target_qual = alias or base.__pg_table__
    if target_qual in _existing_source_qualifiers(source, joins):
        raise QueryBuildError(
            f"{target_qual!r} is already part of this query; join it again via Table.alias(...)"
        )
    if require_using and (on_expr is not None or kind is JoinKind.CROSS):
        raise JoinLintError(
            f"JoinLint(require_using=True): cannot use USING with on=/CROSS on {target_qual!r}"
        )
    tbl_src = TableSource(table=base, alias=alias)
    if kind is JoinKind.CROSS:
        if on_expr is not None or via is not None:
            raise QueryBuildError("CROSS JOIN cannot specify on= or via=")
        return JoinSpec(kind=JoinKind.CROSS, target=tbl_src, predicate=CrossJoin())
    if on_expr is not None:
        if via is not None:
            raise QueryBuildError("Cannot combine join(on=...) with join(via=...)")
        return JoinSpec(kind=kind, target=tbl_src, predicate=OnExprJoin(expr=on_expr))
    if not isinstance(source, TableSource):
        raise TypeError("Cannot join a Table onto a CTE-rooted Select without explicit on=...")
    coalesced_using_cols = tuple(
        c for j in joins if isinstance(j.predicate, UsingJoin) for c in j.predicate.cols
    )
    return resolve_join(
        existing_tables(source, joins),
        target,
        kind=kind,
        via=via,
        require_using=require_using,
        prefer_using=prefer_using,
        coalesced_using_cols=coalesced_using_cols,
    )


def _existing_source_qualifiers(source: FromSource, joins: tuple[JoinSpec, ...]) -> set[str]:
    quals: set[str] = set()
    for t in (source, *(j.target for j in joins)):
        if isinstance(t, TableSource):
            quals.add(t.alias or t.table.__pg_table__)
        elif isinstance(t, (LateralSource, FuncSource, UnnestSource)):
            quals.add(t.alias)
        elif isinstance(t, CteSource):
            quals.add(t.name)
    return quals


_existing_table_qualifiers = _existing_source_qualifiers


def _reject_dup_qual(qual: str, source: FromSource, joins: tuple[JoinSpec, ...], hint: str) -> None:
    if qual in _existing_source_qualifiers(source, joins):
        raise QueryBuildError(f"Duplicate join alias {qual!r} in query; disambiguate with {hint}")


def build_semi_join(
    source: FromSource,
    joins: tuple[JoinSpec, ...],
    target: AnyTable,
    *,
    negated: bool,
    via: ColBase | Sequence[ColBase] | None,
    on: BoolPredicate | None,
) -> SemiJoinSpec:
    if not getattr(target, "__pg_is_cte__", False):
        base, alias = unwrap_table_alias(target)
        target_qual = alias or base.__pg_table__
        if target_qual in _existing_source_qualifiers(source, joins):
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
        pred = pairs_expr(spec.predicate.pairs)
    return SemiJoinSpec(
        negated=negated, target=spec.target, predicate=pred, lint_warning=spec.lint_warning
    )


def build_non_table_join(
    source: FromSource,
    joins: tuple[JoinSpec, ...],
    target: UnnestSource | CteTarget,
    *,
    kind: JoinKind,
    via: ColBase | Sequence[ColBase] | None,
    on: BoolPredicate | None,
    require_using: bool,
) -> JoinSpec:
    """Build a join against an `UnnestSource` or `CteTarget` using unified `on=` / `CROSS` rules."""
    if isinstance(source, ScalarSource):
        raise TypeError("Cannot join onto a table-less Select")
    _require_enum(kind, JoinKind, param="kind")
    is_unnest = isinstance(target, UnnestSource)
    label = "an UnnestSource" if is_unnest else "a Cte"
    if via is not None or require_using:
        raise QueryBuildError(f"Joining {label} does not support via= or require_using=")
    _reject_dup_qual(
        target.alias if is_unnest else target.name,
        source,
        joins,
        'UnnestSource.as_("...")' if is_unnest else "a distinct CTE name",
    )
    on_expr = opt_bool_pred(on, context="Select.join(on=...)")
    if kind is JoinKind.CROSS:
        if on_expr is not None:
            raise QueryBuildError("CROSS JOIN cannot specify on=")
        pred: JoinPredicate = CrossJoin()
    else:
        if on_expr is None:
            raise QueryBuildError(f"Joining {label} requires on=<predicate> or kind=JoinKind.CROSS")
        pred = OnExprJoin(expr=on_expr)
    join_target: UnnestSource | CteSource = (
        target if is_unnest else CteSource(name=target.name, target=target)
    )
    return JoinSpec(kind=kind, target=join_target, predicate=pred)


def build_cte_join(
    source: FromSource,
    joins: tuple[JoinSpec, ...],
    target: CteTarget,
    left: CteJoinKey | None,
    right: CteJoinKey | None,
    *,
    on: BoolPredicate | Sequence[tuple[CteJoinCol, CteJoinCol]] | None,
    kind: JoinKind,
) -> JoinSpec:
    _require_enum(kind, JoinKind, param="kind")
    if not getattr(target, "__pg_is_cte__", False):
        raise TypeError(
            "Select.join_cte(...) only accepts a Cte or CteRef target; "
            "use .join(Table) for foreign-key table joins."
        )
    _reject_dup_qual(target.name, source, joins, "a distinct CTE name")
    cte_src = CteSource(name=target.name, target=target)
    if kind is JoinKind.CROSS:
        if left is not None or right is not None or on is not None:
            raise QueryBuildError("CROSS JOIN cannot specify left/right or on=")
        return JoinSpec(kind=JoinKind.CROSS, target=cte_src, predicate=CrossJoin())
    if isinstance(on, (str, bytes, bytearray)):
        raise TypeError(
            "Select.join_cte(on=...) expects a boolean Expr or column pairs, "
            f"got {type(on).__name__}"
        )
    if on is not None and not isinstance(on, Sequence):
        if left is not None or right is not None:
            raise QueryBuildError("Select.join_cte(...) accepts (left, right) or on=..., not both")
        on_expr = opt_bool_pred(on, context="Select.join_cte(on=...)")
        assert on_expr is not None
        return JoinSpec(kind=kind, target=cte_src, predicate=OnExprJoin(expr=on_expr))
    pairs = normalize_cte_join_pairs(target, left, right, on)
    return JoinSpec(kind=kind, target=cte_src, predicate=OnJoin(pairs=pairs))


def build_selected_exprs(items: Sequence[ColBase | ExprBase]) -> SelectedExprs:
    exprs: list[tuple[RustExpr, str | None]] = []
    meta: list[tuple[str | None, str | None]] = []
    subqueries: list[object] = []
    col_descs: list[ColBase | None] = []
    col_refs: list[tuple[str | None, str] | None] = []
    for it in items:
        if isinstance(it, ColBase):
            exprs.append((it._rust_col(), None))
            meta.append((it.name, it.pg_type))
            col_descs.append(it)
            col_refs.append(None)
        else:
            exprs.append((it._rust, it._alias))
            col_name = it._alias or (it._col_ref[1] if it._col_ref is not None else None)
            meta.append((col_name, it._pg_type))
            subqueries.extend(getattr(it, "_subqueries", ()))
            col_descs.append(None)
            col_refs.append(it._col_ref)
    return SelectedExprs(
        exprs=tuple(exprs),
        meta=tuple(meta),
        subqueries=tuple(subqueries),
        raw_items=tuple(items),
        col_descs=tuple(col_descs),
        col_refs=tuple(col_refs),
    )


def build_lateral_join(
    source: FromSource,
    joins: tuple[JoinSpec, ...],
    target: LateralSubquery,
    *,
    kind: LateralJoinKind = LateralJoinKind.LEFT,
    on: BoolPredicate | None = None,
) -> JoinSpec:
    _require_enum(kind, LateralJoinKind, param="kind")
    _reject_dup_qual(target.alias, source, joins, 'pg.lateral(..., alias="...")')
    on_expr = opt_bool_pred(on, context="Select.join_lateral(on=...)")
    if kind is LateralJoinKind.CROSS:
        if on_expr is not None:
            raise QueryBuildError("CROSS JOIN LATERAL cannot specify on=")
        pred: JoinPredicate = CrossJoin()
    else:
        # No predicate renders as a literal `ON TRUE`, never as a bound `ON $n` parameter.
        pred = OnExprJoin(expr=on_expr) if on_expr is not None else CrossJoin()
    lat_src = LateralSource(subquery=target.subquery, alias=target.alias)
    return JoinSpec(kind=JoinKind(kind.value), target=lat_src, predicate=pred)
