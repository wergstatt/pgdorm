"""Pure closed-world managed-schema validation and cross-boundary FK record."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

_RESERVED_SCHEMAS: frozenset[str] = frozenset(
    {"_pgdorm", "_pgdorm_codegraph", "pg_catalog", "information_schema"}
)


@dataclass(frozen=True, kw_only=True, slots=True)
class CrossBoundaryFk:
    """A foreign key crossing the managed-schema boundary (outward or inward)."""

    constraint_name: str
    source_schema: str
    source_table: str
    target_schema: str
    target_table: str
    direction: Literal["outward", "inward"]


def normalize_managed_schemas(schemas: Sequence[str]) -> tuple[str, ...]:
    """Validate and deduplicate an explicit list of managed PostgreSQL schemas."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in schemas:
        name = raw.strip()
        if not name:
            raise ValueError("Managed schema names must be non-empty strings.")
        if name in _RESERVED_SCHEMAS:
            raise ValueError(f"Schema {name!r} is reserved and cannot be managed.")
        if name not in seen:
            seen.add(name)
            cleaned.append(name)
    if not cleaned:
        raise ValueError("MigrationApp requires at least one explicit schema in `schemas`.")
    return tuple(cleaned)
