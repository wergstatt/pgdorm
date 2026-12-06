"""Live PostgreSQL onboarding audit & `pg_depend` extension auto-discovery."""

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from pgdorm.migrate._assimilate._audit import CatalogExtras, OnboardingReport, analyze_onboarding
from pgdorm.migrate._assimilate._audit_pg import introspect_catalog_extras
from pgdorm.migrate._catalog import (
    FunctionSnapshot,
    PgClass,
    PgDepend,
    PgExtension,
    PgNamespace,
    PgProc,
    PgType,
    SchemaSnapshot,
    TriggerSnapshot,
    ViewSnapshot,
    as_int,
    build_ext_owner_map,
    catalog_pipeline,
    find_live_cross_boundary_fks,
    introspect_schema,
    introspect_schemas,
)
from pgdorm.migrate._plan import sync_object_mirror
from pgdorm.query import select
from pgdorm.runtime import Pool, Transaction


async def discover_required_extensions(
    conn: Pool | Transaction, schemas: Sequence[str]
) -> tuple[str, ...]:
    """Discover required extensions via `pg_depend` (`deptype IN ('n','a')` -> `deptype = 'e'`)."""
    managed = tuple(dict.fromkeys(schemas))
    if not managed:
        return ()
    async with catalog_pipeline(conn) as pipe:
        h_rels = pipe.add(
            select(PgClass)
            .columns(PgClass.oid)
            .join(PgNamespace)
            .where(PgNamespace.nspname.in_any(list(managed)))
        )
        h_procs = pipe.add(
            select(PgProc)
            .columns(PgProc.oid)
            .join(PgNamespace)
            .where(PgNamespace.nspname.in_any(list(managed)))
        )
        h_types = pipe.add(
            select(PgType)
            .columns(PgType.oid)
            .join(PgNamespace)
            .where(PgNamespace.nspname.in_any(list(managed)))
        )
        h_exts = pipe.add(
            select(PgExtension)
            .columns(PgExtension.oid, PgExtension.extname)
            .order_by(PgExtension.extname.asc())
        )
        h_ext_deps = pipe.add(
            select(PgDepend)
            .columns(PgDepend.objid, PgDepend.refobjid)
            .where(PgDepend.deptype == "e")
        )
    ext_owner_by_oid = build_ext_owner_map(h_exts.all(), h_ext_deps.all())
    user_oids = sorted(
        oid
        for oid in (
            *(as_int(r[0]) for r in h_rels.all()),
            *(as_int(r[0]) for r in h_procs.all()),
            *(as_int(r[0]) for r in h_types.all()),
        )
        if oid not in ext_owner_by_oid
    )
    if not user_oids or not ext_owner_by_oid:
        return ()
    dep_rows = await conn.all(
        select(PgDepend)
        .columns(PgDepend.refobjid)
        .where(PgDepend.objid.in_any(user_oids) & PgDepend.deptype.in_any(["n", "a"]))
    )
    required = {
        ext_owner_by_oid[as_int(r[0])]
        for r in dep_rows
        if as_int(r[0]) in ext_owner_by_oid and ext_owner_by_oid[as_int(r[0])] != "plpgsql"
    }
    return tuple(sorted(required))


async def audit_schema(
    conn: Pool | Transaction,
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    ignore_tables: frozenset[str] = frozenset(),
    include_definitions: bool = True,
) -> OnboardingReport:
    """Inspect a live PostgreSQL schema and return a full assimilation readiness report."""
    target_schema = schema or (conn._search_path if isinstance(conn, Pool) else None) or "public"
    managed = tuple(dict.fromkeys(schemas)) if schemas else (target_schema,)
    snap = (
        await introspect_schemas(
            conn, managed, default_schema=target_schema, ignore_tables=ignore_tables
        )
        if len(managed) > 1
        else await introspect_schema(conn, managed[0], ignore_tables=ignore_tables)
    )
    extras = await introspect_catalog_extras(
        conn, target_schema, include_definitions=include_definitions
    )
    cross_fks = await find_live_cross_boundary_fks(conn, managed)
    req_exts = await discover_required_extensions(conn, managed)
    extras = replace(extras, cross_boundary_fks=cross_fks, required_extensions=req_exts)
    return analyze_onboarding(snap, extras, ignore_tables=ignore_tables)


def recover_catalog_objects(
    schema: str, extras: CatalogExtras, migrations_dir: Path | str | None
) -> tuple[Path, ...]:
    """Write non-extension functions, views, matviews, and triggers to the canonical SQL mirror."""
    if migrations_dir is None:
        return ()
    obj_snap = SchemaSnapshot(
        schema=schema,
        tables={},
        functions=tuple(
            FunctionSnapshot(
                schema=schema,
                name=r.name,
                identity_args=r.identity_args,
                definition=r.definition,
            )
            for r in extras.routines
            if r.definition
        ),
        views=tuple(
            ViewSnapshot(
                schema=schema,
                name=v.name,
                materialized=v.materialized,
                definition=v.definition,
            )
            for v in extras.views
            if v.definition
        ),
        triggers=tuple(
            TriggerSnapshot(schema=schema, table=t.table, name=t.name, definition=t.definition)
            for t in extras.triggers
            if t.definition
        ),
    )
    res = sync_object_mirror(obj_snap, migrations_dir, prune=False)
    return tuple(sorted((*res.written, *res.unchanged)))
