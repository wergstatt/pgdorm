"""Silent lazy `pg_catalog.pg_proc` volatility cache for extension and user functions."""

from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from pgdorm._pgdorm import PostgresError, RustCompiledQuery, RustPool, RustSession, RustTx
from pgdorm.model import Col, Table, col, pk
from pgdorm.query import compile_statement, select

type BuiltinKindKey = Literal["scalar", "aggregate", "window", "set_returning"]
type SafeFunctionList = tuple[tuple[str, BuiltinKindKey], ...]


class PgNamespace(Table, schema="pg_catalog", read_only=True):
    """Read-only catalog projection of `pg_catalog.pg_namespace`."""

    oid: Col[int] = pk()
    nspname: Col[str] = col()


class PgProc(Table, schema="pg_catalog", read_only=True):
    """Read-only catalog projection of `pg_catalog.pg_proc` for volatility inspection."""

    proname: Col[str] = col()
    pronamespace: Col[int] = col()
    provolatile: Col[str] = col()
    proretset: Col[bool] = col()
    prokind: Col[str] = col()


@dataclass(frozen=True, kw_only=True, slots=True)
class _SafeFuncCacheEntry:
    safe_functions: SafeFunctionList
    checked_names: frozenset[str]


_MAX_CACHED_POOLS = 64
_PG_PROC_COMPILED: RustCompiledQuery | None = None
_POOL_SAFE_FUNCS: OrderedDict[tuple[int, str | None], _SafeFuncCacheEntry] = OrderedDict()


def _pg_proc_query() -> RustCompiledQuery:
    global _PG_PROC_COMPILED  # noqa: PLW0603 — one-time compiled catalog query cache
    if _PG_PROC_COMPILED is None:
        stmt = (
            select(PgProc)
            .join(PgNamespace, on=(PgNamespace.oid == PgProc.pronamespace))
            .columns(
                PgNamespace.nspname,
                PgProc.proname,
                PgProc.provolatile,
                PgProc.proretset,
                PgProc.prokind,
            )
            .where(PgNamespace.nspname != "pg_catalog")
            .allow_seq_scan(reason="one-time pg_proc volatility catalog load")
        )
        _PG_PROC_COMPILED = compile_statement(stmt, search_path=None)
    return _PG_PROC_COMPILED


def _overload_kind(proretset: bool, prokind: str) -> BuiltinKindKey:
    if prokind == "a":
        return "aggregate"
    if prokind == "w":
        return "window"
    if proretset:
        return "set_returning"
    return "scalar"


def _resolve_overload_group(
    overloads: Sequence[tuple[bool, BuiltinKindKey]],
) -> BuiltinKindKey | None:
    if not overloads or not all(safe for safe, _ in overloads):
        return None
    kinds = {kind for _, kind in overloads}
    if "set_returning" in kinds:
        return "set_returning"
    if len(kinds) == 1:
        return next(iter(kinds))
    return None


def _active_unqualified_schemas(search_path: str | None) -> frozenset[str] | None:
    if search_path is None:
        return None
    parts = {part.strip().lower() for part in search_path.split(",") if part.strip()}
    return frozenset(parts | {"public"})


def classify_safe_functions(
    rows: Sequence[tuple[str, str, str, bool, str]],
    *,
    search_path: str | None = None,
) -> tuple[SafeFunctionList, frozenset[str]]:
    """Classify non-`pg_catalog` overloads into fail-closed `(name, kind)` safe entries."""
    active_schemas = _active_unqualified_schemas(search_path)
    qualified: dict[str, list[tuple[bool, BuiltinKindKey]]] = {}
    unqualified: dict[str, list[tuple[bool, BuiltinKindKey]]] = {}
    seen: set[str] = set()

    for nspname, proname, provolatile, proretset, prokind in rows:
        nsp_low = nspname.lower()
        fn_low = proname.lower()
        qname = f"{nsp_low}.{fn_low}"
        is_safe = provolatile in ("i", "s") and prokind != "p"
        kind = _overload_kind(proretset, prokind)
        qualified.setdefault(qname, []).append((is_safe, kind))
        seen.add(qname)
        in_scope = (
            nsp_low not in ("pg_catalog", "information_schema")
            if active_schemas is None
            else nsp_low in active_schemas
        )
        if in_scope:
            unqualified.setdefault(fn_low, []).append((is_safe, kind))
            seen.add(fn_low)

    safe_map: dict[str, BuiltinKindKey] = {}
    for name, group in qualified.items():
        if (resolved := _resolve_overload_group(group)) is not None:
            safe_map[name] = resolved
    for name, group in unqualified.items():
        if (resolved := _resolve_overload_group(group)) is not None:
            safe_map[name] = resolved

    return tuple(sorted(safe_map.items())), frozenset(seen)


def clear_safe_function_cache() -> None:
    """Clear the per-pool `pg_proc` volatility cache."""
    _POOL_SAFE_FUNCS.clear()


async def ensure_safe_functions(
    rust: RustPool | RustTx | RustSession,
    compiled: RustCompiledQuery,
    *,
    search_path: str | None,
) -> SafeFunctionList:
    """Silently load per-pool safe non-`pg_catalog` functions iff `compiled` has unknown callees."""
    unknown = compiled.unknown_func_names()
    if not unknown:
        return ()
    pool_key = rust.pool_id
    cache_key = (pool_key, search_path)
    unknown_low = frozenset(name.lower() for name in unknown)
    cached = _POOL_SAFE_FUNCS.get(cache_key)
    if cached is not None:
        _POOL_SAFE_FUNCS.move_to_end(cache_key)
        if unknown_low <= cached.checked_names:
            return cached.safe_functions
    try:
        raw_rows, _ = await rust.execute_compiled_silent(_pg_proc_query())
    except PostgresError, RuntimeError, OSError:
        return cached.safe_functions if cached is not None else ()
    parsed: list[tuple[str, str, str, bool, str]] = []
    for row in raw_rows:
        if isinstance(row, tuple) and len(row) == 5:
            parsed.append((str(row[0]), str(row[1]), str(row[2]), bool(row[3]), str(row[4])))
    safe_funcs, seen = classify_safe_functions(parsed, search_path=search_path)
    _POOL_SAFE_FUNCS[cache_key] = _SafeFuncCacheEntry(
        safe_functions=safe_funcs,
        checked_names=seen | unknown_low,
    )
    _POOL_SAFE_FUNCS.move_to_end(cache_key)
    while len(_POOL_SAFE_FUNCS) > _MAX_CACHED_POOLS:
        _POOL_SAFE_FUNCS.popitem(last=False)
    return safe_funcs
