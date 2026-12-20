"""External FK, policy, role, and grant introspection helpers for `pg_catalog`."""

from collections import defaultdict
from collections.abc import Mapping, Sequence

from pgdorm.enums import JoinKind, PolicyCmd, Privilege
from pgdorm.migrate._catalog._ext_filter import IntrospectedRel
from pgdorm.migrate._catalog._models_objects import GrantSnapshot, PolicySnapshot, RoleSnapshot
from pgdorm.migrate._catalog._pg_catalog import (
    PgAttribute,
    PgClass,
    PgDefaultAcl,
    PgNamespace,
    PgRoles,
)
from pgdorm.migrate._catalog._pooler import as_int, as_int_list, catalog_pipeline
from pgdorm.migrate._catalog._sql_norm import normalize_sql_expr
from pgdorm.migrate.enums import GrantTargetKind
from pgdorm.query import ResultRow, cast, func, select
from pgdorm.runtime import Pool, Transaction

_FALSE = False
_POLCMD_LABELS = frozendict(
    {
        "*": PolicyCmd.ALL,
        "r": PolicyCmd.SELECT,
        "a": PolicyCmd.INSERT,
        "w": PolicyCmd.UPDATE,
        "d": PolicyCmd.DELETE,
    }
)
_SCHEMA_PRIV_NAMES: tuple[Privilege, ...] = (Privilege.USAGE, Privilege.CREATE)
_TABLE_PRIV_NAMES: tuple[Privilege, ...] = (
    Privilege.SELECT,
    Privilege.INSERT,
    Privilege.UPDATE,
    Privilege.DELETE,
    Privilege.TRUNCATE,
    Privilege.REFERENCES,
    Privilege.TRIGGER,
)
_SEQ_PRIV_NAMES: tuple[Privilege, ...] = (Privilege.USAGE, Privilege.SELECT, Privilege.UPDATE)
_TABLE_ACL_MAP = frozendict(
    {
        "r": Privilege.SELECT,
        "a": Privilege.INSERT,
        "w": Privilege.UPDATE,
        "d": Privilege.DELETE,
        "D": Privilege.TRUNCATE,
        "x": Privilege.REFERENCES,
        "t": Privilege.TRIGGER,
    }
)
_SEQ_ACL_MAP = frozendict({"U": Privilege.USAGE, "r": Privilege.SELECT, "w": Privilege.UPDATE})


async def _resolve_external_fk_targets(
    conn: Pool | Transaction,
    con_rows: Sequence[ResultRow],
    rel_name_by_oid: dict[int, tuple[str, str]],
    attname_by_rel: dict[int, dict[int, str]],
) -> None:
    fk_refs = {as_int(row[5]) for row in con_rows if row[2] == "f"}
    ext_ref_oids = sorted(o for o in fk_refs if o > 0 and o not in rel_name_by_oid)
    if not ext_ref_oids:
        return
    async with conn.pipeline() as ext_pipe:
        h_ext_rels = ext_pipe.add(
            select(PgClass)
            .columns(PgClass.oid, PgNamespace.nspname, PgClass.relname)
            .join(PgNamespace)
            .where(PgClass.oid.in_any(ext_ref_oids))
        )
        h_ext_attrs = ext_pipe.add(
            select(PgAttribute)
            .columns(PgAttribute.attrelid, PgAttribute.attnum, PgAttribute.attname)
            .where(
                PgAttribute.attrelid.in_any(ext_ref_oids)
                & (PgAttribute.attnum > 0)
                & (PgAttribute.attisdropped == _FALSE)
            )
        )
    for oid_val, nsp, rname in h_ext_rels.all():
        rel_name_by_oid[oid_val] = (nsp, rname)
    for ext_relid, ext_attnum, ext_attname in h_ext_attrs.all():
        attname_by_rel[ext_relid][ext_attnum] = ext_attname


async def _resolve_policy_roles(
    conn: Pool | Transaction, rows: Sequence[ResultRow]
) -> dict[int, str]:
    role_oids = sorted({oid for row in rows for oid in as_int_list(row[6]) if oid > 0})
    if not role_oids:
        return {}
    role_rows = await conn.all(
        select(PgRoles).columns(PgRoles.oid, PgRoles.rolname).where(PgRoles.oid.in_any(role_oids))
    )
    return {as_int(r[0]): str(r[1]) for r in role_rows}


def _collect_policies(
    rows: Sequence[ResultRow], role_names: Mapping[int, str]
) -> dict[int, tuple[PolicySnapshot, ...]]:
    policies_raw: dict[int, list[PolicySnapshot]] = defaultdict(list)
    for relid_r, polname_r, polcmd_r, perm_r, qual_r, wc_r, roles_r in rows:
        oids = as_int_list(roles_r)
        raw_roles = tuple("PUBLIC" if oid == 0 else role_names.get(oid, str(oid)) for oid in oids)
        roles = tuple(sorted(set(raw_roles))) if raw_roles else ("PUBLIC",)
        polcmd_str = str(polcmd_r)
        cmd = _POLCMD_LABELS.get(polcmd_str)
        if cmd is None:  # pragma: no cover - PG pg_policy.polcmd is always *, r, a, w, or d
            cmd = PolicyCmd(polcmd_str.upper())
        policies_raw[as_int(relid_r)].append(
            PolicySnapshot(
                name=str(polname_r),
                permissive=bool(perm_r),
                cmd=cmd,
                roles=roles,
                using_sql=normalize_sql_expr(str(qual_r)) if qual_r is not None else None,
                with_check_sql=normalize_sql_expr(str(wc_r)) if wc_r is not None else None,
            )
        )
    return {k: tuple(sorted(v, key=lambda p: p.name)) for k, v in policies_raw.items()}


def _find_acl_eq_quoted(entry: str) -> int:  # pragma: no cover - out-of-band quoted PG role name
    in_quote = False
    for i, ch in enumerate(entry):
        if ch == '"':
            in_quote = not in_quote
        elif ch == "=" and not in_quote:
            return i
    return -1


def _parse_acl_entry(
    entry: str, priv_map: Mapping[str, Privilege]
) -> tuple[str, set[Privilege]] | None:
    eq_pos = _find_acl_eq_quoted(entry) if '"' in entry else entry.find("=")
    if eq_pos < 0:  # pragma: no cover - pg_default_acl aclitem::text always contains '='
        return None
    raw_grantee = entry[:eq_pos]
    if (
        len(raw_grantee) >= 2 and raw_grantee[0] == '"' and raw_grantee[-1] == '"'
    ):  # pragma: no cover - out-of-band quoted PG role name
        grantee = raw_grantee[1:-1].replace('""', '"')
    else:
        grantee = raw_grantee or "PUBLIC"
    rest = entry[eq_pos + 1 :]
    slash_pos = rest.find("/")
    codes = rest[:slash_pos] if slash_pos >= 0 else rest
    privs = {priv_map[ch] for ch in codes if ch in priv_map}
    return (grantee, privs) if privs else None


def _decode_acl_for_roles(
    acl_items: Sequence[str],
    priv_map: Mapping[str, Privilege],
    allowed_roles: frozenset[str],
) -> dict[str, set[Privilege]]:
    by_role: dict[str, set[Privilege]] = defaultdict(set)
    for entry in acl_items:
        parsed = _parse_acl_entry(entry, priv_map)
        if parsed is not None and parsed[0] in allowed_roles:
            by_role[parsed[0]].update(parsed[1])
    return by_role


def _as_acl_list(raw: object) -> tuple[str, ...]:
    items = raw or ()
    if isinstance(items, Sequence) and not isinstance(items, (str, bytes)):
        return tuple(str(x) for x in items)
    return ()  # pragma: no cover - pg_default_acl.defaclacl::text[] always hydrates as list[str]


def _collect_schema_priv_rows(
    rows: Sequence[ResultRow],
    merged: dict[tuple[str, GrantTargetKind, str, str | None], set[Privilege]],
) -> None:
    for row in rows:
        role, sch = str(row[0]), str(row[1])
        privs = {p for p, flag in zip(_SCHEMA_PRIV_NAMES, row[2:], strict=True) if bool(flag)}
        if privs:
            merged[(role, GrantTargetKind.SCHEMA, sch, None)].update(privs)


def _collect_table_priv_rows(
    rows: Sequence[ResultRow],
    merged: dict[tuple[str, GrantTargetKind, str, str | None], set[Privilege]],
) -> None:
    for row in rows:
        role, sch, tbl = str(row[0]), str(row[1]), str(row[2])
        privs = {p for p, flag in zip(_TABLE_PRIV_NAMES, row[3:], strict=True) if bool(flag)}
        if privs:
            merged[(role, GrantTargetKind.TABLE, sch, tbl)].update(privs)


def _collect_sequence_priv_rows(
    rows: Sequence[ResultRow],
    allowed_roles: frozenset[str],
    merged: dict[tuple[str, GrantTargetKind, str, str | None], set[Privilege]],
) -> None:
    by_schema_seq: dict[str, dict[str, dict[str, set[Privilege]]]] = defaultdict(
        lambda: defaultdict(dict)
    )
    for row in rows:
        role, sch, seq_name = str(row[0]), str(row[1]), str(row[2])
        privs = {p for p, flag in zip(_SEQ_PRIV_NAMES, row[3:], strict=True) if bool(flag)}
        by_schema_seq[sch][seq_name][role] = privs
    for sch, seq_map in by_schema_seq.items():
        seq_dicts = list(seq_map.values())
        for role in allowed_roles:
            common = set.intersection(*(d.get(role, set()) for d in seq_dicts))
            if common:
                merged[(role, GrantTargetKind.SEQUENCES, sch, None)].update(common)


def _collect_default_acl_grants(
    def_rows: Sequence[ResultRow],
    allowed_roles: frozenset[str],
    merged: dict[tuple[str, GrantTargetKind, str, str | None], set[Privilege]],
) -> None:
    for nsp_r, objtype_r, raw_acl in def_rows:
        objtype = str(objtype_r)
        if objtype == "r":
            kind, pmap = GrantTargetKind.DEFAULT_TABLES, _TABLE_ACL_MAP
        elif objtype == "S":
            kind, pmap = GrantTargetKind.DEFAULT_SEQUENCES, _SEQ_ACL_MAP
        else:  # pragma: no cover - non-table/sequence pg_default_acl entries (e.g. functions)
            continue
        decoded = _decode_acl_for_roles(_as_acl_list(raw_acl), pmap, allowed_roles)
        for role, privs in decoded.items():
            merged[(role, kind, str(nsp_r), None)].update(privs)


async def _introspect_roles_and_grants(
    conn: Pool | Transaction,
    *,
    existing_schemas: Sequence[str],
    target_rels: Sequence[IntrospectedRel],
    tracked_roles: frozenset[str],
) -> tuple[tuple[RoleSnapshot, ...], tuple[GrantSnapshot, ...]]:
    if not tracked_roles:
        return (), ()
    role_list = sorted(tracked_roles)
    schema_list = list(existing_schemas)
    table_oids = [r.oid for r in target_rels]
    async with catalog_pipeline(conn) as pipe:
        h_roles = pipe.add(
            select(PgRoles)
            .columns(PgRoles.rolname)
            .where(PgRoles.rolname.in_any(role_list))
            .order_by(PgRoles.rolname.asc())
        )
        h_ns_privs = (
            pipe.add(
                select(PgRoles)
                .join(PgNamespace, kind=JoinKind.CROSS)
                .columns(
                    PgRoles.rolname,
                    PgNamespace.nspname,
                    *(
                        func(
                            "pg_catalog.has_schema_privilege",
                            PgRoles.oid,
                            PgNamespace.oid,
                            priv,
                        )
                        for priv in _SCHEMA_PRIV_NAMES
                    ),
                )
                .where(PgRoles.rolname.in_any(role_list) & PgNamespace.nspname.in_any(schema_list))
                .allow_seq_scan(
                    reason="catalog privilege check for declared roles on managed schemas"
                )
            )
            if schema_list
            else None
        )
        h_tbl_privs = (
            pipe.add(
                select(PgRoles)
                .join(PgClass, kind=JoinKind.CROSS)
                .join(PgNamespace)
                .columns(
                    PgRoles.rolname,
                    PgNamespace.nspname,
                    PgClass.relname,
                    *(
                        func(
                            "pg_catalog.has_table_privilege",
                            PgRoles.oid,
                            PgClass.oid,
                            priv,
                        )
                        for priv in _TABLE_PRIV_NAMES
                    ),
                )
                .where(PgRoles.rolname.in_any(role_list) & PgClass.oid.in_any(table_oids))
                .allow_seq_scan(
                    reason="catalog privilege check for declared roles on managed tables"
                )
            )
            if table_oids
            else None
        )
        h_seq_privs = (
            pipe.add(
                select(PgRoles)
                .join(PgClass, kind=JoinKind.CROSS)
                .join(PgNamespace)
                .columns(
                    PgRoles.rolname,
                    PgNamespace.nspname,
                    PgClass.relname,
                    *(
                        func(
                            "pg_catalog.has_sequence_privilege",
                            PgRoles.oid,
                            PgClass.oid,
                            priv,
                        )
                        for priv in _SEQ_PRIV_NAMES
                    ),
                )
                .where(
                    PgRoles.rolname.in_any(role_list)
                    & PgNamespace.nspname.in_any(schema_list)
                    & (PgClass.relkind == "S")
                )
                .allow_seq_scan(
                    reason="catalog privilege check for declared roles on managed sequences"
                )
            )
            if schema_list
            else None
        )
        h_defs = (
            pipe.add(
                select(PgDefaultAcl)
                .columns(
                    PgNamespace.nspname,
                    PgDefaultAcl.defaclobjtype,
                    cast(PgDefaultAcl.defaclacl, "text[]"),
                )
                .join(PgNamespace)
                .where(PgNamespace.nspname.in_any(schema_list))
            )
            if schema_list
            else None
        )
    existing_role_names = tuple(str(r[0]) for r in h_roles.all())
    if not existing_role_names:
        return (), ()
    allowed = frozenset(existing_role_names)
    merged: dict[tuple[str, GrantTargetKind, str, str | None], set[Privilege]] = defaultdict(set)
    if h_ns_privs is not None:
        _collect_schema_priv_rows(h_ns_privs.all(), merged)
    if h_tbl_privs is not None:
        _collect_table_priv_rows(h_tbl_privs.all(), merged)
    if h_seq_privs is not None:
        _collect_sequence_priv_rows(h_seq_privs.all(), allowed, merged)
    if h_defs is not None:
        _collect_default_acl_grants(h_defs.all(), allowed, merged)
    role_snaps = tuple(RoleSnapshot(name=n) for n in existing_role_names)
    grant_snaps = tuple(
        GrantSnapshot(
            role=r,
            target_kind=kind,
            schema=sch,
            table=tbl_name,
            privileges=tuple(sorted(privs)),
        )
        for (r, kind, sch, tbl_name), privs in sorted(
            merged.items(), key=lambda item: (item[0][0], item[0][1], item[0][2], item[0][3] or "")
        )
        if privs
    )
    return role_snaps, grant_snaps
