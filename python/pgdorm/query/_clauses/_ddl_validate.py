"""Strict identifier, UUID, partition bound, and DDL option validators."""

import re
from uuid import UUID

_SIMPLE_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
_OPCLASS_RE = re.compile(r"^[a-z_][a-z0-9_]*(?:\.[a-z_][a-z0-9_]*)?$")
_SAFE_PG_KEYWORDS = frozenset(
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
        "authorization",
        "between",
        "bigint",
        "binary",
        "bit",
        "boolean",
        "both",
        "case",
        "cast",
        "char",
        "character",
        "check",
        "coalesce",
        "collate",
        "collation",
        "column",
        "concurrently",
        "constraint",
        "create",
        "cross",
        "current_catalog",
        "current_date",
        "current_role",
        "current_schema",
        "current_time",
        "current_timestamp",
        "current_user",
        "dec",
        "decimal",
        "default",
        "deferrable",
        "desc",
        "distinct",
        "do",
        "else",
        "end",
        "except",
        "exists",
        "extract",
        "false",
        "fetch",
        "float",
        "for",
        "foreign",
        "freeze",
        "from",
        "full",
        "grant",
        "greatest",
        "group",
        "grouping",
        "having",
        "ilike",
        "in",
        "initially",
        "inner",
        "inout",
        "int",
        "integer",
        "intersect",
        "interval",
        "into",
        "is",
        "isnull",
        "join",
        "lateral",
        "leading",
        "least",
        "left",
        "like",
        "limit",
        "localtime",
        "localtimestamp",
        "merge_action",
        "natural",
        "not",
        "notnull",
        "null",
        "nullif",
        "numeric",
        "offset",
        "on",
        "only",
        "or",
        "order",
        "outer",
        "overlaps",
        "placing",
        "primary",
        "references",
        "returning",
        "right",
        "select",
        "session_user",
        "similar",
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
        "values",
        "variadic",
        "verbose",
        "when",
        "where",
        "window",
        "with",
    }
)

_VALID_INDEX_ORDERS = frozenset(
    {
        "",
        "ASC",
        "DESC",
        "ASC NULLS FIRST",
        "ASC NULLS LAST",
        "DESC NULLS FIRST",
        "DESC NULLS LAST",
    }
)
_VALID_PARTITION_STRATEGIES = frozenset({"RANGE", "LIST", "HASH"})
_ON_DELETE_SQL: dict[str, str] = {
    "no_action": "NO ACTION",
    "NO ACTION": "NO ACTION",
    "restrict": "RESTRICT",
    "RESTRICT": "RESTRICT",
    "cascade": "CASCADE",
    "CASCADE": "CASCADE",
    "set_null": "SET NULL",
    "SET NULL": "SET NULL",
    "set_default": "SET DEFAULT",
    "SET DEFAULT": "SET DEFAULT",
}


def raise_value_error(message: str) -> None:
    """Raise `ValueError` for explicit public API / DDL validation contracts."""
    raise ValueError(message)


def coerce_uuid_str(value: str) -> UUID:
    """Parse a UUID string or raise a contextual `ValueError`."""
    try:
        return UUID(value)
    except ValueError as exc:
        raise ValueError(f'invalid UUID string "{value}"') from exc


def quote_ident(name: str) -> str:
    """Quote a PostgreSQL identifier when it is reserved or non-simple."""
    if "\x00" in name or not name:
        raise ValueError(f"Invalid PostgreSQL identifier: {name!r}")
    if _SIMPLE_IDENT_RE.match(name) and name not in _SAFE_PG_KEYWORDS:
        return name
    escaped = name.replace('"', '""')
    return f'"{escaped}"'


def qual_ident(schema: str | None, name: str) -> str:
    """Format an optionally schema-qualified PostgreSQL identifier."""
    if schema:
        return f"{quote_ident(schema)}.{quote_ident(name)}"
    return quote_ident(name)


def quote_sql_str(value: str) -> str:
    """Quote a single-quoted PostgreSQL string literal."""
    if "\x00" in value:
        raise ValueError("SQL string literal cannot contain NUL byte")
    return "'" + value.replace("'", "''") + "'"


def validate_opclass(opclass: str) -> str:
    """Validate an index operator class name."""
    if not _OPCLASS_RE.match(opclass):
        raise ValueError(f"Invalid index opclass (operator class): {opclass!r}")
    return opclass


def validate_index_order(order: str) -> str:
    """Validate an index column ordering modifier."""
    normalized = order.strip().upper()
    if normalized not in _VALID_INDEX_ORDERS:
        raise ValueError(f"Invalid index column order: {order!r}")
    return normalized


def validate_partition_strategy(strategy: str) -> str:
    """Validate a PostgreSQL partitioning strategy."""
    normalized = strategy.strip().upper()
    if normalized not in _VALID_PARTITION_STRATEGIES:
        raise ValueError(f"Invalid partition strategy: {strategy!r}")
    return normalized


def normalize_on_delete(on_delete: str) -> str:
    """Validate and normalize an `ON DELETE` referential action."""
    if on_delete in _ON_DELETE_SQL:
        return _ON_DELETE_SQL[on_delete]
    upper = on_delete.strip().upper()
    if upper in _ON_DELETE_SQL:
        return _ON_DELETE_SQL[upper]
    raise ValueError(f"Invalid ON DELETE action: {on_delete!r}")


def _skip_quoted(raw: str, start: int) -> int:
    i = start + 1
    n = len(raw)
    while i < n:
        if raw[i] == "'":
            if i + 1 < n and raw[i + 1] == "'":
                i += 2
                continue
            return i + 1
        i += 1
    raise ValueError(f"Unterminated string literal in FOR VALUES clause: {raw!r}")


def _scan_for_values(raw: str) -> None:
    depth = 0
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == "'":
            i = _skip_quoted(raw, i)
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                raise ValueError(f"Unbalanced parentheses in FOR VALUES clause: {raw!r}")
        elif ch == ";":
            raise ValueError(f"Forbidden semicolon in FOR VALUES clause: {raw!r}")
        elif raw.startswith("--", i) or raw.startswith("/*", i):
            raise ValueError(f"Forbidden SQL comment in FOR VALUES clause: {raw!r}")
        i += 1
    if depth != 0:
        raise ValueError(f"Unbalanced parentheses in FOR VALUES clause: {raw!r}")


def validate_for_values(for_values: str) -> str:
    """Validate a PostgreSQL partition `FOR VALUES ...` clause against injection."""
    if "\x00" in for_values:
        raise ValueError("NUL byte not allowed in FOR VALUES clause")
    stripped = for_values.strip()
    upper = stripped.upper()
    if not upper.startswith(("FROM (", "IN (", "WITH (")):
        raise ValueError(
            f"Invalid FOR VALUES clause (expected FROM (...), IN (...), or WITH (...)): "
            f"{for_values!r}"
        )
    _scan_for_values(stripped)
    return stripped
