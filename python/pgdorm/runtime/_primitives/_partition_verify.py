"""Declarative partition-bounds normalization and idempotency verification."""

from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID

from pgdorm.model import PartitionBounds, SchemaLintError, TableInfo


def _consume_quoted_csv(text: str, i: int, buf: list[str]) -> int:
    n = len(text)
    buf.append("'")
    i += 1
    while i < n:
        ch = text[i]
        buf.append(ch)
        if ch == "'":
            if i + 1 < n and text[i + 1] == "'":
                buf.append("'")
                i += 2
                continue
            return i + 1
        i += 1
    return i


def _split_top_level_csv(text: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "'":
            i = _consume_quoted_csv(text, i, buf)
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _strip_pg_type_cast(token: str) -> str:
    in_quote = False
    for i, ch in enumerate(token):
        if ch == "'":
            in_quote = not in_quote
        elif not in_quote and token[i : i + 2] == "::":
            return token[:i].strip()
    return token.strip()


def _normalize_string_atom(text: str) -> tuple[str, object]:
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        dt = None
    if dt is not None:
        if dt.tzinfo is not None:
            return ("dt_utc", dt.astimezone(UTC))
        if len(text) == 10 and text[4] == "-" and text[7] == "-":
            return ("date", date.fromisoformat(text))
        return ("dt_naive", dt)
    try:
        return ("uuid", UUID(text))
    except ValueError:
        return ("str", text)


def _parse_bound_atom(raw: str) -> tuple[str, object]:
    tok = _strip_pg_type_cast(raw).strip()
    upper = tok.upper()
    if upper in ("MINVALUE", "MAXVALUE", "NULL"):
        return ("kw", upper)
    if upper in ("TRUE", "FALSE"):
        return ("bool", upper == "TRUE")
    if tok.startswith("'") and tok.endswith("'"):
        return _normalize_string_atom(tok[1:-1].replace("''", "'"))
    try:
        return ("num", Decimal(tok).normalize()) if "." in tok else ("int", int(tok))
    except ValueError, ArithmeticError:
        return ("raw", tok)


def _atoms_equal(left: tuple[str, object], right: tuple[str, object]) -> bool:
    if left == right:
        return True
    if {left[0], right[0]} == {"int", "num"}:
        return Decimal(str(left[1])).normalize() == Decimal(str(right[1])).normalize()
    return False


def _parse_range_parts(
    body: str,
) -> tuple[list[tuple[str, object]], list[tuple[str, object]]] | None:
    upper = body.upper()
    if not upper.startswith("FROM ("):
        return None
    to_idx = upper.find(") TO (")
    if to_idx < 0 or not body.endswith(")"):
        return None
    from_raw = _split_top_level_csv(body[len("FROM (") : to_idx])
    to_raw = _split_top_level_csv(body[to_idx + len(") TO (") : -1])
    return [_parse_bound_atom(t) for t in from_raw], [_parse_bound_atom(t) for t in to_raw]


def _match_range_body(live_body: str, expected_body: str) -> bool:
    left = _parse_range_parts(live_body)
    right = _parse_range_parts(expected_body)
    if left is None or right is None:
        return False
    l_from, l_to = left
    r_from, r_to = right
    if len(l_from) != len(r_from) or len(l_to) != len(r_to):
        return False
    return all(_atoms_equal(a, b) for a, b in zip(l_from, r_from, strict=True)) and all(
        _atoms_equal(a, b) for a, b in zip(l_to, r_to, strict=True)
    )


def _match_list_body(live_body: str, expected_body: str) -> bool:
    if not live_body.upper().startswith("IN (") or not live_body.endswith(")"):
        return False
    if not expected_body.upper().startswith("IN (") or not expected_body.endswith(")"):
        return False
    live_items = [_parse_bound_atom(t) for t in _split_top_level_csv(live_body[4:-1])]
    exp_items = [_parse_bound_atom(t) for t in _split_top_level_csv(expected_body[4:-1])]
    if len(live_items) != len(exp_items):
        return False
    remaining = list(exp_items)
    for item in live_items:
        found = next((i for i, e in enumerate(remaining) if _atoms_equal(item, e)), None)
        if found is None:
            return False
        remaining.pop(found)
    return True


def _parse_hash_kv(body: str) -> dict[str, int] | None:
    if not body.upper().startswith("WITH (") or not body.endswith(")"):
        return None
    kv: dict[str, int] = {}
    for part in _split_top_level_csv(body[6:-1]):
        pieces = part.split()
        if len(pieces) == 2 and pieces[1].isdigit():
            kv[pieces[0].lower()] = int(pieces[1])
    return kv


def partition_bounds_match(pg_expr: str, expected: PartitionBounds) -> bool:
    """Return True if PostgreSQL's `pg_get_expr(relpartbound, oid)` matches `expected`."""
    expr = pg_expr.strip()
    if expected.kind == "default":
        return expr.upper() == "DEFAULT"
    if not expr.upper().startswith("FOR VALUES ") or expected.values_sql is None:
        return False
    live_body = expr[len("FOR VALUES ") :].strip()
    exp_body = expected.values_sql.strip()
    if expected.kind == "range":
        return _match_range_body(live_body, exp_body)
    if expected.kind == "list":
        return _match_list_body(live_body, exp_body)
    if expected.kind == "hash":
        return _parse_hash_kv(live_body) == _parse_hash_kv(exp_body)
    return False  # pragma: no cover  # closed PartitionBounds.kind set: default/range/list/hash


def verify_partition_rows(
    parent_table: type[object],
    specs: Sequence[tuple[str, PartitionBounds]],
    live_rows: Sequence[tuple[str, str | None, str | None, str | None, str]],
) -> None:
    """Validate existing PG partition metadata against expected parent table and bounds."""
    meta = TableInfo.try_of(parent_table)
    expected_parent_schema = (meta.schema if meta is not None else None) or "public"
    expected_parent_name = meta.table if meta is not None else ""
    bounds_by_name = dict(specs)
    for part_name, parent_schema, parent_name, bound_expr, _part_schema in live_rows:
        expected = bounds_by_name.get(part_name)
        if expected is None:
            continue
        if parent_name is None or bound_expr is None:
            raise SchemaLintError(
                f"Existing relation {part_name!r} is a standalone non-partition table, "
                f"not a partition of {expected_parent_schema}.{expected_parent_name}"
            )
        if parent_schema != expected_parent_schema or parent_name != expected_parent_name:
            raise SchemaLintError(
                f"Partition {part_name!r} is attached to {parent_schema}.{parent_name}, "
                f"which does not match expected partition parent "
                f"{expected_parent_schema}.{expected_parent_name}"
            )
        if not partition_bounds_match(bound_expr, expected):
            raise SchemaLintError(
                f"Partition {part_name!r} already exists and has bounds {bound_expr!r}, "
                f"which do not match expected {expected!r}"
            )
