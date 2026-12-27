"""Per-table RLS, policy, primary key, and TypeTable seed diffing helpers."""

from pgdorm.migrate._catalog import (
    PolicySnapshot,
    TableSnapshot,
    canonicalize_sql_expr_for_hash,
)
from pgdorm.migrate._plan._op_base import PlanOp, _raise_schema_lint
from pgdorm.migrate._plan._ops_constraints import AddPrimaryKey
from pgdorm.migrate._plan._ops_constraints_misc import DropConstraint, RenameConstraint
from pgdorm.migrate._plan._ops_data import SyncTypeTable
from pgdorm.migrate._plan._ops_policy import CreatePolicy, DropPolicy
from pgdorm.migrate._plan._ops_rls import DisableRls, EnableRls, ForceRls
from pgdorm.migrate.enums import ConstraintKind, PolicyCmd


def _policy_sig(
    p: PolicySnapshot,
) -> tuple[bool, PolicyCmd, tuple[str, ...], str | None, str | None]:
    norm_roles = ("PUBLIC",) if "PUBLIC" in p.roles else tuple(sorted(p.roles))
    return (
        p.permissive,
        p.cmd,
        norm_roles,
        canonicalize_sql_expr_for_hash(p.using_sql),
        canonicalize_sql_expr_for_hash(p.with_check_sql),
    )


def _diff_rls_toggles(tref: str, cur: TableSnapshot, des: TableSnapshot) -> list[PlanOp]:
    if not cur.rls_enabled and des.rls_enabled:
        return [EnableRls(table=tref, force=des.rls_forced)]
    if cur.rls_enabled and not des.rls_enabled:
        return [DisableRls(table=tref, no_force=cur.rls_forced)]
    if cur.rls_enabled and des.rls_enabled and cur.rls_forced != des.rls_forced:
        return [ForceRls(table=tref, force=des.rls_forced)]
    return []


def _policy_changed(
    cp: PolicySnapshot,
    dp: PolicySnapshot,
    can_p: dict[str, PolicySnapshot],
) -> bool:
    csig = _policy_sig(cp)
    if csig == _policy_sig(dp):
        return False
    can = can_p.get(dp.name)
    return not (can is not None and csig == _policy_sig(can))


def _diff_rls_and_policies(
    tref: str,
    cur: TableSnapshot,
    des: TableSnapshot,
    canon_des: TableSnapshot | None,
) -> list[PlanOp]:
    ops = _diff_rls_toggles(tref, cur, des)
    can_p = {p.name: p for p in (canon_des.policies if canon_des else ())}
    cur_p = {p.name: p for p in cur.policies}
    des_p = {p.name: p for p in des.policies}
    for n, cp in cur_p.items():
        dp = des_p.get(n)
        if dp is None:
            ops.append(DropPolicy(table=tref, name=n))
        elif _policy_changed(cp, dp, can_p):
            ops.append(DropPolicy(table=tref, name=n))
            ops.append(CreatePolicy.from_snapshot(tref, dp))
    for n, dp in des_p.items():
        if n not in cur_p:
            ops.append(CreatePolicy.from_snapshot(tref, dp))
    return ops


def _diff_pk(
    tref: str, cur: TableSnapshot, des: TableSnapshot, preserved: set[str]
) -> list[PlanOp]:
    has_temp_pk = any(
        t.is_primary_key for t in (*cur.temporal_constraints, *des.temporal_constraints)
    )
    if has_temp_pk:
        return []
    ops: list[PlanOp] = []
    cur_pk_name = cur.primary_key_name or f"{cur.name}_pkey"
    des_pk_name = des.primary_key_name or f"{des.name}_pkey"
    if cur.primary_key_columns != des.primary_key_columns:
        if cur.primary_key_columns and cur_pk_name not in preserved:
            ops.append(
                DropConstraint(table=tref, name=cur_pk_name, constraint_kind=ConstraintKind.PK)
            )
        if des.primary_key_columns:
            ops.append(AddPrimaryKey(table=tref, name=des_pk_name, columns=des.primary_key_columns))
    elif (
        cur.primary_key_columns
        and cur.primary_key_name
        and des.primary_key_name
        and cur.primary_key_name != des.primary_key_name
    ):
        ops.append(
            RenameConstraint(
                table=tref, old_name=cur.primary_key_name, new_name=des.primary_key_name
            )
        )
    return ops


def _diff_type_seeds(tref: str, cur: TableSnapshot, des: TableSnapshot) -> list[PlanOp]:
    if cur.type_seeds == des.type_seeds:
        return []
    cur_map = dict(cur.type_seeds)
    des_map = dict(des.type_seeds)
    for k, old_code in cur_map.items():
        if k in des_map and des_map[k] != old_code:
            _raise_schema_lint(
                f"TypeTable '{tref}' seed (id={k!r}) is immutable: "
                f"cannot rename code {old_code!r} -> {des_map[k]!r}"
            )
    pk_col = next(
        (c for c in des.columns if c.primary_key), des.columns[0] if des.columns else None
    )
    if pk_col is None or not des.type_seeds:
        return []
    return [
        SyncTypeTable(
            table=tref,
            pk_column=pk_col.name,
            pk_pg_type=pk_col.pg_type,
            seeds=des.type_seeds,
            prune=bool(set(cur_map) - set(des_map)),
        )
    ]


def _diff_pk_and_seeds(tref: str, cur: TableSnapshot, des: TableSnapshot) -> list[PlanOp]:
    preserved = set(des.preserved_constraints)
    return [*_diff_pk(tref, cur, des, preserved), *_diff_type_seeds(tref, cur, des)]
