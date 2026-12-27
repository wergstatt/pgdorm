"""PostgreSQL type descriptor (`PgType`), OID table, and custom type validation."""

import re
from dataclasses import dataclass
from functools import lru_cache

from pgdorm.model._expr._errors import SchemaLintError

SYSTEM_XID_COLS: tuple[str, str] = ("xmin", "xmax")

_PG_OID_SQL: dict[str, tuple[str, int, int]] = {
    "bool": ("BOOLEAN", 16, 1000),
    "bytea": ("BYTEA", 17, 1001),
    "char": ('"char"', 18, 1002),
    "name": ("NAME", 19, 1003),
    "int8": ("BIGINT", 20, 1016),
    "int2": ("SMALLINT", 21, 1005),
    "int4": ("INTEGER", 23, 1007),
    "text": ("TEXT", 25, 1009),
    "oid": ("OID", 26, 1028),
    "tid": ("TID", 27, 1010),
    "xid": ("XID", 28, 1011),
    "json": ("JSON", 114, 199),
    "point": ("point", 600, 1017),
    "box": ("box", 603, 1020),
    "cidr": ("CIDR", 650, 651),
    "float4": ("REAL", 700, 1021),
    "float8": ("DOUBLE PRECISION", 701, 1022),
    "inet": ("INET", 869, 1041),
    "varchar": ("VARCHAR", 1043, 1015),
    "date": ("DATE", 1082, 1182),
    "time": ("TIME", 1083, 1183),
    "timestamp": ("TIMESTAMP", 1114, 1115),
    "timestamptz": ("TIMESTAMPTZ", 1184, 1185),
    "interval": ("INTERVAL", 1186, 1187),
    "numeric": ("NUMERIC", 1700, 1231),
    "uuid": ("UUID", 2950, 2951),
    "pg_lsn": ("PG_LSN", 3220, 3221),
    "tsvector": ("TSVECTOR", 3614, 3643),
    "tsquery": ("TSQUERY", 3615, 3645),
    "regconfig": ("REGCONFIG", 3734, 3735),
    "jsonb": ("JSONB", 3802, 3807),
    "int4range": ("INT4RANGE", 3904, 3905),
    "numrange": ("NUMRANGE", 3906, 3907),
    "tsrange": ("TSRANGE", 3908, 3909),
    "tstzrange": ("TSTZRANGE", 3910, 3911),
    "daterange": ("DATERANGE", 3912, 3913),
    "int8range": ("INT8RANGE", 3926, 3927),
    "jsonpath": ("JSONPATH", 4072, 4073),
    "int4multirange": ("INT4MULTIRANGE", 4451, 6150),
    "nummultirange": ("NUMMULTIRANGE", 4532, 6151),
    "tsmultirange": ("TSMULTIRANGE", 4533, 6152),
    "tstzmultirange": ("TSTZMULTIRANGE", 4534, 6153),
    "datemultirange": ("DATEMULTIRANGE", 4535, 6155),
    "int8multirange": ("INT8MULTIRANGE", 4536, 6157),
    "xid8": ("XID8", 5069, 271),
    "oid8": ("OID8", 6437, 6442),
}

_PG_ALIAS_TO_CANON: dict[str, str] = {
    "boolean": "bool",
    "smallint": "int2",
    "int": "int4",
    "integer": "int4",
    "bigint": "int8",
    "real": "float4",
    "double precision": "float8",
    "float": "float8",
    "character varying": "text",
    "varchar": "text",
    "timestamp without time zone": "timestamp",
    "timestamp with time zone": "timestamptz",
    "time without time zone": "time",
    "decimal": "numeric",
    '"char"': "char",
}

_VARCHAR_RE = re.compile(r"^(?:varchar|character varying)\((\d+)\)$")
_NUMERIC_RE = re.compile(r"^(?:numeric|decimal)\((\d+)(?:,\s*(\d+))?\)$")
_MALFORMED_BUILTIN_PREFIXES: tuple[str, ...] = (
    "varchar(",
    "character varying(",
    "numeric(",
    "decimal(",
)
_IDENT_PART = r'(?:[a-zA-Z_][a-zA-Z0-9_]*|"(?:[^"\x00]|"")+")'
_CUSTOM_TYPE_RE = re.compile(
    rf"^{_IDENT_PART}(?:\.{_IDENT_PART})?(?:\([a-zA-Z0-9_,\s.\-]+\))?(?:\[\])*$"
)
_JSON_BASE_TYPES = frozenset({"json", "jsonb", "jsonpath"})


def is_forbidden_json_pg_type(raw: str) -> bool:
    s = raw.strip()
    if s.lower().startswith("custom:"):
        s = s[7:].strip()
    while s.endswith("[]"):
        s = s[:-2].strip()
    if "." in s:
        s = s.rsplit(".", 1)[1].strip()
    return s.strip('"').lower() in _JSON_BASE_TYPES


def validate_custom_pg_type(raw: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise SchemaLintError("CustomType pg_type must be a non-empty PostgreSQL type name.")
    cleaned = raw.strip()
    if is_forbidden_json_pg_type(cleaned):
        raise SchemaLintError(
            "JSON/JSONB table columns are forbidden in CustomType/TypeDecorator; "
            "use typed `Col[MyModel] = pg.jsonb()` or normalized child tables."
        )
    if "\x00" in cleaned or not _CUSTOM_TYPE_RE.match(cleaned):
        raise SchemaLintError(f"Invalid custom PostgreSQL type expression: {raw!r}")
    return cleaned


_PG_CANON_SQL_NAME: dict[str, str] = {
    "bool": "boolean",
    "int2": "smallint",
    "int4": "integer",
    "int8": "bigint",
    "float4": "real",
    "float8": "double precision",
}


def _make_pg_type(sql_b: str, canon_b: str, oid_pair: tuple[int, int], dims: int) -> PgType:
    suffix = "[]" * dims
    scalar_oid, arr_oid = oid_pair
    norm_canon = _PG_CANON_SQL_NAME.get(canon_b, canon_b)
    return PgType(
        sql=f"{sql_b}{suffix}",
        canonical=f"{norm_canon}{suffix}",
        oid=arr_oid if dims > 0 else scalar_oid,
        is_array=dims > 0,
        elem_type=f"{norm_canon}{'[]' * (dims - 1)}" if dims > 0 else None,
    )


def _parse_custom_prefix(base: str, dims: int, raw: str) -> PgType:
    inner = base[7:].strip()
    if not inner or "\x00" in inner or not _CUSTOM_TYPE_RE.match(inner):
        raise TypeError(f"Invalid custom PostgreSQL type: {raw!r}")
    known = _PG_OID_SQL.get(inner.lower())
    if known is not None:
        sql_b, s_oid, a_oid = known
        return _make_pg_type(sql_b, f"custom:{inner.lower()}", (s_oid, a_oid), dims)
    return _make_pg_type(inner, f"custom:{inner}", (0, 0), dims)


def _parse_builtin_pg_type(base: str, dims: int, raw: str) -> PgType:
    low = base.lower()
    if m := _VARCHAR_RE.match(low):
        n = m.group(1)
        return _make_pg_type(f"VARCHAR({n})", f"varchar({n})", (1043, 1015), dims)
    if m := _NUMERIC_RE.match(low):
        sql_mod = f"({m.group(1)}, {m.group(2)})" if m.group(2) is not None else f"({m.group(1)})"
        can_mod = f"({m.group(1)},{m.group(2)})" if m.group(2) is not None else f"({m.group(1)})"
        return _make_pg_type(f"NUMERIC{sql_mod}", f"numeric{can_mod}", (1700, 1231), dims)
    if low.startswith(_MALFORMED_BUILTIN_PREFIXES):
        raise TypeError(f"Invalid PostgreSQL type modifier: {raw!r}")
    canon = _PG_ALIAS_TO_CANON.get(low, low)
    if canon in _PG_OID_SQL:
        sql_b, s_oid, a_oid = _PG_OID_SQL[canon]
        return _make_pg_type(sql_b, canon, (s_oid, a_oid), dims)
    if _CUSTOM_TYPE_RE.match(base):
        return _make_pg_type(base, base, (0, 0), dims)
    raise TypeError(f"Unsupported PostgreSQL type: {raw!r}")


@lru_cache(maxsize=512)
def _parse_pg_type_cached(raw: str) -> PgType:
    s = raw.strip()
    if not s:
        raise ValueError("PostgreSQL type name must be non-empty")
    dims = 0
    base = s
    while base.endswith("[]"):
        dims += 1
        base = base[:-2].strip()
    if base.startswith("custom:"):
        return _parse_custom_prefix(base, dims, raw)
    return _parse_builtin_pg_type(base, dims, raw)


@dataclass(frozen=True, kw_only=True, slots=True)
class PgType:
    """Parsed canonical PostgreSQL type descriptor with wire OID and SQL spelling."""

    sql: str
    canonical: str
    oid: int
    is_array: bool = False
    elem_type: str | None = None

    @classmethod
    def parse(cls, raw: str) -> PgType:
        return _parse_pg_type_cached(raw)


__all__ = [
    "SYSTEM_XID_COLS",
    "PgType",
    "is_forbidden_json_pg_type",
    "validate_custom_pg_type",
]
