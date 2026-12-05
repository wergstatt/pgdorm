"""Joined-table (CTI) subtypes: which table holds each column, and how ancestor rows join in.

An aliased subtype `CleaningTask.alias("ct")` joins its ancestors as `ct__task`, so inherited
columns resolve to `ct__task.summary` and two aliases of one subtype never collide.
"""

import operator
from functools import reduce

from pgdorm._pgdorm import RustExpr
from pgdorm.enums import JoinKind
from pgdorm.model import (
    AnyTable,
    CtiSubtypeInfo,
    Expr,
    QueryBuildError,
    Table,
    cti_qualifier,
    unwrap_table_alias,
)
from pgdorm.query._joins import CrossJoin, JoinSpec, OnExprJoin, OnJoin, TableSource, UsingJoin


def cti_ancestors(tbl: AnyTable) -> tuple[tuple[type[Table], str], ...]:
    """`(ancestor, shared pk column)` pairs of a joined-table subtype, nearest parent first."""
    out: list[tuple[type[Table], str]] = []
    cur = tbl
    while isinstance(cur.__pg_inheritance__, CtiSubtypeInfo):
        info = cur.__pg_inheritance__
        out.append((info.parent, info.pk_name))
        cur = info.parent
    return tuple(out)


def column_qualifier(tbl: AnyTable, alias: str | None, col_name: str) -> str:
    owner_table = tbl.__pg_columns__[col_name].owner.__pg_table__
    return cti_qualifier(alias, owner_table, tbl.__pg_table__)


def cti_scope(tbl: AnyTable, qual: str) -> frozenset[str]:
    """Every qualifier a column of `tbl` (referenced as `qual`) can carry."""
    own = tbl.__pg_table__
    ancestors = {cti_qualifier(qual, a.__pg_table__, own) for a, _ in cti_ancestors(tbl)}
    return frozenset({qual, *ancestors})


def physical_table(tbl: AnyTable, cols: tuple[str, ...]) -> AnyTable | None:
    """The one table of `tbl`'s CTI chain holding all `cols`, i.e. that one index could cover."""
    owners = {tbl.__pg_columns__[c].owner.__pg_table__ for c in cols}
    by_table = {tbl.__pg_table__: tbl, **{a.__pg_table__: a for a, _ in cti_ancestors(tbl)}}
    return by_table.get(owners.pop()) if len(owners) == 1 else None


def _ancestor_source(anc: type[Table], qual: str) -> TableSource:
    return TableSource(table=anc, alias=None if qual == anc.__pg_table__ else qual)


def cti_parent_joins(
    tbl: AnyTable,
    alias: str | None,
    *,
    kind: JoinKind = JoinKind.INNER,
    using: bool = False,
    present: frozenset[str] = frozenset(),
) -> tuple[JoinSpec, ...]:
    """Join every ancestor of `tbl` on the shared primary key (skipping qualifiers in `present`)."""
    own_q = alias or tbl.__pg_table__
    plain = alias is None or alias == tbl.__pg_table__
    joins: list[JoinSpec] = []
    for anc, pk in cti_ancestors(tbl):
        qual = cti_qualifier(alias, anc.__pg_table__, tbl.__pg_table__)
        if qual in present:
            continue
        joins.append(
            JoinSpec(
                kind=kind,
                target=_ancestor_source(anc, qual),
                predicate=(
                    UsingJoin(cols=(pk,))
                    if using and plain
                    else OnJoin(pairs=((own_q, pk, qual, pk),))
                ),
            )
        )
    return tuple(joins)


def _pairs_expr(pairs: tuple[tuple[str, str, str, str], ...]) -> Expr[bool]:
    return reduce(
        operator.and_,
        (
            Expr[bool](RustExpr.binary(RustExpr.column(rc, rt), "=", RustExpr.column(lc, lt)))
            for lt, lc, rt, rc in pairs
        ),
    )


def _discriminated(spec: JoinSpec, tbl: AnyTable, anc: type[Table], qual: str) -> JoinSpec:
    """Keep only `tbl`'s rows of `anc` in an outer join (other variants must not match)."""
    info = tbl.__pg_inheritance__
    assert isinstance(info, CtiSubtypeInfo) and isinstance(spec.predicate, OnJoin)
    if info.disjoint is None or info.parent is not anc:
        raise QueryBuildError(
            f"Outer-joining {tbl.__name__!r} through a foreign key on {anc.__name__!r} needs a "
            f"discriminator on {anc.__name__!r}; outer-join {anc.__name__!r} instead"
        )
    disc = anc.__pg_columns__[info.disjoint.discriminator_col]._with_alias(qual)
    pred = _pairs_expr(spec.predicate.pairs) & disc._eq_raw(info.disjoint.variant)
    return JoinSpec(
        kind=spec.kind,
        target=_ancestor_source(anc, qual),
        predicate=OnExprJoin(expr=pred),
        lint_warning=spec.lint_warning,
    )


def _inner_on_expr_join(
    spec: JoinSpec, tbl: AnyTable, alias: str | None, present: frozenset[str]
) -> tuple[JoinSpec, ...]:
    """`on=` may name inherited columns, so it rides the last ancestor join (all in scope)."""
    assert isinstance(spec.predicate, OnExprJoin)
    parents = cti_parent_joins(tbl, alias, present=present)
    if not parents:
        return (spec,)
    if tbl.__pg_filters__:
        raise QueryBuildError(
            f"join(on=...) onto {tbl.__name__!r} with a default_filter is not supported; "
            "join it through its foreign key (or via=) instead"
        )
    last = parents[-1]
    assert isinstance(last.predicate, OnJoin)
    pred = _pairs_expr(last.predicate.pairs) & spec.predicate.expr
    return (
        JoinSpec(kind=JoinKind.CROSS, target=spec.target, predicate=CrossJoin()),
        *parents[:-1],
        JoinSpec(
            kind=JoinKind.INNER,
            target=last.target,
            predicate=OnExprJoin(expr=pred),
            lint_warning=spec.lint_warning,
        ),
    )


def expand_cti_join(spec: JoinSpec, present: frozenset[str]) -> tuple[JoinSpec, ...]:
    """Expand a join onto a joined-table subtype into joins of the subtype and its ancestors.

    A foreign key that lives on an ancestor (`Room -> CleaningTask` via `task.room_id`) joins that
    ancestor first and the subtype after it by primary key, so the predicate never references a
    table before it is in scope.
    """
    if not isinstance(spec.target, TableSource) or not cti_ancestors(spec.target.table):
        return (spec,)
    tbl, alias = spec.target.table, spec.target.alias
    anc_kind = JoinKind.INNER if spec.kind is JoinKind.INNER else JoinKind.LEFT
    pairs = spec.predicate.pairs if isinstance(spec.predicate, OnJoin) else ()
    referenced = {rt for _, _, rt, _ in pairs}
    hit = next(
        (
            (anc, pk, qual)
            for anc, pk in cti_ancestors(tbl)
            if (qual := cti_qualifier(alias, anc.__pg_table__, tbl.__pg_table__)) in referenced
        ),
        None,
    )
    if hit is None and isinstance(spec.predicate, OnExprJoin) and spec.kind is JoinKind.INNER:
        return _inner_on_expr_join(spec, tbl, alias, present)
    if hit is None:
        return (spec, *cti_parent_joins(tbl, alias, kind=anc_kind, present=present))
    anc, pk, qual = hit
    first = (
        JoinSpec(
            kind=spec.kind,
            target=_ancestor_source(anc, qual),
            predicate=spec.predicate,
            lint_warning=spec.lint_warning,
        )
        if spec.kind is JoinKind.INNER
        else _discriminated(spec, tbl, anc, qual)
    )
    own_q = alias or tbl.__pg_table__
    sub = JoinSpec(
        kind=anc_kind,
        target=TableSource(table=tbl, alias=alias),
        predicate=OnJoin(pairs=((qual, pk, own_q, pk),)),
    )
    return (first, sub, *cti_parent_joins(tbl, alias, kind=anc_kind, present=present | {qual}))


def lateral_cti_joins(
    spec: JoinSpec, target: AnyTable, present: frozenset[str]
) -> tuple[JoinSpec, ...]:
    """Re-join a lateral subtype's ancestors outside it, where its inherited columns are named."""
    tbl, alias = unwrap_table_alias(target)
    qual = alias or tbl.__pg_table__
    kind = JoinKind.INNER if spec.kind is JoinKind.INNER else JoinKind.LEFT
    joins = cti_parent_joins(tbl, qual, kind=kind)
    clash = [_qual(j) for j in joins if _qual(j) in present]
    if clash:
        raise QueryBuildError(
            f"{clash[0]!r} is already part of this query; asof_join/knn_join "
            f"{tbl.__name__!r} via Table.alias(...) so its parent rows join under their own name"
        )
    return joins


def _qual(j: JoinSpec) -> str:
    assert isinstance(j.target, TableSource)
    return j.target.alias or j.target.table.__pg_table__
