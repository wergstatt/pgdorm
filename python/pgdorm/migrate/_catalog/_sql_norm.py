"""PostgreSQL type, expression, opclass, and index normalization and validation."""

import re

from pgdorm._compat import frozendict
from pgdorm.enums import IndexMethod, IndexOrder
from pgdorm.migrate._catalog._ident_norm import (
    collapse_ws_outside_quotes,
    is_builtin_pg_type_base,
    lowercase_outside_quotes,
    peel_array_suffix,
    split_type_schema,
    unquote_simple_idents,
)

_TYPE_ALIASES: frozendict[str, str] = frozendict(
    {
        "int2": "smallint",
        "int4": "integer",
        "int": "integer",
        "int8": "bigint",
        "float4": "real",
        "float8": "double precision",
        "bool": "boolean",
        "time": "time without time zone",
        "timetz": "time with time zone",
        "timestamptz": "timestamp with time zone",
        "timestamp": "timestamp without time zone",
        "bpchar": "character",
        "char": "character",
        "varchar": "character varying",
        "decimal": "numeric",
    }
)

VARCHAR_LEN_RE = re.compile(r"^(?:character varying|varchar)\s*\((\d+)\)$", re.IGNORECASE)
CHAR_LEN_RE = re.compile(r"^(?:character|char|bpchar)\s*\((\d+)\)$", re.IGNORECASE)
NUMERIC_PREC_RE = re.compile(
    r"^(?:numeric|decimal)\s*\(\s*(\d+)\s*(?:,\s*(\d+)\s*)?\)$", re.IGNORECASE
)
_TIMESTAMP_PREC_RE = re.compile(
    r"^(timestamp|time)(tz)?\s*\(\s*(\d+)\s*\)(?:\s+(with|without)\s+time\s+zone)?$",
    re.IGNORECASE,
)
_ARRAY_RE = re.compile(r"^(.+)\[\]$")
_EMPTY_ARRAY_CAST_RE = re.compile(r"^array\[\s*\]::", re.IGNORECASE)
_CAST_SUFFIX_RE = re.compile(
    r"::(?:text|character varying(?:\(\d+\))?|varchar(?:\(\d+\))?|integer|bigint|smallint"
    r"|numeric(?:\(\d+(?:,\s*\d+)?\))?|double precision|real|boolean|jsonb|json|uuid"
    r"|timestamp with time zone|timestamp without time zone|date|regclass"
    r"|\"?[a-z_][a-z0-9_]*\"?\[\])$",
    re.IGNORECASE,
)
_SQL_CANON_LITERALS: frozendict[str, str] = frozendict(
    {
        "current_timestamp": "now()",
        "now()": "now()",
        "current_date": "CURRENT_DATE",
        "true": "true",
        "false": "false",
    }
)
_OPCLASS_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)?$")
_BUILTIN_INDEX_METHOD_VALUES = frozenset(m.value for m in IndexMethod)
_DEFAULT_TEMPORAL_PRECISION: frozendict[str, str] = frozendict(
    {
        "timestamp(6) with time zone": "timestamp with time zone",
        "timestamp(6) without time zone": "timestamp without time zone",
        "time(6) without time zone": "time without time zone",
        "time(6) with time zone": "time with time zone",
    }
)


def normalize_pg_type_for_schema(
    pg_type: str,
    *,
    table_schema: str = "public",
    extra_schemas: frozenset[str] = frozenset(),
) -> str:
    """Canonicalize redundant schema prefixes and default `(6)` temporal precision on types."""
    norm = normalize_pg_type(pg_type)
    base, arr_suffix = peel_array_suffix(norm)
    nsp, rest = split_type_schema(base)
    if nsp is not None and nsp in {"pg_catalog", "public", table_schema, *extra_schemas}:
        base = rest
    base = _DEFAULT_TEMPORAL_PRECISION.get(base, base)
    return f"{base}{arr_suffix}"


def is_builtin_pg_type(pg_type: str) -> bool:
    """Return True when `pg_type` names a core `pg_catalog` PostgreSQL type."""
    return is_builtin_pg_type_base(normalize_pg_type(pg_type))


def normalize_pg_type(raw: str) -> str:
    """Normalize PostgreSQL type aliases into the canonical `format_type()` spelling."""
    s = " ".join(lowercase_outside_quotes(raw.strip()).split())
    if s.startswith("custom:"):
        s = s.removeprefix("custom:").strip()
    if m := _ARRAY_RE.match(s):
        return f"{normalize_pg_type(m.group(1))}[]"
    if s in _TYPE_ALIASES:
        return _TYPE_ALIASES[s]
    if m := VARCHAR_LEN_RE.match(s):
        out = f"character varying({m.group(1)})"
    elif m := CHAR_LEN_RE.match(s):
        out = f"character({m.group(1)})"
    elif m := NUMERIC_PREC_RE.match(s):
        out = f"numeric({m.group(1)},{m.group(2) if m.group(2) is not None else '0'})"
    elif m := _TIMESTAMP_PREC_RE.match(s):
        base, tz_flag, prec, tz_clause = m.group(1).lower(), m.group(2), m.group(3), m.group(4)
        with_tz = bool(tz_flag) or (tz_clause is not None and tz_clause.lower() == "with")
        out = f"{base}({prec}) {'with' if with_tz else 'without'} time zone"
    else:
        out = s
    return out


def balanced_outer_parens(s: str) -> bool:
    depth, in_single = 0, False
    for i, ch in enumerate(s):
        if ch == "'":
            in_single = not in_single
        elif not in_single and ch in "()":
            depth += 1 if ch == "(" else -1
            if depth == 0 and i < len(s) - 1:
                return False
    return depth == 0


def _strip_outer_parens(s: str) -> str:
    while s.startswith("(") and s.endswith(")") and balanced_outer_parens(s):
        s = s[1:-1].strip()
    return s


def normalize_sql_expr(expr: str | None) -> str | None:
    """Canonicalize PG default/check/index expressions so live introspection matches IR."""
    if expr is None:
        return None
    s = _strip_outer_parens(collapse_ws_outside_quotes(expr))
    if not _EMPTY_ARRAY_CAST_RE.match(s):
        s = _strip_outer_parens(_CAST_SUFFIX_RE.sub("", s).strip())
    s = unquote_simple_idents(s)
    return _SQL_CANON_LITERALS.get(s.lower(), s)


def validate_opclass(opclass: str | None) -> None:
    if opclass is not None and not _OPCLASS_RE.match(opclass):
        raise ValueError(f"Invalid index opclass {opclass!r}: expected a PostgreSQL identifier")


def _strip_quoted(expr: str) -> str:
    out: list[str] = []
    quote = ""
    for ch in expr:
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
        else:
            out.append(ch)
    if quote:
        raise ValueError("unclosed SQL quote")
    return "".join(out)


def validate_sql_fragment(expr: str | None, *, label: str) -> None:
    if not expr:
        return
    try:
        unquoted = _strip_quoted(expr)
    except ValueError as exc:
        raise ValueError(f"Invalid {label}: {exc}") from None
    if ";" in unquoted:
        raise ValueError(f"Invalid {label}: multiple SQL statements are forbidden")
    depth = 0
    for ch in unquoted:
        if ch in "()":
            depth += 1 if ch == "(" else -1
            if depth < 0:
                raise ValueError(f"Invalid {label}: unbalanced parentheses")
    if depth != 0:
        raise ValueError(f"Invalid {label}: unbalanced parentheses")


def normalize_sql_sig(expr: str | None) -> str | None:
    """Canonicalize a SQL expression for equality comparison while preserving literal case."""
    s = normalize_sql_expr(expr)
    return lowercase_outside_quotes(s) if s else None


def normalize_index_using(raw: IndexMethod | str) -> IndexMethod | str:
    """Normalize built-in access methods to `IndexMethod` while preserving custom extension AMs."""
    if isinstance(raw, IndexMethod):
        return raw
    low = str(raw).strip().lower()
    return IndexMethod(low) if low in _BUILTIN_INDEX_METHOD_VALUES else low


def normalize_index_order_enum(raw: str) -> IndexOrder:
    """Normalize index sort-order values (mapping `'ASC'` to `IndexOrder.ASC`)."""
    cleaned = " ".join(raw.strip().upper().split())
    return IndexOrder.ASC if cleaned in ("", "ASC") else IndexOrder(cleaned)
