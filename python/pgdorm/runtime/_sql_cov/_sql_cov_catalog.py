"""Live `pg_catalog.pg_proc` safe-function discovery with bounded per-pool LRU caching."""

from collections import OrderedDict
from collections.abc import Awaitable, Sequence
from typing import Protocol, runtime_checkable

from pgdorm.model import deceptive_stable_builtins


class _SilentCatalogEngine(Protocol):
    def execute_compiled_silent(
        self, compiled: object
    ) -> Awaitable[tuple[Sequence[object], int | None]]: ...


@runtime_checkable
class _HasUnknownFunctions(Protocol):
    def has_unknown_functions(self) -> bool: ...


@runtime_checkable
class _HasPoolId(Protocol):
    pool_id: int


_MAX_CACHED_POOLS = 64
_POOL_SAFE_FUNCS: OrderedDict[tuple[int, str | None], tuple[tuple[str, str], ...]] = OrderedDict()

_PROKIND_MAP: dict[str, str] = {
    "f": "scalar",
    "a": "aggregate",
    "w": "window",
}


def clear_safe_function_cache() -> None:
    _POOL_SAFE_FUNCS.clear()


def _classify_proc_row(
    row: object,
    deceptive: frozenset[str],
    by_name: dict[str, set[str]],
    unsafe: set[str],
) -> None:
    if not isinstance(row, (tuple, list)) or len(row) < 5:
        return
    nsp, proname, provol, proretset, prokind = row[0], row[1], row[2], row[3], row[4]
    if not isinstance(nsp, str) or not isinstance(proname, str):
        return
    bare = proname.lower()
    fqn = f"{nsp.lower()}.{bare}"
    mapped_kind = _PROKIND_MAP.get(str(prokind))
    if bare in deceptive or proretset or provol not in ("i", "s") or mapped_kind is None:
        unsafe.add(fqn)
        unsafe.add(bare)
        return
    by_name.setdefault(fqn, set()).add(mapped_kind)
    by_name.setdefault(bare, set()).add(mapped_kind)


def classify_safe_functions(
    rows: Sequence[object],
    *,
    search_path: str | None,
) -> tuple[tuple[tuple[str, str], ...], frozenset[str]]:
    del search_path
    deceptive = deceptive_stable_builtins()
    by_name: dict[str, set[str]] = {}
    unsafe: set[str] = set()
    for row in rows:
        _classify_proc_row(row, deceptive, by_name, unsafe)
    safe = [
        (name, next(iter(by_name[name])))
        for name in sorted(by_name)
        if name not in unsafe and len(by_name[name]) == 1
    ]
    return tuple(safe), frozenset(unsafe)


def _needs_catalog_lookup(compiled: object) -> bool:
    if isinstance(compiled, _HasUnknownFunctions):
        return bool(compiled.has_unknown_functions())
    return True


def _cache_put(key: tuple[int, str | None], value: tuple[tuple[str, str], ...]) -> None:
    if key in _POOL_SAFE_FUNCS:
        _POOL_SAFE_FUNCS.move_to_end(key)
        _POOL_SAFE_FUNCS[key] = value
        return
    if len(_POOL_SAFE_FUNCS) >= _MAX_CACHED_POOLS:
        _POOL_SAFE_FUNCS.popitem(last=False)
    _POOL_SAFE_FUNCS[key] = value


async def ensure_safe_functions(
    engine: _SilentCatalogEngine,
    compiled: object,
    *,
    search_path: str | None,
) -> tuple[tuple[str, str], ...]:
    if not _needs_catalog_lookup(compiled):
        return ()
    pool_id = int(engine.pool_id) if isinstance(engine, _HasPoolId) else id(engine)
    key = (pool_id, search_path)
    if key in _POOL_SAFE_FUNCS:
        _POOL_SAFE_FUNCS.move_to_end(key)
        return _POOL_SAFE_FUNCS[key]

    try:
        rows, _ = await engine.execute_compiled_silent(compiled)
    except Exception:  # noqa: BLE001 — fallback to empty catalog on silent probe failure
        return ()
    safe, _ = classify_safe_functions(rows, search_path=search_path)
    _cache_put(key, safe)
    return safe


__all__ = [
    "_MAX_CACHED_POOLS",
    "_POOL_SAFE_FUNCS",
    "classify_safe_functions",
    "clear_safe_function_cache",
    "ensure_safe_functions",
]
