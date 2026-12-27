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
    for opc in opclasses:
        if opc is None:
            continue
        norm = (normalize_opclass(opc) or "").lower()
        if (norm in _TRGM_OPCLASSES or "trgm" in norm) and not has_pg_trgm:
            return False
        if "vector" in norm or "halfvec" in norm:
            return False
    return True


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


_CHECK_CONDEF_RE = re.compile(
    r"^CHECK\s*\((.+)\)(?:\s+(?:NO\s+INHERIT|NOT\s+VALID|NOT\s+ENFORCED))*\s*$",
    re.IGNORECASE | re.DOTALL,
)


def extract_check_expr(cdef: str) -> str | None:
    """Extract the inner expression from a PG `CHECK (...) [NO INHERIT|NOT VALID|NOT ENFORCED]`."""
    m = _CHECK_CONDEF_RE.match(cdef.strip())
    return m.group(1) if m is not None else None


_OP_WRAP_RE = re.compile(r"^OPERATOR\s*\((?:[^.)]+\.)?([^)]+)\)$", re.IGNORECASE)

_LITERAL_CAST_RE = re.compile(
    r"('(?:''|[^'])*')\s*::\s*(?:text|jsonb|json|character varying|varchar)\b(?!\s*\[)",
    re.IGNORECASE,
)

_PAREN_NUM_CAST_RE = re.compile(r"\(([a-z_][a-z0-9_]*)\)\s*::\s*numeric\b", re.IGNORECASE)

_TRAILING_CAST_RE = re.compile(
    r"^(.+?)\s*::\s*(?:text|jsonb|json|character varying|varchar)$",
    re.IGNORECASE,
)

_CONST_EXPR_MAP: dict[str, str] = {
    "CURRENT_TIMESTAMP": "now()",
    "TRUE": "true",
    "FALSE": "false",
}


def consume_quoted(src: str, start: int, quote: str, *, escape_backslash: bool) -> int:
    """Advance past a SQL single- or double-quoted literal starting at `start`."""
    i = start + 1
    n = len(src)
    while i < n:
        ch = src[i]
        if escape_backslash and ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == quote:
            if i + 1 < n and src[i + 1] == quote:
                i += 2
                continue
            return i + 1
        i += 1
    return n


def next_quoted_end(src: str, pos: int) -> int | None:
    """If `src[pos]` starts a SQL quoted literal/ident, return its end index, else None."""
    ch = src[pos]
    if ch in ("E", "e") and pos + 1 < len(src) and src[pos + 1] == "'":
        return consume_quoted(src, pos + 1, "'", escape_backslash=True)
    if ch == "'":
        return consume_quoted(src, pos, "'", escape_backslash=False)
    if ch == '"':
        return consume_quoted(src, pos, '"', escape_backslash=False)
    return None


def _outer_parens_wrap_all(s: str) -> bool:
    depth = 0
    i = 0
    n = len(s)
    while i < n:
        q_end = next_quoted_end(s, i)
        if q_end is not None:
            i = q_end
            continue
        ch = s[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0 and i < n - 1:
                return False
        i += 1
    return depth == 0


def _strip_outer_parens(expr: str) -> str:
    s = expr.strip()
    while s.startswith("(") and s.endswith(")") and _outer_parens_wrap_all(s):
        s = s[1:-1].strip()
    return s


def _clean_double_quoted_ident(raw_ident: str) -> str:
    inner = raw_ident[1:-1].replace('""', '"')
    if _SIMPLE_IDENT_RE.match(inner) and inner not in PG_KEYWORDS:
        return inner
    return raw_ident


def _tokenize_and_clean(expr: str) -> str:
    expr = expr.strip()
    out: list[str] = []
    i = 0
    n = len(expr)
    pending_space = False
    while i < n:
        ch = expr[i]
        if ch.isspace():
            pending_space = True
            i += 1
            continue
        if pending_space:
            out.append(" ")
            pending_space = False
        q_end = next_quoted_end(expr, i)
        if q_end is not None:
            token = expr[i:q_end]
            out.append(_clean_double_quoted_ident(token) if ch == '"' else token)
            i = q_end
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _strip_redundant_literal_casts(expr: str) -> str:
    if "(" not in expr:
        return _LITERAL_CAST_RE.sub(r"\1", expr)
    m = _TRAILING_CAST_RE.match(expr)
    if m is not None:
        inner = _strip_outer_parens(m.group(1))
        if inner.startswith("'") and inner.endswith("'"):
            return inner
    return expr


def normalize_sql_expr(expr: str) -> str:
    """Normalize a PostgreSQL expression string for stable comparison."""
    cleaned = _strip_outer_parens(_tokenize_and_clean(expr.strip()))
    cleaned = _strip_outer_parens(_strip_redundant_literal_casts(cleaned))
    cleaned = _PAREN_NUM_CAST_RE.sub(r"(\1)", cleaned)
    return _CONST_EXPR_MAP.get(cleaned.upper(), cleaned)


def canonicalize_sql_expr_for_hash(expr: str | None) -> str | None:
    """Normalize and case-fold unquoted SQL for canonical snapshot hashing."""
    if expr is None:
        return None
    norm = normalize_sql_expr(expr)
    out: list[str] = []
    i = 0
    n = len(norm)
    while i < n:
        q_end = next_quoted_end(norm, i)
        if q_end is not None:
            out.append(norm[i:q_end])
            i = q_end
            continue
        out.append(norm[i].lower())
        i += 1
    return "".join(out)


def split_top_level_commas(text: str) -> list[str]:
    """Split `text` on commas outside parentheses and SQL quoted literals."""
    parts: list[str] = []
    depth = 0
    start = 0
    i = 0
    n = len(text)
    while i < n:
        q_end = next_quoted_end(text, i)
        if q_end is not None:
            i = q_end
            continue
        ch = text[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(text[start:i].strip())
            start = i + 1
        i += 1
    tail = text[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def _unquote_ident(token: str) -> str:
    s = token.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return s[1:-1].replace('""', '"')
    return s


def _find_matching_paren(src: str, open_idx: int) -> int:
    depth = 0
    i = open_idx
    n = len(src)
    while i < n:
        q_end = next_quoted_end(src, i)
        if q_end is not None:
            i = q_end
            continue
        ch = src[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _parse_exclude_element(item: str) -> tuple[str, str]:
    parts = re.split(r"\s+WITH\s+", item, maxsplit=1, flags=re.IGNORECASE)
    if len(parts) != 2:
        raise ValueError(f"Invalid EXCLUDE element: {item!r}")
    col_name = _unquote_ident(parts[0])
    op = parts[1].strip()
    op_m = _OP_WRAP_RE.match(op)
    if op_m is not None:
        op = op_m.group(1).strip()
    return col_name, op


def parse_exclude_condef(condef: str) -> tuple[str, tuple[tuple[str, str], ...], str | None]:
    """Parse PostgreSQL `pg_get_constraintdef` output for an `EXCLUDE` constraint."""
    s = condef.strip()
    m = re.match(
        r"^EXCLUDE\s+(?:USING\s+(?:\"([^\"]+)\"|([A-Za-z_][A-Za-z0-9_]*))\s*)?\(",
        s,
        re.IGNORECASE,
    )
    if m is None:
        raise ValueError(f"Unable to parse EXCLUDE constraint definition: {condef!r}")
    using = (m.group(1) or m.group(2) or "gist").lower()
    open_idx = m.end() - 1
    end_idx = _find_matching_paren(s, open_idx)
    if end_idx == -1:
        raise ValueError(f"Unable to parse EXCLUDE constraint definition: {condef!r}")
    body = s[open_idx + 1 : end_idx]
    rest = s[end_idx + 1 :].strip()
    where_sql: str | None = None
    m_w = re.match(r"^WHERE\s*\((.+)\)\s*$", rest, re.IGNORECASE | re.DOTALL)
    if m_w is not None:
        where_sql = normalize_sql_expr(m_w.group(1))
    elements = tuple(_parse_exclude_element(item) for item in split_top_level_commas(body))
    return using, elements, where_sql
