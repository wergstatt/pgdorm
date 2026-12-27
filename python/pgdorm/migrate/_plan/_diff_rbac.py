"""Declarative RBAC role and grant diffing helpers."""

from pgdorm.migrate._catalog import GrantSnapshot, SchemaSnapshot
from pgdorm.migrate._plan._op_base import PlanOp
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
from pgdorm.migrate.enums import DefaultPrivilegeObject, GrantTargetKind, Privilege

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
