"""Declarative RBAC role and grant diffing helpers."""

from pgdorm.migrate._catalog import (
    GrantSnapshot,
    PolicySnapshot,
    SchemaSnapshot,
    TableSnapshot,
    canonicalize_sql_expr_for_hash,
)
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
    CreateRole,
    GrantRole,
    GrantSchema,
    RevokeRole,
    RevokeSchema,
)
from pgdorm.migrate._plan._ops_rbac_grants import (
    AlterDefaultPrivileges,
    GrantSchemaSequences,
    GrantTable,
    RevokeSchemaSequences,
    RevokeTable,
)
from pgdorm.migrate.enums import (
    ConstraintKind,
    DefaultPrivilegeObject,
    GrantTargetKind,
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


_TABLE_ALL = frozenset(
    {
        Privilege.SELECT,
        Privilege.INSERT,
        Privilege.UPDATE,
        Privilege.DELETE,
        Privilege.TRUNCATE,
        Privilege.REFERENCES,
        Privilege.TRIGGER,
    }
)

_SEQ_ALL = frozenset({Privilege.USAGE, Privilege.SELECT, Privilege.UPDATE})

_SCHEMA_ALL = frozenset({Privilege.USAGE, Privilege.CREATE})


def _expand_priv_set(kind: GrantTargetKind, privs: tuple[Privilege, ...]) -> set[Privilege]:
    out: set[Privilege] = set()
    for p in privs:
        if p is not Privilege.ALL:
            out.add(p)
        elif kind in (GrantTargetKind.TABLE, GrantTargetKind.DEFAULT_TABLES):
            out.update(_TABLE_ALL)
        elif kind in (GrantTargetKind.SEQUENCES, GrantTargetKind.DEFAULT_SEQUENCES):
            out.update(_SEQ_ALL)
        else:
            out.update(_SCHEMA_ALL)
    return out


def _merge_grants(
    grants: tuple[GrantSnapshot, ...],
) -> dict[tuple[str, GrantTargetKind, str, str | None], set[Privilege]]:
    merged: dict[tuple[str, GrantTargetKind, str, str | None], set[Privilege]] = {}
    for g in grants:
        key = (g.role, g.target_kind, g.schema, g.table)
        merged.setdefault(key, set()).update(_expand_priv_set(g.target_kind, g.privileges))
    return merged


def _table_grant_ref(
    schema: str, table: str | None, *, default_schema: str, multi_schema: bool
) -> str:
    if not table:
        return schema
    qual = multi_schema or schema != default_schema
    return f"{schema}.{table}" if qual else table


def _grant_op(
    role: str,
    kind: GrantTargetKind,
    schema: str,
    table: str | None,
    privileges: tuple[Privilege, ...],
    *,
    revoke: bool,
    default_schema: str = "public",
    multi_schema: bool = False,
) -> PlanOp:
    if kind is GrantTargetKind.SCHEMA:
        cls_s = RevokeSchema if revoke else GrantSchema
        return cls_s(schema=schema, role=role, privileges=privileges)
    if kind is GrantTargetKind.TABLE:
        tref = _table_grant_ref(
            schema, table, default_schema=default_schema, multi_schema=multi_schema
        )
        cls_t = RevokeTable if revoke else GrantTable
        return cls_t(table=tref, role=role, privileges=privileges)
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


def _diff_roles(cur: SchemaSnapshot, des: SchemaSnapshot) -> list[PlanOp]:
    ops: list[PlanOp] = []
    cur_roles = {r.name: set(r.members) for r in cur.roles}
    des_roles = {r.name: set(r.members) for r in des.roles}
    for rname in sorted(des_roles):
        if rname not in cur_roles:
            ops.append(CreateRole(name=rname))
    for rname, des_members in sorted(des_roles.items()):
        cur_members = cur_roles.get(rname, set())
        ops.extend(GrantRole(role=rname, grantee=m) for m in sorted(des_members - cur_members))
        ops.extend(RevokeRole(role=rname, grantee=m) for m in sorted(cur_members - des_members))
    return ops


def _diff_roles_and_grants(
    cur: SchemaSnapshot,
    des: SchemaSnapshot,
    *,
    default_schema: str,
    multi_schema: bool,
    dropped_tables: frozenset[tuple[str, str]] = frozenset(),
) -> list[PlanOp]:
    ops = _diff_roles(cur, des)
    cur_g = _merge_grants(cur.grants)
    des_g = _merge_grants(des.grants)
    all_keys = sorted(
        set(cur_g) | set(des_g),
        key=lambda k: (k[2], k[1].value, k[3] or "", k[0]),
    )
    for role, kind, sch, tbl in all_keys:
        c_privs = cur_g.get((role, kind, sch, tbl), set())
        d_privs = des_g.get((role, kind, sch, tbl), set())
        to_grant = tuple(sorted(d_privs - c_privs, key=lambda p: p.value))
        to_revoke = tuple(sorted(c_privs - d_privs, key=lambda p: p.value))
        if to_grant:
            ops.append(
                _grant_op(
                    role,
                    kind,
                    sch,
                    tbl,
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
                    role,
                    kind,
                    sch,
                    tbl,
                    to_revoke,
                    revoke=True,
                    default_schema=default_schema,
                    multi_schema=multi_schema,
                )
            )
    return ops
