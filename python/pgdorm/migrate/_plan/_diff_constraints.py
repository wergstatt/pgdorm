"""Per-table constraint and index diffing helpers."""

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass

from pgdorm.migrate._catalog import (
    CheckSnapshot,
    ExcludeSnapshot,
    FkSnapshot,
    IndexSnapshot,
    NamedProto,
    TableSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
    canonicalize_sql_expr_for_hash,
    normalize_on_delete,
    normalize_opclass,
    normalize_storage_param_value,
)
from pgdorm.migrate._plan._op_base import PlanOp
from pgdorm.migrate._plan._ops_con_check import AddCheck, AddExclude, AddTemporalConstraint
from pgdorm.migrate._plan._ops_constraints import AddForeignKey, AddUnique
from pgdorm.migrate._plan._ops_constraints_misc import (
    AlterConstraintDeferrable,
    AlterConstraintEnforced,
    DropConstraint,
    RenameConstraint,
    ValidateConstraint,
)
from pgdorm.migrate._plan._ops_index import CreateIndex, DropIndex, RenameIndex
from pgdorm.migrate.enums import ConstraintKind, IndexOrder


def _no_adjust(_cur: object, _des: object) -> list[PlanOp]:
    return []


@dataclass(frozen=True, kw_only=True, slots=True)
class _Kind[S: NamedProto]:
    same: Callable[[S, S], bool]
    rename: Callable[[str, str], PlanOp]
    drop: Callable[[S], PlanOp]
    add: Callable[[S], PlanOp]
    adjust: Callable[[S, S], list[PlanOp]] = _no_adjust


def _diff_named[S: NamedProto](
    cur: Sequence[S],
    des: Sequence[S],
    kind: _Kind[S],
    *,
    keep: Collection[str] = (),
) -> list[PlanOp]:
    des_by_name = {d.name: d for d in des}
    ops: list[PlanOp] = []
    taken: set[str] = set()
    unmatched: list[S] = []
    for c in cur:
        d = des_by_name.get(c.name)
        if d is None or not kind.same(c, d):
            unmatched.append(c)
            continue
        taken.add(d.name)
        ops.extend(kind.adjust(c, d))
    dropped: list[S] = []
    for c in unmatched:
        d = next((x for x in des if x.name not in taken and kind.same(c, x)), None)
        if d is None:
            dropped.append(c)
            continue
        taken.add(d.name)
        ops.append(kind.rename(c.name, d.name))
        ops.extend(kind.adjust(c, d))
    ops.extend(kind.drop(c) for c in dropped if c.name not in keep)
    ops.extend(kind.add(d) for d in des if d.name not in taken)
    return ops


def _same_as_live[S: NamedProto](
    sig: Callable[[S], object],
    canonical: Sequence[S],
) -> Callable[[S, S], bool]:
    can_by_name = {x.name: x for x in canonical}

    def _same(c: S, d: S) -> bool:
        csig = sig(c)
        if csig == sig(d):
            return True
        can = can_by_name.get(d.name)
        return can is not None and csig == sig(can)

    return _same


def _constraint_kind[S: NamedProto](
    tref: str,
    ck_kind: ConstraintKind,
    *,
    same: Callable[[S, S], bool],
    add: Callable[[S], PlanOp],
    adjust: Callable[[S, S], list[PlanOp]] = _no_adjust,
) -> _Kind[S]:
    return _Kind(
        same=same,
        rename=lambda old, new: RenameConstraint(table=tref, old_name=old, new_name=new),
        drop=lambda c: DropConstraint(table=tref, name=c.name, constraint_kind=ck_kind),
        add=add,
        adjust=adjust,
    )


def _fk_sig(
    fk: FkSnapshot, default_schema: str
) -> tuple[tuple[str, ...], str, str, tuple[str, ...], str | None, bool]:
    return (
        fk.columns,
        fk.ref_schema or default_schema,
        fk.ref_table,
        fk.ref_columns,
        normalize_on_delete(fk.on_delete),
        fk.period,
    )


def _fk_adjust(tref: str, c_fk: FkSnapshot, d_fk: FkSnapshot) -> list[PlanOp]:
    ops: list[PlanOp] = []
    if c_fk.deferrable != d_fk.deferrable or c_fk.initially_deferred != d_fk.initially_deferred:
        ops.append(
            AlterConstraintDeferrable(
                table=tref,
                name=d_fk.name,
                deferrable=d_fk.deferrable,
                initially_deferred=d_fk.initially_deferred,
            )
        )
    if c_fk.enforced != d_fk.enforced:
        ops.append(AlterConstraintEnforced(table=tref, name=d_fk.name, enforced=d_fk.enforced))
    elif not c_fk.validated and d_fk.validated and d_fk.enforced:
        ops.append(ValidateConstraint(table=tref, name=d_fk.name))
    return ops


def _diff_fks(
    tref: str,
    cur: TableSnapshot,
    des: TableSnapshot,
    default_schema: str,
) -> list[PlanOp]:
    kind = _constraint_kind(
        tref,
        ConstraintKind.FK,
        same=lambda c, d: _fk_sig(c, default_schema) == _fk_sig(d, default_schema),
        add=lambda d: AddForeignKey(table=tref, fk=d),
        adjust=lambda c, d: _fk_adjust(tref, c, d),
    )
    return _diff_named(cur.foreign_keys, des.foreign_keys, kind, keep=des.preserved_constraints)


def _check_adjust(tref: str, c_ck: CheckSnapshot, d_ck: CheckSnapshot) -> list[PlanOp]:
    if not c_ck.validated and d_ck.validated and d_ck.enforced:
        return [ValidateConstraint(table=tref, name=d_ck.name)]
    return []


def _diff_checks(
    tref: str,
    cur: TableSnapshot,
    des: TableSnapshot,
    canon_des: TableSnapshot | None,
) -> list[PlanOp]:
    same_expr = _same_as_live(
        lambda ck: canonicalize_sql_expr_for_hash(ck.expr_sql),
        canon_des.checks if canon_des else (),
    )
    # PG 18 cannot ALTER CONSTRAINT ENFORCED on CHECK; mismatched enforced falls through
    kind = _constraint_kind(
        tref,
        ConstraintKind.CHECK,
        same=lambda c, d: c.enforced == d.enforced and same_expr(c, d),
        add=lambda d: AddCheck(table=tref, check=d),
        adjust=lambda c, d: _check_adjust(tref, c, d),
    )
    return _diff_named(cur.checks, des.checks, kind, keep=des.preserved_constraints)


def _index_sig(ix: IndexSnapshot, table_schema: str) -> tuple[object, ...]:
    raw_exprs = ix.exprs or (None,) * len(ix.columns)
    norm_exprs = tuple(canonicalize_sql_expr_for_hash(e) for e in raw_exprs)
    norm_cols = tuple(
        f"__expr_{i}__" if norm_exprs[i] is not None else c for i, c in enumerate(ix.columns)
    )
    orders = tuple(o.value for o in ix.column_orders)
    if all(o == IndexOrder.ASC.value for o in orders):
        orders = ()
    opcs = tuple(normalize_opclass(o, table_schema=table_schema) for o in ix.opclasses)
    if all(o is None for o in opcs):
        opcs = ()
    sp = tuple((k.lower(), normalize_storage_param_value(v)) for k, v in sorted(ix.storage_params))
    return (
        norm_cols,
        ix.unique,
        ix.using.lower(),
        canonicalize_sql_expr_for_hash(ix.where_sql),
        ix.nulls_not_distinct,
        orders,
        opcs,
        norm_exprs if any(e is not None for e in norm_exprs) else (),
        ix.include,
        sp,
    )


def _diff_indexes(
    tref: str,
    cur: TableSnapshot,
    des: TableSnapshot,
    canon_des: TableSnapshot | None,
    table_schema: str,
) -> list[PlanOp]:
    part = des.partition_by is not None
    invalid_drops: list[PlanOp] = [
        DropIndex(table=tref, name=ix.name, partitioned=part) for ix in cur.indexes if not ix.valid
    ]
    kind = _Kind(
        same=_same_as_live(
            lambda ix: _index_sig(ix, table_schema),
            canon_des.indexes if canon_des else (),
        ),
        rename=lambda old, new: RenameIndex(table=tref, old_name=old, new_name=new),
        drop=lambda c: DropIndex(table=tref, name=c.name, partitioned=part),
        add=lambda d: CreateIndex(table=tref, index=d, partitioned=part),
    )
    cur_valid = [ix for ix in cur.indexes if ix.valid]
    return [*invalid_drops, *_diff_named(cur_valid, des.indexes, kind)]


def _unique_sig(u: UniqueSnapshot) -> tuple[tuple[str, ...], bool]:
    return (u.columns, u.nulls_not_distinct)


def _temporal_sig(t: TemporalSnapshot) -> tuple[tuple[str, ...], str, bool]:
    return (t.columns, t.range_column, t.is_primary_key)


def _exclude_sig(ex: ExcludeSnapshot) -> tuple[str, tuple[tuple[str, str], ...], str | None]:
    return (ex.using.lower(), ex.elements, canonicalize_sql_expr_for_hash(ex.where_sql))


def _diff_uniques_temporals_excludes(
    tref: str,
    cur: TableSnapshot,
    des: TableSnapshot,
    canon_des: TableSnapshot | None = None,
) -> list[PlanOp]:
    keep = des.preserved_constraints
    part = des.partition_by is not None
    unique_kind = _constraint_kind(
        tref,
        ConstraintKind.UNIQUE,
        same=lambda c, d: _unique_sig(c) == _unique_sig(d),
        add=lambda d: AddUnique(table=tref, unique=d, transactional_only=part),
    )
    temporal_kind = _constraint_kind(
        tref,
        ConstraintKind.TEMPORAL,
        same=lambda c, d: _temporal_sig(c) == _temporal_sig(d),
        add=lambda d: AddTemporalConstraint(table=tref, temporal=d),
    )
    exclude_kind = _constraint_kind(
        tref,
        ConstraintKind.EXCLUDE,
        same=_same_as_live(_exclude_sig, canon_des.excludes if canon_des else ()),
        add=lambda d: AddExclude(table=tref, exclude=d),
    )
    return [
        *_diff_named(cur.unique_constraints, des.unique_constraints, unique_kind, keep=keep),
        *_diff_named(cur.temporal_constraints, des.temporal_constraints, temporal_kind, keep=keep),
        *_diff_named(cur.excludes, des.excludes, exclude_kind, keep=keep),
    ]
