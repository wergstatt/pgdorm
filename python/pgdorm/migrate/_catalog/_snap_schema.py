"""Multi-schema snapshot dataclass."""

from collections.abc import Mapping
from dataclasses import dataclass, field

from pgdorm._compat import frozendict
from pgdorm.migrate._catalog._snap_index import GrantSnapshot, RoleSnapshot, TableSnapshot
from pgdorm.migrate._catalog._snap_serde import _SnapshotBase
from pgdorm.migrate._catalog._snapshots_hash import compute_schema_canonical_hash


def _table_unvalidated(tkey: str, tbl: TableSnapshot) -> list[tuple[str, str]]:
    out = [
        (tkey, col.not_null_constraint)
        for col in tbl.columns
        if col.not_null_constraint and not col.not_null_validated
    ]
    out.extend((tkey, fk.name) for fk in tbl.foreign_keys if not fk.validated and fk.enforced)
    out.extend((tkey, ck.name) for ck in tbl.checks if not ck.validated and ck.enforced)
    return out


@dataclass(frozen=True, kw_only=True, slots=True)
class SchemaSnapshot(_SnapshotBase):
    """Normalized snapshot of one or more managed PostgreSQL schemas."""

    schema: str
    schemas: tuple[str, ...] = ()
    tables: Mapping[str, TableSnapshot] = field(default_factory=frozendict)
    extensions: tuple[str, ...] = ()
    roles: tuple[RoleSnapshot, ...] = field(default=(), metadata={"omit_default": True})
    grants: tuple[GrantSnapshot, ...] = field(default=(), metadata={"omit_default": True})

    def __post_init__(self) -> None:
        if not isinstance(self.tables, frozendict):
            object.__setattr__(self, "tables", frozendict(self.tables))
        if self.schemas:
            object.__setattr__(self, "schemas", tuple(dict.fromkeys(self.schemas)))
        object.__setattr__(self, "extensions", tuple(sorted(set(self.extensions))))

    @property
    def invalid_indexes(self) -> tuple[tuple[str, str], ...]:
        return tuple(
            (tkey, ix.name)
            for tkey, tbl in sorted(self.tables.items())
            for ix in tbl.indexes
            if not ix.valid
        )

    @property
    def unvalidated_constraints(self) -> tuple[tuple[str, str], ...]:
        out: list[tuple[str, str]] = []
        for tkey, tbl in sorted(self.tables.items()):
            out.extend(_table_unvalidated(tkey, tbl))
        return tuple(out)

    def canonical_hash(self) -> str:
        return compute_schema_canonical_hash(
            schema=self.schema,
            schemas=self.schemas,
            tables=self.tables,
            extensions=self.extensions,
            roles=self.roles,
            grants=self.grants,
        )


__all__ = ["GrantSnapshot", "RoleSnapshot", "SchemaSnapshot", "TableSnapshot"]
