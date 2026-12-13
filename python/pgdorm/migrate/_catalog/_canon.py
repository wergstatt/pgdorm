import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from pgdorm._pgdorm import RustCompiledDdl, create_extension_ddl, ddl_as_query
from pgdorm.enums import IndexMethod, IndexOrder
from pgdorm.migrate._catalog._from_pg import introspect_schemas, strip_check_wrapper
from pgdorm.migrate._catalog._models import (
    CheckSnapshot,
    DdlColSpec,
    FunctionSnapshot,
    IndexSnapshot,
    TableSnapshot,
    TemporalSnapshot,
    TriggerSnapshot,
    UniqueSnapshot,
    ViewSnapshot,
    normalize_sql_expr,
)
from pgdorm.migrate._catalog._pg_catalog import (
    PgAttrdef,
    PgAttribute,
    PgClass,
    PgConstraint,
    PgIndex,
    PgNamespace,
    PgProc,
)
from pgdorm.migrate._catalog._pooler import (
    as_int,
    as_int_list,
    parse_indexdef_keys,
    pooler_search_path,
)
from pgdorm.migrate._catalog._snapshot import SchemaSnapshot
from pgdorm.model import EXTENSION_SCHEMA, DdlFkSpec, SchemaLintError
from pgdorm.query import ResultRow, func, select
from pgdorm.runtime import Pool

_FUNC_CALL_RE = re.compile(r"(?:([A-Za-z_][A-Za-z0-9_$]*)\s*\.\s*)?([A-Za-z_][A-Za-z0-9_$]*)\s*\(")
_SQL_SYNTAX_CALLS: frozenset[str] = frozenset(
    {
        "array",
        "cast",
        "coalesce",
        "extract",
        "greatest",
        "least",
        "nullif",
        "overlay",
        "position",
        "row",
        "substring",
        "trim",
        "values",
    }
)
_VOLATILITY_LABELS: Mapping[str, str] = frozendict(
    {"i": "IMMUTABLE", "s": "STABLE", "v": "VOLATILE"}
)

type _ColDdlKey = tuple[str, str, bool, bool, bool, str | None, str | None, bool]
type _ChkDdlKey = tuple[str, str]
type _IdxDdlKey = tuple[str, tuple[str, ...], str | None, tuple[str | None, ...], str, str | None]
type _TableDdlKey = tuple[tuple[_ColDdlKey, ...], tuple[_ChkDdlKey, ...], tuple[_IdxDdlKey, ...]]
type _CanonCacheKey = tuple[int, str, str, bool, _TableDdlKey]
type _PkFuncCheck = tuple[str, str, tuple[tuple[str | None, str], ...]]
type _CixTarget = tuple[str, str, bool, bool]


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateIndexDdlSpec:
    schema: str
    table: str
    name: str
    columns: list[str]
    unique: bool = False
    nulls_not_distinct: bool = False
    concurrently: bool = False
    where_sql: str | None = None
    column_orders: Sequence[IndexOrder] | None = None
    using: IndexMethod | None = None
    opclass: str | None = None
    exprs: list[str | None] = field(default_factory=list)


@dataclass(frozen=True, kw_only=True, slots=True)
class _CanonTableResult:
    defaults: frozendict[str, str]
    checks: frozendict[str, str]
    index_wheres: frozendict[str, str] = frozendict()
    index_exprs: frozendict[str, tuple[str | None, ...]] = frozendict()
    index_opclasses: frozendict[str, str | None] = frozendict()


_MAX_CANON_CACHE = 4096
_CANON_CACHE: dict[_CanonCacheKey, _CanonTableResult] = {}


def clear_canon_cache() -> None:
    _CANON_CACHE.clear()


def _table_ddl_key(tbl: TableSnapshot) -> _TableDdlKey:
    return (
        tuple(
            (
                c.name,
                c.pg_type,
                c.nullable,
                c.primary_key,
                c.identity,
                c.default_sql,
                c.generated_expr,
                c.generated_stored,
            )
            for c in tbl.columns
        ),
        tuple((chk.name, chk.expr_sql) for chk in tbl.checks),
        tuple(
            (idx.name, idx.columns, idx.where_sql, idx.exprs, idx.using, idx.opclass)
            for idx in tbl.indexes
        ),
    )


def can_canon_index_exprs(exprs: tuple[str | None, ...], declared_funcs: frozenset[str]) -> bool:
    return any(exprs) and all(
        fschema in (None, "pg_catalog") and fname not in declared_funcs
        for expr in exprs
        if expr is not None
        for fschema, fname in extract_default_func_names(expr)
    )


def can_canon_index_opclass(opclass: str | None, *, has_pg_trgm: bool) -> bool:
    if opclass is None:
        return False
    if opclass in ("gin_trgm_ops", "gist_trgm_ops"):
        return has_pg_trgm
    return True


def _build_scratch_index_ddl(
    tbl_idx: int,
    idx_pos: int,
    tbl: TableSnapshot,
    idx: IndexSnapshot,
    declared_funcs: frozenset[str],
    *,
    has_pg_trgm: bool,
) -> tuple[str, RustCompiledDdl, bool, bool] | None:
    canon_exprs = can_canon_index_exprs(idx.exprs, declared_funcs)
    canon_opclass = (not any(idx.exprs) or canon_exprs) and can_canon_index_opclass(
        idx.opclass, has_pg_trgm=has_pg_trgm
    )
    if idx.where_sql is None and not canon_exprs and not canon_opclass:
        return None
    cix_name = f"_pgdorm_cix_{tbl_idx}_{idx_pos}"
    cols = list(idx.columns) if canon_exprs or not any(idx.exprs) else [tbl.columns[0].name]
    ddl = RustCompiledDdl.create_index(
        CreateIndexDdlSpec(
            schema="pg_temp",
            table=f"_pgdorm_canon_{tbl_idx}",
            name=cix_name,
            columns=cols,
            where_sql=idx.where_sql,
            using=IndexMethod(idx.using.lower()) if canon_opclass else None,
            opclass=idx.opclass if canon_opclass else None,
            exprs=list(idx.exprs) if canon_exprs else [],
        )
    )
    return cix_name, ddl, canon_exprs, canon_opclass


def _scratch_index_ddls(
    uncached: Sequence[tuple[str, TableSnapshot, _CanonCacheKey]],
    declared_funcs: frozenset[str] = frozenset(),
    *,
    has_pg_trgm: bool = True,
) -> tuple[list[RustCompiledDdl], dict[str, _CixTarget]]:
    ddls: list[RustCompiledDdl] = []
    cix_to_target: dict[str, _CixTarget] = {}
    for tbl_idx, (tname, tbl, _) in enumerate(uncached):
        for idx_pos, idx in enumerate(tbl.indexes):
            built = _build_scratch_index_ddl(
                tbl_idx, idx_pos, tbl, idx, declared_funcs, has_pg_trgm=has_pg_trgm
            )
            if built is None:
                continue
            cix_name, ddl, canon_exprs, canon_opclass = built
            cix_to_target[cix_name] = (tname, idx.name, canon_exprs, canon_opclass)
            ddls.append(ddl)
    return ddls, cix_to_target


def _parse_canon_index_rows(
    rows: Sequence[ResultRow],
    cix_to_target: Mapping[str, _CixTarget],
    col_map_by_rel: Mapping[str, dict[int, str]],
    wheres_by_table: dict[str, dict[str, str]],
    exprs_by_table: dict[str, dict[str, tuple[str | None, ...]]],
    opclasses_by_table: dict[str, dict[str, str | None]],
) -> None:
    for rel, cix_name, raw_indkey, raw_nkey, raw_pred, raw_indexdef in rows:
        tname, orig_idx_name, canon_exprs, canon_opclass = cix_to_target[str(cix_name)]
        if raw_pred is not None and (norm_where := normalize_sql_expr(str(raw_pred))) is not None:
            wheres_by_table[tname][orig_idx_name] = norm_where
        if not canon_exprs and not canon_opclass:
            continue
        key_attnums = as_int_list(raw_indkey)[: as_int(raw_nkey)]
        _, raw_exprs, canon_oc = parse_indexdef_keys(
            str(raw_indexdef), key_attnums, col_map_by_rel.get(str(rel), {})
        )
        if canon_exprs and raw_exprs:  # pragma: no branch
            exprs_by_table[tname][orig_idx_name] = tuple(
                normalize_sql_expr(e) if e is not None else None for e in raw_exprs
            )
        if canon_opclass:
            opclasses_by_table[tname][orig_idx_name] = canon_oc


def _collect_pk_func_checks(tables: Iterable[TableSnapshot]) -> tuple[list[_PkFuncCheck], set[str]]:
    pk_checks: list[_PkFuncCheck] = []
    all_names: set[str] = set()
    for tbl in tables:
        part_cols = frozenset(tbl.partition_by.columns) if tbl.partition_by else frozenset()
        for c in tbl.columns:
            if (
                c.primary_key
                and c.name not in part_cols
                and not c.identity
                and c.generated_expr is None
                and c.default_sql is not None
                and (refs := extract_default_func_names(c.default_sql))
            ):
                pk_checks.append((tbl.name, c.name, refs))
                all_names.update(fname for _, fname in refs)
    return pk_checks, all_names


def _verify_proc_volatilities(
    rows: Sequence[ResultRow], pk_checks: Sequence[_PkFuncCheck], schema: str
) -> None:
    vol_map: dict[tuple[str, str], str] = {}
    for nsp, name, vol in rows:
        key = (str(nsp).lower(), str(name).lower())
        if vol_map.get(key) != "v":
            vol_map[key] = str(vol)
    for tname, cname, refs in pk_checks:
        check_pk_func_volatility(tname, cname, refs, vol_map, schema)


def _apply_canon_results(
    desired: SchemaSnapshot, results: Mapping[str, _CanonTableResult]
) -> SchemaSnapshot:
    new_tables: dict[str, TableSnapshot] = {}
    for tname, tbl in desired.tables.items():
        if (res := results.get(tname)) is None:
            new_tables[tname] = tbl
            continue
        new_tables[tname] = replace(
            tbl,
            columns=tuple(
                replace(
                    c,
                    default_sql=res.defaults.get(c.name, c.default_sql)
                    if (c.default_sql is not None and not c.identity and c.generated_expr is None)
                    else c.default_sql,
                    generated_expr=res.defaults.get(c.name, c.generated_expr)
                    if c.generated_expr is not None
                    else None,
                )
                for c in tbl.columns
            ),
            checks=tuple(
                replace(chk, expr_sql=res.checks.get(chk.name, chk.expr_sql)) for chk in tbl.checks
            ),
            indexes=tuple(
                replace(
                    idx,
                    where_sql=res.index_wheres.get(idx.name, idx.where_sql),
                    exprs=res.index_exprs.get(idx.name, idx.exprs),
                    opclass=res.index_opclasses.get(idx.name, idx.opclass),
                )
                for idx in tbl.indexes
            ),
        )
    return replace(desired, tables=new_tables)


async def _fetch_uncached_canon(
    pool: Pool,
    uncached: Sequence[tuple[str, TableSnapshot, _CanonCacheKey]],
    schema: str,
    declared_funcs: frozenset[str] = frozenset(),
    *,
    has_pg_trgm: bool = True,
) -> dict[str, _CanonTableResult]:
    pk_checks, all_names = _collect_pk_func_checks(tbl for _, tbl, _ in uncached)
    scratch_to_orig = {f"_pgdorm_canon_{idx}": tname for idx, (tname, _, _) in enumerate(uncached)}
    idx_ddls, cix_to_target = _scratch_index_ddls(uncached, declared_funcs, has_pg_trgm=has_pg_trgm)

    # Single 1-RTT fused pipeline: BEGIN + optional search_path + optional pg_proc lookup +
    # CREATE TEMP TABLE ... ON COMMIT DROP + scratch indexes + catalog SELECTs + COMMIT.
    async with (
        pool.transaction(local_settings=pooler_search_path(pool)) as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        proc_handle = (
            pipe.add(
                select(PgProc)
                .join(PgNamespace)
                .columns(PgNamespace.nspname, PgProc.proname, PgProc.provolatile)
                .where(PgProc.proname.in_any(sorted(all_names)))
                .allow_seq_scan(reason="catalog lookup of PK default function volatility")
            )
            if all_names
            else None
        )
        for scratch, (_, tbl, _) in zip(scratch_to_orig, uncached, strict=True):
            ddl = RustCompiledDdl.create_temp_scratch(
                scratch, list(tbl.columns), [(chk.name, chk.expr_sql) for chk in tbl.checks]
            )
            pipe._add_compiled(ddl_as_query(ddl))
        for idx_ddl in idx_ddls:
            pipe._add_compiled(ddl_as_query(idx_ddl))
        scratch_rel = (PgClass.relnamespace == func("pg_catalog.pg_my_temp_schema")) & (
            PgClass.relname.in_any(list(scratch_to_orig))
        )
        attrs = pipe.add(
            select(PgAttribute)
            .join(PgClass)
            .columns(PgClass.relname, PgAttribute.attnum, PgAttribute.attname)
            .where(scratch_rel & (PgAttribute.attnum > 0))
            .allow_seq_scan(reason="catalog lookup of freshly created temp tables")
        )
        defaults = pipe.add(
            select(PgAttrdef)
            .join(PgClass)
            .columns(
                PgClass.relname,
                PgAttrdef.adnum,
                func("pg_catalog.pg_get_expr", PgAttrdef.adbin, PgAttrdef.adrelid),
            )
            .where(scratch_rel)
            .allow_seq_scan(reason="catalog lookup of freshly created temp tables")
        )
        checks = pipe.add(
            select(PgConstraint)
            .join(PgClass)
            .columns(
                PgClass.relname,
                PgConstraint.conname,
                func("pg_catalog.pg_get_constraintdef", PgConstraint.oid),
            )
            .where(scratch_rel & (PgConstraint.contype == "c"))
            .allow_seq_scan(reason="catalog lookup of freshly created temp tables")
        )
        idx_cls = PgClass.alias("idx_cls")
        idxs_handle = (
            pipe.add(
                select(PgIndex)
                .join(PgClass, via=PgIndex.indrelid)
                .join(idx_cls, via=PgIndex.indexrelid)
                .columns(
                    PgClass.relname,
                    idx_cls.relname,
                    PgIndex.indkey,
                    PgIndex.indnkeyatts,
                    func("pg_catalog.pg_get_expr", PgIndex.indpred, PgIndex.indrelid),
                    func("pg_catalog.pg_get_indexdef", PgIndex.indexrelid),
                )
                .where(scratch_rel)
                .allow_seq_scan(reason="catalog lookup of freshly created temp scratch indexes")
            )
            if cix_to_target
            else None
        )

    if proc_handle is not None:
        _verify_proc_volatilities(proc_handle.all(), pk_checks, schema)

    attname: dict[tuple[str, int], str] = {}
    col_map_by_rel: dict[str, dict[int, str]] = {}
    for rel, num, name in attrs.all():
        rel_s, num_i, name_s = str(rel), as_int(num), str(name)
        attname[(rel_s, num_i)] = name_s
        col_map_by_rel.setdefault(rel_s, {})[num_i] = name_s
    defs_by_table: dict[str, dict[str, str]] = {tname: {} for tname, _, _ in uncached}
    checks_by_table: dict[str, dict[str, str]] = {tname: {} for tname, _, _ in uncached}
    wheres_by_table: dict[str, dict[str, str]] = {tname: {} for tname, _, _ in uncached}
    exprs_by_table: dict[str, dict[str, tuple[str | None, ...]]] = {
        tname: {} for tname, _, _ in uncached
    }
    opclasses_by_table: dict[str, dict[str, str | None]] = {tname: {} for tname, _, _ in uncached}
    for rel, num, expr in defaults.all():
        if (norm := normalize_sql_expr(str(expr))) is not None:  # pragma: no branch
            defs_by_table[scratch_to_orig[str(rel)]][attname[(str(rel), as_int(num))]] = norm
    for rel, conname, condef in checks.all():
        checks_by_table[scratch_to_orig[str(rel)]][str(conname)] = strip_check_wrapper(str(condef))
    if idxs_handle is not None:
        _parse_canon_index_rows(
            idxs_handle.all(),
            cix_to_target,
            col_map_by_rel,
            wheres_by_table,
            exprs_by_table,
            opclasses_by_table,
        )

    fetched: dict[str, _CanonTableResult] = {}
    for tname, _, cache_key in uncached:
        table_res = _CanonTableResult(
            defaults=frozendict(defs_by_table[tname]),
            checks=frozendict(checks_by_table[tname]),
            index_wheres=frozendict(wheres_by_table[tname]),
            index_exprs=frozendict(exprs_by_table[tname]),
            index_opclasses=frozendict(opclasses_by_table[tname]),
        )
        if len(_CANON_CACHE) >= _MAX_CANON_CACHE:  # pragma: no cover - eviction guard
            _CANON_CACHE.clear()
        _CANON_CACHE[cache_key] = table_res
        fetched[tname] = table_res
    return fetched


class _CanonRollbackError(Exception):
    pass


def _abort_canon() -> None:
    raise _CanonRollbackError


@dataclass(frozen=True, kw_only=True, slots=True)
class _CanonTableSpec:
    schema: str
    name: str
    columns: Sequence[DdlColSpec]
    pk_columns: list[str]
    uniques: Sequence[UniqueSnapshot] = ()
    temporals: Sequence[TemporalSnapshot] = ()
    fks: Sequence[DdlFkSpec] = ()
    checks: Sequence[CheckSnapshot] = ()
    partition_by: None = None


_PLAIN_TRG_RE = re.compile(r"^(\s*CREATE)(\s+TRIGGER\b)", re.IGNORECASE)


def _index_func_names(desired: SchemaSnapshot) -> frozenset[str]:
    names: set[str] = set()
    for tbl in desired.tables.values():
        for idx in tbl.indexes:
            for expr in idx.exprs:
                if expr:
                    names.update(fn for _, fn in extract_default_func_names(expr))
    return frozenset(names)


def _append_prog_index_ddls(
    desired: SchemaSnapshot, declared_funcs: frozenset[str], ddls: list[RustCompiledDdl]
) -> set[tuple[str, str]]:
    """Emit functional indexes skipped by temp-table canon so PG canonicalizes exprs + opclass."""
    created: set[tuple[str, str]] = set()
    for tname, tbl in desired.tables.items():
        t_schema = tbl.schema or desired.schema
        for idx in tbl.indexes:
            if not any(idx.exprs) or can_canon_index_exprs(idx.exprs, declared_funcs):
                continue
            ddls.append(
                RustCompiledDdl.create_index(
                    CreateIndexDdlSpec(
                        schema=t_schema,
                        table=tbl.name,
                        name=idx.name,
                        columns=list(idx.columns),
                        unique=idx.unique,
                        nulls_not_distinct=idx.nulls_not_distinct,
                        where_sql=idx.where_sql,
                        using=IndexMethod(idx.using.lower()) if idx.using else None,
                        opclass=idx.opclass,
                        exprs=list(idx.exprs),
                    )
                )
            )
            created.add((tname, idx.name))
    return created


def _canon_programmable_ddls(
    desired: SchemaSnapshot, installed_extensions: frozenset[str] | None
) -> tuple[list[RustCompiledDdl], set[tuple[str, str]]]:
    ddls: list[RustCompiledDdl] = []
    if installed_extensions is not None:
        ddls.extend(
            create_extension_ddl(ext, EXTENSION_SCHEMA)
            for ext in desired.extensions
            if ext not in installed_extensions
        )
    all_schemas = sorted(
        {
            *desired.schemas,
            *(t.schema or desired.schema for t in desired.tables.values()),
            *(f.schema for f in desired.functions),
            *(v.schema for v in desired.views),
            *(tr.schema for tr in desired.triggers),
        }
    )
    ddls.extend(
        RustCompiledDdl.create_schema(sch, if_not_exists=True)
        for sch in all_schemas
        if sch != "public"
    )
    idx_fns = _index_func_names(desired)
    pre_fns = [fn for fn in desired.functions if fn.name.lower() in idx_fns]
    post_fns = [fn for fn in desired.functions if fn.name.lower() not in idx_fns]
    ddls.extend(RustCompiledDdl.legacy_routine(fn.definition) for fn in pre_fns)
    for tbl in desired.tables.values():
        cols = [
            DdlColSpec(name=c.name, pg_type=c.pg_type, nullable=c.nullable) for c in tbl.columns
        ]
        ddls.append(
            RustCompiledDdl.create_table(
                _CanonTableSpec(
                    schema=tbl.schema or desired.schema,
                    name=tbl.name,
                    columns=cols,
                    pk_columns=list(tbl.pk_columns()),
                )
            )
        )
    declared_funcs = frozenset(fn.name.lower() for fn in desired.functions)
    canon_idxs = _append_prog_index_ddls(desired, declared_funcs, ddls)
    ddls.extend(RustCompiledDdl.legacy_routine(fn.definition) for fn in post_fns)
    for v in desired.views:
        if v.materialized:
            ddls.append(
                RustCompiledDdl.drop_materialized_view(
                    v.schema, v.name, if_exists=True, cascade=True
                )
            )
            ddls.append(
                RustCompiledDdl.create_materialized_view(
                    v.schema, v.name, v.definition, with_data=False, if_not_exists=False
                )
            )
        else:
            ddls.append(RustCompiledDdl.drop_view(v.schema, v.name, if_exists=True, cascade=True))
            ddls.append(
                RustCompiledDdl.create_view(v.schema, v.name, v.definition, or_replace=True)
            )
    for tr in desired.triggers:
        stmt = _PLAIN_TRG_RE.sub(r"\1 OR REPLACE\2", tr.definition, count=1)
        ddls.append(RustCompiledDdl.legacy_routine(stmt))
    return ddls, canon_idxs


def _merge_canon_indexes(
    desired: SchemaSnapshot, live: SchemaSnapshot, canon_idxs: set[tuple[str, str]]
) -> Mapping[str, TableSnapshot]:
    if not canon_idxs:
        return desired.tables
    new_tables = dict(desired.tables)
    for tname, tbl in desired.tables.items():
        live_tbl = live.tables.get(tname) or live.tables.get(
            f"{tbl.schema or desired.schema}.{tbl.name}"
        )
        if live_tbl is None:
            continue
        live_by_name = {i.name: i for i in live_tbl.indexes}
        updated_idxs = tuple(
            replace(
                idx,
                exprs=live_by_name[idx.name].exprs or idx.exprs,
                opclass=live_by_name[idx.name].opclass,
            )
            if (tname, idx.name) in canon_idxs and idx.name in live_by_name
            else idx
            for idx in tbl.indexes
        )
        new_tables[tname] = replace(tbl, indexes=updated_idxs)
    return frozendict(new_tables)


def _merge_canon_programmable(
    desired: SchemaSnapshot, live: SchemaSnapshot, canon_idxs: set[tuple[str, str]]
) -> SchemaSnapshot:
    fn_by_key = {f.key: f for f in live.functions}
    v_by_key = {v.key: v for v in live.views}
    tr_by_key = {tr.key: tr for tr in live.triggers}
    new_fns: list[FunctionSnapshot] = [fn_by_key.get(f.key, f) for f in desired.functions]
    new_views: list[ViewSnapshot] = [v_by_key.get(v.key, v) for v in desired.views]
    new_trgs: list[TriggerSnapshot] = [tr_by_key.get(tr.key, tr) for tr in desired.triggers]
    return replace(
        desired,
        tables=_merge_canon_indexes(desired, live, canon_idxs),
        functions=tuple(sorted(new_fns, key=lambda f: f.key)),
        views=tuple(sorted(new_views, key=lambda v: v.key)),
        triggers=tuple(sorted(new_trgs, key=lambda tr: tr.key)),
    )


async def _canonicalize_programmable_objects(
    pool: Pool,
    desired: SchemaSnapshot,
    *,
    installed_extensions: frozenset[str] | None,
) -> SchemaSnapshot:
    if not (desired.functions or desired.views or desired.triggers):
        return desired
    ddls, canon_idxs = _canon_programmable_ddls(desired, installed_extensions)
    target_schemas = tuple(
        sorted(
            {
                desired.schema,
                *desired.schemas,
                *(f.schema for f in desired.functions),
                *(v.schema for v in desired.views),
                *(tr.schema for tr in desired.triggers),
            }
        )
    )
    canon_live: SchemaSnapshot | None = None
    try:
        async with pool.transaction(local_settings=pooler_search_path(pool)) as tx:
            async with tx.pipeline(commit=False) as pipe:
                for ddl in ddls:
                    pipe._add_compiled(ddl_as_query(ddl))
            canon_live = await introspect_schemas(tx, target_schemas, default_schema=desired.schema)
            _abort_canon()
    except _CanonRollbackError:
        pass
    assert canon_live is not None
    return _merge_canon_programmable(desired, canon_live, canon_idxs)


async def canonicalize_snapshot_with_pg(
    pool: Pool,
    desired: SchemaSnapshot,
    *,
    installed_extensions: frozenset[str] | None = None,
) -> SchemaSnapshot:
    """Canonicalize CHECK/DEFAULT/generated/index and programmable expressions on PG."""
    targets = [
        (tname, tbl)
        for tname, tbl in desired.tables.items()
        if tbl.checks
        or any(c.default_sql is not None or c.generated_expr is not None for c in tbl.columns)
        or any(
            idx.where_sql is not None or any(idx.exprs) or idx.opclass is not None
            for idx in tbl.indexes
        )
    ]
    out = desired
    if targets:
        ver, search_path = pool.server_version_num, pool._search_path or ""
        has_pg_trgm = installed_extensions is None or "pg_trgm" in installed_extensions
        results: dict[str, _CanonTableResult] = {}
        uncached: list[tuple[str, TableSnapshot, _CanonCacheKey]] = []
        for tname, tbl in targets:
            cache_key = (ver, search_path, desired.schema, has_pg_trgm, _table_ddl_key(tbl))
            if (cached := _CANON_CACHE.get(cache_key)) is not None:
                results[tname] = cached
            else:
                uncached.append((tname, tbl, cache_key))

        if uncached:
            declared_funcs = frozenset(fn.name.lower() for fn in desired.functions)
            results.update(
                await _fetch_uncached_canon(
                    pool, uncached, desired.schema, declared_funcs, has_pg_trgm=has_pg_trgm
                )
            )
        out = _apply_canon_results(desired, results)
    return await _canonicalize_programmable_objects(
        pool, out, installed_extensions=installed_extensions
    )


def extract_default_func_names(default_sql: str) -> tuple[tuple[str | None, str], ...]:
    """Extract `(schema_or_none, func_name)` pairs invoked by a `DEFAULT` SQL expression."""
    seen: dict[tuple[str | None, str], None] = {}
    for match in _FUNC_CALL_RE.finditer(default_sql):
        schema_part, fn_name = match.group(1), match.group(2).lower()
        if schema_part is None and fn_name in _SQL_SYNTAX_CALLS:
            continue
        seen[(schema_part.lower() if schema_part is not None else None, fn_name)] = None
    return tuple(seen)


def check_pk_func_volatility(
    table: str,
    column: str,
    func_refs: tuple[tuple[str | None, str], ...],
    proc_volatilities: Mapping[tuple[str, str], str],
    schema: str,
    *,
    partition_columns: Collection[str] = (),
) -> None:
    """Reject PK function defaults whose `pg_proc.provolatile` is not `'v'` (`VOLATILE`)."""
    if not func_refs or column in partition_columns:
        return
    resolved: list[tuple[str, str]] = []
    for fschema, fname in func_refs:
        candidates = (
            ((fschema, fname),)
            if fschema is not None
            else ((schema, fname), ("pg_catalog", fname), ("public", fname))
        )
        for cand in candidates:  # pragma: no branch
            if (vol := proc_volatilities.get(cand)) is not None:
                resolved.append((f"{cand[0]}.{cand[1]}", vol))
                break
    if not resolved or any(vol == "v" for _, vol in resolved):
        return
    details = ", ".join(f"{name} is {_VOLATILITY_LABELS.get(vol, vol)}" for name, vol in resolved)
    raise SchemaLintError(
        f"Primary key {table}.{column} default uses non-VOLATILE function(s) ({details}); "
        "PK generators must be VOLATILE (pg_proc.provolatile = 'v')."
    )
