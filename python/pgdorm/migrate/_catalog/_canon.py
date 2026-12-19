import contextlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

from pgdorm._pgdorm import RustCompiledDdl, ddl_as_query
from pgdorm.enums import IndexMethod, IndexOrder
from pgdorm.migrate._catalog._from_pg import strip_check_wrapper
from pgdorm.migrate._catalog._models import (
    CreatePolicyDdlSpec,
    DdlCheckSpec,
    DdlColSpec,
    IndexSnapshot,
    TableSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
    normalize_sql_expr,
)
from pgdorm.migrate._catalog._pg_catalog import (
    PgAttrdef,
    PgAttribute,
    PgClass,
    PgConstraint,
    PgIndex,
    PgNamespace,
    PgPolicy,
)
from pgdorm.migrate._catalog._pooler import (
    as_int,
    as_int_list,
    parse_indexdef_keys,
    pooler_search_path,
)
from pgdorm.migrate._catalog._snapshot import SchemaSnapshot
from pgdorm.model import DdlFkSpec
from pgdorm.query import ResultRow, func, select
from pgdorm.runtime import PipeHandle, Pipeline, Pool, Transaction

type _ColDdlKey = tuple[str, str, bool, bool, bool, str | None, str | None, bool]
type _ChkDdlKey = tuple[str, str]
type _IdxDdlKey = tuple[
    str,
    tuple[str, ...],
    str | None,
    tuple[str | None, ...],
    str,
    tuple[str | None, ...],
    tuple[str, ...],
]
type _ExDdlKey = tuple[str, str | None]
type _PolDdlKey = tuple[str, bool, str, str | None, str | None]
type _TableDdlKey = tuple[
    tuple[_ColDdlKey, ...],
    tuple[_ChkDdlKey, ...],
    tuple[_IdxDdlKey, ...],
    tuple[_ExDdlKey, ...],
    tuple[_PolDdlKey, ...],
]
type _CanonCacheKey = tuple[int, str, str, bool, _TableDdlKey]
type _CixTarget = tuple[str, str, bool, bool, bool]
_BUILTIN_INDEX_METHODS = frozenset(m.value for m in IndexMethod)
_FALSE = False


@dataclass(frozen=True, kw_only=True, slots=True)
class _StubTableDdlSpec:
    schema: str
    name: str
    columns: Sequence[DdlColSpec]
    primary_key_name: str | None = None
    pk_columns: list[str] = field(default_factory=list)
    uniques: tuple[UniqueSnapshot, ...] = ()
    temporals: tuple[TemporalSnapshot, ...] = ()
    fks: tuple[DdlFkSpec, ...] = ()
    checks: tuple[DdlCheckSpec, ...] = ()
    partition_by: None = None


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
    using: IndexMethod | str | None = None
    opclasses: tuple[str | None, ...] = ()
    include: tuple[str, ...] = ()
    exprs: list[str | None] = field(default_factory=list)
    storage_params: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class _CanonTableResult:
    defaults: frozendict[str, str]
    checks: frozendict[str, str]
    index_wheres: frozendict[str, str] = frozendict()
    index_exprs: frozendict[str, tuple[str | None, ...]] = frozendict()
    index_opclasses: frozendict[str, tuple[str | None, ...]] = frozendict()
    exclude_wheres: frozendict[str, str] = frozendict()
    policies: frozendict[str, tuple[str | None, str | None]] = frozendict()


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
            (idx.name, idx.columns, idx.where_sql, idx.exprs, idx.using, idx.opclasses, idx.include)
            for idx in tbl.indexes
        ),
        tuple((ex.name, ex.where_sql) for ex in tbl.excludes),
        tuple((p.name, p.permissive, p.cmd, p.using_sql, p.with_check_sql) for p in tbl.policies),
    )


def can_canon_index_opclasses(
    opclasses: tuple[str | None, ...], *, has_pg_trgm: bool, using: str = "btree"
) -> bool:
    if not any(opclasses) or using.lower() not in _BUILTIN_INDEX_METHODS:
        return False
    if any(oc in ("gin_trgm_ops", "gist_trgm_ops") for oc in opclasses):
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
    canon_opclass = can_canon_index_opclasses(
        idx.opclasses, has_pg_trgm=has_pg_trgm, using=idx.using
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
            opclasses=idx.opclasses if canon_opclass else (),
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
            cix_to_target[cix_name] = (tname, idx.name, canon_exprs, canon_opclass, False)
            ddls.append(ddl)
        for ex_pos, ex in enumerate(tbl.excludes):
            if ex.where_sql is None or not tbl.columns:
                continue
            cex_name = f"_pgdorm_cex_{tbl_idx}_{ex_pos}"
            ddl = RustCompiledDdl.create_index(
                CreateIndexDdlSpec(
                    schema="pg_temp",
                    table=f"_pgdorm_canon_{tbl_idx}",
                    name=cex_name,
                    columns=[tbl.columns[0].name],
                    where_sql=ex.where_sql,
                )
            )
            cix_to_target[cex_name] = (tname, ex.name, False, False, True)
            ddls.append(ddl)
    return ddls, cix_to_target


def _parse_one_canon_index_row(
    row: ResultRow,
    cix_to_target: Mapping[str, _CixTarget],
    col_map_by_rel: Mapping[str, dict[int, str]],
    maps: _ExprCanonMaps,
) -> None:
    rel, cix_name, raw_indkey, raw_nkey, raw_pred, raw_indexdef = row
    tname, orig_name, canon_exprs, canon_opclass, is_exclude = cix_to_target[str(cix_name)]
    if raw_pred is not None and (norm_where := normalize_sql_expr(str(raw_pred))) is not None:
        target_wheres = maps.exclude_wheres if is_exclude else maps.wheres
        target_wheres[tname][orig_name] = norm_where
    if not canon_exprs and not canon_opclass:
        return
    key_attnums = as_int_list(raw_indkey)[: as_int(raw_nkey)]
    _, raw_exprs, canon_ocs = parse_indexdef_keys(
        str(raw_indexdef), key_attnums, col_map_by_rel.get(str(rel), {})
    )
    if canon_exprs and raw_exprs:  # pragma: no branch
        maps.exprs[tname][orig_name] = tuple(
            normalize_sql_expr(e) if e is not None else None for e in raw_exprs
        )
    if canon_opclass:
        maps.opclasses[tname][orig_name] = canon_ocs


def _parse_canon_index_rows(
    rows: Sequence[ResultRow],
    cix_to_target: Mapping[str, _CixTarget],
    col_map_by_rel: Mapping[str, dict[int, str]],
    maps: _ExprCanonMaps,
) -> None:
    for row in rows:
        _parse_one_canon_index_row(row, cix_to_target, col_map_by_rel, maps)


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
                    opclasses=res.index_opclasses.get(idx.name, idx.opclasses),
                )
                for idx in tbl.indexes
            ),
            excludes=tuple(
                replace(ex, where_sql=res.exclude_wheres.get(ex.name, ex.where_sql))
                for ex in tbl.excludes
            ),
            policies=tuple(
                replace(
                    pol,
                    using_sql=res.policies[pol.name][0]
                    if pol.name in res.policies
                    else pol.using_sql,
                    with_check_sql=res.policies[pol.name][1]
                    if pol.name in res.policies
                    else pol.with_check_sql,
                )
                for pol in tbl.policies
            ),
        )
    return replace(desired, tables=new_tables)


def _stub_cols(tbl: TableSnapshot) -> list[DdlColSpec]:
    return [DdlColSpec(name=c.name, pg_type=c.pg_type, nullable=c.nullable) for c in tbl.columns]


def _enqueue_missing_cols(
    pipe: Pipeline,
    eff_sch: str,
    tbl: TableSnapshot,
    live_cols: frozenset[str],
) -> None:
    for col in tbl.columns:
        if col.name not in live_cols:
            pipe._add_compiled(
                ddl_as_query(
                    RustCompiledDdl.add_column(
                        eff_sch,
                        tbl.name,
                        DdlColSpec(name=col.name, pg_type=col.pg_type, nullable=True),
                    )
                )
            )


def _enqueue_policy_stubs(
    pipe: Pipeline,
    desired: SchemaSnapshot,
    all_schemas: Sequence[str],
    existing: KnownExistingCatalog,
) -> None:
    for sch in all_schemas:
        if sch not in existing.schemas:
            pipe._add_compiled(ddl_as_query(RustCompiledDdl.create_schema(sch, if_not_exists=True)))
    for tbl in desired.tables.values():
        eff_sch = tbl.schema or desired.schema
        key = (eff_sch, tbl.name)
        if key not in existing.rels:
            stub = _StubTableDdlSpec(schema=eff_sch, name=tbl.name, columns=_stub_cols(tbl))
            pipe._add_compiled(ddl_as_query(RustCompiledDdl.create_table(stub)))
        elif (
            live_cols := existing.cols_by_rel.get(key)
        ) is not None:  # pragma: no branch - cols_by_rel covers every existing rel
            _enqueue_missing_cols(pipe, eff_sch, tbl, live_cols)


class _RollbackCanonError(Exception):
    """Sentinel error that rolls back policy canonicalization scratch DDL cleanly."""


def _enqueue_table_policy_canon(
    pipe: Pipeline, tbl: TableSnapshot
) -> PipeHandle[tuple[str, str, str]]:
    pipe._add_compiled(
        ddl_as_query(RustCompiledDdl.create_temp_scratch(tbl.name, _stub_cols(tbl), []))
    )
    for pol in tbl.policies:
        pol_ddl = RustCompiledDdl.create_policy(
            CreatePolicyDdlSpec(
                schema="pg_temp",
                table=tbl.name,
                name=pol.name,
                using_sql=pol.using_sql,
                with_check_sql=pol.with_check_sql,
                cmd=pol.cmd,
                permissive=pol.permissive,
                roles=(),
            )
        )
        pipe._add_compiled(ddl_as_query(pol_ddl))
    handle = pipe.add(
        select(PgPolicy)
        .join(PgClass)
        .columns(
            PgPolicy.polname,
            func("pg_catalog.pg_get_expr", PgPolicy.polqual, PgPolicy.polrelid, returns=str),
            func("pg_catalog.pg_get_expr", PgPolicy.polwithcheck, PgPolicy.polrelid, returns=str),
        )
        .where(PgClass.relnamespace == func("pg_catalog.pg_my_temp_schema"))
        .allow_seq_scan(reason="catalog lookup of freshly created temp policy table")
    )
    pipe._add_compiled(ddl_as_query(RustCompiledDdl.drop_table("pg_temp", tbl.name)))
    return handle


@dataclass(frozen=True, kw_only=True, slots=True)
class KnownExistingCatalog:
    """Pre-fetched schemas, tables, and column names avoiding a probe RTT in policy canon."""

    schemas: frozenset[str]
    rels: frozenset[tuple[str, str]]
    cols_by_rel: Mapping[tuple[str, str], frozenset[str]] = field(default_factory=dict)


async def _probe_existing_catalog(
    tx: Transaction, all_schemas: Sequence[str]
) -> KnownExistingCatalog:
    async with tx.pipeline(commit=False) as probe:
        h_ns = probe.add(
            select(PgNamespace)
            .columns(PgNamespace.nspname)
            .where(PgNamespace.nspname.in_any(all_schemas))
        )
        h_rels = probe.add(
            select(PgClass)
            .columns(PgNamespace.nspname, PgClass.relname, PgAttribute.attname)
            .join(PgNamespace)
            .join(PgAttribute, on=PgAttribute.attrelid == PgClass.oid)
            .where(
                PgNamespace.nspname.in_any(all_schemas)
                & PgClass.relkind.in_any(["r", "p"])
                & (PgAttribute.attnum > 0)
                & (PgAttribute.attisdropped == _FALSE)
            )
        )
    cols_acc: dict[tuple[str, str], set[str]] = {}
    for sch_r, rel_r, att_r in h_rels.all():
        cols_acc.setdefault((str(sch_r), str(rel_r)), set()).add(str(att_r))
    return KnownExistingCatalog(
        schemas=frozenset(str(r[0]) for r in h_ns.all()),
        rels=frozenset(cols_acc),
        cols_by_rel={k: frozenset(v) for k, v in cols_acc.items()},
    )


async def _run_policy_canon_tx(
    pool: Pool,
    desired: SchemaSnapshot,
    all_schemas: Sequence[str],
    policy_targets: Sequence[tuple[str, TableSnapshot]],
    handles: list[tuple[str, PipeHandle[tuple[str, str, str]]]],
    *,
    known_existing: KnownExistingCatalog | None = None,
) -> None:
    async with pool.transaction(local_settings=pooler_search_path(pool)) as tx:
        existing = (
            known_existing
            if known_existing is not None
            else await _probe_existing_catalog(tx, all_schemas)
        )
        async with tx.pipeline(commit=False) as pipe:
            _enqueue_policy_stubs(pipe, desired, all_schemas, existing)
            handles.extend(
                (tname, _enqueue_table_policy_canon(pipe, tbl)) for tname, tbl in policy_targets
            )
        raise _RollbackCanonError


async def _fetch_uncached_policies(
    pool: Pool,
    desired: SchemaSnapshot,
    policy_targets: Sequence[tuple[str, TableSnapshot]],
    *,
    known_existing: KnownExistingCatalog | None = None,
) -> dict[str, dict[str, tuple[str | None, str | None]]]:
    """Canonicalize RLS policy predicates in a rolled-back transaction using `pg_temp` tables."""
    if not policy_targets:
        return {}
    all_schemas = sorted({tbl.schema or desired.schema for tbl in desired.tables.values()})
    handles: list[tuple[str, PipeHandle[tuple[str, str, str]]]] = []
    with contextlib.suppress(_RollbackCanonError):
        await _run_policy_canon_tx(
            pool,
            desired,
            all_schemas,
            policy_targets,
            handles,
            known_existing=known_existing,
        )

    out: dict[str, dict[str, tuple[str | None, str | None]]] = {
        tname: {} for tname, _ in policy_targets
    }
    for tname, handle in handles:
        for polname, qual_r, wc_r in handle.all():
            out[tname][str(polname)] = (
                normalize_sql_expr(str(qual_r)) if qual_r is not None else None,
                normalize_sql_expr(str(wc_r)) if wc_r is not None else None,
            )
    return out


def _needs_expr_canon(tbl: TableSnapshot) -> bool:
    return bool(
        tbl.checks
        or any(c.default_sql is not None or c.generated_expr is not None for c in tbl.columns)
        or any(
            idx.where_sql is not None or any(idx.exprs) or any(idx.opclasses) for idx in tbl.indexes
        )
        or any(ex.where_sql is not None for ex in tbl.excludes)
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class _ExprCanonMaps:
    defaults: dict[str, dict[str, str]]
    checks: dict[str, dict[str, str]]
    wheres: dict[str, dict[str, str]]
    exprs: dict[str, dict[str, tuple[str | None, ...]]]
    opclasses: dict[str, dict[str, tuple[str | None, ...]]]
    exclude_wheres: dict[str, dict[str, str]]


async def _fetch_expr_canon(
    pool: Pool,
    expr_uncached: Sequence[tuple[str, TableSnapshot, _CanonCacheKey]],
    *,
    has_pg_trgm: bool,
) -> _ExprCanonMaps:
    maps = _ExprCanonMaps(
        defaults={tname: {} for tname, _, _ in expr_uncached},
        checks={tname: {} for tname, _, _ in expr_uncached},
        wheres={tname: {} for tname, _, _ in expr_uncached},
        exprs={tname: {} for tname, _, _ in expr_uncached},
        opclasses={tname: {} for tname, _, _ in expr_uncached},
        exclude_wheres={tname: {} for tname, _, _ in expr_uncached},
    )
    if not expr_uncached:
        return maps
    scratch_to_orig = {
        f"_pgdorm_canon_{idx}": tname for idx, (tname, _, _) in enumerate(expr_uncached)
    }
    idx_ddls, cix_to_target = _scratch_index_ddls(expr_uncached, has_pg_trgm=has_pg_trgm)

    # Single 1-RTT fused pipeline: BEGIN + optional search_path + CREATE TEMP TABLE
    # ON COMMIT DROP + scratch indexes + catalog SELECTs + COMMIT.
    async with (
        pool.transaction(local_settings=pooler_search_path(pool)) as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        for scratch, (_, tbl, _) in zip(scratch_to_orig, expr_uncached, strict=True):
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
    for rel, num, expr in defaults.all():
        if (norm := normalize_sql_expr(str(expr))) is not None:  # pragma: no branch
            maps.defaults[scratch_to_orig[str(rel)]][attname[(str(rel), as_int(num))]] = norm
    for rel, conname, condef in checks.all():
        maps.checks[scratch_to_orig[str(rel)]][str(conname)] = strip_check_wrapper(str(condef))
    if idxs_handle is not None:
        _parse_canon_index_rows(idxs_handle.all(), cix_to_target, col_map_by_rel, maps)
    return maps


async def _fetch_uncached_canon(
    pool: Pool,
    desired: SchemaSnapshot,
    uncached: Sequence[tuple[str, TableSnapshot, _CanonCacheKey]],
    *,
    has_pg_trgm: bool = True,
    known_existing: KnownExistingCatalog | None = None,
) -> dict[str, _CanonTableResult]:
    expr_maps = await _fetch_expr_canon(
        pool,
        [item for item in uncached if _needs_expr_canon(item[1])],
        has_pg_trgm=has_pg_trgm,
    )
    policies_by_table = await _fetch_uncached_policies(
        pool,
        desired,
        [(tname, tbl) for tname, tbl, _ in uncached if tbl.policies],
        known_existing=known_existing,
    )

    fetched: dict[str, _CanonTableResult] = {}
    for tname, _, cache_key in uncached:
        table_res = _CanonTableResult(
            defaults=frozendict(expr_maps.defaults.get(tname, {})),
            checks=frozendict(expr_maps.checks.get(tname, {})),
            index_wheres=frozendict(expr_maps.wheres.get(tname, {})),
            index_exprs=frozendict(expr_maps.exprs.get(tname, {})),
            index_opclasses=frozendict(expr_maps.opclasses.get(tname, {})),
            exclude_wheres=frozendict(expr_maps.exclude_wheres.get(tname, {})),
            policies=frozendict(policies_by_table.get(tname, {})),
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
    known_existing: KnownExistingCatalog | None = None,
) -> SchemaSnapshot:
    """Canonicalize CHECK/DEFAULT/generated/index/policy expressions on PostgreSQL."""
    targets = [
        (tname, tbl)
        for tname, tbl in desired.tables.items()
        if _needs_expr_canon(tbl) or tbl.policies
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
        results.update(
            await _fetch_uncached_canon(
                pool,
                desired,
                uncached,
                has_pg_trgm=has_pg_trgm,
                known_existing=known_existing,
            )
        )
    return _apply_canon_results(desired, results)
