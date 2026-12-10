from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pgdorm.migrate._catalog._models import (
    FunctionSnapshot,
    IndexSnapshot,
    MigrationError,
    UnmanagedIndexSnapshot,
    ViewSnapshot,
    normalize_sql_expr,
)
from pgdorm.migrate._catalog._pg_catalog import (
    PgAttribute,
    PgClass,
    PgDepend,
    PgExtension,
    PgNamespace,
    PgProc,
)
from pgdorm.migrate._catalog._pooler import (
    as_int,
    as_int_list,
    catalog_pipeline,
    decode_indoptions,
    parse_indexdef_keys,
    unmanaged_index_reason,
)
from pgdorm.migrate._catalog._snapshot import SchemaSnapshot
from pgdorm.query import ResultRow, func, not_exists, select
from pgdorm.runtime import Pool, Transaction

_FALSE = False


def build_ext_owner_map(
    ext_rows: Sequence[ResultRow], dep_rows: Sequence[ResultRow]
) -> dict[int, str]:
    ext_name_by_oid = {as_int(r[0]): str(r[1]) for r in ext_rows}
    return {
        as_int(r[0]): ext_name_by_oid[as_int(r[1])]
        for r in dep_rows
        if as_int(r[1]) in ext_name_by_oid
    }


def filter_extension_rels(
    raw_rels: Sequence[ResultRow], ext_owner_by_oid: Mapping[int, str]
) -> tuple[list[ResultRow], tuple[tuple[str, str], ...]]:
    ext_owned_tables = tuple(
        sorted(
            (str(name_raw), ext_owner_by_oid[as_int(oid_raw)])
            for oid_raw, name_raw, kind_raw, is_part_raw, *_ in raw_rels
            if as_int(oid_raw) in ext_owner_by_oid
            and str(kind_raw) in ("r", "p")
            and not bool(is_part_raw)
        )
    )
    return [r for r in raw_rels if as_int(r[0]) not in ext_owner_by_oid], ext_owned_tables


async def fetch_existing_schemas(
    conn: Pool | Transaction, schemas: Sequence[str]
) -> tuple[str, ...]:
    if not schemas:  # pragma: no cover
        return ()
    rows = await conn.all(
        select(PgNamespace)
        .columns(PgNamespace.nspname)
        .where(PgNamespace.nspname.in_any(list(schemas)))
        .order_by(PgNamespace.nspname.asc())
    )
    return tuple(str(r[0]) for r in rows)


async def extension_installed(conn: Pool | Transaction, extname: str) -> bool:
    """Return whether PostgreSQL extension `extname` is installed in `pg_catalog.pg_extension`."""
    row = await conn.one_or_none(
        select(PgExtension).columns(PgExtension.extname).where(PgExtension.extname == extname)
    )
    return row is not None


type _ExtFkRef = tuple[str, str, str, str, str, tuple[str, ...]]


def _collect_external_fk_refs(desired: SchemaSnapshot) -> list[_ExtFkRef]:
    internal = {(tbl.schema or desired.schema, tbl.name) for tbl in desired.tables.values()}
    return [
        (t_schema, tbl.name, fk.name, r_schema, fk.ref_table, fk.ref_columns)
        for tbl in desired.tables.values()
        for t_schema in (tbl.schema or desired.schema,)
        for fk in tbl.foreign_keys
        for r_schema in (fk.ref_schema or t_schema,)
        if (r_schema, fk.ref_table) not in internal
    ]


def _verify_external_fk_refs(
    ext_refs: Sequence[_ExtFkRef],
    oid_by_key: Mapping[tuple[str, str], int],
    cols_by_oid: Mapping[int, set[str]],
) -> None:
    for t_schema, t_name, fk_name, r_schema, r_table, r_cols in ext_refs:
        oid = oid_by_key.get((r_schema, r_table))
        if oid is None:
            raise MigrationError(
                f"External FK {fk_name!r} on {t_schema}.{t_name} references missing table "
                f"{r_schema}.{r_table!r}."
            )
        missing_cols = [c for c in r_cols if c not in cols_by_oid.get(oid, set())]
        if missing_cols:  # pragma: no cover - defensive missing-column guard
            raise MigrationError(
                f"External FK {fk_name!r} on {t_schema}.{t_name} references missing column(s) "
                f"{missing_cols!r} on {r_schema}.{r_table!r}."
            )


async def validate_external_fks(conn: Pool | Transaction, desired: SchemaSnapshot) -> None:
    """Verify FKs targeting tables outside `desired.tables` exist in `pg_catalog`."""
    ext_refs = _collect_external_fk_refs(desired)
    if not ext_refs:
        return
    rel_rows = await conn.all(
        select(PgClass)
        .columns(PgClass.oid, PgNamespace.nspname, PgClass.relname)
        .join(PgNamespace)
        .where(
            PgNamespace.nspname.in_any(sorted({r[3] for r in ext_refs}))
            & PgClass.relname.in_any(sorted({r[4] for r in ext_refs}))
            & PgClass.relkind.in_any(["r", "p"])
        )
    )
    oid_by_key = {(str(r[1]), str(r[2])): as_int(r[0]) for r in rel_rows}
    cols_by_oid: dict[int, set[str]] = defaultdict(set)
    if found_oids := sorted(oid_by_key.values()):
        attr_rows = await conn.all(
            select(PgAttribute)
            .columns(PgAttribute.attrelid, PgAttribute.attname)
            .where(
                PgAttribute.attrelid.in_any(found_oids)
                & (PgAttribute.attnum > 0)
                & (PgAttribute.attisdropped == _FALSE)
            )
        )
        for relid, attname in attr_rows:
            cols_by_oid[as_int(relid)].add(str(attname))
    _verify_external_fk_refs(ext_refs, oid_by_key, cols_by_oid)


@dataclass(frozen=True, kw_only=True, slots=True)
class IntrospectedRel:
    oid: int
    schema: str
    relname: str
    relpersistence: str
    rls_enabled: bool = False
    rls_forced: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class CatalogDiscovery:
    existing: tuple[str, ...]
    rels: list[IntrospectedRel]
    ext_owners: dict[int, str]
    extensions: tuple[str, ...]
    views: tuple[ViewSnapshot, ...]
    functions: tuple[FunctionSnapshot, ...]


async def fetch_schemas_rels_and_exts(
    conn: Pool | Transaction, schemas: Sequence[str]
) -> CatalogDiscovery:
    """Pass 1: fetch namespaces, tables, views, routines, and extension owners in 1 RTT."""
    schema_list = list(dict.fromkeys(schemas))
    ext_proc_dep = PgDepend.alias("ext_proc_dep")
    async with catalog_pipeline(conn) as pipe:
        h_ns = pipe.add(
            select(PgNamespace)
            .columns(PgNamespace.nspname)
            .where(PgNamespace.nspname.in_any(schema_list))
            .order_by(PgNamespace.nspname.asc())
        )
        h_rels = pipe.add(
            select(PgClass)
            .columns(
                PgClass.oid,
                PgNamespace.nspname,
                PgClass.relname,
                PgClass.relpersistence,
                PgClass.relrowsecurity,
                PgClass.relforcerowsecurity,
            )
            .join(PgNamespace)
            .where(
                PgNamespace.nspname.in_any(schema_list)
                & PgClass.relkind.in_any(["r", "p"])
                & (PgClass.relispartition == _FALSE)
            )
            .order_by(PgNamespace.nspname.asc(), PgClass.relname.asc())
        )
        h_views = pipe.add(
            select(PgClass)
            .columns(
                PgClass.oid,
                PgNamespace.nspname,
                PgClass.relname,
                PgClass.relkind,
                func("pg_catalog.pg_get_viewdef", PgClass.oid),
            )
            .join(PgNamespace)
            .where(PgNamespace.nspname.in_any(schema_list) & PgClass.relkind.in_any(["v", "m"]))
            .order_by(PgNamespace.nspname.asc(), PgClass.relname.asc())
        )
        # Filter aggregates (`prokind = 'a'`) and extension routines before `pg_get_functiondef`.
        h_procs = pipe.add(
            select(PgProc)
            .columns(
                PgNamespace.nspname,
                PgProc.proname,
                func("pg_catalog.pg_get_function_identity_arguments", PgProc.oid),
                func("pg_catalog.pg_get_functiondef", PgProc.oid),
            )
            .join(PgNamespace)
            .where(
                PgNamespace.nspname.in_any(schema_list)
                & PgProc.prokind.in_any(["f", "p"])
                & not_exists(
                    select(ext_proc_dep).where(
                        (ext_proc_dep.objid == PgProc.oid) & (ext_proc_dep.deptype == "e")
                    )
                )
            )
            .order_by(PgNamespace.nspname.asc(), PgProc.proname.asc(), PgProc.oid.asc())
        )
        h_ext_deps = pipe.add(
            select(PgDepend)
            .columns(PgDepend.objid, PgDepend.refobjid)
            .where(PgDepend.deptype == "e")
        )
        h_exts = pipe.add(
            select(PgExtension)
            .columns(PgExtension.oid, PgExtension.extname)
            .order_by(PgExtension.extname.asc())
        )
    ext_rows = h_exts.all()
    ext_owners = build_ext_owner_map(ext_rows, h_ext_deps.all())
    existing = tuple(str(r[0]) for r in h_ns.all())
    rels = [
        IntrospectedRel(
            oid=as_int(r[0]),
            schema=str(r[1]),
            relname=str(r[2]),
            relpersistence=str(r[3]),
            rls_enabled=bool(r[4]),
            rls_forced=bool(r[5]),
        )
        for r in h_rels.all()
    ]
    views = tuple(
        ViewSnapshot(
            schema=str(r[1]),
            name=str(r[2]),
            materialized=(str(r[3]) == "m"),
            definition=str(r[4] or ""),
        )
        for r in h_views.all()
        if as_int(r[0]) not in ext_owners
    )
    functions = tuple(
        sorted(
            (
                FunctionSnapshot(
                    schema=str(r[0]),
                    name=str(r[1]),
                    identity_args=str(r[2] or ""),
                    definition=str(r[3] or ""),
                )
                for r in h_procs.all()
            ),
            key=lambda fn: fn.key,
        )
    )
    return CatalogDiscovery(
        existing=existing,
        rels=rels,
        ext_owners=ext_owners,
        extensions=tuple(str(r[1]) for r in ext_rows),
        views=views,
        functions=functions,
    )


def classify_table_indexes(
    idx_rows: Sequence[ResultRow], col_map: dict[int, str]
) -> tuple[tuple[IndexSnapshot, ...], tuple[UnmanagedIndexSnapshot, ...]]:
    indexes: list[IndexSnapshot] = []
    unmanaged: list[UnmanagedIndexSnapshot] = []
    for row in idx_rows:
        iname, am_str, nkey, natts = str(row[2]), str(row[10]), as_int(row[5]), as_int(row[4])
        key_attnums = as_int_list(row[3])[:nkey]
        if (reason := unmanaged_index_reason(am_str, key_attnums, natts, nkey)) is not None:
            unmanaged.append(
                UnmanagedIndexSnapshot(
                    name=iname, access_method=am_str, indexdef=str(row[11]), reason=reason
                )
            )
            continue
        ords = decode_indoptions(as_int_list(row[12]) if len(row) > 12 else [], nkey)
        where = normalize_sql_expr(str(row[9]) if row[9] is not None else None)
        cols, raw_exprs, opclass = parse_indexdef_keys(str(row[11]), key_attnums, col_map)
        norm_exprs = tuple(normalize_sql_expr(e) if e is not None else None for e in raw_exprs)
        indexes.append(
            IndexSnapshot(
                name=iname,
                columns=cols,
                column_orders=ords,
                unique=bool(row[6]),
                nulls_not_distinct=bool(row[13]) if len(row) > 13 else False,
                where_sql=where,
                valid=bool(row[8]),
                using=am_str,
                opclass=opclass,
                exprs=norm_exprs,
            )
        )
    return (
        tuple(sorted(indexes, key=lambda i: i.name)),
        tuple(sorted(unmanaged, key=lambda i: i.name)),
    )


def index_rows_by_rel(
    idx_rows: Sequence[ResultRow],
    con_idx_oids: set[int],
    ext_owned_oids: Mapping[int, str],
) -> tuple[dict[int, list[ResultRow]], dict[int, bool]]:
    idxs_by_rel: dict[int, list[ResultRow]] = defaultdict(list)
    nnd_by_idx_oid: dict[int, bool] = {}
    for idx_row in idx_rows:
        idx_oid = as_int(idx_row[1])
        if idx_oid in ext_owned_oids:  # pragma: no cover - extension-owned index guard
            continue
        nnd_by_idx_oid[idx_oid] = bool(idx_row[13]) if len(idx_row) > 13 else False
        if idx_oid not in con_idx_oids:
            idxs_by_rel[as_int(idx_row[0])].append(idx_row)
    return idxs_by_rel, nnd_by_idx_oid


def classify_pg_types(
    type_rows: Sequence[ResultRow], table_names: set[str], *, schema: str
) -> tuple[list[int], dict[int, str], frozenset[str], frozenset[str]]:
    enum_oids: list[int] = []
    enum_names: dict[int, str] = {}
    domains: set[str] = set()
    composites: set[str] = set()
    for toid_raw, tname_raw, tty_raw in type_rows:
        toid_i, tname_s, tty_s = as_int(toid_raw), str(tname_raw), str(tty_raw)
        if tty_s == "e":
            enum_oids.append(toid_i)
            enum_names[toid_i] = f"{schema}.{tname_s}"
        elif tty_s == "d":
            domains.add(tname_s)
        elif tty_s == "c" and tname_s not in table_names and not tname_s.startswith("_"):
            composites.add(tname_s)
    return enum_oids, enum_names, frozenset(domains), frozenset(composites)
