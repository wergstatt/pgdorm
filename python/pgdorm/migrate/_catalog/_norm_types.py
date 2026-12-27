"""PostgreSQL type, opclass, collation, storage-param, and ON DELETE normalization."""

import re
from collections.abc import Sequence

from pgdorm.migrate.enums import OnDelete

_SIMPLE_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
_SCHEMA_QUAL_RE = re.compile(r'^(?:"([^"]+)"|([A-Za-z_][A-Za-z0-9_]*))\.(.+)$')
_ARRAY_SUFFIX_RE = re.compile(r"(\[\s*\])+$")
_TEMPORAL_DEFAULT_PREC_RE = re.compile(
    r"^(timestamp|time)\(6\)\s+(with time zone|without time zone)((?:\[\])*)$",
    re.IGNORECASE,
)
_TYPE_MOD_RE = re.compile(
    r"^(character varying|varchar|character|bpchar|char|numeric|decimal|"
    r"timestamptz|timestamp|timetz|time|bit varying|varbit|bit)"
    r"\s*\(([^)]+)\)"
    r"(?:\s+(with time zone|without time zone))?$",
    re.IGNORECASE,
)

PG_KEYWORDS: frozenset[str] = frozenset(
    {
        "all",
        "analyse",
        "analyze",
        "and",
        "any",
        "array",
        "as",
        "asc",
        "asymmetric",
        "both",
        "case",
        "cast",
        "char",
        "check",
        "collate",
        "column",
        "constraint",
        "create",
        "current_catalog",
        "current_date",
        "current_role",
        "current_time",
        "current_timestamp",
        "current_user",
        "default",
        "deferrable",
        "desc",
        "distinct",
        "do",
        "else",
        "end",
        "except",
        "false",
        "fetch",
        "for",
        "foreign",
        "from",
        "grant",
        "group",
        "having",
        "in",
        "initially",
        "intersect",
        "into",
        "lateral",
        "leading",
        "limit",
        "localtime",
        "localtimestamp",
        "not",
        "null",
        "offset",
        "on",
        "only",
        "or",
        "order",
        "placing",
        "primary",
        "references",
        "returning",
        "select",
        "session_user",
        "some",
        "symmetric",
        "table",
        "then",
        "to",
        "trailing",
        "true",
        "union",
        "unique",
        "user",
        "using",
        "variadic",
        "when",
        "where",
        "window",
        "with",
    }
)

_BUILTIN_PG_TYPES: frozenset[str] = frozenset(
    {
        "bigint",
        "bigserial",
        "bit",
        "bit varying",
        "bool",
        "boolean",
        "box",
        "bpchar",
        "bytea",
        "char",
        "character",
        "character varying",
        "cidr",
        "circle",
        "date",
        "datemultirange",
        "daterange",
        "decimal",
        "double precision",
        "float4",
        "float8",
        "inet",
        "int",
        "int2",
        "int4",
        "int4multirange",
        "int4range",
        "int8",
        "int8multirange",
        "int8range",
        "integer",
        "interval",
        "json",
        "jsonb",
        "line",
        "lseg",
        "macaddr",
        "macaddr8",
        "money",
        "name",
        "numeric",
        "nummultirange",
        "numrange",
        "oid",
        "path",
        "pg_lsn",
        "point",
        "polygon",
        "real",
        "regclass",
        "regconfig",
        "regdictionary",
        "regnamespace",
        "regoper",
        "regoperator",
        "regproc",
        "regprocedure",
        "regrole",
        "regtype",
        "serial",
        "smallint",
        "smallserial",
        "text",
        "tid",
        "time",
        "time with time zone",
        "time without time zone",
        "timestamp",
        "timestamp with time zone",
        "timestamp without time zone",
        "timestamptz",
        "timetz",
        "tsmultirange",
        "tsquery",
        "tsrange",
        "tstzmultirange",
        "tstzrange",
        "tsvector",
        "uuid",
        "varbit",
        "varchar",
        "xid",
        "xid8",
        "xml",
    }
)

_TYPE_ALIASES: dict[str, str] = {
    "int2": "smallint",
    "int4": "integer",
    "int": "integer",
    "int8": "bigint",
    "float4": "real",
    "float8": "double precision",
    "bool": "boolean",
    "varchar": "character varying",
    "bpchar": "character",
    "char": "character",
    "decimal": "numeric",
    "timestamptz": "timestamp with time zone",
    "timestamp": "timestamp without time zone",
    "timetz": "time with time zone",
    "time": "time without time zone",
    "varbit": "bit varying",
}

_MOD_HEAD_MAP: dict[str, str] = {
    "character varying": "character varying",
    "varchar": "character varying",
    "character": "character",
    "bpchar": "character",
    "char": "character",
    "bit varying": "bit varying",
    "varbit": "bit varying",
    "bit": "bit",
}

_ON_DELETE_SIMPLE: dict[str, str | None] = {
    "no action": None,
    "no_action": None,
    "restrict": "RESTRICT",
    "cascade": "CASCADE",
    "set null": "SET NULL",
    "set_null": "SET NULL",
    "set default": "SET DEFAULT",
    "set_default": "SET DEFAULT",
}

_TRGM_OPCLASSES: frozenset[str] = frozenset({"gin_trgm_ops", "gist_trgm_ops"})
_STORAGE_BOOL_MAP: dict[str, str] = {
    "on": "true",
    "off": "false",
    "yes": "true",
    "no": "false",
    "true": "true",
    "false": "false",
}


def split_type_schema(pg_type: str) -> tuple[str | None, str]:
    """Split an optional schema qualifier from a PostgreSQL type string."""
    s = pg_type.strip()
    m = _SCHEMA_QUAL_RE.match(s)
    if m is None:
        return None, s
    schema = m.group(1) if m.group(1) is not None else m.group(2)
    return schema, m.group(3)


def _format_modified_type(head: str, mod: str, tz: str | None) -> str:
    if head in ("numeric", "decimal"):
        return f"numeric({mod if ',' in mod else f'{mod},0'})"
    if head in _MOD_HEAD_MAP:
        return f"{_MOD_HEAD_MAP[head]}({mod})"
    if head == "timestamptz":
        return f"timestamp({mod}) with time zone"
    if head == "timetz":
        return f"time({mod}) with time zone"
    return f"{head}({mod}) {tz or 'without time zone'}"


def _normalize_single_type(base: str) -> str:
    if base.startswith('"'):
        return base
    schema, rest = split_type_schema(base)
    if schema is not None:
        if schema == "pg_catalog":
            return _normalize_single_type(rest)
        quoted_sch = (
            f'"{schema}"' if rest.startswith('"') and not base.startswith(f"{schema}.") else schema
        )
        return f"{quoted_sch}.{rest}"
    lower = " ".join(rest.split()).lower()
    if lower in _TYPE_ALIASES:
        return _TYPE_ALIASES[lower]
    m = _TYPE_MOD_RE.match(lower)
    if m is not None:
        mod = ",".join(part.strip() for part in m.group(2).split(","))
        tz = m.group(3).lower() if m.group(3) else None
        return _format_modified_type(m.group(1).lower(), mod, tz)
    return lower


def normalize_pg_type(pg_type: str) -> str:
    """Canonicalize PostgreSQL type aliases while preserving quoted user types."""
    s = pg_type.strip()
    m = _ARRAY_SUFFIX_RE.search(s)
    suffix = ""
    if m is not None:
        suffix = re.sub(r"\s+", "", m.group(0))
        s = s[: m.start()].rstrip()
    return f"{_normalize_single_type(s)}{suffix}"


_EXTENSION_TYPES: dict[str, frozenset[str]] = {
    "vector": frozenset({"vector", "halfvec", "sparsevec", "bit"}),
    "citext": frozenset({"citext"}),
    "hstore": frozenset({"hstore"}),
    "ltree": frozenset({"ltree", "lquery", "ltxtquery"}),
    "cube": frozenset({"cube"}),
    "earthdistance": frozenset({"earth"}),
    "postgis": frozenset({"geometry", "geography", "box2d", "box3d"}),
    "isn": frozenset({"ean13", "isbn", "isbn13", "ismn", "ismn13", "issn", "issn13", "upc"}),
}


def _is_extension_type(rest: str, extensions: Sequence[str]) -> bool:
    base = _ARRAY_SUFFIX_RE.sub("", rest).split("(", 1)[0].strip().lower()
    return any(base in _EXTENSION_TYPES.get(ext.lower(), frozenset()) for ext in extensions)


def canonicalize_type_for_compare(
    pg_type: str,
    *,
    table_schema: str | None = None,
    extensions: Sequence[str] = (),
) -> str:
    """Normalize a PG type for snapshot hashing and diff comparison."""
    norm = normalize_pg_type(pg_type)
    m = _TEMPORAL_DEFAULT_PREC_RE.match(norm)
    if m is not None:
        norm = f"{m.group(1).lower()} {m.group(2).lower()}{m.group(3)}"
    schema, rest = split_type_schema(norm)
    if schema is not None and (
        schema == "pg_catalog"
        or (table_schema and schema == table_schema)
        or (schema == "public" and _is_extension_type(rest, extensions))
    ):
        return rest
    return norm


def is_builtin_pg_type(pg_type: str) -> bool:
    """Return True when `pg_type` names a built-in PostgreSQL catalog type."""
    s = _ARRAY_SUFFIX_RE.sub("", normalize_pg_type(pg_type)).strip()
    schema, rest = split_type_schema(s)
    if schema is not None and schema != "pg_catalog":
        return False
    base = " ".join(re.sub(r"\([^)]*\)", "", rest).strip().lower().split())
    return base in _BUILTIN_PG_TYPES


def normalize_opclass(
    opclass: str | None,
    *,
    table_schema: str | None = None,
    extra_schemas: frozenset[str] = frozenset(),
) -> str | None:
    """Strip redundant schema qualifiers from an index operator class."""
    if opclass is None or not opclass.strip():
        return None
    schema, rest = split_type_schema(opclass.strip())
    if schema is None:
        return rest
    strip_schemas = {"pg_catalog", "public", *extra_schemas}
    if table_schema:
        strip_schemas.add(table_schema)
    return rest if schema in strip_schemas else f"{schema}.{rest}"


def can_canon_index_opclasses(
    opclasses: Sequence[str | None],
    *,
    has_pg_trgm: bool,
    using: str = "btree",
) -> bool:
    """Return True when live PG canonicalization can safely create a temp index."""
    if using.lower() not in ("btree", "gin", "gist", "brin", "hash", "spgist"):
        return False
    return not any(
        (normalize_opclass(opc) or "") in _TRGM_OPCLASSES and not has_pg_trgm
        for opc in opclasses
        if opc is not None
    )


def _unquote_coll_part(part: str) -> str:
    p = part.strip()
    if len(p) >= 2 and p[0] == '"' and p[-1] == '"':
        return p[1:-1].replace('""', '"')
    return p


def normalize_collation(
    collation: str | None,
    *,
    table_schema: str | None = None,
) -> str | None:
    """Normalize collation names across quoted, `pg_catalog.`, and same-schema spellings."""
    if collation is None:
        return None
    s = collation.strip()
    if not s or s.lower() in ("default", '"default"'):
        return None
    schema, rest = split_type_schema(s)
    if schema is not None:
        sch = _unquote_coll_part(schema)
        name = _unquote_coll_part(rest)
        if name.lower() == "default" and sch in ("pg_catalog", "public"):
            return None
        if sch == "pg_catalog" or (table_schema is not None and sch == table_schema):
            return name
        return f"{sch}.{name}"
    name = _unquote_coll_part(s)
    return None if name.lower() == "default" else name


def normalize_storage_param_value(val: str) -> str:
    """Normalize an index storage parameter value across PG reloptions and Python IR."""
    s = val.strip()
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        s = s[1:-1].replace("''", "'")
    return _STORAGE_BOOL_MAP.get(s.lower(), s)


def parse_reloptions(raw: Sequence[str] | None) -> tuple[tuple[str, str], ...]:
    """Parse PostgreSQL `pg_class.reloptions` array entries into sorted `(key, value)` pairs."""
    if not raw:
        return ()
    pairs = [
        (k.strip().lower(), v.strip())
        for item in raw
        if "=" in item
        for k, v in (item.split("=", 1),)
    ]
    return tuple(sorted(pairs))


def normalize_on_delete(on_delete: str | OnDelete | None) -> str | None:
    """Normalize FK `ON DELETE` action strings across PG and Python model representations."""
    if on_delete is None:
        return None
    raw = on_delete.value if isinstance(on_delete, OnDelete) else str(on_delete)
    s = " ".join(raw.strip().split())
    if not s:
        return None
    low = s.lower()
    if low in _ON_DELETE_SIMPLE:
        return _ON_DELETE_SIMPLE[low]
    for prefix, canon in (("set null", "SET NULL"), ("set default", "SET DEFAULT")):
        if low.startswith(prefix):
            return f"{canon} {s[len(prefix) :].strip()}"
    return s.upper()
