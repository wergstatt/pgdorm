"""SQL fragment validation, type-widening checks, and identifier/column extraction helpers."""

import re
from collections.abc import Iterable

from pgdorm.migrate._catalog import MigrationHazard
from pgdorm.migrate.enums import HazardLevel

_PG_MAX_IDENT_BYTES = 63
_IDENT_TOKEN_RE = re.compile(r'"([^"]+)"|\b([a-zA-Z_][a-zA-Z0-9_]*)\b')
_VOLATILE_DEFAULT_PATTERNS: tuple[str, ...] = (
    "clock_timestamp(",
    "random(",
    "gen_random_uuid(",
    "uuidv4(",
    "uuidv7(",
    "nextval(",
    "txid_current(",
    "pg_current_xact_id(",
    "timeofday(",
    "statement_timestamp(",
)
_PG_SQL_KEYWORDS: frozenset[str] = frozenset(
    {
        "and",
        "or",
        "not",
        "is",
        "null",
        "true",
        "false",
        "in",
        "like",
        "ilike",
        "between",
        "case",
        "when",
        "then",
        "else",
        "end",
        "cast",
        "as",
        "from",
        "select",
        "where",
        "exists",
        "any",
        "all",
        "some",
        "coalesce",
        "nullif",
        "lower",
        "upper",
        "length",
        "current_user",
        "current_setting",
        "now",
        "current_timestamp",
        "current_date",
        "text",
        "integer",
        "bigint",
        "boolean",
        "numeric",
        "uuid",
        "date",
        "timestamp",
        "timestamptz",
        "jsonb",
        "json",
    }
)


def _step_sql_char(
    expr: str, idx: int, quote: str | None, depth: int, label: str
) -> tuple[int, str | None, int]:
    ch = expr[idx]
    if quote is not None:
        if ch == quote and idx + 1 < len(expr) and expr[idx + 1] == quote:
            return idx + 2, quote, depth
        return idx + 1, None if ch == quote else quote, depth
    if ch in ("'", '"'):
        return idx + 1, ch, depth
    if ch == "(":
        return idx + 1, None, depth + 1
    if ch == ")":
        if depth <= 0:
            raise ValueError(f"Invalid {label} expression (unbalanced parentheses): {expr!r}")
        return idx + 1, None, depth - 1
    if ch == ";":
        raise ValueError(f"Invalid {label} expression (forbidden semicolon): {expr!r}")
    return idx + 1, None, depth


def validate_sql_fragment(expr: str, *, label: str) -> str:
    """Validate balanced quotes/parens and reject NUL/semicolon injection tokens."""
    if "\x00" in expr:
        raise ValueError(f"Invalid {label} expression: NUL byte not allowed")
    depth = 0
    quote: str | None = None
    i = 0
    n = len(expr)
    while i < n:
        i, quote, depth = _step_sql_char(expr, i, quote, depth, label)
    if quote is not None or depth != 0:
        raise ValueError(f"Invalid {label} expression (unclosed quote or parens): {expr!r}")
    return expr


def check_ident_length(name: str, *, table: str | None = None) -> tuple[MigrationHazard, ...]:
    """Return an `identifier_too_long` hazard if `name` exceeds PostgreSQL's 63-byte limit."""
    if len(name.encode("utf-8")) > _PG_MAX_IDENT_BYTES:
        return (
            MigrationHazard(
                level=HazardLevel.BREAKING,
                code="identifier_too_long",
                message=f"Identifier '{name}' exceeds PostgreSQL's 63-byte limit",
                table=table,
            ),
        )
    return ()


def is_volatile_default(default_sql: str | None) -> bool:
    """Return True if a column DEFAULT expression invokes a volatile function."""
    if not default_sql:
        return False
    low = default_sql.lower()
    return any(tok in low for tok in _VOLATILE_DEFAULT_PATTERNS)


def extract_referenced_cols(
    expr_sql: str | None,
    known_cols: set[str] | frozenset[str] | None = None,
) -> set[str]:
    """Extract candidate column names referenced in a SQL expression."""
    if not expr_sql:
        return set()
    cleaned = re.sub(r"'(?:''|[^'])*'", " ", expr_sql)
    found: set[str] = set()
    for m in _IDENT_TOKEN_RE.finditer(cleaned):
        ident = m.group(1) or m.group(2)
        if not ident:
            continue
        if known_cols:
            if ident in known_cols:
                found.add(ident)
        elif ident.lower() not in _PG_SQL_KEYWORDS:
            found.add(ident)
    return found


def _is_safe_varchar_widening(old_n: str, new_n: str) -> bool:
    m_old = re.match(r"^character varying\((\d+)\)$", old_n)
    if not m_old:
        return False
    if new_n in ("text", "character varying"):
        return True
    m_new = re.match(r"^character varying\((\d+)\)$", new_n)
    return bool(m_new and int(m_new.group(1)) >= int(m_old.group(1)))


def _is_safe_numeric_widening(old_n: str, new_n: str) -> bool:
    m_old = re.match(r"^numeric\((\d+),(\d+)\)$", old_n)
    if not m_old:
        return False
    if new_n == "numeric":
        return True
    m_new = re.match(r"^numeric\((\d+),(\d+)\)$", new_n)
    return bool(
        m_new
        and int(m_new.group(2)) == int(m_old.group(2))
        and int(m_new.group(1)) >= int(m_old.group(1))
    )


def is_safe_type_widening(old_type: str | None, new_type: str) -> bool:
    """Return True when PG can perform `ALTER COLUMN TYPE` without a full table rewrite."""
    if old_type is None:
        return False
    from pgdorm.migrate._catalog import normalize_pg_type  # noqa: PLC0415

    old_n = normalize_pg_type(old_type)
    new_n = normalize_pg_type(new_type)
    if old_n == new_n or (old_n == "character varying" and new_n == "text"):
        return True
    return _is_safe_varchar_widening(old_n, new_n) or _is_safe_numeric_widening(old_n, new_n)


def non_ident_hazards(hazards: Iterable[MigrationHazard]) -> list[MigrationHazard]:
    return [h for h in hazards if h.code != "identifier_too_long"]
