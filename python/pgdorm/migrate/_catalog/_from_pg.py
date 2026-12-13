"""Live PostgreSQL `pg_catalog` introspection and snapshot assembly."""

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pgdorm.migrate._catalog._ext_filter import (
    IntrospectedRel,
    classify_table_indexes,
    fetch_schemas_rels_and_exts,
    index_rows_by_rel,
)
from pgdorm.migrate._catalog._models import (
    CheckSnapshot,
    FkSnapshot,
    PartitionSnapshot,
    PolicySnapshot,
    TableSnapshot,
    TemporalSnapshot,
    TriggerSnapshot,
    UniqueSnapshot,
    normalize_sql_expr,
)
from pgdorm.migrate._catalog._pg_catalog import (
    PgAm,
    PgAttrdef,
    PgAttribute,
    PgClass,
    PgConstraint,
    PgIndex,
    PgNamespace,
    PgPartitionedTable,
    PgPolicy,
    PgRoles,
    PgTrigger,
    PgType,
)
from pgdorm.migrate._catalog._pooler import (
    as_int,
    as_int_list,
    build_table_columns,
    catalog_pipeline,
    decode_confdeltype,
    extract_comments,
    index_constraints,
)
from pgdorm.migrate._catalog._snapshot import SchemaSnapshot
from pgdorm.migrate._catalog._view_deps import build_view_deps_query, parse_view_deps
from pgdorm.model import AnyTable
from pgdorm.query import ResultRow, cast, func, lit, select
from pgdorm.runtime import PipeHandle, Pool, Transaction

__all__ = ["introspect_schema", "introspect_schemas", "strip_check_wrapper"]

_FALSE = False
_CHECK_WRAP_RE = re.compile(
    r"^CHECK\s*\((.*)\)(?:\s+NOT\s+(?:VALID|ENFORCED))?$", re.IGNORECASE | re.DOTALL
)
_WITHOUT_OVERLAPS_RE = re.compile(r"WITHOUT\s+OVERLAPS", re.IGNORECASE)
_PART_STRATEGIES = frozendict({"r": "RANGE", "l": "LIST", "h": "HASH"})
_POLCMD_LABELS = frozendict(
    {"*": "ALL", "r": "SELECT", "a": "INSERT", "w": "UPDATE", "d": "DELETE"}
)

type TableConstraints = tuple[
    tuple[FkSnapshot, ...],
    tuple[UniqueSnapshot, ...],
    tuple[TemporalSnapshot, ...],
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
    tbl_comments: Mapping[int, str | None]
    policies_by_rel: Mapping[int, tuple[PolicySnapshot, ...]]


def _build_table_constraints(rel_oid: int, lookup: _CatalogLookup) -> TableConstraints:
    col_map = lookup.attname_by_rel[rel_oid]
    fks: list[FkSnapshot] = []
    uniques: list[UniqueSnapshot] = []
    temporals: list[TemporalSnapshot] = []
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
        tuple(sorted(checks, key=lambda c: c.name)),
    )


def _build_table_snapshot(
    rel: IntrospectedRel, lookup: _CatalogLookup, *, schema_tag: str | None
) -> TableSnapshot:
    col_map = lookup.attname_by_rel[rel.oid]
    pk_nums = lookup.pk_order.get(rel.oid, ())
    part_info = lookup.part_by_rel.get(rel.oid)
    fks, uniques, temporals, checks = _build_table_constraints(rel.oid, lookup)
    indexes, unmanaged = classify_table_indexes(lookup.idxs_by_rel[rel.oid], col_map)
    part_spec = (
        PartitionSnapshot(
            strategy=_PART_STRATEGIES.get(part_info[0], part_info[0].upper()),
            columns=tuple(col_map[n] for n in part_info[1] if n > 0 and n in col_map),
        )
        if part_info is not None
        else None
    )
    return TableSnapshot(
        name=rel.relname,
        schema=schema_tag,
        columns=build_table_columns(
            rel.oid,
            lookup.attrs_by_rel[rel.oid],
            lookup.def_map,
            set(pk_nums),
            lookup.nn_by_col,
            lookup.user_type_nsp,
        ),
        primary_key_columns=tuple(col_map[n] for n in pk_nums if n in col_map),
        primary_key_name=lookup.pk_names.get(rel.oid),
        foreign_keys=fks,
        unique_constraints=uniques,
        checks=checks,
        temporal_constraints=temporals,
        indexes=indexes,
        unmanaged_indexes=unmanaged,
        partition_by=part_spec,
        type_seeds=lookup.live_seeds.get((rel.schema, rel.relname), ()),
        unlogged=(rel.relpersistence == "u"),
        comment=lookup.tbl_comments.get(rel.oid),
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


def _build_triggers(
    trg_rows: Sequence[ResultRow], rel_name_by_oid: Mapping[int, tuple[str, str]]
) -> tuple[TriggerSnapshot, ...]:
    out: list[TriggerSnapshot] = []
    for row in trg_rows:
        schema, tbl_name = rel_name_by_oid[as_int(row[0])]
        out.append(
            TriggerSnapshot(
                schema=schema,
                table=tbl_name,
                name=str(row[1]),
                definition=str(row[2] or ""),
            )
        )
    return tuple(sorted(out, key=lambda tr: tr.key))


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
        roles = tuple("PUBLIC" if oid == 0 else role_names.get(oid, str(oid)) for oid in oids) or (
            "PUBLIC",
        )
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


async def _introspect_target_schemas(
    conn: Pool | Transaction,
    schemas: Sequence[str],
    *,
    default_schema: str,
    multi_schema: bool,
    ignore_tables: frozenset[str],
    type_tables: Sequence[AnyTable],
) -> SchemaSnapshot:
    if not schemas:  # pragma: no cover
        return SchemaSnapshot(schema=default_schema, schemas=(), tables={})

    # Pass 1 (1 RTT): namespaces, tables, views, routines, and extension owners across all schemas.
    disc = await fetch_schemas_rels_and_exts(conn, schemas)
    if multi_schema and not disc.existing:
        return SchemaSnapshot(schema=default_schema, schemas=(), tables={}, extensions=())

    existing_schemas = disc.existing if (multi_schema or default_schema != "public") else ()
    target_rels = _filter_target_rels(disc.rels, ignore_tables, disc.ext_owners)
    if not target_rels:
        return SchemaSnapshot(
            schema=default_schema,
            schemas=existing_schemas,
            tables={},
            extensions=disc.extensions,
            functions=disc.functions,
            views=disc.views,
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
    seed_handles: list[tuple[tuple[str, str], PipeHandle[ResultRow]]] = []
    async with catalog_pipeline(conn) as pipe:
        h_attrs = pipe.add(
            select(PgAttribute)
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
                func("pg_catalog.col_description", PgAttribute.attrelid, PgAttribute.attnum),
            )
            .where(
                PgAttribute.attrelid.in_any(table_oids)
                & (PgAttribute.attnum > 0)
                & (PgAttribute.attisdropped == _FALSE)
            )
            .order_by(PgAttribute.attrelid.asc(), PgAttribute.attnum.asc())
        )
        h_tbl_comments = pipe.add(
            select(PgClass)
            .columns(PgClass.oid, func("pg_catalog.obj_description", PgClass.oid, lit("pg_class")))
            .where(PgClass.oid.in_any(table_oids))
        )
        h_schema_comment = (
            pipe.add(
                select(PgNamespace)
                .columns(func("pg_catalog.obj_description", PgNamespace.oid, lit("pg_namespace")))
                .where(PgNamespace.nspname == default_schema)
            )
            if not multi_schema
            else None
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
            )
            .where(
                PgConstraint.conrelid.in_any(table_oids)
                & (PgConstraint.conparentid == 0)
                & PgConstraint.contype.in_any(["p", "f", "u", "c", "n"])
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
        h_vdeps = pipe.add(build_view_deps_query(table_oids))
        h_user_types = pipe.add(
            select(PgType)
            .columns(PgType.oid, PgNamespace.nspname)
            .join(PgNamespace)
            .where(PgNamespace.nspname != "pg_catalog")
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
        h_triggers = pipe.add(
            select(PgTrigger)
            .columns(
                PgTrigger.tgrelid,
                PgTrigger.tgname,
                func("pg_catalog.pg_get_triggerdef", PgTrigger.oid),
            )
            .where(PgTrigger.tgrelid.in_any(table_oids) & (PgTrigger.tgisinternal == _FALSE))
            .order_by(PgTrigger.tgrelid.asc(), PgTrigger.tgname.asc())
        )
        for key, tbl in matched_tts:
            pk_c = tbl.__pg_columns__[f"{tbl.__pg_table__}_id"]
            cd_c = tbl.__pg_columns__["code"]
            seed_handles.append(
                (key, pipe.add(select(tbl).columns(pk_c, cd_c).order_by(pk_c.asc())))
            )

    con_rows = h_cons.all()
    pol_rows = h_policies.all()
    attname_by_rel, attrs_by_rel = _index_attr_rows(h_attrs.all())
    await _resolve_external_fk_targets(conn, con_rows, rel_name_by_oid, attname_by_rel)
    role_names = await _resolve_policy_roles(conn, pol_rows)

    pk_order, pk_names, nn_by_col, cons_by_rel, con_idx_oids = index_constraints(con_rows)
    idxs_by_rel, nnd_by_idx_oid = index_rows_by_rel(h_idxs.all(), con_idx_oids, disc.ext_owners)
    tbl_comments, schema_comment = extract_comments(
        h_tbl_comments.all(), h_schema_comment.all() if h_schema_comment is not None else ()
    )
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
        user_type_nsp={as_int(r[0]): str(r[1]) for r in h_user_types.all()},
        live_seeds={
            key: tuple(sorted((str(r[0]), str(r[1])) for r in h.all())) for key, h in seed_handles
        },
        tbl_comments=tbl_comments,
        policies_by_rel=_collect_policies(pol_rows, role_names),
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
        view_dependencies=parse_view_deps(h_vdeps.all(), rel_name_by_oid, attname_by_rel),
        extensions=disc.extensions,
        schema_comment=schema_comment,
        functions=disc.functions,
        views=disc.views,
        triggers=_build_triggers(h_triggers.all(), rel_name_by_oid),
    )


async def introspect_schema(
    conn: Pool | Transaction,
    schema: str,
    *,
    ignore_tables: frozenset[str] = frozenset(),
    type_tables: Sequence[AnyTable] = (),
) -> SchemaSnapshot:
    """Introspect live `pg_catalog` via 100% pure pipelined `pgdorm` ORM queries."""
    return await _introspect_target_schemas(
        conn,
        (schema,),
        default_schema=schema,
        multi_schema=False,
        ignore_tables=ignore_tables,
        type_tables=type_tables,
    )


async def introspect_schemas(
    conn: Pool | Transaction,
    schemas: Sequence[str],
    *,
    default_schema: str = "public",
    ignore_tables: frozenset[str] = frozenset(),
    type_tables: Sequence[AnyTable] = (),
) -> SchemaSnapshot:
    """Introspect multiple schemas into one `SchemaSnapshot` in O(1) flushes (<= 2 RTTs)."""
    return await _introspect_target_schemas(
        conn,
        schemas,
        default_schema=default_schema,
        multi_schema=True,
        ignore_tables=ignore_tables,
        type_tables=type_tables,
    )
