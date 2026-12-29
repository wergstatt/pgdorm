"""Immutable leaf snapshot dataclasses for columns and constraints."""

from dataclasses import dataclass, field
from typing import Annotated

from pydantic import BeforeValidator

from pgdorm.migrate._catalog._norm_types import (
    normalize_collation,
    normalize_on_delete,
    normalize_pg_type,
)
from pgdorm.migrate._catalog._snap_serde import (
    _SnapshotBase,
    coerce_index_using,
    to_json_value,
    validate_index_using,
)
from pgdorm.migrate.enums import IndexMethod


@dataclass(frozen=True, kw_only=True, slots=True)
class ColumnSnapshot(_SnapshotBase):
    """Normalized snapshot of a PostgreSQL table column."""

    name: str
    pg_type: str
    nullable: bool = False
    primary_key: bool = False
    identity: bool = False
    default_sql: str | None = None
    generated_expr: str | None = None
    generated_stored: bool = False
    not_null_constraint: str | None = field(default=None, metadata={"omit_default": True})
    not_null_validated: bool = field(default=True, metadata={"omit_default": True})
    server_managed: bool = field(default=False, metadata={"omit_default": True})
    collation: str | None = field(default=None, metadata={"omit_default": True})
    comment: str | None = field(default=None, metadata={"omit_default": True})

    def __post_init__(self) -> None:
        object.__setattr__(self, "pg_type", normalize_pg_type(self.pg_type))
        if self.collation is not None:
            object.__setattr__(self, "collation", normalize_collation(self.collation))


@dataclass(frozen=True, kw_only=True, slots=True)
class FkSnapshot(_SnapshotBase):
    """Normalized snapshot of a PostgreSQL foreign key constraint."""

    name: str
    columns: tuple[str, ...]
    ref_schema: str | None = None
    ref_table: str
    ref_columns: tuple[str, ...]
    on_delete: str | None = None
    validated: bool = True
    enforced: bool = field(default=True, metadata={"omit_default": True})
    deferrable: bool = field(default=False, metadata={"omit_default": True})
    initially_deferred: bool = field(default=False, metadata={"omit_default": True})
    period: bool = field(default=False, metadata={"omit_default": True})

    def __post_init__(self) -> None:
        object.__setattr__(self, "columns", tuple(self.columns))
        object.__setattr__(self, "ref_columns", tuple(self.ref_columns))
        object.__setattr__(self, "on_delete", normalize_on_delete(self.on_delete))


@dataclass(frozen=True, kw_only=True, slots=True)
class UniqueSnapshot(_SnapshotBase):
    """Normalized snapshot of a PostgreSQL UNIQUE constraint."""

    name: str
    columns: tuple[str, ...]
    nulls_not_distinct: bool = field(default=False, metadata={"omit_default": True})

    def __post_init__(self) -> None:
        object.__setattr__(self, "columns", tuple(self.columns))


@dataclass(frozen=True, kw_only=True, slots=True)
class CheckSnapshot(_SnapshotBase):
    """Normalized snapshot of a PostgreSQL CHECK constraint."""

    name: str
    expr_sql: str
    validated: bool = True
    enforced: bool = field(default=True, metadata={"omit_default": True})


@dataclass(frozen=True, kw_only=True, slots=True)
class TemporalSnapshot(_SnapshotBase):
    """Normalized snapshot of a PostgreSQL 18+ WITHOUT OVERLAPS temporal constraint."""

    name: str
    columns: tuple[str, ...]
    range_column: str
    is_primary_key: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "columns", tuple(self.columns))


@dataclass(frozen=True, kw_only=True, slots=True)
class ExcludeSnapshot(_SnapshotBase):
    """Normalized snapshot of a PostgreSQL EXCLUDE constraint."""

    name: str
    using: Annotated[IndexMethod | str, BeforeValidator(validate_index_using)] = IndexMethod.GIST
    elements: tuple[tuple[str, str], ...] = ()
    where_sql: str | None = field(default=None, metadata={"omit_default": True})

    def __post_init__(self) -> None:
        object.__setattr__(self, "using", coerce_index_using(self.using))
        object.__setattr__(self, "elements", tuple((str(c), str(op)) for c, op in self.elements))


__all__ = [
    "CheckSnapshot",
    "ColumnSnapshot",
    "ExcludeSnapshot",
    "FkSnapshot",
    "TemporalSnapshot",
    "UniqueSnapshot",
    "to_json_value",
]
