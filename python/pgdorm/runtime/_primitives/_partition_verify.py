"""Declarative partition parent validation and PostgreSQL-canonical bounds comparison."""

from collections import Counter
from collections.abc import Mapping, Sequence

from pgdorm.model import PartitionBounds, SchemaLintError, TableInfo


def resolve_partition_schema_name(raw_name: str, default_schema: str) -> tuple[str, str]:
    """Split an optional `schema.table` partition name against `default_schema`."""
    if "." in raw_name:
        sc, nm = raw_name.split(".", 1)
        return sc.strip(), nm.strip()
    return default_schema, raw_name.strip()


def _consume_quoted(text: str, i: int, buf: list[str]) -> int:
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
    depth, i, n = 0, 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "'":
            i = _consume_quoted(text, i, buf)
            continue
        if ch in "()":
            depth += 1 if ch == "(" else -1
        elif ch == "," and depth == 0:
            parts.append("".join(buf).strip())
            buf, i = [], i + 1
            continue
        buf.append(ch)
        i += 1
    if tail := "".join(buf).strip():
        parts.append(tail)
    return parts


def canonical_partition_bounds_match(live_expr: str, probe_expr: str, *, kind: str) -> bool:
    """Compare two PostgreSQL `pg_get_expr(relpartbound, oid)` strings."""
    live, probe = live_expr.strip(), probe_expr.strip()
    if live == probe:
        return True
    if (
        kind == "list"
        and live.upper().startswith("FOR VALUES IN (")
        and probe.upper().startswith("FOR VALUES IN (")
        and live.endswith(")")
        and probe.endswith(")")
    ):
        return Counter(_split_top_level_csv(live[15:-1])) == Counter(
            _split_top_level_csv(probe[15:-1])
        )
    return False


def _validate_existing_row(
    row: tuple[str, str | None, str | None, str | None, str],
    expected: PartitionBounds,
    parent_schema: str,
    parent_name: str,
) -> str | None:
    part_name, p_schema, p_name, bound_expr, _ = row
    if p_name is None or bound_expr is None:
        raise SchemaLintError(
            f"Existing relation {part_name!r} is a standalone non-partition table, "
            f"not a partition of {parent_schema}.{parent_name}"
        )
    if p_schema != parent_schema or p_name != parent_name:
        raise SchemaLintError(
            f"Partition {part_name!r} is attached to {p_schema}.{p_name}, "
            f"which does not match expected partition parent {parent_schema}.{parent_name}"
        )
    if expected.kind == "default":
        if bound_expr.strip().upper() != "DEFAULT":
            raise SchemaLintError(
                f"Partition {part_name!r} already exists and has bounds {bound_expr!r}, "
                f"which do not match expected {expected!r}"
            )
        return None
    return bound_expr


def verify_existing_partition_parents(
    parent_table: type[object],
    specs: Sequence[tuple[str, PartitionBounds]],
    live_rows: Sequence[tuple[str, str | None, str | None, str | None, str]],
) -> list[tuple[tuple[str, str], PartitionBounds, str]]:
    """Validate pre-existing partition parent links and return non-default bounds to probe."""
    meta = TableInfo.try_of(parent_table)
    p_schema = (meta.schema if meta is not None else None) or "public"
    p_name = meta.table if meta is not None else ""
    by_key = {resolve_partition_schema_name(n, p_schema): b for n, b in specs}
    to_probe: list[tuple[tuple[str, str], PartitionBounds, str]] = []
    for row in live_rows:
        key = (row[4], row[0])
        if (exp := by_key.get(key)) is not None and (
            bound := _validate_existing_row(row, exp, p_schema, p_name)
        ) is not None:
            to_probe.append((key, exp, bound))
    return to_probe


def verify_probed_partition_bounds(
    to_probe: Sequence[tuple[tuple[str, str], PartitionBounds, str]],
    probed_exprs: Mapping[tuple[str, str], str],
) -> None:
    """Validate pre-existing partition bounds against PostgreSQL-canonicalized probe bounds."""
    for key, expected, live_bound in to_probe:
        probe_expr = probed_exprs.get(key)
        if probe_expr is None or not canonical_partition_bounds_match(
            live_bound, probe_expr, kind=expected.kind
        ):
            raise SchemaLintError(
                f"Partition {key[1]!r} already exists and has bounds {live_bound!r}, "
                f"which do not match expected {expected!r}"
            )
