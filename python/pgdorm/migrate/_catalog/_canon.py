import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace

from pgdorm._pgdorm import RustCompiledDdl, ddl_as_query
from pgdorm.migrate._catalog._from_pg import strip_check_wrapper
from pgdorm.migrate._catalog._models import SchemaSnapshot, TableSnapshot, normalize_sql_expr
from pgdorm.migrate._catalog._pg_catalog import (
    PgAttrdef,
    PgAttribute,
    PgClass,
    PgConstraint,
    PgNamespace,
    PgProc,
)
from pgdorm.migrate._catalog._pooler import as_int, pooler_search_path
from pgdorm.model import SchemaLintError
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
type _TableDdlKey = tuple[tuple[_ColDdlKey, ...], tuple[_ChkDdlKey, ...]]
type _CanonCacheKey = tuple[int, str, str, _TableDdlKey]
type _PkFuncCheck = tuple[str, str, tuple[tuple[str | None, str], ...]]


@dataclass(frozen=True, kw_only=True, slots=True)
class _CanonTableResult:
    defaults: frozendict[str, str]
    checks: frozendict[str, str]


_MAX_CANON_CACHE = 4096
_CANON_CACHE: dict[_CanonCacheKey, _CanonTableResult] = {}


def clear_canon_cache() -> None:
    _CANON_CACHE.clear()


def _table_ddl_key(tbl: TableSnapshot) -> _TableDdlKey:
    cols = tuple(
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
    )
    chks = tuple((chk.name, chk.expr_sql) for chk in tbl.checks)
    return (cols, chks)


def _scratch_ddl(scratch_name: str, tbl: TableSnapshot) -> RustCompiledDdl:
    col_specs = [
        (
            c.name,
            c.pg_type,
            c.nullable,
            c.identity,
            c.default_sql,
            c.generated_expr,
            c.generated_stored,
        )
        for c in tbl.columns
    ]
    chk_specs = [(chk.name, chk.expr_sql) for chk in tbl.checks]
    return RustCompiledDdl.create_temp_scratch(scratch_name, col_specs, chk_specs)


def _collect_pk_func_checks(tables: Iterable[TableSnapshot]) -> tuple[list[_PkFuncCheck], set[str]]:
    pk_checks: list[_PkFuncCheck] = []
    all_names: set[str] = set()
    for tbl in tables:
        for c in tbl.columns:
            if (
                not c.primary_key
                or c.identity
                or c.generated_expr is not None
                or c.default_sql is None
            ):
                continue
            refs = extract_default_func_names(c.default_sql)
            if refs:
                pk_checks.append((tbl.name, c.name, refs))
                all_names.update(fname for _, fname in refs)
    return pk_checks, all_names


def _verify_proc_volatilities(
    rows: Sequence[ResultRow], pk_checks: Sequence[_PkFuncCheck], schema: str
) -> None:
    vol_map: dict[tuple[str, str], str] = {}
    for nsp, name, vol in rows:
        key = (str(nsp).lower(), str(name).lower())
        # If overloaded, treat as volatile if any overload is volatile.
        if vol_map.get(key) != "v":
            vol_map[key] = str(vol)
    for tname, cname, refs in pk_checks:
        check_pk_func_volatility(tname, cname, refs, vol_map, schema)


def _store_canon_cache(key: _CanonCacheKey, value: _CanonTableResult) -> None:
    if len(_CANON_CACHE) >= _MAX_CANON_CACHE:  # pragma: no cover - eviction guard
        _CANON_CACHE.clear()
    _CANON_CACHE[key] = value


def _apply_canon_results(
    desired: SchemaSnapshot, results: Mapping[str, _CanonTableResult]
) -> SchemaSnapshot:
    new_tables: dict[str, TableSnapshot] = {}
    for tname, tbl in desired.tables.items():
        res = results.get(tname)
        if res is None:
            new_tables[tname] = tbl
            continue
        new_cols = tuple(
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
        )
        new_checks = tuple(
            replace(chk, expr_sql=res.checks.get(chk.name, chk.expr_sql)) for chk in tbl.checks
        )
        new_tables[tname] = replace(tbl, columns=new_cols, checks=new_checks)
    return replace(desired, tables=new_tables)


async def _fetch_uncached_canon(
    pool: Pool,
    uncached: Sequence[tuple[str, TableSnapshot, _CanonCacheKey]],
    schema: str,
) -> dict[str, _CanonTableResult]:
    pk_checks, all_names = _collect_pk_func_checks(tbl for _, tbl, _ in uncached)
    scratch_to_orig = {f"_pgdorm_canon_{idx}": tname for idx, (tname, _, _) in enumerate(uncached)}

    # Single 1-RTT fused pipeline: BEGIN + optional search_path + optional pg_proc lookup +
    # CREATE TEMP TABLE ... ON COMMIT DROP + catalog SELECTs + COMMIT (drops all scratch tables).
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
            pipe._add_compiled(ddl_as_query(_scratch_ddl(scratch, tbl)))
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

    if proc_handle is not None:
        _verify_proc_volatilities(proc_handle.all(), pk_checks, schema)

    attname = {(str(rel), as_int(num)): str(name) for rel, num, name in attrs.all()}
    defs_by_table: dict[str, dict[str, str]] = {tname: {} for tname, _, _ in uncached}
    checks_by_table: dict[str, dict[str, str]] = {tname: {} for tname, _, _ in uncached}
    for rel, num, expr in defaults.all():
        norm = normalize_sql_expr(str(expr))
        if norm is not None:  # pragma: no branch
            cname = attname[(str(rel), as_int(num))]
            defs_by_table[scratch_to_orig[str(rel)]][cname] = norm
    for rel, conname, condef in checks.all():
        tname = scratch_to_orig[str(rel)]
        checks_by_table[tname][str(conname)] = strip_check_wrapper(str(condef))

    fetched: dict[str, _CanonTableResult] = {}
    for tname, _, cache_key in uncached:
        table_res = _CanonTableResult(
            defaults=frozendict(defs_by_table[tname]),
            checks=frozendict(checks_by_table[tname]),
        )
        _store_canon_cache(cache_key, table_res)
        fetched[tname] = table_res
    return fetched


async def canonicalize_snapshot_with_pg(pool: Pool, desired: SchemaSnapshot) -> SchemaSnapshot:
    """Canonicalize CHECK/DEFAULT/generated expressions on the server in 1 RTT (0 RTT cached)."""
    targets = [
        (tname, tbl)
        for tname, tbl in desired.tables.items()
        if tbl.checks
        or any(c.default_sql is not None or c.generated_expr is not None for c in tbl.columns)
    ]
    if not targets:
        return desired

    ver = pool.server_version_num
    search_path = pool._search_path or ""
    results: dict[str, _CanonTableResult] = {}
    uncached: list[tuple[str, TableSnapshot, _CanonCacheKey]] = []
    for tname, tbl in targets:
        cache_key = (ver, search_path, desired.schema, _table_ddl_key(tbl))
        cached = _CANON_CACHE.get(cache_key)
        if cached is not None:
            results[tname] = cached
        else:
            uncached.append((tname, tbl, cache_key))

    if uncached:
        results.update(await _fetch_uncached_canon(pool, uncached, desired.schema))

    return _apply_canon_results(desired, results)


def extract_default_func_names(default_sql: str) -> tuple[tuple[str | None, str], ...]:
    """Extract `(schema_or_none, func_name)` pairs invoked by a `DEFAULT` SQL expression."""
    seen: set[tuple[str | None, str]] = set()
    out: list[tuple[str | None, str]] = []
    for match in _FUNC_CALL_RE.finditer(default_sql):
        schema_part = match.group(1)
        fn_name = match.group(2).lower()
        if schema_part is None and fn_name in _SQL_SYNTAX_CALLS:
            continue
        key = (schema_part.lower() if schema_part is not None else None, fn_name)
        if key not in seen:  # pragma: no branch
            seen.add(key)
            out.append(key)
    return tuple(out)


def check_pk_func_volatility(
    table: str,
    column: str,
    func_refs: tuple[tuple[str | None, str], ...],
    proc_volatilities: Mapping[tuple[str, str], str],
    schema: str,
) -> None:
    """Reject PK function defaults whose `pg_proc.provolatile` is not `'v'` (`VOLATILE`)."""
    if not func_refs:  # pragma: no cover
        return
    resolved: list[tuple[str, str]] = []
    for fschema, fname in func_refs:
        candidates = (
            ((fschema, fname),)
            if fschema is not None
            else ((schema, fname), ("pg_catalog", fname), ("public", fname))
        )
        for cand in candidates:  # pragma: no branch
            vol = proc_volatilities.get(cand)
            if vol is not None:
                resolved.append((f"{cand[0]}.{cand[1]}", vol))
                break
    if not resolved or any(vol == "v" for _, vol in resolved):
        return
    details = ", ".join(f"{name} is {_VOLATILITY_LABELS.get(vol, vol)}" for name, vol in resolved)
    raise SchemaLintError(
        f"Primary key {table}.{column} default uses non-VOLATILE function(s) ({details}); "
        "PK generators must be VOLATILE (pg_proc.provolatile = 'v')."
    )


async def validate_pk_default_volatility(pool: Pool, desired: SchemaSnapshot) -> None:
    """Verify every PK function default in `desired` invokes a `VOLATILE` PostgreSQL function."""
    pk_checks, all_names = _collect_pk_func_checks(desired.tables.values())
    if not pk_checks:
        return
    rows = await pool.all(
        select(PgProc)
        .join(PgNamespace)
        .columns(PgNamespace.nspname, PgProc.proname, PgProc.provolatile)
        .where(PgProc.proname.in_any(sorted(all_names)))
        .allow_seq_scan(reason="catalog lookup of PK default function volatility")
    )
    _verify_proc_volatilities(rows, pk_checks, desired.schema)
