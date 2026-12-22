"""Live `pg_catalog` parent & bound verification for idempotent partition creation."""

import datetime as dt
import re
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from enum import Enum
from uuid import UUID

from pgdorm._pgdorm import RustCompiledQuery
from pgdorm.model import PartitionBounds, SchemaLintError, Table
from pgdorm.query import current_schema, func, select
from pgdorm.query._internal import compile_statement
from pgdorm.runtime._primitives._pg_catalog import PgClass, PgInherits, PgNamespace

_RANGE_RE = re.compile(r"^FOR\s+VALUES\s+FROM\s+\((.+)\)\s+TO\s+\((.+)\)$", re.IGNORECASE)
_LIST_RE = re.compile(r"^FOR\s+VALUES\s+IN\s+\((.+)\)$", re.IGNORECASE)
_HASH_RE = re.compile(
    r"^FOR\s+VALUES\s+WITH\s+\(\s*modulus\s+(\d+)\s*,\s*remainder\s+(\d+)\s*\)$",
    re.IGNORECASE,
)


_TUPLE_TOK_RE = re.compile(r"(?:'(?:''|[^'])*'|[^,])+")


def _split_sql_tuple(raw: str) -> list[str]:
    """Split a comma-separated SQL literal tuple while respecting single-quoted strings."""
    return [m.group(0).strip() for m in _TUPLE_TOK_RE.finditer(raw)]


def _unquote_sql_literal(tok: str) -> str:
    s = tok.strip()
    if "::" in s and s.startswith("'") and (end := s.rfind("'", 1)) > 0:
        s = s[: end + 1]
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        return s[1:-1].replace("''", "'")
    return s


def _match_temporal_or_uuid(unquoted: str, expected: object) -> bool:
    ok = False
    try:
        if isinstance(expected, dt.datetime):
            parsed = dt.datetime.fromisoformat(unquoted)
            ok = (parsed.tzinfo is None) == (expected.tzinfo is None) and parsed == expected
        elif isinstance(expected, dt.date):
            ok = dt.date.fromisoformat(unquoted) == expected
        else:
            ok = UUID(unquoted) == expected
    except ValueError:
        ok = False
    return ok


def _match_numeric(unquoted: str, expected: float | Decimal) -> bool:
    try:
        return Decimal(unquoted) == Decimal(str(expected))
    except InvalidOperation:
        return False


def _bound_token_matches(actual_tok: str, expected: object) -> bool:
    if isinstance(expected, Enum):
        expected = expected.value
    keyword = getattr(expected, "keyword", None)
    if isinstance(keyword, str):
        return actual_tok.strip().upper() == keyword.upper()
    if expected is None:
        return actual_tok.strip().upper() == "NULL"
    if isinstance(expected, bool):
        return actual_tok.strip().lower() == ("true" if expected else "false")
    unquoted = _unquote_sql_literal(actual_tok)
    if isinstance(expected, (int, float, Decimal)):
        return _match_numeric(unquoted, expected)
    if isinstance(expected, (dt.datetime, dt.date, UUID)):
        return _match_temporal_or_uuid(unquoted, expected)
    return isinstance(expected, str) and unquoted == expected


def _match_range_bound(actual_expr: str, bounds: PartitionBounds) -> bool:
    m = _RANGE_RE.match(actual_expr)
    if m is None:
        return False
    lo_toks = _split_sql_tuple(m.group(1))
    hi_toks = _split_sql_tuple(m.group(2))
    if len(lo_toks) != len(bounds.lower) or len(hi_toks) != len(bounds.upper):
        return False
    return all(
        _bound_token_matches(tok, exp) for tok, exp in zip(lo_toks, bounds.lower, strict=True)
    ) and all(
        _bound_token_matches(tok, exp) for tok, exp in zip(hi_toks, bounds.upper, strict=True)
    )


def _match_list_bound(actual_expr: str, bounds: PartitionBounds) -> bool:
    m = _LIST_RE.match(actual_expr)
    if m is None:
        return False
    toks = _split_sql_tuple(m.group(1))
    if len(toks) != len(bounds.values):
        return False
    remaining = list(bounds.values)
    for tok in toks:
        idx = next((i for i, exp in enumerate(remaining) if _bound_token_matches(tok, exp)), None)
        if idx is None:
            return False
        remaining.pop(idx)
    return True


def partition_bounds_match(actual_expr: str, bounds: PartitionBounds) -> bool:
    """Return True when PostgreSQL's `pg_get_expr(relpartbound, oid)` matches `bounds`."""
    cleaned = actual_expr.strip()
    if bounds.strategy == "DEFAULT":
        return cleaned.upper() == "DEFAULT"
    if bounds.strategy == "HASH":
        m = _HASH_RE.match(cleaned)
        return (
            m is not None
            and int(m.group(1)) == bounds.modulus
            and int(m.group(2)) == bounds.remainder
        )
    if bounds.strategy == "RANGE":
        return _match_range_bound(cleaned, bounds)
    return _match_list_bound(cleaned, bounds)


def compile_verify_partitions_query(
    parent: type[Table],
    specs: Sequence[tuple[str, PartitionBounds]],
    *,
    search_path: str | None,
) -> RustCompiledQuery:
    """Compile a catalog lookup checking parent & partition bounds for existing partitions."""
    part_schema = parent.__pg_schema__ or search_path
    c_cls = PgClass.alias("c")
    c_ns = PgNamespace.alias("cn")
    p_cls = PgClass.alias("p")
    p_ns = PgNamespace.alias("pn")
    ns_cond = c_ns.nspname == part_schema if part_schema else c_ns.nspname == current_schema()
    part_names = [name for name, _ in specs]
    stmt = (
        select(c_cls)
        .join(c_ns, on=c_cls.relnamespace == c_ns.oid)
        .left_join(PgInherits, on=PgInherits.inhrelid == c_cls.oid)
        .left_join(p_cls, on=PgInherits.inhparent == p_cls.oid)
        .left_join(p_ns, on=p_cls.relnamespace == p_ns.oid)
        .columns(
            c_cls.relname,
            p_ns.nspname,
            p_cls.relname,
            func("pg_catalog.pg_get_expr", c_cls.relpartbound, c_cls.oid),
            c_ns.nspname,
        )
        .where(ns_cond & c_cls.relname.in_any(part_names))
    )
    return compile_statement(stmt, search_path=search_path)


def _check_partition_entry(
    expected_parent: str,
    name: str,
    bounds: PartitionBounds,
    entry: tuple[object, object, object, object],
) -> None:
    actual_p_schema, actual_p_name, actual_bound, part_schema = entry
    if actual_p_name != expected_parent or actual_p_schema != part_schema:
        actual_desc = (
            f"{actual_p_schema}.{actual_p_name}"
            if actual_p_name is not None
            else "standalone non-partition table"
        )
        raise SchemaLintError(
            f"Existing relation {part_schema}.{name} does not match expected partition parent "
            f"{part_schema}.{expected_parent} (found {actual_desc})"
        )
    if not isinstance(actual_bound, str) or not partition_bounds_match(actual_bound, bounds):
        for_vals, is_def = bounds.to_sql()
        expected_desc = "DEFAULT" if is_def else f"FOR VALUES {for_vals}"
        raise SchemaLintError(
            f"Existing partition {part_schema}.{name} of {expected_parent} has bounds "
            f"{actual_bound!r}, expected {expected_desc!r}"
        )


def verify_partition_rows(
    parent: type[Table],
    specs: Sequence[tuple[str, PartitionBounds]],
    rows: Sequence[object],
) -> None:
    """Raise `SchemaLintError` if any existing relation disagrees on parent or partition bounds."""
    by_name = {
        str(row[0]): (row[1], row[2], row[3], row[4])
        for row in rows
        if isinstance(row, tuple) and len(row) == 5
    }
    expected_parent = parent.__pg_table__
    for name, bounds in specs:
        if (entry := by_name.get(name)) is not None:
            _check_partition_entry(expected_parent, name, bounds, entry)
