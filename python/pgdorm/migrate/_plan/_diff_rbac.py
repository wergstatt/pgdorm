"""Declarative RBAC role and grant diffing helpers."""

from pgdorm.migrate._catalog import (
    GrantSnapshot,
    MigrationHazard,
    PolicySnapshot,
    SchemaSnapshot,
    TableSnapshot,
    canonicalize_sql_expr_for_hash,
    expand_privileges,
)
from pgdorm.migrate._plan._diff_constraints import _same_as_live
from pgdorm.migrate._plan._op_base import PlanOp, _raise_schema_lint
from pgdorm.migrate._plan._ops_constraints import AddPrimaryKey
from pgdorm.migrate._plan._ops_constraints_misc import DropConstraint, RenameConstraint
from pgdorm.migrate._plan._ops_data import SyncTypeTable
from pgdorm.migrate._plan._ops_policy import (
    CreatePolicy,
    DisableRls,
    DropPolicy,
    EnableRls,
    ForceRls,
)
from pgdorm.migrate._plan._ops_rbac import (
    AlterDefaultPrivileges,
    CreateRole,
    GrantRole,
    GrantSchema,
    RevokeRole,
    RevokeSchema,
    UnmanageRole,
)
from pgdorm.migrate._plan._ops_rbac_grants import (
    GrantSchemaSequences,
    GrantTable,
    RevokeSchemaSequences,
    RevokeTable,
)
from pgdorm.migrate.enums import (
    ConstraintKind,
    DefaultPrivilegeObject,
    GrantTargetKind,
    HazardLevel,
    PolicyCmd,
    Privilege,
)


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


def _diff_rls_and_policies(
    tref: str,
    cur: TableSnapshot,
    des: TableSnapshot,
    canon_des: TableSnapshot | None,
) -> list[PlanOp]:
    ops = _diff_rls_toggles(tref, cur, des)
    same_policy = _same_as_live(_policy_sig, canon_des.policies if canon_des else ())
    cur_p = {p.name: p for p in cur.policies}
    des_p = {p.name: p for p in des.policies}
    for n, cp in cur_p.items():
        dp = des_p.get(n)
        if dp is None:
            ops.append(DropPolicy(table=tref, name=n))
        elif not same_policy(cp, dp):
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
    cur_map = dict(cur.type_seeds)
    des_map = dict(des.type_seeds)
    if cur_map == des_map:
        return []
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


type _GrantKey = tuple[str, GrantTargetKind, str, str | None, tuple[str, ...]]


def _merge_grants(
    grants: tuple[GrantSnapshot, ...],
) -> dict[_GrantKey, set[Privilege]]:
    merged: dict[_GrantKey, set[Privilege]] = {}
    for g in grants:
        key = (g.role, g.target_kind, g.schema, g.table, g.columns)
        merged.setdefault(key, set()).update(expand_privileges(g.target_kind, g.privileges))
    return merged


def _table_grant_ref(
    schema: str, table: str | None, *, default_schema: str, multi_schema: bool
) -> str:
    if not table:
        return schema
    qual = multi_schema or schema != default_schema
    return f"{schema}.{table}" if qual else table


def _grant_op(
    key: _GrantKey,
    privileges: tuple[Privilege, ...],
    *,
    revoke: bool,
    default_schema: str = "public",
    multi_schema: bool = False,
) -> PlanOp:
    role, kind, schema, table, columns = key
    if kind is GrantTargetKind.SCHEMA:
        cls_s = RevokeSchema if revoke else GrantSchema
        return cls_s(schema=schema, role=role, privileges=privileges)
    if kind is GrantTargetKind.TABLE:
        tref = _table_grant_ref(
            schema, table, default_schema=default_schema, multi_schema=multi_schema
        )
        cls_t = RevokeTable if revoke else GrantTable
        return cls_t(table=tref, role=role, privileges=privileges, columns=columns)
    if kind is GrantTargetKind.SEQUENCES:
        cls_q = RevokeSchemaSequences if revoke else GrantSchemaSequences
        return cls_q(schema=schema, role=role, privileges=privileges)
    obj = (
        DefaultPrivilegeObject.TABLES
        if kind is GrantTargetKind.DEFAULT_TABLES
        else DefaultPrivilegeObject.SEQUENCES
    )
    return AlterDefaultPrivileges(
        schema=schema, role=role, object_kind=obj, privileges=privileges, revoke=revoke
    )


def _diff_roles(cur: SchemaSnapshot, des: SchemaSnapshot) -> tuple[list[PlanOp], list[PlanOp]]:
    ops: list[PlanOp] = []
    unmanage_ops: list[PlanOp] = []
    cur_roles = {r.name: set(r.members) for r in cur.roles}
    des_roles = {r.name: set(r.members) for r in des.roles}
    for rname in sorted(des_roles):
        if rname not in cur_roles:
            ops.append(CreateRole(name=rname))
    for rname, des_members in sorted(des_roles.items()):
        cur_members = cur_roles.get(rname, set())
        ops.extend(GrantRole(role=rname, grantee=m) for m in sorted(des_members - cur_members))
        ops.extend(RevokeRole(role=rname, grantee=m) for m in sorted(cur_members - des_members))
    for rname in sorted(cur_roles):
        if rname not in des_roles:
            ops.extend(RevokeRole(role=rname, grantee=m) for m in sorted(cur_roles[rname]))
            unmanage_ops.append(UnmanageRole(name=rname))
    return ops, unmanage_ops


def _diff_roles_and_grants(
    cur: SchemaSnapshot,
    des: SchemaSnapshot,
    *,
    default_schema: str,
    multi_schema: bool,
    dropped_tables: frozenset[tuple[str, str]] = frozenset(),
) -> list[PlanOp]:
    ops, unmanage_ops = _diff_roles(cur, des)
    cur_g = _merge_grants(cur.grants)
    des_g = _merge_grants(des.grants)
    all_keys = sorted(
        set(cur_g) | set(des_g),
        key=lambda k: (k[2], k[1].value, k[3] or "", k[4], k[0]),
    )
    for key in all_keys:
        _, kind, sch, tbl, _ = key
        c_privs = cur_g.get(key, set())
        d_privs = des_g.get(key, set())
        to_grant = tuple(sorted(d_privs - c_privs, key=lambda p: p.value))
        to_revoke = tuple(sorted(c_privs - d_privs, key=lambda p: p.value))
        if to_grant:
            ops.append(
                _grant_op(
                    key,
                    to_grant,
                    revoke=False,
                    default_schema=default_schema,
                    multi_schema=multi_schema,
                )
            )
        is_dropped_tbl = (
            kind is GrantTargetKind.TABLE and tbl is not None and (sch, tbl) in dropped_tables
        )
        if to_revoke and not is_dropped_tbl:
            ops.append(
                _grant_op(
                    key,
                    to_revoke,
                    revoke=True,
                    default_schema=default_schema,
                    multi_schema=multi_schema,
                )
            )
    ops.extend(unmanage_ops)
    return ops


def full_role_revocation_hazards(
    cur: SchemaSnapshot,
    des: SchemaSnapshot,
) -> tuple[MigrationHazard, ...]:
    """Return BREAKING hazards for any managed role that loses all of its privileges."""
    cur_g = _merge_grants(cur.grants)
    des_g = _merge_grants(des.grants)
    cur_roles = {r.name for r in cur.roles}
    cur_priv_roles = {role for (role, *_), privs in cur_g.items() if privs}
    des_priv_roles = {role for (role, *_), privs in des_g.items() if privs}
    wiped = sorted((cur_roles & cur_priv_roles) - des_priv_roles)
    return tuple(
        MigrationHazard(
            level=HazardLevel.BREAKING,
            code="revoke_all_role_privileges",
            message=(
                f"Managed role '{role}' loses all privileges in this plan "
                "(all schema/table/sequence grants revoked)"
            ),
        )
        for role in wiped
    )
