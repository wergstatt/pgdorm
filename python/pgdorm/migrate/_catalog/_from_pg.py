"""Pipelined 2-pass live `pg_catalog` schema introspection (`introspect_schemas`)."""

from collections.abc import Sequence
from dataclasses import dataclass, replace

from pgdorm.migrate._catalog._from_pg_fks import (
    CatalogPipeHandle,
    CatalogPipeline,
    CatalogPool,
    extension_installed,
    find_live_cross_boundary_fks,
    validate_external_fks,
)
from pgdorm.migrate._catalog._from_pg_objects import (
    _build_role_and_grant_selects,
    _parse_roles_and_grants_rows,
)
from pgdorm.migrate._catalog._from_pg_parse import LiveTableInputs, as_int, build_live_table
from pgdorm.migrate._catalog._pg_catalog import (
    PgAttrdef,
    PgAttribute,
    PgClass,
    PgCollation,
    PgConstraint,
    PgDescription,
    PgExtension,
    PgIndex,
    PgNamespace,
    PgPartitionedTable,
    PgPolicy,
    PgRoles,
    PgType,
)
from pgdorm.migrate._catalog._snap_schema import (
    GrantSnapshot,
    RoleSnapshot,
    SchemaSnapshot,
    TableSnapshot,
)
from pgdorm.model import AnyTable, Table, TypeTable, func, lit
from pgdorm.query import select

__all__ = [
    "extension_installed",
    "find_live_cross_boundary_fks",
    "introspect_schemas",
    "validate_external_fks",
]


@dataclass(frozen=True, kw_only=True, slots=True)
class _Pass2Catalog:
    attr: Sequence[Sequence[object]]
    ad: Sequence[Sequence[object]]
    con: Sequence[Sequence[object]]
    idx: Sequence[Sequence[object]]
    part: Sequence[Sequence[object]]
    pol: Sequence[Sequence[object]]
    desc: Sequence[Sequence[object]]
    roles: Sequence[Sequence[object]]
    rbac_rows: Sequence[Sequence[Sequence[object]]]
    seed_rows: dict[str, Sequence[Sequence[object]]]


@dataclass(frozen=True, kw_only=True, slots=True)
class _RelPipeHandles:
    attr: CatalogPipeHandle[Sequence[object]]
    ad: CatalogPipeHandle[Sequence[object]]
    con: CatalogPipeHandle[Sequence[object]]
    idx: CatalogPipeHandle[Sequence[object]]
    part: CatalogPipeHandle[Sequence[object]]
    pol: CatalogPipeHandle[Sequence[object]]
    desc: CatalogPipeHandle[Sequence[object]]
    roles: CatalogPipeHandle[Sequence[object]]


async def _fetch_pass1(
    pool: CatalogPool, sch_list: list[str]
) -> tuple[
    Sequence[Sequence[object]],
    Sequence[Sequence[object]],
    Sequence[Sequence[object]],
]:
    async with pool.pipeline() as pipe:
        h_ns = pipe.add(
            select(PgNamespace)
            .columns(PgNamespace.oid, PgNamespace.nspname)
            .where(PgNamespace.nspname.in_any(sch_list))
            .allow_seq_scan(reason="pg_catalog schema introspection")
        )
        h_rel = pipe.add(
            select(PgClass)
            .columns(
                PgClass.oid,
                PgNamespace.nspname,
                PgClass.relname,
                PgClass.relkind,
                PgClass.relpersistence,
                PgClass.relrowsecurity,
                PgClass.relforcerowsecurity,
                PgClass.relispartition,
            )
            .join(PgNamespace, on=PgClass.relnamespace == PgNamespace.oid)
            .where(PgNamespace.nspname.in_any(sch_list), PgClass.relkind.in_any(["r", "p"]))
            .allow_seq_scan(reason="pg_catalog relation introspection")
        )
        h_ext = pipe.add(
            select(PgExtension)
            .columns(PgExtension.extname)
            .order_by(PgExtension.extname)
            .allow_seq_scan(reason="pg_catalog extension introspection")
        )
    return h_ns.all(), h_rel.all(), h_ext.all()


def _enqueue_rel_queries(
    pipe: CatalogPipeline, sch_list: list[str], rel_oids: list[int]
) -> _RelPipeHandles:
    idx_rel, tbl_rel = PgClass.alias("idx_rel"), PgClass.alias("tbl_rel")
    coll_ns, type_ns = PgNamespace.alias("coll_ns"), PgNamespace.alias("type_ns")
    h_attr = pipe.add(
        select(PgAttribute)
        .columns(
            PgAttribute.attrelid,
            PgAttribute.attnum,
            PgAttribute.attname,
            func("format_type", PgAttribute.atttypid, PgAttribute.atttypmod),
            PgAttribute.attnotnull,
            PgAttribute.attidentity,
            PgAttribute.attgenerated,
            PgCollation.collname,
            coll_ns.nspname.alias("coll_schema"),
            type_ns.nspname.alias("type_schema"),
        )
        .join(PgClass, on=PgAttribute.attrelid == PgClass.oid)
        .join(PgNamespace, on=PgClass.relnamespace == PgNamespace.oid)
        .join(PgType, on=PgAttribute.atttypid == PgType.oid)
        .join(type_ns, on=PgType.typnamespace == type_ns.oid)
        .left_join(PgCollation, on=PgAttribute.attcollation == PgCollation.oid)
        .left_join(coll_ns, on=PgCollation.collnamespace == coll_ns.oid)
        .where(
            PgNamespace.nspname.in_any(sch_list),
            PgClass.relkind.in_any(["r", "p"]),
            PgAttribute.attnum > 0,
            PgAttribute.attisdropped == False,  # noqa: E712
        )
        .order_by(PgAttribute.attrelid, PgAttribute.attnum)
        .allow_seq_scan(reason="pg_catalog attribute introspection")
    )
    h_ad = pipe.add(
        select(PgAttrdef)
        .columns(
            PgAttrdef.adrelid,
            PgAttrdef.adnum,
            func("pg_get_expr", PgAttrdef.adbin, PgAttrdef.adrelid),
        )
        .join(PgClass, on=PgAttrdef.adrelid == PgClass.oid)
        .join(PgNamespace, on=PgClass.relnamespace == PgNamespace.oid)
        .where(PgNamespace.nspname.in_any(sch_list))
        .allow_seq_scan(reason="pg_catalog attrdef introspection")
    )
    h_con = pipe.add(
        select(PgConstraint)
        .columns(
            PgConstraint.conrelid,
            PgConstraint.conname,
            PgConstraint.contype,
            PgConstraint.conkey,
            PgConstraint.confrelid,
            PgConstraint.confkey,
            PgConstraint.convalidated,
            PgConstraint.conenforced,
            PgConstraint.condeferrable,
            PgConstraint.condeferred,
            PgConstraint.conperiod,
            func("pg_get_constraintdef", PgConstraint.oid, True),
        )
        .join(PgClass, on=PgConstraint.conrelid == PgClass.oid)
        .join(PgNamespace, on=PgClass.relnamespace == PgNamespace.oid)
        .where(PgNamespace.nspname.in_any(sch_list), PgConstraint.conparentid == 0)
        .allow_seq_scan(reason="pg_catalog constraint introspection")
    )
    h_idx = pipe.add(
        select(PgIndex)
        .columns(
            PgIndex.indrelid,
            idx_rel.relname,
            PgIndex.indisunique,
            PgIndex.indisprimary,
            PgIndex.indisvalid,
            PgIndex.indnullsnotdistinct,
            idx_rel.reloptions,
            func("pg_get_indexdef", PgIndex.indexrelid),
        )
        .join(tbl_rel, on=PgIndex.indrelid == tbl_rel.oid)
        .join(PgNamespace, on=tbl_rel.relnamespace == PgNamespace.oid)
        .join(idx_rel, on=PgIndex.indexrelid == idx_rel.oid)
        .where(PgNamespace.nspname.in_any(sch_list))
        .allow_seq_scan(reason="pg_catalog index introspection")
    )
    h_part = pipe.add(
        select(PgPartitionedTable)
        .columns(
            PgPartitionedTable.partrelid,
            PgPartitionedTable.partstrat,
            PgPartitionedTable.partattrs,
            func("pg_get_partkeydef", PgPartitionedTable.partrelid),
        )
        .join(PgClass, on=PgPartitionedTable.partrelid == PgClass.oid)
        .join(PgNamespace, on=PgClass.relnamespace == PgNamespace.oid)
        .where(PgNamespace.nspname.in_any(sch_list))
        .allow_seq_scan(reason="pg_catalog partition introspection")
    )
    h_pol = pipe.add(
        select(PgPolicy)
        .columns(
            PgPolicy.polrelid,
            PgPolicy.polname,
            PgPolicy.polcmd,
            PgPolicy.polpermissive,
            PgPolicy.polroles,
            func("pg_get_expr", PgPolicy.polqual, PgPolicy.polrelid),
            func("pg_get_expr", PgPolicy.polwithcheck, PgPolicy.polrelid),
        )
        .join(PgClass, on=PgPolicy.polrelid == PgClass.oid)
        .join(PgNamespace, on=PgClass.relnamespace == PgNamespace.oid)
        .where(PgNamespace.nspname.in_any(sch_list))
        .allow_seq_scan(reason="pg_catalog policy introspection")
    )
    h_desc = pipe.add(
        select(PgDescription)
        .columns(PgDescription.objoid, PgDescription.objsubid, PgDescription.description)
        .where(
            PgDescription.classoid == lit("pg_class").cast("regclass", returns=int),
            PgDescription.objoid.in_any(rel_oids),
        )
        .allow_seq_scan(reason="pg_catalog description introspection")
    )
    h_roles = pipe.add(
        select(PgRoles)
        .columns(PgRoles.oid, PgRoles.rolname)
        .allow_seq_scan(reason="pg_catalog role oid map")
    )
    return _RelPipeHandles(
        attr=h_attr,
        ad=h_ad,
        con=h_con,
        idx=h_idx,
        part=h_part,
        pol=h_pol,
        desc=h_desc,
        roles=h_roles,
    )


def _enqueue_seed_queries(
    pipe: CatalogPipeline, seed_targets: list[tuple[str, AnyTable]]
) -> list[tuple[str, CatalogPipeHandle[Sequence[object]]]]:
    out: list[tuple[str, CatalogPipeHandle[Sequence[object]]]] = []
    for key, tt in seed_targets:
        pk_col, code_col = getattr(tt, "pk", None), getattr(tt, "code", None)
        if pk_col is not None and code_col is not None:
            raw_pk = pk_col.cast("text", returns=str) if hasattr(pk_col, "cast") else pk_col
            out.append((key, pipe.add(select(tt).columns(raw_pk, code_col))))
    return out


async def _fetch_pass2(
    pool: CatalogPool,
    sch_list: list[str],
    existing_schemas: tuple[str, ...],
    *,
    rel_oids: list[int],
    tracked_roles: frozenset[str],
    seed_targets: list[tuple[str, AnyTable]],
) -> _Pass2Catalog:
    rbac_selects = (
        _build_role_and_grant_selects(existing_schemas, tracked_roles) if tracked_roles else []
    )
    async with pool.pipeline() as pipe:
        rel_h = _enqueue_rel_queries(pipe, sch_list, rel_oids) if rel_oids else None
        h_rbac = [pipe.add(q) for q in rbac_selects]
        h_seeds = _enqueue_seed_queries(pipe, seed_targets)

    rbac_rows: list[list[Sequence[object]]] = [
        [r for r in h.all() if isinstance(r, Sequence)] for h in h_rbac
    ]
    return _Pass2Catalog(
        attr=rel_h.attr.all() if rel_h is not None else (),
        ad=rel_h.ad.all() if rel_h is not None else (),
        con=rel_h.con.all() if rel_h is not None else (),
        idx=rel_h.idx.all() if rel_h is not None else (),
        part=rel_h.part.all() if rel_h is not None else (),
        pol=rel_h.pol.all() if rel_h is not None else (),
        desc=rel_h.desc.all() if rel_h is not None else (),
        roles=rel_h.roles.all() if rel_h is not None else (),
        rbac_rows=rbac_rows,
        seed_rows={k: h.all() for k, h in h_seeds},
    )


def _group_by_oid(rows: Sequence[Sequence[object]]) -> dict[int, list[Sequence[object]]]:
    grouped: dict[int, list[Sequence[object]]] = {}
    for row in rows:
        grouped.setdefault(as_int(row[0]), []).append(row)
    return grouped


def _filter_active_rels(
    rel_rows: Sequence[Sequence[object]],
    ignore_tables: frozenset[str],
    *,
    multi: bool,
) -> tuple[list[Sequence[object]], list[tuple[str, str]], set[str]]:
    active_rels: list[Sequence[object]] = []
    target_rels: list[tuple[str, str]] = []
    active_keys: set[str] = set()
    for rel in rel_rows:
        sch, rname, is_part = str(rel[1]), str(rel[2]), bool(rel[7])
        if is_part or rname in ignore_tables or f"{sch}.{rname}" in ignore_tables:
            continue
        active_rels.append(rel)
        target_rels.append((sch, rname))
        active_keys.add(f"{sch}.{rname}" if multi else rname)
    return active_rels, target_rels, active_keys


def _collect_seed_targets(
    type_tables: Sequence[type],
    active_keys: set[str],
    *,
    prim: str,
    multi: bool,
) -> list[tuple[str, AnyTable]]:
    targets: list[tuple[str, AnyTable]] = []
    for tt in type_tables:
        if not issubclass(tt, (Table, TypeTable)):
            continue
        tname = getattr(tt, "__pg_table__", None)
        tsch = getattr(tt, "__pg_schema__", None) or prim
        key = f"{tsch}.{tname}" if multi else str(tname)
        if key in active_keys:
            targets.append((key, tt))
    return targets


def _assemble_live_tables(
    active_rels: Sequence[Sequence[object]],
    p2: _Pass2Catalog,
    *,
    multi: bool,
) -> dict[str, TableSnapshot]:
    role_oid_map = {as_int(r[0]): str(r[1]) for r in p2.roles}
    ad_map = {(as_int(r[0]), as_int(r[1])): str(r[2]) for r in p2.ad if r[2] is not None}
    desc_map = {(as_int(r[0]), as_int(r[1])): str(r[2]) for r in p2.desc if r[2] is not None}
    attrs_by = _group_by_oid(p2.attr)
    cons_by = _group_by_oid(p2.con)
    idxs_by = _group_by_oid(p2.idx)
    pols_by = _group_by_oid(p2.pol)
    part_by = {as_int(r[0]): r for r in p2.part}

    tables: dict[str, TableSnapshot] = {}
    for rel in active_rels:
        oid_i = as_int(rel[0])
        sch, rname = str(rel[1]), str(rel[2])
        key = f"{sch}.{rname}" if multi else rname
        tbl = build_live_table(
            LiveTableInputs(
                rel=rel,
                rel_attrs=attrs_by.get(oid_i, ()),
                rel_cons=cons_by.get(oid_i, ()),
                rel_idxs=idxs_by.get(oid_i, ()),
                part_row=part_by.get(oid_i),
                ad_map=ad_map,
                rel_pols=pols_by.get(oid_i, ()),
                role_oid_map=role_oid_map,
                desc_map=desc_map,
            )
        )
        if key in p2.seed_rows:
            seeds = tuple(sorted((str(r[0]), str(r[1])) for r in p2.seed_rows[key]))
            tbl = replace(tbl, type_seeds=seeds)
        tables[key] = tbl
    return tables


async def introspect_schemas(
    pool: CatalogPool,
    schemas: Sequence[str],
    *,
    primary_schema: str | None = None,
    default_schema: str | None = None,
    ignore_tables: frozenset[str] = frozenset(),
    type_tables: Sequence[type] = (),
    tracked_roles: frozenset[str] = frozenset(),
    roles: Sequence[object] = (),
) -> SchemaSnapshot:
    """Introspect one or more PostgreSQL schemas into a normalized `SchemaSnapshot` (<= 2 RTTs)."""
    sch_list = list(dict.fromkeys(schemas))
    prim = primary_schema or default_schema or (sch_list[0] if sch_list else "public")
    if roles:
        tracked_roles = tracked_roles | frozenset(getattr(r, "name", str(r)) for r in roles)
    if not sch_list:
        return SchemaSnapshot(schema=prim, schemas=(), tables={})

    ns_rows, rel_rows, ext_rows = await _fetch_pass1(pool, sch_list)
    existing_schemas = tuple(str(r[1]) for r in ns_rows)
    exts = tuple(str(r[0]) for r in ext_rows)
    multi = len(sch_list) > 1

    active_rels, target_rels, active_keys = _filter_active_rels(
        rel_rows, ignore_tables, multi=multi
    )
    if not active_rels and not tracked_roles:
        return SchemaSnapshot(schema=prim, schemas=existing_schemas, tables={}, extensions=exts)

    seed_targets = _collect_seed_targets(type_tables, active_keys, prim=prim, multi=multi)
    p2 = await _fetch_pass2(
        pool,
        sch_list,
        existing_schemas,
        rel_oids=[as_int(r[0]) for r in active_rels],
        tracked_roles=tracked_roles,
        seed_targets=seed_targets,
    )
    tables = _assemble_live_tables(active_rels, p2, multi=multi)

    out_roles: tuple[RoleSnapshot, ...] = ()
    out_grants: tuple[GrantSnapshot, ...] = ()
    if tracked_roles:
        out_roles, out_grants = _parse_roles_and_grants_rows(
            p2.rbac_rows, target_rels=tuple(target_rels), tracked_roles=tracked_roles
        )
    return SchemaSnapshot(
        schema=prim,
        schemas=existing_schemas,
        tables=tables,
        extensions=exts,
        roles=out_roles,
        grants=out_grants,
    )
