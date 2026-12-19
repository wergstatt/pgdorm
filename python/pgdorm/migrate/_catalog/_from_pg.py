"""Live PostgreSQL `pg_catalog` introspection and snapshot assembly."""

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from pgdorm.enums import JoinKind
from pgdorm.migrate._catalog._ext_filter import (
    IntrospectedRel,
    classify_table_indexes,
    fetch_schemas_rels_and_exts,
    index_rows_by_rel,
)
from pgdorm.migrate._catalog._models import (
    CheckSnapshot,
    ExcludeSnapshot,
    FkSnapshot,
    GrantSnapshot,
    PartitionSnapshot,
    PolicySnapshot,
    RoleSnapshot,
    TableSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
    normalize_sql_expr,
)
from pgdorm.migrate._catalog._pg_catalog import (
    PgAm,
    PgAttrdef,
    PgAttribute,
    PgClass,
    PgCollation,
    PgConstraint,
    PgDefaultAcl,
    PgDescription,
    PgIndex,
    PgNamespace,
    PgPartitionedTable,
    PgPolicy,
    PgRoles,
    PgType,
)
from pgdorm.migrate._catalog._pooler import (
    as_int,
    as_int_list,
    build_table_columns,
    catalog_pipeline,
    decode_confdeltype,
    index_constraints,
    parse_exclude_condef,
)
from pgdorm.migrate._catalog._snapshot import SchemaSnapshot
from pgdorm.model import AnyTable
from pgdorm.query import ResultRow, cast, func, select
from pgdorm.runtime import PipeHandle, Pool, Transaction

__all__ = ["introspect_schema", "introspect_schemas", "strip_check_wrapper"]

_FALSE = False
_PG_CLASS_OID = 1259
_CHECK_WRAP_RE = re.compile(
    r"^CHECK\s*\((.*)\)(?:\s+NOT\s+(?:VALID|ENFORCED))?$", re.IGNORECASE | re.DOTALL
)
_WITHOUT_OVERLAPS_RE = re.compile(r"WITHOUT\s+OVERLAPS", re.IGNORECASE)
_PART_STRATEGIES = frozendict({"r": "RANGE", "l": "LIST", "h": "HASH"})
_POLCMD_LABELS = frozendict(
    {"*": "ALL", "r": "SELECT", "a": "INSERT", "w": "UPDATE", "d": "DELETE"}
)
_SCHEMA_PRIV_NAMES: tuple[str, ...] = ("USAGE", "CREATE")
_TABLE_PRIV_NAMES: tuple[str, ...] = (
    "SELECT",
    "INSERT",
    "UPDATE",
    "DELETE",
    "TRUNCATE",
    "REFERENCES",
    "TRIGGER",
)
_SEQ_PRIV_NAMES: tuple[str, ...] = ("USAGE", "SELECT", "UPDATE")
_TABLE_ACL_MAP = frozendict(
    {
        "r": "SELECT",
        "a": "INSERT",
        "w": "UPDATE",
        "d": "DELETE",
        "D": "TRUNCATE",
        "x": "REFERENCES",
        "t": "TRIGGER",
    }
)
_SEQ_ACL_MAP = frozendict({"U": "USAGE", "r": "SELECT", "w": "UPDATE"})

type TableConstraints = tuple[
    tuple[FkSnapshot, ...],
    tuple[UniqueSnapshot, ...],
    tuple[TemporalSnapshot, ...],
    tuple[ExcludeSnapshot, ...],
    tuple[CheckSnapshot, ...],
]


def _filter_target_rels(
    rel_rows: Sequence[IntrospectedRel],
    ignore_tables: frozenset[str],
    ext_owned_oids: Mapping[int, str],
) -> list[IntrospectedRel]:
    return [
        r
        for r in rel_rows
        if r.relname not in ignore_tables
        and f"{r.schema}.{r.relname}" not in ignore_tables
        and r.oid not in ext_owned_oids
    ]


def _index_attr_rows(
    attr_rows: Sequence[ResultRow],
) -> tuple[dict[int, dict[int, str]], dict[int, list[ResultRow]]]:
    attname_by_rel: dict[int, dict[int, str]] = defaultdict(dict)
    attrs_by_rel: dict[int, list[ResultRow]] = defaultdict(list)
    for row in attr_rows:
        relid = as_int(row[0])
        attname_by_rel[relid][as_int(row[1])] = str(row[2])
        attrs_by_rel[relid].append(row)
    return attname_by_rel, attrs_by_rel


def _index_descriptions(
    desc_rows: Sequence[ResultRow],
) -> tuple[dict[int, str], dict[tuple[int, int], str]]:
    table_comments: dict[int, str] = {}
    col_comments: dict[tuple[int, int], str] = {}
    for objoid_r, subid_r, desc_r in desc_rows:
        if not desc_r:  # pragma: no cover - PG removes row on IS ''; guards external catalog writes
            continue
        text = str(desc_r)
        oid, subid = as_int(objoid_r), as_int(subid_r)
        if subid == 0:
            table_comments[oid] = text
        elif subid > 0:  # pragma: no branch - pg_class pg_description objsubid is >= 0
            col_comments[(oid, subid)] = text
    return table_comments, col_comments


def strip_check_wrapper(condef: str) -> str:
    m = _CHECK_WRAP_RE.match(condef.strip())
    inner = m.group(1) if m else condef
    return normalize_sql_expr(inner) or inner


@dataclass(frozen=True, kw_only=True, slots=True)
class _CatalogLookup:
    attrs_by_rel: Mapping[int, Sequence[ResultRow]]
    attname_by_rel: dict[int, dict[int, str]]
    def_map: dict[tuple[int, int], str]
    pk_order: Mapping[int, tuple[int, ...]]
    pk_names: Mapping[int, str]
    nn_by_col: dict[tuple[int, int], tuple[str, bool]]
    cons_by_rel: Mapping[int, Sequence[ResultRow]]
    idxs_by_rel: Mapping[int, Sequence[ResultRow]]
    rel_name_by_oid: dict[int, tuple[str, str]]
    nnd_by_idx_oid: Mapping[int, bool]
    part_by_rel: Mapping[int, tuple[str, list[int]]]
    user_type_nsp: Mapping[int, str]
    live_seeds: Mapping[tuple[str, str], tuple[tuple[str, str], ...]]
    policies_by_rel: Mapping[int, tuple[PolicySnapshot, ...]]
    table_comments: Mapping[int, str]
    col_comments: Mapping[tuple[int, int], str]


def _build_table_constraints(rel_oid: int, lookup: _CatalogLookup) -> TableConstraints:
    col_map = lookup.attname_by_rel[rel_oid]
    fks: list[FkSnapshot] = []
    uniques: list[UniqueSnapshot] = []
    temporals: list[TemporalSnapshot] = []
    excludes: list[ExcludeSnapshot] = []
    checks: list[CheckSnapshot] = []
    for row in lookup.cons_by_rel[rel_oid]:
        conname, contype, convalidated, conenforced = (
            str(row[1]),
            str(row[2]),
            bool(row[3]),
            bool(row[13]),
        )
        key_cols = tuple(col_map[n] for n in as_int_list(row[4]) if n in col_map)
        if contype == "f":
            ref_oid = as_int(row[5])
            ref_schema, ref_table = lookup.rel_name_by_oid[ref_oid]
            ref_col_map = lookup.attname_by_rel[ref_oid]
            fks.append(
                FkSnapshot(
                    name=conname,
                    columns=key_cols,
                    ref_schema=ref_schema,
                    ref_table=ref_table,
                    ref_columns=tuple(
                        ref_col_map[n] for n in as_int_list(row[6]) if n in ref_col_map
                    ),
                    on_delete=decode_confdeltype(
                        str(row[7]), as_int_list(row[8]) if row[8] is not None else None, col_map
                    ),
                    validated=convalidated,
                    deferrable=bool(row[11]),
                    initially_deferred=bool(row[12]),
                    enforced=conenforced,
                    period=bool(row[14]),
                )
            )
        elif contype in ("u", "p") and _WITHOUT_OVERLAPS_RE.search(str(row[10])) and key_cols:
            temporals.append(
                TemporalSnapshot(
                    name=conname,
                    columns=key_cols[:-1],
                    range_column=key_cols[-1],
                    is_primary_key=(contype == "p"),
                )
            )
        elif contype == "u":
            uniques.append(
                UniqueSnapshot(
                    name=conname,
                    columns=key_cols,
                    nulls_not_distinct=lookup.nnd_by_idx_oid.get(as_int(row[9]), False),
                )
            )
        elif contype == "x":
            using, elements, where_sql = parse_exclude_condef(str(row[10]))
            excludes.append(
                ExcludeSnapshot(
                    name=conname,
                    using=using,
                    elements=elements,
                    where_sql=where_sql,
                )
            )
        elif contype == "c":
            checks.append(
                CheckSnapshot(
                    name=conname,
                    expr_sql=strip_check_wrapper(str(row[10])),
                    validated=convalidated,
                    enforced=conenforced,
                )
            )
    return (
        tuple(sorted(fks, key=lambda f: f.name)),
        tuple(sorted(uniques, key=lambda u: u.name)),
        tuple(sorted(temporals, key=lambda t: t.name)),
        tuple(sorted(excludes, key=lambda e: e.name)),
        tuple(sorted(checks, key=lambda c: c.name)),
    )


def _build_table_snapshot(
    rel: IntrospectedRel, lookup: _CatalogLookup, *, schema_tag: str | None
) -> TableSnapshot:
    col_map = lookup.attname_by_rel[rel.oid]
    pk_nums = lookup.pk_order.get(rel.oid, ())
    part_info = lookup.part_by_rel.get(rel.oid)
    fks, uniques, temporals, excludes, checks = _build_table_constraints(rel.oid, lookup)
    indexes, unmanaged = classify_table_indexes(lookup.idxs_by_rel[rel.oid], col_map)
    part_spec = (
        PartitionSnapshot(
            strategy=_PART_STRATEGIES.get(part_info[0], part_info[0].upper()),
            columns=tuple(col_map[n] for n in part_info[1] if n > 0 and n in col_map),
        )
        if part_info is not None
        else None
    )
    attr_rows = lookup.attrs_by_rel[rel.oid]
    base_cols = build_table_columns(
        rel.oid,
        attr_rows,
        lookup.def_map,
        set(pk_nums),
        lookup.nn_by_col,
        lookup.user_type_nsp,
    )
    cols = tuple(
        replace(col, comment=comment)
        if (comment := lookup.col_comments.get((rel.oid, as_int(row[1])))) is not None
        else col
        for col, row in zip(base_cols, attr_rows, strict=True)
    )
    return TableSnapshot(
        name=rel.relname,
        schema=schema_tag,
        columns=cols,
        primary_key_columns=tuple(col_map[n] for n in pk_nums if n in col_map),
        primary_key_name=lookup.pk_names.get(rel.oid),
        foreign_keys=fks,
        unique_constraints=uniques,
        checks=checks,
        temporal_constraints=temporals,
        excludes=excludes,
        indexes=indexes,
        unmanaged_indexes=unmanaged,
        partition_by=part_spec,
        type_seeds=lookup.live_seeds.get((rel.schema, rel.relname), ()),
        unlogged=(rel.relpersistence == "u"),
        comment=lookup.table_comments.get(rel.oid),
        rls_enabled=rel.rls_enabled,
        rls_forced=rel.rls_forced,
        policies=lookup.policies_by_rel.get(rel.oid, ()),
    )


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


def _match_type_tables(
    type_tables: Sequence[AnyTable],
    present_keys: set[tuple[str, str]],
    *,
    default_schema: str,
    single_schema: str | None,
) -> list[tuple[tuple[str, str], AnyTable]]:
    return [
        (key, tbl)
        for tbl in type_tables
        if tbl.__pg_is_type_table__
        for key in (
            (
                single_schema
                if single_schema is not None
                else (tbl.__pg_schema__ or default_schema),
                tbl.__pg_table__,
            ),
        )
        if key in present_keys
    ]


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
        policies_raw[as_int(relid_r)].append(
            PolicySnapshot(
                name=str(polname_r),
                permissive=bool(perm_r),
                cmd=_POLCMD_LABELS.get(str(polcmd_r), str(polcmd_r).upper()),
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


def _parse_acl_entry(entry: str, priv_map: Mapping[str, str]) -> tuple[str, set[str]] | None:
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
    priv_map: Mapping[str, str],
    allowed_roles: frozenset[str],
) -> dict[str, set[str]]:
    by_role: dict[str, set[str]] = defaultdict(set)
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
    merged: dict[tuple[str, str, str, str | None], set[str]],
) -> None:
    for row in rows:
        role, sch = str(row[0]), str(row[1])
        privs = {p for p, flag in zip(_SCHEMA_PRIV_NAMES, row[2:], strict=True) if bool(flag)}
        if privs:
            merged[(role, "schema", sch, None)].update(privs)


def _collect_table_priv_rows(
    rows: Sequence[ResultRow],
    merged: dict[tuple[str, str, str, str | None], set[str]],
) -> None:
    for row in rows:
        role, sch, tbl = str(row[0]), str(row[1]), str(row[2])
        privs = {p for p, flag in zip(_TABLE_PRIV_NAMES, row[3:], strict=True) if bool(flag)}
        if privs:
            merged[(role, "table", sch, tbl)].update(privs)


def _collect_sequence_priv_rows(
    rows: Sequence[ResultRow],
    allowed_roles: frozenset[str],
    merged: dict[tuple[str, str, str, str | None], set[str]],
) -> None:
    by_schema_seq: dict[str, dict[str, dict[str, set[str]]]] = defaultdict(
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
                merged[(role, "sequences", sch, None)].update(common)


def _collect_default_acl_grants(
    def_rows: Sequence[ResultRow],
    allowed_roles: frozenset[str],
    merged: dict[tuple[str, str, str, str | None], set[str]],
) -> None:
    for nsp_r, objtype_r, raw_acl in def_rows:
        objtype = str(objtype_r)
        if objtype == "r":
            kind, pmap = "default_tables", _TABLE_ACL_MAP
        elif objtype == "S":
            kind, pmap = "default_sequences", _SEQ_ACL_MAP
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
    merged: dict[tuple[str, str, str, str | None], set[str]] = defaultdict(set)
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


async def _introspect_target_schemas(
    conn: Pool | Transaction,
    schemas: Sequence[str],
    *,
    default_schema: str,
    multi_schema: bool,
    ignore_tables: frozenset[str],
    type_tables: Sequence[AnyTable],
    roles: Sequence[str] = (),
) -> SchemaSnapshot:
    if not schemas:  # pragma: no cover
        return SchemaSnapshot(schema=default_schema, schemas=(), tables={})

    explicit_roles = frozenset(r for r in roles if r and r != "PUBLIC")
    # Pass 1 (1 RTT): namespaces, tables, and extension owners across all schemas.
    disc = await fetch_schemas_rels_and_exts(conn, schemas)
    if multi_schema and not disc.existing:
        role_snaps, grant_snaps = await _introspect_roles_and_grants(
            conn,
            existing_schemas=(),
            target_rels=(),
            tracked_roles=explicit_roles,
        )
        return SchemaSnapshot(
            schema=default_schema,
            schemas=(),
            tables={},
            extensions=(),
            roles=role_snaps,
            grants=grant_snaps,
        )

    existing_schemas = disc.existing if (multi_schema or default_schema != "public") else ()
    target_rels = _filter_target_rels(disc.rels, ignore_tables, disc.ext_owners)
    if not target_rels:
        role_snaps, grant_snaps = await _introspect_roles_and_grants(
            conn,
            existing_schemas=disc.existing,
            target_rels=(),
            tracked_roles=explicit_roles,
        )
        return SchemaSnapshot(
            schema=default_schema,
            schemas=existing_schemas,
            tables={},
            extensions=disc.extensions,
            roles=role_snaps,
            grants=grant_snaps,
        )

    table_oids = [r.oid for r in target_rels]
    rel_name_by_oid = {r.oid: (r.schema, r.relname) for r in target_rels}
    idx_cls = PgClass.alias("idx_cls")
    matched_tts = _match_type_tables(
        type_tables,
        {(r.schema, r.relname) for r in target_rels},
        default_schema=default_schema,
        single_schema=None if multi_schema else default_schema,
    )

    # Pass 2 (1 RTT): fuse ALL pg_catalog reads + TypeTable seed reads across ALL schemas.
    coll_ns = PgNamespace.alias("coll_ns")
    seed_handles: list[tuple[tuple[str, str], PipeHandle[ResultRow]]] = []
    async with catalog_pipeline(conn) as pipe:
        h_attrs = pipe.add(
            select(PgAttribute)
            .left_join(PgType, on=PgAttribute.atttypid == PgType.oid)
            .left_join(PgNamespace, on=PgType.typnamespace == PgNamespace.oid)
            .left_join(PgCollation, on=PgAttribute.attcollation == PgCollation.oid)
            .left_join(coll_ns, on=PgCollation.collnamespace == coll_ns.oid)
            .columns(
                PgAttribute.attrelid,
                PgAttribute.attnum,
                PgAttribute.attname,
                func("pg_catalog.format_type", PgAttribute.atttypid, PgAttribute.atttypmod),
                PgAttribute.attnotnull,
                PgAttribute.attidentity,
                PgAttribute.attgenerated,
                PgAttribute.atttypid,
                PgAttribute.attndims,
                PgNamespace.nspname,
                PgCollation.collname,
                coll_ns.nspname,
            )
            .where(
                PgAttribute.attrelid.in_any(table_oids)
                & (PgAttribute.attnum > 0)
                & (PgAttribute.attisdropped == _FALSE)
            )
            .order_by(PgAttribute.attrelid.asc(), PgAttribute.attnum.asc())
        )
        h_defs = pipe.add(
            select(PgAttrdef)
            .columns(
                PgAttrdef.adrelid,
                PgAttrdef.adnum,
                func("pg_catalog.pg_get_expr", PgAttrdef.adbin, PgAttrdef.adrelid),
            )
            .where(PgAttrdef.adrelid.in_any(table_oids))
        )
        h_cons = pipe.add(
            select(PgConstraint)
            .columns(
                PgConstraint.conrelid,
                PgConstraint.conname,
                PgConstraint.contype,
                PgConstraint.convalidated,
                PgConstraint.conkey,
                PgConstraint.confrelid,
                PgConstraint.confkey,
                PgConstraint.confdeltype,
                PgConstraint.confdelsetcols,
                PgConstraint.conindid,
                func("pg_catalog.pg_get_constraintdef", PgConstraint.oid),
                PgConstraint.condeferrable,
                PgConstraint.condeferred,
                PgConstraint.conenforced,
                PgConstraint.conperiod,
            )
            .where(
                PgConstraint.conrelid.in_any(table_oids)
                & (PgConstraint.conparentid == 0)
                & PgConstraint.contype.in_any(["p", "f", "u", "c", "n", "x"])
            )
            .order_by(PgConstraint.conname.asc())
        )
        h_idxs = pipe.add(
            select(PgIndex)
            .columns(
                PgIndex.indrelid,
                PgIndex.indexrelid,
                idx_cls.relname,
                PgIndex.indkey,
                PgIndex.indnatts,
                PgIndex.indnkeyatts,
                PgIndex.indisunique,
                PgIndex.indisprimary,
                PgIndex.indisvalid,
                func("pg_catalog.pg_get_expr", PgIndex.indpred, PgIndex.indrelid),
                PgAm.amname,
                func("pg_catalog.pg_get_indexdef", PgIndex.indexrelid),
                PgIndex.indoption,
                PgIndex.indnullsnotdistinct,
                idx_cls.reloptions,
            )
            .join(idx_cls, via=PgIndex.indexrelid)
            .join(PgAm, via=idx_cls.relam)
            .where(PgIndex.indrelid.in_any(table_oids) & (PgIndex.indisprimary == _FALSE))
            .order_by(idx_cls.relname.asc())
        )
        h_parts = pipe.add(
            select(PgPartitionedTable)
            .columns(
                PgPartitionedTable.partrelid,
                PgPartitionedTable.partstrat,
                PgPartitionedTable.partattrs,
            )
            .where(PgPartitionedTable.partrelid.in_any(table_oids))
        )
        h_policies = pipe.add(
            select(PgPolicy)
            .columns(
                PgPolicy.polrelid,
                PgPolicy.polname,
                PgPolicy.polcmd,
                PgPolicy.polpermissive,
                func("pg_catalog.pg_get_expr", PgPolicy.polqual, PgPolicy.polrelid),
                func("pg_catalog.pg_get_expr", PgPolicy.polwithcheck, PgPolicy.polrelid),
                cast(PgPolicy.polroles, "int8[]"),
            )
            .where(PgPolicy.polrelid.in_any(table_oids))
            .order_by(PgPolicy.polname.asc())
        )
        h_descs = pipe.add(
            select(PgDescription)
            .columns(
                PgDescription.objoid,
                PgDescription.objsubid,
                PgDescription.description,
            )
            .where(
                (PgDescription.classoid == _PG_CLASS_OID) & PgDescription.objoid.in_any(table_oids)
            )
        )
        for key, tbl in matched_tts:
            pk_c = tbl.__pg_columns__[f"{tbl.__pg_table__}_id"]
            cd_c = tbl.__pg_columns__["code"]
            seed_handles.append(
                (
                    key,
                    pipe.add(select(tbl).columns(cast(pk_c, "int4"), cd_c).order_by(pk_c.asc())),
                )
            )

    con_rows = h_cons.all()
    pol_rows = h_policies.all()
    attr_rows = h_attrs.all()
    attname_by_rel, attrs_by_rel = _index_attr_rows(attr_rows)
    user_type_nsp = {
        as_int(r[7]): str(r[9]) for r in attr_rows if r[9] is not None and str(r[9]) != "pg_catalog"
    }
    await _resolve_external_fk_targets(conn, con_rows, rel_name_by_oid, attname_by_rel)
    role_names = await _resolve_policy_roles(conn, pol_rows)
    tracked_roles = explicit_roles | {r for r in role_names.values() if r != "PUBLIC"}
    role_snaps, grant_snaps = await _introspect_roles_and_grants(
        conn,
        existing_schemas=disc.existing,
        target_rels=target_rels,
        tracked_roles=tracked_roles,
    )

    pk_order, pk_names, nn_by_col, cons_by_rel, con_idx_oids = index_constraints(con_rows)
    idxs_by_rel, nnd_by_idx_oid = index_rows_by_rel(h_idxs.all(), con_idx_oids, disc.ext_owners)
    table_comments, col_comments = _index_descriptions(h_descs.all())
    lookup = _CatalogLookup(
        attrs_by_rel=attrs_by_rel,
        attname_by_rel=attname_by_rel,
        def_map={(as_int(r[0]), as_int(r[1])): str(r[2]) for r in h_defs.all()},
        pk_order=pk_order,
        pk_names=pk_names,
        nn_by_col=nn_by_col,
        cons_by_rel=cons_by_rel,
        idxs_by_rel=idxs_by_rel,
        rel_name_by_oid=rel_name_by_oid,
        nnd_by_idx_oid=nnd_by_idx_oid,
        part_by_rel={relid: (strat, list(attrs)) for relid, strat, attrs in h_parts.all()},
        user_type_nsp=user_type_nsp,
        live_seeds={
            key: tuple(sorted((str(r[0]), str(r[1])) for r in h.all())) for key, h in seed_handles
        },
        policies_by_rel=_collect_policies(pol_rows, role_names),
        table_comments=table_comments,
        col_comments=col_comments,
    )
    tables = {
        (f"{rel.schema}.{rel.relname}" if multi_schema else rel.relname): _build_table_snapshot(
            rel, lookup, schema_tag=rel.schema if multi_schema else None
        )
        for rel in target_rels
    }
    return SchemaSnapshot(
        schema=default_schema,
        schemas=existing_schemas,
        tables=tables,
        extensions=disc.extensions,
        roles=role_snaps,
        grants=grant_snaps,
    )


async def introspect_schema(
    conn: Pool | Transaction,
    schema: str,
    *,
    ignore_tables: frozenset[str] = frozenset(),
    type_tables: Sequence[AnyTable] = (),
    roles: Sequence[str] = (),
) -> SchemaSnapshot:
    """Introspect live `pg_catalog` via 100% pure pipelined `pgdorm` ORM queries."""
    return await _introspect_target_schemas(
        conn,
        (schema,),
        default_schema=schema,
        multi_schema=False,
        ignore_tables=ignore_tables,
        type_tables=type_tables,
        roles=roles,
    )


async def introspect_schemas(
    conn: Pool | Transaction,
    schemas: Sequence[str],
    *,
    default_schema: str = "public",
    ignore_tables: frozenset[str] = frozenset(),
    type_tables: Sequence[AnyTable] = (),
    roles: Sequence[str] = (),
) -> SchemaSnapshot:
    """Introspect multiple schemas into one `SchemaSnapshot` in O(1) flushes (<= 2 RTTs)."""
    return await _introspect_target_schemas(
        conn,
        schemas,
        default_schema=default_schema,
        multi_schema=True,
        ignore_tables=ignore_tables,
        type_tables=type_tables,
        roles=roles,
    )
