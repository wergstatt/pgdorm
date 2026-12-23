"""Live PostgreSQL `pg_catalog` introspection and snapshot assembly."""

from collections.abc import Sequence

from pgdorm.migrate._catalog._ext_filter import fetch_schemas_rels_and_exts, index_rows_by_rel
from pgdorm.migrate._catalog._from_pg_objects import (
    _collect_policies,
    _introspect_roles_and_grants,
    _resolve_external_fk_targets,
    _resolve_policy_roles,
)
from pgdorm.migrate._catalog._from_pg_tables import (
    _build_table_snapshot,
    _CatalogLookup,
    _filter_target_rels,
    _index_attr_rows,
    _index_descriptions,
    _match_type_tables,
    strip_check_wrapper,
)
from pgdorm.migrate._catalog._pg_catalog import (
    PgAm,
    PgAttrdef,
    PgAttribute,
    PgClass,
    PgCollation,
    PgConstraint,
    PgDescription,
    PgIndex,
    PgNamespace,
    PgPartitionedTable,
    PgPolicy,
    PgType,
)
from pgdorm.migrate._catalog._pooler import as_int, catalog_pipeline, index_constraints
from pgdorm.migrate._catalog._snapshot import SchemaSnapshot
from pgdorm.model import AnyTable, Int4
from pgdorm.query import ResultRow, cast, func, select
from pgdorm.runtime import PipeHandle, Pool, Transaction

__all__ = ["introspect_schema", "introspect_schemas", "strip_check_wrapper"]

_FALSE = False
_PG_CLASS_OID = 1259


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
                cast(PgPolicy.polroles, list[int]),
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
                    pipe.add(select(tbl).columns(cast(pk_c, Int4), cd_c).order_by(pk_c.asc())),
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
