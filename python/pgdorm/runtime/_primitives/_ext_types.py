"""Per-pool lazy PostgreSQL extension type discovery (`pg_type`) and psycopg adapter sync."""

import threading
from collections.abc import Sequence
from dataclasses import dataclass

from pgdorm.runtime._primitives import _codecs_oids as oids
from pgdorm.runtime._primitives._pg_codecs import normalize_param
from pgdorm.runtime._primitives._wire_types import ColumnDesc

_PG_TYPE_SELECT = (
    "SELECT n.nspname, t.typname, t.oid, t.typarray, t.typdelim, "
    "CASE WHEN t.typtype = 'd' THEN coalesce((WITH RECURSIVE _b(oid, typbasetype, typtype, "
    "typelem, typarray, depth) AS (SELECT b0.oid, b0.typbasetype, b0.typtype, b0.typelem, "
    "b0.typarray, 1 FROM pg_catalog.pg_type b0 WHERE b0.oid = t.typbasetype UNION ALL "
    "SELECT bn.oid, bn.typbasetype, bn.typtype, bn.typelem, bn.typarray, _b.depth + 1 "
    "FROM pg_catalog.pg_type bn JOIN _b ON bn.oid = _b.typbasetype WHERE _b.typtype = 'd' "
    "AND _b.typbasetype <> 0 AND _b.depth < 32) SELECT _b.oid FROM _b WHERE _b.typtype <> 'd' "
    "AND _b.oid < 16384 AND NOT (_b.typelem <> 0 AND _b.typarray = 0) LIMIT 1), 0::oid) "
    "ELSE 0::oid END FROM pg_catalog.pg_type t JOIN pg_catalog.pg_namespace n "
    "ON n.oid = t.typnamespace WHERE "
)
_PG_TYPE_TAIL = (
    " AND t.typtype IN ('b', 'c', 'd', 'e', 'r', 'm') "
    "AND NOT (t.typelem <> 0 AND t.typarray = 0) "
    "ORDER BY pg_catalog.pg_type_is_visible(t.oid) DESC, n.nspname ASC"
)
_SQL_TYPES_BY_NAME = f"{_PG_TYPE_SELECT}t.typname = ANY($1){_PG_TYPE_TAIL}"
_SQL_TYPES_BY_OID = f"{_PG_TYPE_SELECT}(t.oid = ANY($1) OR t.typarray = ANY($1)){_PG_TYPE_TAIL}"


@dataclass(frozen=True, kw_only=True, slots=True)
class PgTypeMeta:
    """Cached PostgreSQL `pg_type` entry for a dynamic extension or user type."""

    name: str
    schema: str
    oid: int
    array_oid: int
    delimiter: str = ","
    base_oid: int = 0


def _row_to_pg_type_meta(row: tuple[object, ...]) -> PgTypeMeta:
    nsp, typname, raw_oid, raw_arr, raw_delim = row[:5]
    raw_base = row[5] if len(row) > 5 else 0
    assert isinstance(raw_oid, int) and isinstance(raw_arr, int) and isinstance(raw_base, int)
    delim, base = (str(raw_delim) if raw_delim else ","), (raw_base if 0 < raw_base < 16384 else 0)
    return PgTypeMeta(
        name=str(typname),
        schema=str(nsp),
        oid=raw_oid,
        array_oid=raw_arr,
        delimiter=delim,
        base_oid=base,
    )


def _register_domain_loaders(adapters: object, oid: int, base_oid: int) -> None:
    from psycopg import pq  # noqa: PLC0415 — lazy driver import
    from psycopg.adapt import AdaptersMap  # noqa: PLC0415

    assert isinstance(adapters, AdaptersMap)
    for fmt in (pq.Format.TEXT, pq.Format.BINARY):
        if (loader_cls := adapters.get_loader(base_oid, fmt)) is not None:
            adapters.register_loader(oid, loader_cls)


def _unquote_ident(part: str) -> str:
    p = part.strip()
    return p[1:-1].replace('""', '"') if len(p) >= 2 and p[0] == '"' and p[-1] == '"' else p.lower()


def normalize_custom_type_key(raw: str) -> tuple[str | None, str]:
    """Normalize a PG type string (e.g. `'custom:ext.citext[]'`) to `(schema | None, name)`."""
    s = raw.strip().removeprefix("custom:").strip()
    while s.endswith("[]"):
        s = s[:-2].strip()
    if (paren := s.find("(")) > 0:
        s = s[:paren].strip()
    if "." in s:
        sch_raw, name_raw = s.split(".", 1)
        return _unquote_ident(sch_raw), _unquote_ident(name_raw)
    return None, _unquote_ident(s)


class ExtensionTypeRegistry:
    """Thread-safe per-pool cache of discovered `pg_type` OIDs, array OIDs, and delimiters."""

    __slots__ = ("_by_key", "_by_oid", "_lock", "_version")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_key: dict[tuple[str | None, str], PgTypeMeta] = {}
        self._by_oid: dict[int, PgTypeMeta] = {}
        self._version = 0

    def unloaded_keys(self, raw_types: Sequence[str]) -> list[tuple[str | None, str]]:
        with self._lock:
            out: list[tuple[str | None, str]] = []
            seen: set[tuple[str | None, str]] = set()
            for raw in raw_types:
                key = normalize_custom_type_key(raw)
                if key[1] and key not in seen and key not in self._by_key:
                    seen.add(key)
                    out.append(key)
            return out

    def delimiter_for(self, raw_type: str) -> str:
        key = normalize_custom_type_key(raw_type)
        with self._lock:
            meta = self._by_key.get(key) or (
                self._by_key.get((None, key[1])) if key[0] is not None else None
            )
            return meta.delimiter if meta is not None else ","

    def has_oid(self, oid: int) -> bool:
        with self._lock:
            return oid in self._by_oid

    def register_rows(self, rows: Sequence[tuple[object, ...]]) -> None:
        if not rows:
            return
        seen: set[str] = set()
        with self._lock:
            for row in rows:
                m = _row_to_pg_type_meta(row)
                if (old := self._by_key.get((m.schema, m.name))) is not None and old.oid != m.oid:
                    self._by_oid.pop(old.oid, None)
                    self._by_oid.pop(old.array_oid, None)
                self._by_key[(m.schema, m.name)] = m
                if m.name not in seen:
                    self._by_key[(None, m.name)] = m
                    seen.add(m.name)
                self._by_oid[m.oid] = m
                if m.array_oid > 0:
                    self._by_oid[m.array_oid] = m
            self._version += 1

    def invalidate(self) -> None:
        with self._lock:
            if not self._by_key and not self._by_oid:
                return
            self._by_key.clear()
            self._by_oid.clear()
            self._version += 1

    def sync_adapters(self, adapters: object, current_ver: int) -> int:
        if current_ver == self._version:
            return current_ver
        from psycopg.adapt import AdaptersMap  # noqa: PLC0415 — lazy driver import
        from psycopg.types import TypeInfo  # noqa: PLC0415

        assert isinstance(adapters, AdaptersMap)
        with self._lock:
            ver, metas = self._version, tuple(dict.fromkeys(self._by_oid.values()))
        for m in metas:
            TypeInfo(m.name, m.oid, m.array_oid, delimiter=m.delimiter).register(adapters)
            if m.base_oid > 0:
                _register_domain_loaders(adapters, m.oid, m.base_oid)
        return ver


async def _fetch_pg_type_rows(
    raw_conn: object, sql: str, param: object, param_oid: int
) -> list[tuple[object, ...]]:
    from psycopg import AsyncConnection  # noqa: PLC0415 — lazy driver import

    assert isinstance(raw_conn, AsyncConnection)
    async with raw_conn.cursor(binary=False) as cur:
        await cur.execute(
            sql.encode("utf-8"), (normalize_param(param, param_oid),), prepare=False, binary=False
        )
        return await cur.fetchall()


async def fetch_extension_types_by_names(
    raw_conn: object, registry: ExtensionTypeRegistry, keys: Sequence[tuple[str | None, str]]
) -> None:
    if names := list(dict.fromkeys(name for _, name in keys)):
        rows = await _fetch_pg_type_rows(raw_conn, _SQL_TYPES_BY_NAME, names, oids.OID_TEXT_ARRAY)
        registry.register_rows(rows)


async def fetch_extension_types_by_oids(
    raw_conn: object, registry: ExtensionTypeRegistry, missing_oids: Sequence[int]
) -> None:
    if uniq := list(dict.fromkeys(missing_oids)):
        rows = await _fetch_pg_type_rows(raw_conn, _SQL_TYPES_BY_OID, uniq, oids.OID_OID_ARRAY)
        registry.register_rows(rows)


def refresh_cursor_loaders(cur: object, adapters: object) -> None:
    from psycopg import AsyncCursor  # noqa: PLC0415 — lazy driver import
    from psycopg.adapt import AdaptersMap, Transformer  # noqa: PLC0415

    assert isinstance(cur, AsyncCursor) and isinstance(adapters, AdaptersMap)
    if cur.pgresult is not None:
        tx = Transformer(adapters)
        tx.set_pgresult(cur.pgresult)
        cur._tx = tx


async def ensure_conn_ext_types(
    raw_conn: object,
    adapters: object,
    registry: ExtensionTypeRegistry | None,
    names: Sequence[str],
    current_ver: int,
    *,
    can_query: bool = True,
) -> int:
    if registry is None:
        return current_ver
    if names and can_query and (missing := registry.unloaded_keys(names)):
        await fetch_extension_types_by_names(raw_conn, registry, missing)
    return registry.sync_adapters(adapters, current_ver)


async def sync_unknown_result_oids(
    raw_conn: object,
    adapters: object,
    registry: ExtensionTypeRegistry | None,
    cols: tuple[ColumnDesc, ...],
    cur: object,
    current_ver: int,
    *,
    can_query: bool = True,
) -> int:
    if registry is None or not can_query:
        return current_ver
    unknown = [
        c.type_oid
        for c in cols
        if c.format_code == 0 and c.type_oid >= 16384 and not registry.has_oid(c.type_oid)
    ]
    if not unknown:
        return current_ver
    await fetch_extension_types_by_oids(raw_conn, registry, unknown)
    ver = registry.sync_adapters(adapters, current_ver)
    refresh_cursor_loaders(cur, adapters)
    return ver


def validate_str_result_cols(cols: tuple[ColumnDesc, ...], str_cols: tuple[int, ...]) -> None:
    for idx in str_cols:
        if idx >= len(cols):
            continue
        c = cols[idx]
        if c.format_code == 1 and (
            c.type_oid == oids.OID_BYTEA
            or (c.type_oid != 0 and c.type_oid not in oids.BINARY_CAPABLE_OIDS)
        ):
            raise TypeError(
                f"Column {c.name!r} declared as str received raw binary bytes "
                f"(PG type OID {c.type_oid}) after the statement executed on PostgreSQL; "
                "use pgd.types.CustomType(...) or cast to text"
            )
