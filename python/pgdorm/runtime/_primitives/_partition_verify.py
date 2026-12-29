"""Declarative partition-bounds normalization and idempotency verification."""

from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, tzinfo
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pgdorm.model import PartitionBounds, SchemaLintError, TableInfo

_INT_PG_TYPES = frozenset({"smallint", "int2", "integer", "int4", "int", "bigint", "int8"})
_NUM_PG_TYPES = frozenset({"numeric", "decimal", "real", "float4", "double precision", "float8"})
_TSTZ_PG_TYPES = frozenset({"timestamptz", "timestamp with time zone"})
_TS_PG_TYPES = frozenset({"timestamp", "timestamp without time zone"})
_BOOL_PG_TYPES = frozenset({"boolean", "bool"})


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


def _resolve_tz(session_tz: str | None) -> tzinfo:
    if not session_tz:
        return UTC
    try:
        return ZoneInfo(session_tz)
    except ZoneInfoNotFoundError, ValueError:
        return UTC


def _unquote_sql_atom(raw: str) -> tuple[bool, str]:
    tok = _strip_pg_type_cast(raw).strip()
    if len(tok) >= 2 and tok.startswith("'") and tok.endswith("'"):
        return True, tok[1:-1].replace("''", "'")
    return False, tok


def _coerce_tstz(text: str, tz: tzinfo) -> tuple[str, object]:
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return ("dt_utc", dt.astimezone(UTC))


_TYPE_COERCERS: dict[str, Callable[[str, tzinfo], tuple[str, object]]] = {
    **dict.fromkeys(_INT_PG_TYPES, lambda s, _tz: ("int", int(s))),
    **dict.fromkeys(_NUM_PG_TYPES, lambda s, _tz: ("num", Decimal(s).normalize())),
    **dict.fromkeys(_TSTZ_PG_TYPES, _coerce_tstz),
    **dict.fromkeys(
        _TS_PG_TYPES, lambda s, _tz: ("dt_naive", datetime.fromisoformat(s).replace(tzinfo=None))
    ),
    "date": lambda s, _tz: ("date", datetime.fromisoformat(s).date()),
    **dict.fromkeys(_BOOL_PG_TYPES, lambda s, _tz: ("bool", s.lower() in ("true", "t", "1"))),
    "uuid": lambda s, _tz: ("uuid", UUID(s)),
}


def _coerce_atom_for_pg_type(text: str, base: str, tz: tzinfo) -> tuple[str, object]:
    fn = _TYPE_COERCERS.get(base)
    if fn is None:
        return ("str", text)
    try:
        return fn(text, tz)
    except ValueError, ArithmeticError:
        return ("raw", text)


def _col_type_at(col_types: Sequence[str] | None, idx: int) -> str | None:
    return col_types[idx] if (col_types is not None and idx < len(col_types)) else None


def _parse_atom(raw: str, pg_type: str | None, tz: tzinfo) -> tuple[str, object]:
    if pg_type is None:
        return _parse_bound_atom(raw)
    quoted, text = _unquote_sql_atom(raw)
    upper = text.upper()
    if not quoted and upper in ("MINVALUE", "MAXVALUE", "NULL"):
        return ("kw", upper)
    base = pg_type.split("(", 1)[0].strip().lower()
    return _coerce_atom_for_pg_type(text, base, tz)


def _atoms_equal(left: tuple[str, object], right: tuple[str, object]) -> bool:
    if left == right:
        return True
    if {left[0], right[0]} == {"int", "num"}:
        return Decimal(str(left[1])).normalize() == Decimal(str(right[1])).normalize()
    return False


def _parse_range_parts(
    body: str,
    col_types: Sequence[str] | None = None,
    tz: tzinfo = UTC,
) -> tuple[list[tuple[str, object]], list[tuple[str, object]]] | None:
    upper = body.upper()
    if not upper.startswith("FROM ("):
        return None
    to_idx = upper.find(") TO (")
    if to_idx < 0 or not body.endswith(")"):
        return None
    from_raw = _split_top_level_csv(body[len("FROM (") : to_idx])
    to_raw = _split_top_level_csv(body[to_idx + len(") TO (") : -1])
    return (
        [_parse_atom(t, _col_type_at(col_types, i), tz) for i, t in enumerate(from_raw)],
        [_parse_atom(t, _col_type_at(col_types, i), tz) for i, t in enumerate(to_raw)],
    )


def _match_range_body(
    live_body: str,
    expected_body: str,
    *,
    col_types: Sequence[str] | None = None,
    tz: tzinfo = UTC,
) -> bool:
    left = _parse_range_parts(live_body, col_types, tz)
    right = _parse_range_parts(expected_body, col_types, tz)
    if left is None or right is None:
        return False
    l_from, l_to = left
    r_from, r_to = right
    if len(l_from) != len(r_from) or len(l_to) != len(r_to):
        return False
    return all(_atoms_equal(a, b) for a, b in zip(l_from, r_from, strict=True)) and all(
        _atoms_equal(a, b) for a, b in zip(l_to, r_to, strict=True)
    )


def _match_list_body(
    live_body: str,
    expected_body: str,
    *,
    col_types: Sequence[str] | None = None,
    tz: tzinfo = UTC,
) -> bool:
    if not live_body.upper().startswith("IN (") or not live_body.endswith(")"):
        return False
    if not expected_body.upper().startswith("IN (") or not expected_body.endswith(")"):
        return False
    list_ty = _col_type_at(col_types, 0)
    live_items = [_parse_atom(t, list_ty, tz) for t in _split_top_level_csv(live_body[4:-1])]
    exp_items = [_parse_atom(t, list_ty, tz) for t in _split_top_level_csv(expected_body[4:-1])]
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


def partition_bounds_match(
    pg_expr: str,
    expected: PartitionBounds,
    *,
    col_types: Sequence[str] | None = None,
    session_tz: str | None = None,
) -> bool:
    """Return True if PostgreSQL's `pg_get_expr(relpartbound, oid)` matches `expected`."""
    expr = pg_expr.strip()
    if expected.kind == "default":
        return expr.upper() == "DEFAULT"
    if not expr.upper().startswith("FOR VALUES ") or expected.values_sql is None:
        return False
    live_body = expr[len("FOR VALUES ") :].strip()
    exp_body = expected.values_sql.strip()
    tz = _resolve_tz(session_tz)
    if expected.kind == "range":
        return _match_range_body(live_body, exp_body, col_types=col_types, tz=tz)
    if expected.kind == "list":
        return _match_list_body(live_body, exp_body, col_types=col_types, tz=tz)
    if expected.kind == "hash":
        return _parse_hash_kv(live_body) == _parse_hash_kv(exp_body)
    return False  # pragma: no cover  # closed PartitionBounds.kind set: default/range/list/hash


def _partition_col_types(meta: TableInfo | None) -> tuple[str, ...] | None:
    if meta is None or meta.partition_by is None:
        return None
    return tuple(meta.columns[c].pg_type for c in meta.partition_by.columns if c in meta.columns)


def verify_partition_rows(
    parent_table: type[object],
    specs: Sequence[tuple[str, PartitionBounds]],
    live_rows: Sequence[tuple[str, str | None, str | None, str | None, str]],
    *,
    session_tz: str | None = None,
) -> None:
    """Validate existing PG partition metadata against expected parent table and bounds."""
    meta = TableInfo.try_of(parent_table)
    expected_parent_schema = (meta.schema if meta is not None else None) or "public"
    expected_parent_name = meta.table if meta is not None else ""
    col_types = _partition_col_types(meta)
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
        if not partition_bounds_match(
            bound_expr, expected, col_types=col_types, session_tz=session_tz
        ):
            raise SchemaLintError(
                f"Partition {part_name!r} already exists and has bounds {bound_expr!r}, "
                f"which do not match expected {expected!r}"
            )
