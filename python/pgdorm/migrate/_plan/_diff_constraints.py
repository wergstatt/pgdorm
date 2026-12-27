"""Per-table constraint and index diffing helpers."""

from pgdorm.migrate._catalog import (
    CheckSnapshot,
    ExcludeSnapshot,
    FkSnapshot,
    IndexSnapshot,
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
    AlterConstraintEnforced,
    DropConstraint,
    RenameConstraint,
    ValidateConstraint,
)
from pgdorm.migrate._plan._ops_index import CreateIndex, DropIndex, RenameIndex
from pgdorm.migrate.enums import ConstraintKind, IndexOrder


def _fk_sig(
    fk: FkSnapshot, default_schema: str
) -> tuple[tuple[str, ...], str, str, tuple[str, ...], str | None, bool, bool, bool]:
    return (
        fk.columns,
        fk.ref_schema or default_schema,
        fk.ref_table,
        fk.ref_columns,
        normalize_on_delete(fk.on_delete),
        fk.deferrable,
        fk.initially_deferred,
        fk.period,
    )


def _fk_enforcement_ops(tref: str, name: str, c_fk: FkSnapshot, d_fk: FkSnapshot) -> list[PlanOp]:
    if c_fk.enforced != d_fk.enforced:
        return [AlterConstraintEnforced(table=tref, name=name, enforced=d_fk.enforced)]
    if not c_fk.validated and d_fk.validated and d_fk.enforced:
        return [ValidateConstraint(table=tref, name=name)]
    return []


def _match_renamed_fk(
    c_fk: FkSnapshot,
    des_fks: tuple[FkSnapshot, ...],
    matched_des: set[str],
    default_schema: str,
) -> FkSnapshot | None:
    csig = _fk_sig(c_fk, default_schema)
    return next(
        (
            d_fk
            for d_fk in des_fks
            if d_fk.name not in matched_des and _fk_sig(d_fk, default_schema) == csig
        ),
        None,
    )


def _diff_fks(
    tref: str,
    cur: TableSnapshot,
    des: TableSnapshot,
    default_schema: str,
) -> list[PlanOp]:
    ops: list[PlanOp] = []
    preserved = set(des.preserved_constraints)
    des_by_name = {fk.name: fk for fk in des.foreign_keys}
    matched_cur: set[str] = set()
    matched_des: set[str] = set()

    for c_fk in cur.foreign_keys:
        d_fk = des_by_name.get(c_fk.name)
        if d_fk is not None and _fk_sig(c_fk, default_schema) == _fk_sig(d_fk, default_schema):
            matched_cur.add(c_fk.name)
            matched_des.add(d_fk.name)
            ops.extend(_fk_enforcement_ops(tref, d_fk.name, c_fk, d_fk))

    for c_fk in cur.foreign_keys:
        if c_fk.name in matched_cur:
            continue
        renamed = _match_renamed_fk(c_fk, des.foreign_keys, matched_des, default_schema)
        if renamed is not None:
            matched_cur.add(c_fk.name)
            matched_des.add(renamed.name)
            ops.append(RenameConstraint(table=tref, old_name=c_fk.name, new_name=renamed.name))
            ops.extend(_fk_enforcement_ops(tref, renamed.name, c_fk, renamed))

    ops.extend(
        DropConstraint(table=tref, name=c_fk.name, constraint_kind=ConstraintKind.FK)
        for c_fk in cur.foreign_keys
        if c_fk.name not in matched_cur and c_fk.name not in preserved
    )
    ops.extend(
        AddForeignKey(table=tref, fk=d_fk)
        for d_fk in des.foreign_keys
        if d_fk.name not in matched_des
    )
    return ops


def _check_matches(
    c_ck: CheckSnapshot,
    d_ck: CheckSnapshot,
    can_by_name: dict[str, CheckSnapshot],
) -> bool:
    c_expr = canonicalize_sql_expr_for_hash(c_ck.expr_sql)
    if c_expr == canonicalize_sql_expr_for_hash(d_ck.expr_sql):
        return True
    can_ck = can_by_name.get(d_ck.name)
    return can_ck is not None and canonicalize_sql_expr_for_hash(can_ck.expr_sql) == c_expr


def _match_renamed_check(
    c_ck: CheckSnapshot,
    des_checks: tuple[CheckSnapshot, ...],
    matched_des: set[str],
    can_by_name: dict[str, CheckSnapshot],
) -> CheckSnapshot | None:
    return next(
        (
            d_ck
            for d_ck in des_checks
            if d_ck.name not in matched_des
            and c_ck.enforced == d_ck.enforced
            and _check_matches(c_ck, d_ck, can_by_name)
        ),
        None,
    )


def _validate_if_needed(
    ops: list[PlanOp], tref: str, c_ck: CheckSnapshot, d_ck: CheckSnapshot
) -> None:
    if not c_ck.validated and d_ck.validated and d_ck.enforced:
        ops.append(ValidateConstraint(table=tref, name=d_ck.name))


def _diff_checks(
    tref: str,
    cur: TableSnapshot,
    des: TableSnapshot,
    canon_des: TableSnapshot | None,
) -> list[PlanOp]:
    ops: list[PlanOp] = []
    preserved = set(des.preserved_constraints)
    can_by_name = {c.name: c for c in (canon_des.checks if canon_des else ())}
    des_by_name = {c.name: c for c in des.checks}
    matched_cur: set[str] = set()
    matched_des: set[str] = set()

    for c_ck in cur.checks:
        d_ck = des_by_name.get(c_ck.name)
        # PG 18 cannot ALTER CONSTRAINT ENFORCED on CHECK; mismatched enforced falls through
        if (
            d_ck is not None
            and c_ck.enforced == d_ck.enforced
            and _check_matches(c_ck, d_ck, can_by_name)
        ):
            matched_cur.add(c_ck.name)
            matched_des.add(d_ck.name)
            _validate_if_needed(ops, tref, c_ck, d_ck)

    for c_ck in cur.checks:
        if c_ck.name in matched_cur:
            continue
        renamed = _match_renamed_check(c_ck, des.checks, matched_des, can_by_name)
        if renamed is not None:
            matched_cur.add(c_ck.name)
            matched_des.add(renamed.name)
            ops.append(RenameConstraint(table=tref, old_name=c_ck.name, new_name=renamed.name))
            _validate_if_needed(ops, tref, c_ck, renamed)

    ops.extend(
        DropConstraint(table=tref, name=c_ck.name, constraint_kind=ConstraintKind.CHECK)
        for c_ck in cur.checks
        if c_ck.name not in matched_cur and c_ck.name not in preserved
    )
    ops.extend(
        AddCheck(table=tref, check=d_ck) for d_ck in des.checks if d_ck.name not in matched_des
    )
    return ops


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
    using = str(ix.using.value) if hasattr(ix.using, "value") else str(ix.using).lower()
    return (
        norm_cols,
        ix.unique,
        using,
        canonicalize_sql_expr_for_hash(ix.where_sql),
        ix.nulls_not_distinct,
        orders,
        opcs,
        norm_exprs if any(e is not None for e in norm_exprs) else (),
        ix.include,
        sp,
    )


def _index_matches(
    c_ix: IndexSnapshot,
    d_ix: IndexSnapshot,
    can_by_name: dict[str, IndexSnapshot],
    table_schema: str,
) -> bool:
    csig = _index_sig(c_ix, table_schema)
    if csig == _index_sig(d_ix, table_schema):
        return True
    can_ix = can_by_name.get(d_ix.name)
    return can_ix is not None and csig == _index_sig(can_ix, table_schema)


def _diff_indexes(
    tref: str,
    cur: TableSnapshot,
    des: TableSnapshot,
    canon_des: TableSnapshot | None,
    table_schema: str,
) -> list[PlanOp]:
    part = des.partition_by is not None
    can_by_name = {ix.name: ix for ix in (canon_des.indexes if canon_des else ())}
    ops: list[PlanOp] = [
        DropIndex(table=tref, name=ix.name, partitioned=part) for ix in cur.indexes if not ix.valid
    ]
    cur_valid = [ix for ix in cur.indexes if ix.valid]
    des_by_name = {ix.name: ix for ix in des.indexes}
    matched_cur: set[str] = set()
    matched_des: set[str] = set()

    for c_ix in cur_valid:
        d_ix = des_by_name.get(c_ix.name)
        if d_ix is not None and _index_matches(c_ix, d_ix, can_by_name, table_schema):
            matched_cur.add(c_ix.name)
            matched_des.add(d_ix.name)

    for c_ix in cur_valid:
        if c_ix.name in matched_cur:
            continue
        renamed = next(
            (
                d_ix
                for d_ix in des.indexes
                if d_ix.name not in matched_des
                and _index_matches(c_ix, d_ix, can_by_name, table_schema)
            ),
            None,
        )
        if renamed is not None:
            matched_cur.add(c_ix.name)
            matched_des.add(renamed.name)
            ops.append(RenameIndex(table=tref, old_name=c_ix.name, new_name=renamed.name))

    ops.extend(
        DropIndex(table=tref, name=c_ix.name, partitioned=part)
        for c_ix in cur_valid
        if c_ix.name not in matched_cur
    )
    ops.extend(
        CreateIndex(table=tref, index=d_ix, partitioned=part)
        for d_ix in des.indexes
        if d_ix.name not in matched_des
    )
    return ops


def _unique_sig(u: UniqueSnapshot) -> tuple[tuple[str, ...], bool]:
    return (u.columns, u.nulls_not_distinct)


def _diff_uniques(
    tref: str, cur: TableSnapshot, des: TableSnapshot, preserved: set[str]
) -> list[PlanOp]:
    ops: list[PlanOp] = []
    des_u = {u.name: u for u in des.unique_constraints}
    m_cu: set[str] = set()
    m_du: set[str] = set()
    for cu in cur.unique_constraints:
        du = des_u.get(cu.name)
        if du is not None and _unique_sig(cu) == _unique_sig(du):
            m_cu.add(cu.name)
            m_du.add(du.name)
    for cu in cur.unique_constraints:
        if cu.name in m_cu:
            continue
        hit = next(
            (
                du
                for du in des.unique_constraints
                if du.name not in m_du and _unique_sig(cu) == _unique_sig(du)
            ),
            None,
        )
        if hit is not None:
            m_cu.add(cu.name)
            m_du.add(hit.name)
            ops.append(RenameConstraint(table=tref, old_name=cu.name, new_name=hit.name))
    ops.extend(
        DropConstraint(table=tref, name=cu.name, constraint_kind=ConstraintKind.UNIQUE)
        for cu in cur.unique_constraints
        if cu.name not in m_cu and cu.name not in preserved
    )
    ops.extend(
        AddUnique(table=tref, unique=du, transactional_only=des.partition_by is not None)
        for du in des.unique_constraints
        if du.name not in m_du
    )
    return ops


def _temporal_sig(t: TemporalSnapshot) -> tuple[tuple[str, ...], str, bool]:
    return (t.columns, t.range_column, t.is_primary_key)


def _diff_temporals(
    tref: str, cur: TableSnapshot, des: TableSnapshot, preserved: set[str]
) -> list[PlanOp]:
    ops: list[PlanOp] = []
    des_t = {t.name: t for t in des.temporal_constraints}
    m_ct: set[str] = set()
    m_dt: set[str] = set()
    for ct in cur.temporal_constraints:
        dt = des_t.get(ct.name)
        if dt is not None and _temporal_sig(ct) == _temporal_sig(dt):
            m_ct.add(ct.name)
            m_dt.add(dt.name)
    for ct in cur.temporal_constraints:
        if ct.name in m_ct:
            continue
        hit = next(
            (
                dt
                for dt in des.temporal_constraints
                if dt.name not in m_dt and _temporal_sig(ct) == _temporal_sig(dt)
            ),
            None,
        )
        if hit is not None:
            m_ct.add(ct.name)
            m_dt.add(hit.name)
            ops.append(RenameConstraint(table=tref, old_name=ct.name, new_name=hit.name))
    ops.extend(
        DropConstraint(table=tref, name=ct.name, constraint_kind=ConstraintKind.TEMPORAL)
        for ct in cur.temporal_constraints
        if ct.name not in m_ct and ct.name not in preserved
    )
    ops.extend(
        AddTemporalConstraint(table=tref, temporal=dt)
        for dt in des.temporal_constraints
        if dt.name not in m_dt
    )
    return ops


def _exclude_sig(ex: ExcludeSnapshot) -> tuple[str, tuple[tuple[str, str], ...], str | None]:
    using = str(ex.using.value) if hasattr(ex.using, "value") else str(ex.using).lower()
    return (using, ex.elements, canonicalize_sql_expr_for_hash(ex.where_sql))


def _exclude_matches(
    ce: ExcludeSnapshot,
    de: ExcludeSnapshot,
    can_by_name: dict[str, ExcludeSnapshot],
) -> bool:
    csig = _exclude_sig(ce)
    if csig == _exclude_sig(de):
        return True
    can_e = can_by_name.get(de.name)
    return can_e is not None and csig == _exclude_sig(can_e)


def _diff_excludes(
    tref: str,
    cur: TableSnapshot,
    des: TableSnapshot,
    preserved: set[str],
    canon_des: TableSnapshot | None = None,
) -> list[PlanOp]:
    ops: list[PlanOp] = []
    can_by_name = {e.name: e for e in (canon_des.excludes if canon_des else ())}
    des_e = {e.name: e for e in des.excludes}
    m_ce: set[str] = set()
    m_de: set[str] = set()
    for ce in cur.excludes:
        de = des_e.get(ce.name)
        if de is not None and _exclude_matches(ce, de, can_by_name):
            m_ce.add(ce.name)
            m_de.add(de.name)
    for ce in cur.excludes:
        if ce.name in m_ce:
            continue
        hit = next(
            (
                de
                for de in des.excludes
                if de.name not in m_de and _exclude_matches(ce, de, can_by_name)
            ),
            None,
        )
        if hit is not None:
            m_ce.add(ce.name)
            m_de.add(hit.name)
            ops.append(RenameConstraint(table=tref, old_name=ce.name, new_name=hit.name))
    ops.extend(
        DropConstraint(table=tref, name=ce.name, constraint_kind=ConstraintKind.EXCLUDE)
        for ce in cur.excludes
        if ce.name not in m_ce and ce.name not in preserved
    )
    ops.extend(AddExclude(table=tref, exclude=de) for de in des.excludes if de.name not in m_de)
    return ops


def _diff_uniques_temporals_excludes(
    tref: str,
    cur: TableSnapshot,
    des: TableSnapshot,
    canon_des: TableSnapshot | None = None,
) -> list[PlanOp]:
    preserved = set(des.preserved_constraints)
    return [
        *_diff_uniques(tref, cur, des, preserved),
        *_diff_temporals(tref, cur, des, preserved),
        *_diff_excludes(tref, cur, des, preserved, canon_des),
    ]
