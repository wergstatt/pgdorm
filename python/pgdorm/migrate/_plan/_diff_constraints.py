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
    AlterConstraintEnforced,
    DropConstraint,
    MigrationOp,
    RenameConstraint,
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


def _rename_and_validate(
    tname: str,
    old_name: str,
    new_name: str,
    *,
    validated: bool,
    cur_enforced: bool = True,
    des_enforced: bool = True,
) -> list[MigrationOp]:
    ops: list[MigrationOp] = []
    if old_name != new_name:
        ops.append(RenameConstraint(table=tname, old_name=old_name, new_name=new_name))
    if cur_enforced != des_enforced:
        ops.append(AlterConstraintEnforced(table=tname, name=new_name, enforced=des_enforced))
    elif des_enforced and not validated:
        ops.append(ValidateConstraint(table=tname, name=new_name))
    return ops


def _diff_primary_key(
    tname: str, cur: TableSnapshot, des: TableSnapshot, preserved: frozenset[str]
) -> list[MigrationOp]:
    if any(tc.is_primary_key for tc in (*cur.temporal_constraints, *des.temporal_constraints)):
        return []
    cur_pk, des_pk = cur.pk_columns(), des.pk_columns()
    if cur_pk == des_pk:
        des_pk_name = des.primary_key_name or (auto_pk_ident(tname, des_pk) if des_pk else None)
        if cur_pk and cur.primary_key_name and des_pk_name and cur.primary_key_name != des_pk_name:
            return [
                RenameConstraint(table=tname, old_name=cur.primary_key_name, new_name=des_pk_name)
            ]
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
        if fk_sig in des_fk_by_sig:
            des_fk = des_fk_by_sig[fk_sig]
            ops.extend(
                _rename_and_validate(
                    tname,
                    fk.name,
                    des_fk.name,
                    validated=fk.validated,
                    cur_enforced=fk.enforced,
                    des_enforced=des_fk.enforced,
                )
            )
        elif fk.name not in preserved:
            ops.append(DropConstraint(table=tname, name=fk.name, constraint_kind=_CK.FK))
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
        if uq_sig in des_uq_by_sig:
            des_uq = des_uq_by_sig[uq_sig]
            if uq.name != des_uq.name:
                ops.append(RenameConstraint(table=tname, old_name=uq.name, new_name=des_uq.name))
        elif uq.name not in preserved:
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
        if _check_sig(cur_chk) not in (_check_sig(des_chk), _check_sig(cmp_chk)) or (
            cur_chk.enforced != des_chk.enforced
        ):
            ops.append(DropConstraint(table=tname, name=name, constraint_kind=_CK.CHECK))
            ops.append(AddCheck(table=tname, check=des_chk))
        elif des_chk.enforced and not cur_chk.validated:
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
    rem_des_by_sig: dict[str, CheckSnapshot] = {}
    for c in rem_des:
        rem_des_by_sig.setdefault(_check_sig(c), c)
        rem_des_by_sig.setdefault(_check_sig(canon_chk_by_name[c.name]), c)
    rem_cur_sigs = {_check_sig(c) for c in rem_cur}
    for chk in rem_cur:
        sig = _check_sig(chk)
        if sig in rem_des_by_sig:
            des_chk = rem_des_by_sig[sig]
            if chk.enforced != des_chk.enforced:
                ops.append(DropConstraint(table=tname, name=chk.name, constraint_kind=_CK.CHECK))
                ops.append(AddCheck(table=tname, check=des_chk))
            else:
                ops.extend(
                    _rename_and_validate(
                        tname,
                        chk.name,
                        des_chk.name,
                        validated=chk.validated,
                        cur_enforced=chk.enforced,
                        des_enforced=des_chk.enforced,
                    )
                )
        elif chk.name not in preserved:
            ops.append(DropConstraint(table=tname, name=chk.name, constraint_kind=_CK.CHECK))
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
        if tc_sig in des_tc_by_sig:
            des_tc = des_tc_by_sig[tc_sig]
            if tc.name != des_tc.name:
                ops.append(RenameConstraint(table=tname, old_name=tc.name, new_name=des_tc.name))
        elif tc.name not in preserved:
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
