from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

from pgdorm._pgdorm import RustCompiledDdl, ddl_as_query
from pgdorm.enums import IndexMethod, IndexOrder
from pgdorm.migrate._catalog._from_pg import strip_check_wrapper
from pgdorm.migrate._catalog._models import (
    IndexSnapshot,
    TableSnapshot,
    normalize_sql_expr,
)
from pgdorm.migrate._catalog._pg_catalog import (
    PgAttrdef,
    PgAttribute,
    PgClass,
    PgConstraint,
    PgIndex,
)
from pgdorm.migrate._catalog._pooler import (
    as_int,
    as_int_list,
    parse_indexdef_keys,
    pooler_search_path,
)
from pgdorm.migrate._catalog._snapshot import SchemaSnapshot
from pgdorm.query import ResultRow, func, select
from pgdorm.runtime import Pool

type _ColDdlKey = tuple[str, str, bool, bool, bool, str | None, str | None, bool]
type _ChkDdlKey = tuple[str, str]
type _IdxDdlKey = tuple[str, tuple[str, ...], str | None, tuple[str | None, ...], str, str | None]
type _TableDdlKey = tuple[tuple[_ColDdlKey, ...], tuple[_ChkDdlKey, ...], tuple[_IdxDdlKey, ...]]
type _CanonCacheKey = tuple[int, str, str, bool, _TableDdlKey]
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
    *,
    has_pg_trgm: bool,
) -> tuple[str, RustCompiledDdl, bool, bool] | None:
    canon_exprs = any(idx.exprs)
    canon_opclass = can_canon_index_opclass(idx.opclass, has_pg_trgm=has_pg_trgm)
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
    *,
    has_pg_trgm: bool = True,
) -> tuple[list[RustCompiledDdl], dict[str, _CixTarget]]:
    ddls: list[RustCompiledDdl] = []
    cix_to_target: dict[str, _CixTarget] = {}
    for tbl_idx, (tname, tbl, _) in enumerate(uncached):
        for idx_pos, idx in enumerate(tbl.indexes):
            built = _build_scratch_index_ddl(tbl_idx, idx_pos, tbl, idx, has_pg_trgm=has_pg_trgm)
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
    *,
    has_pg_trgm: bool = True,
) -> dict[str, _CanonTableResult]:
    scratch_to_orig = {f"_pgdorm_canon_{idx}": tname for idx, (tname, _, _) in enumerate(uncached)}
    idx_ddls, cix_to_target = _scratch_index_ddls(uncached, has_pg_trgm=has_pg_trgm)

    # Single 1-RTT fused pipeline: BEGIN + optional search_path + CREATE TEMP TABLE ON COMMIT DROP
    # + scratch indexes + catalog SELECTs + COMMIT.
    async with (
        pool.transaction(local_settings=pooler_search_path(pool)) as tx,
        tx.pipeline(commit=True) as pipe,
    ):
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


async def canonicalize_snapshot_with_pg(
    pool: Pool,
    desired: SchemaSnapshot,
    *,
    installed_extensions: frozenset[str] | None = None,
) -> SchemaSnapshot:
    """Canonicalize CHECK/DEFAULT/generated/index expressions on PostgreSQL via temp tables."""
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
    if not targets:
        return desired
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
        results.update(await _fetch_uncached_canon(pool, uncached, has_pg_trgm=has_pg_trgm))
    return _apply_canon_results(desired, results)
