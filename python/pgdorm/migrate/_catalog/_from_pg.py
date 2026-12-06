from collections.abc import Sequence

from pgdorm.migrate._catalog._ext_filter import (
    fetch_schemas_rels_and_exts,
    index_rows_by_rel,
)
from pgdorm.migrate._catalog._from_pg_parse import (
    build_table_snapshot,
    filter_target_rels,
    index_attr_rows,
    strip_check_wrapper,
)
from pgdorm.migrate._catalog._models import SchemaSnapshot, TableSnapshot
from pgdorm.migrate._catalog._pg_catalog import (
    PgAm,
    PgAttrdef,
    PgAttribute,
    PgClass,
    PgConstraint,
    PgIndex,
    PgNamespace,
    PgPartitionedTable,
    PgType,
)
from pgdorm.migrate._catalog._pooler import (
    as_int,
    catalog_pipeline,
    extract_comments,
    index_constraints,
)
from pgdorm.migrate._catalog._view_deps import build_view_deps_query, parse_view_deps
from pgdorm.model import AnyTable
from pgdorm.query import ResultRow, func, lit, select
from pgdorm.runtime import PipeHandle, Pool, Transaction

__all__ = ["introspect_schema", "introspect_schemas", "strip_check_wrapper"]

_FALSE = False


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
    matched: list[tuple[tuple[str, str], AnyTable]] = []
    for tbl in type_tables:
        if not tbl.__pg_is_type_table__:
            continue
        sch = single_schema if single_schema is not None else (tbl.__pg_schema__ or default_schema)
        key = (sch, tbl.__pg_table__)
        if key in present_keys:
            matched.append((key, tbl))
    return matched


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

    # Wave 1 (1 RTT): namespaces, tables across all target schemas, and extension owners.
    existing, rel_rows, ext_owned_oids, exts = await fetch_schemas_rels_and_exts(conn, schemas)
    if multi_schema and not existing:
        return SchemaSnapshot(schema=default_schema, schemas=(), tables={}, extensions=())

    target_rels = filter_target_rels(rel_rows, ignore_tables, ext_owned_oids)
    if not target_rels:
        return SchemaSnapshot(
            schema=default_schema,
            schemas=existing if multi_schema else (),
            tables={},
            extensions=exts,
        )

    table_oids = [r.oid for r in target_rels]
    rel_name_by_oid: dict[int, tuple[str, str]] = {
        r.oid: (r.schema, r.relname) for r in target_rels
    }
    present_keys = {(r.schema, r.relname) for r in target_rels}
    idx_cls = PgClass.alias("idx_cls")
    matched_tts = _match_type_tables(
        type_tables,
        present_keys,
        default_schema=default_schema,
        single_schema=None if multi_schema else default_schema,
    )

    # Wave 2 (1 RTT): fuse ALL pg_catalog reads + TypeTable seed reads across ALL schemas.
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
        for key, tbl in matched_tts:
            pk_c = tbl.__pg_columns__[f"{tbl.__pg_table__}_id"]
            cd_c = tbl.__pg_columns__["code"]
            seed_handles.append(
                (key, pipe.add(select(tbl).columns(pk_c, cd_c).order_by(pk_c.asc())))
            )

    def_map = {(as_int(r[0]), as_int(r[1])): str(r[2]) for r in h_defs.all()}
    con_rows = h_cons.all()
    attname_by_rel, attrs_by_rel = index_attr_rows(h_attrs.all())
    await _resolve_external_fk_targets(conn, con_rows, rel_name_by_oid, attname_by_rel)

    pk_order, pk_names, nn_by_col, cons_by_rel, con_idx_oids = index_constraints(con_rows)
    idxs_by_rel, nnd_by_idx_oid = index_rows_by_rel(h_idxs.all(), con_idx_oids, ext_owned_oids)
    part_by_rel = {relid: (strat, list(attrs)) for relid, strat, attrs in h_parts.all()}
    live_seeds = {
        key: tuple(sorted((str(r[0]), str(r[1])) for r in h.all())) for key, h in seed_handles
    }
    user_type_nsp = {as_int(r[0]): str(r[1]) for r in h_user_types.all()}
    sc_rows = h_schema_comment.all() if h_schema_comment is not None else ()
    tbl_comments, schema_comment = extract_comments(h_tbl_comments.all(), sc_rows)

    tables: dict[str, TableSnapshot] = {
        (f"{rel.schema}.{rel.relname}" if multi_schema else rel.relname): build_table_snapshot(
            rel,
            schema_tag=rel.schema if multi_schema else None,
            attrs=attrs_by_rel[rel.oid],
            col_map=attname_by_rel[rel.oid],
            def_map=def_map,
            pk_nums=pk_order.get(rel.oid, ()),
            pk_name=pk_names.get(rel.oid),
            nn_by_col=nn_by_col,
            con_rows=cons_by_rel[rel.oid],
            idx_rows=idxs_by_rel[rel.oid],
            rel_name_by_oid=rel_name_by_oid,
            attname_by_rel=attname_by_rel,
            nnd_by_idx_oid=nnd_by_idx_oid,
            part_info=part_by_rel.get(rel.oid),
            user_type_nsp=user_type_nsp,
            seeds=live_seeds.get((rel.schema, rel.relname), ()),
            comment=tbl_comments.get(rel.oid),
        )
        for rel in target_rels
    }
    vdeps = parse_view_deps(h_vdeps.all(), rel_name_by_oid, attname_by_rel)
    return SchemaSnapshot(
        schema=default_schema,
        schemas=existing if multi_schema else (),
        tables=tables,
        view_dependencies=vdeps,
        extensions=exts,
        schema_comment=schema_comment,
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
