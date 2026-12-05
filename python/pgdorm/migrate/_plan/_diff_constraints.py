from pgdorm.migrate._catalog import (
    CheckSnapshot,
    FkSnapshot,
    TableSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
    clamp_pg_ident,
    normalize_sql_expr,
)
from pgdorm.migrate._plan._ops import (
    AddCheck,
    AddForeignKey,
    AddPrimaryKey,
    AddTemporalConstraint,
    AddUnique,
    DropConstraint,
    MigrationOp,
    ValidateConstraint,
)
from pgdorm.migrate.enums import ConstraintKind as _CK
from pgdorm.model import auto_pk_ident

type _FkSig = tuple[tuple[str, ...], str, str, tuple[str, ...], str | None, bool, bool]


def _fk_sig(fk: FkSnapshot, default_schema: str) -> _FkSig:
    return (
        fk.columns,
        fk.ref_schema or default_schema,
        fk.ref_table,
        fk.ref_columns,
        (fk.on_delete or "").upper() or None,
        fk.deferrable,
        fk.initially_deferred,
    )


def _unique_sig(uq: UniqueSnapshot) -> tuple[tuple[str, ...], bool]:
    return (uq.columns, uq.nulls_not_distinct)


def _check_sig(chk: CheckSnapshot) -> str:
    return (normalize_sql_expr(chk.expr_sql) or chk.expr_sql).lower()


def _temporal_sig(tc: TemporalSnapshot) -> tuple[tuple[str, ...], str, bool]:
    return (tc.columns, tc.range_column, tc.is_primary_key)


def _diff_primary_key(
    tname: str, cur: TableSnapshot, des: TableSnapshot, preserved: frozenset[str]
) -> list[MigrationOp]:
    has_temporal_pk = any(tc.is_primary_key for tc in cur.temporal_constraints) or any(
        tc.is_primary_key for tc in des.temporal_constraints
    )
    if has_temporal_pk:
        return []
    cur_pk, des_pk = cur.pk_columns(), des.pk_columns()
    if cur_pk == des_pk:
        return []
    ops: list[MigrationOp] = []
    if cur_pk:
        pk_name = cur.primary_key_name or clamp_pg_ident(f"{tname}_pkey")
        if pk_name not in preserved:
            ops.append(DropConstraint(table=tname, name=pk_name, constraint_kind=_CK.PK))
    if des_pk:
        new_pk_name = des.primary_key_name or auto_pk_ident(tname, des_pk)
        ops.append(AddPrimaryKey(table=tname, name=new_pk_name, columns=des_pk))
    return ops


def _diff_foreign_keys(
    tname: str,
    cur: TableSnapshot,
    des: TableSnapshot,
    schema: str,
    preserved: frozenset[str],
) -> list[MigrationOp]:
    ops: list[MigrationOp] = []
    cur_fk_by_sig = {_fk_sig(f, schema): f for f in cur.foreign_keys}
    des_fk_by_sig = {_fk_sig(f, schema): f for f in des.foreign_keys}
    for fk_sig, fk in cur_fk_by_sig.items():
        if fk_sig not in des_fk_by_sig:
            if fk.name not in preserved:
                ops.append(DropConstraint(table=tname, name=fk.name, constraint_kind=_CK.FK))
        elif not fk.validated:
            ops.append(ValidateConstraint(table=tname, name=fk.name))
    for fk_sig, fk in des_fk_by_sig.items():
        if fk_sig not in cur_fk_by_sig:
            ops.append(AddForeignKey(table=tname, fk=fk))
    return ops


def _diff_uniques(
    tname: str,
    cur: TableSnapshot,
    des: TableSnapshot,
    preserved: frozenset[str],
    *,
    is_part: bool,
) -> list[MigrationOp]:
    ops: list[MigrationOp] = []
    cur_uq_by_sig = {_unique_sig(u): u for u in cur.unique_constraints}
    des_uq_by_sig = {_unique_sig(u): u for u in des.unique_constraints}
    for uq_sig, uq in cur_uq_by_sig.items():
        if uq_sig not in des_uq_by_sig and uq.name not in preserved:
            ops.append(DropConstraint(table=tname, name=uq.name, constraint_kind=_CK.UNIQUE))
    for uq_sig, uq in des_uq_by_sig.items():
        if uq_sig not in cur_uq_by_sig:
            ops.append(AddUnique(table=tname, unique=uq, transactional_only=is_part))
    return ops


def _diff_named_checks(
    tname: str,
    cur_chk_by_name: dict[str, CheckSnapshot],
    des_chk_by_name: dict[str, CheckSnapshot],
    canon_chk_by_name: dict[str, CheckSnapshot],
) -> tuple[list[MigrationOp], set[str], set[str]]:
    ops: list[MigrationOp] = []
    matched_cur: set[str] = set()
    matched_des: set[str] = set()
    for name, cur_chk in cur_chk_by_name.items():
        if name not in des_chk_by_name:
            continue
        des_chk = des_chk_by_name[name]
        cmp_chk = canon_chk_by_name[name]
        matched_cur.add(name)
        matched_des.add(name)
        if _check_sig(cur_chk) not in (_check_sig(des_chk), _check_sig(cmp_chk)):
            ops.append(DropConstraint(table=tname, name=name, constraint_kind=_CK.CHECK))
            ops.append(AddCheck(table=tname, check=des_chk))
        elif not cur_chk.validated:
            ops.append(ValidateConstraint(table=tname, name=name))
    return ops, matched_cur, matched_des


def _diff_checks(
    tname: str,
    cur: TableSnapshot,
    des: TableSnapshot,
    canon_des: TableSnapshot | None,
    preserved: frozenset[str],
) -> list[MigrationOp]:
    # Match CHECKs by name first so expression edits with a stable name (including STI
    # auto-generated `chk_<table>_<disc>_variants`) always emit DropConstraint + AddCheck.
    cur_chk_by_name = {c.name: c for c in cur.checks}
    des_chk_by_name = {c.name: c for c in des.checks}
    canon_chk_by_name = {c.name: c for c in (canon_des or des).checks}
    ops, matched_cur, matched_des = _diff_named_checks(
        tname, cur_chk_by_name, des_chk_by_name, canon_chk_by_name
    )
    rem_cur = [c for c in cur.checks if c.name not in matched_cur]
    rem_des = [c for c in des.checks if c.name not in matched_des]
    rem_des_sigs = {_check_sig(c) for c in rem_des} | {
        _check_sig(canon_chk_by_name[c.name]) for c in rem_des
    }
    rem_cur_sigs = {_check_sig(c) for c in rem_cur}
    for chk in rem_cur:
        if _check_sig(chk) not in rem_des_sigs:
            if chk.name not in preserved:
                ops.append(DropConstraint(table=tname, name=chk.name, constraint_kind=_CK.CHECK))
        elif not chk.validated:
            ops.append(ValidateConstraint(table=tname, name=chk.name))
    for chk in rem_des:
        if not ({_check_sig(chk), _check_sig(canon_chk_by_name[chk.name])} & rem_cur_sigs):
            ops.append(AddCheck(table=tname, check=chk))
    return ops


def _diff_temporals(
    tname: str, cur: TableSnapshot, des: TableSnapshot, preserved: frozenset[str]
) -> list[MigrationOp]:
    ops: list[MigrationOp] = []
    cur_tc_by_sig = {_temporal_sig(t): t for t in cur.temporal_constraints}
    des_tc_by_sig = {_temporal_sig(t): t for t in des.temporal_constraints}
    for tc_sig, tc in cur_tc_by_sig.items():
        if tc_sig not in des_tc_by_sig and tc.name not in preserved:
            ops.append(DropConstraint(table=tname, name=tc.name, constraint_kind=_CK.TEMPORAL))
    for tc_sig, tc in des_tc_by_sig.items():
        if tc_sig not in cur_tc_by_sig:
            ops.append(AddTemporalConstraint(table=tname, temporal=tc))
    return ops


def diff_table_constraints(
    tname: str,
    cur: TableSnapshot,
    des: TableSnapshot,
    *,
    schema: str,
    canon_des: TableSnapshot | None = None,
    is_part: bool = False,
) -> list[MigrationOp]:
    preserved = frozenset(des.preserved_constraints)
    return [
        *_diff_primary_key(tname, cur, des, preserved),
        *_diff_foreign_keys(tname, cur, des, schema, preserved),
        *_diff_uniques(tname, cur, des, preserved, is_part=is_part),
        *_diff_checks(tname, cur, des, canon_des, preserved),
        *_diff_temporals(tname, cur, des, preserved),
    ]
