"""Live PostgreSQL expression, index predicate/opclass, and RLS policy canonicalization."""

import contextlib
from collections.abc import Sequence

from pgdorm._compat import frozendict
from pgdorm._pgdorm import RustCompiledDdl, ddl_as_query
from pgdorm.migrate._catalog._canon_ddl import (
    _CANON_CACHE,
    _MAX_CANON_CACHE,
    CreateIndexDdlSpec,
    KnownExistingCatalog,
    _apply_canon_results,
    _CanonCacheKey,
    _CanonTableResult,
    _enqueue_policy_stubs,
    _ExprCanonMaps,
    _needs_expr_canon,
    _parse_canon_index_rows,
    _scratch_index_ddls,
    _stub_cols,
    _table_ddl_key,
    clear_canon_cache,
)
from pgdorm.migrate._catalog._from_pg_tables import strip_check_wrapper
from pgdorm.migrate._catalog._models import CreatePolicyDdlSpec
from pgdorm.migrate._catalog._models_objects import TableSnapshot
from pgdorm.migrate._catalog._pg_catalog import (
    PgAttrdef,
    PgAttribute,
    PgClass,
    PgConstraint,
    PgIndex,
    PgNamespace,
    PgPolicy,
)
from pgdorm.migrate._catalog._pooler import as_int, pooler_search_path
from pgdorm.migrate._catalog._snapshot import SchemaSnapshot
from pgdorm.migrate._catalog._sql_norm import is_builtin_pg_type, normalize_sql_expr
from pgdorm.query import Select, func, select, select_expr
from pgdorm.runtime import PipeHandle, Pipeline, Pool, Transaction, TxOptions

__all__ = [
    "CreateIndexDdlSpec",
    "KnownExistingCatalog",
    "canonicalize_snapshot_with_pg",
    "clear_canon_cache",
]

_FALSE = False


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


async def _probe_existing_catalog(
    tx: Transaction, all_schemas: Sequence[str], *, lock_q: Select[tuple[object]]
) -> KnownExistingCatalog:
    async with tx.pipeline(commit=False) as probe:
        probe.add(lock_q)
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
    lock_q = select_expr(
        func("pg_advisory_xact_lock", func("hashtext", "pgdorm:policy_canon"))
    ).allow_unprobeable(
        reason="serializes rolled-back policy canonicalization stubs across workers"
    )
    async with pool.transaction(TxOptions(local_settings=pooler_search_path(pool))) as tx:
        existing = (
            known_existing
            if known_existing is not None
            else await _probe_existing_catalog(tx, all_schemas, lock_q=lock_q)
        )
        async with tx.pipeline(commit=False) as pipe:
            if known_existing is not None:
                pipe.add(lock_q)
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
        pool.transaction(TxOptions(local_settings=pooler_search_path(pool))) as tx,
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


def _has_non_builtin_col_type(tbl: TableSnapshot) -> bool:
    return any(not is_builtin_pg_type(c.pg_type) for c in tbl.columns)


def _uses_trgm_opclass(tbl: TableSnapshot) -> bool:
    return any(
        oc is not None and oc.rsplit(".", 1)[-1].lower() in ("gin_trgm_ops", "gist_trgm_ops")
        for idx in tbl.indexes
        for oc in idx.opclasses
    )


async def canonicalize_snapshot_with_pg(
    pool: Pool,
    desired: SchemaSnapshot,
    *,
    installed_extensions: frozenset[str] | None = None,
    known_existing: KnownExistingCatalog | None = None,
) -> SchemaSnapshot:
    """Canonicalize CHECK/DEFAULT/generated/index/policy expressions on PostgreSQL."""
    missing_exts = (
        frozenset(desired.extensions) - installed_extensions
        if installed_extensions is not None
        else frozenset()
    )
    targets = [
        (tname, tbl)
        for tname, tbl in desired.tables.items()
        if (_needs_expr_canon(tbl) or tbl.policies)
        and not (missing_exts and _has_non_builtin_col_type(tbl))
    ]
    if not targets:
        return desired
    ver, search_path = pool.server_version_num, pool.search_path or ""
    has_pg_trgm = installed_extensions is None or "pg_trgm" in installed_extensions
    results: dict[str, _CanonTableResult] = {}
    uncached: list[tuple[str, TableSnapshot, _CanonCacheKey]] = []
    for tname, tbl in targets:
        tbl_trgm = has_pg_trgm if _uses_trgm_opclass(tbl) else True
        cache_key = (ver, search_path, desired.schema, tbl_trgm, _table_ddl_key(tbl))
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
