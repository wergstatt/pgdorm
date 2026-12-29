"""RBAC, table, and multi-schema snapshot dataclasses."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from pgdorm._compat import frozendict
from pgdorm.migrate._catalog._snap_index import (
    IndexSnapshot,
    PartitionSnapshot,
    PolicySnapshot,
)
from pgdorm.migrate._catalog._snap_parts import (
    CheckSnapshot,
    ColumnSnapshot,
    ExcludeSnapshot,
    FkSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
    expect_mapping_seq,
    expect_str_pairs,
    expect_str_seq,
    opt_str,
    require_key,
    to_json_value,
)
from pgdorm.migrate._catalog._snapshots_hash import compute_schema_canonical_hash
from pgdorm.migrate.enums import GrantTargetKind, Privilege
from pgdorm.model import JsonValue


def _parse_policy_entries(raw: object) -> tuple[PolicySnapshot, ...]:
    if not raw:
        return ()
    if isinstance(raw, (str, bytes)) or not isinstance(raw, Sequence):
        raise TypeError("Expected sequence for 'policies'")
    out: list[PolicySnapshot] = []
    for item in raw:
        if isinstance(item, str):
            out.append(PolicySnapshot(name=item))
        elif isinstance(item, Mapping):
            out.append(PolicySnapshot.from_dict(item))
        else:
            raise TypeError("Expected mapping or string in 'policies'")
    return tuple(out)


@dataclass(frozen=True, kw_only=True, slots=True)
class RoleSnapshot:
    """Normalized snapshot of a managed database role and its memberships."""

    name: str
    members: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "members", tuple(sorted(set(self.members))))

    def to_dict(self) -> dict[str, JsonValue]:
        entries: list[tuple[str, JsonValue]] = [("name", to_json_value(self.name))]
        if self.members:
            entries.append(("members", to_json_value(self.members)))
        return dict(entries)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> RoleSnapshot:
        raw_members = data.get("members", ())
        members = expect_str_seq(raw_members, "members") if raw_members else ()
        return cls(name=str(require_key(data, "name")), members=members)


@dataclass(frozen=True, kw_only=True, slots=True)
class GrantSnapshot:
    """Normalized snapshot of a declarative privilege grant."""

    role: str
    target_kind: GrantTargetKind
    schema: str
    table: str | None = None
    columns: tuple[str, ...] = ()
    privileges: tuple[Privilege, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.target_kind, GrantTargetKind):
            msg = f"target_kind must be a GrantTargetKind, got {type(self.target_kind).__name__}"
            raise TypeError(msg)
        privs = tuple(self.privileges)
        for priv in privs:
            if not isinstance(priv, Privilege):
                raise TypeError(f"privileges must be a Privilege, got {type(priv).__name__}")
        role = "PUBLIC" if self.role.strip().upper() == "PUBLIC" else self.role.strip()
        object.__setattr__(self, "role", role)
        object.__setattr__(self, "privileges", tuple(dict.fromkeys(privs)))
        if self.columns:
            object.__setattr__(self, "columns", tuple(sorted(set(self.columns))))

    def to_dict(self) -> dict[str, JsonValue]:
        entries: list[tuple[str, JsonValue]] = [
            ("role", to_json_value(self.role)),
            ("target_kind", str(self.target_kind.value)),
            ("schema", to_json_value(self.schema)),
            ("privileges", [str(p.value) for p in self.privileges]),
        ]
        if self.table is not None:
            entries.append(("table", to_json_value(self.table)))
        if self.columns:
            entries.append(("columns", to_json_value(self.columns)))
        return dict(entries)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> GrantSnapshot:
        raw_kind = require_key(data, "target_kind")
        kind = (
            raw_kind
            if isinstance(raw_kind, GrantTargetKind)
            else GrantTargetKind(str(raw_kind).strip().lower())
        )
        raw_privs = data.get("privileges", ())
        if isinstance(raw_privs, (str, bytes)) or not isinstance(raw_privs, Sequence):
            raise TypeError("Expected sequence for 'privileges'")
        privs = tuple(
            p if isinstance(p, Privilege) else Privilege(str(p).strip().upper()) for p in raw_privs
        )
        raw_cols = data.get("columns", ())
        return cls(
            role=str(require_key(data, "role")),
            target_kind=kind,
            schema=str(require_key(data, "schema")),
            table=opt_str(data.get("table")),
            columns=expect_str_seq(raw_cols, "columns") if raw_cols else (),
            privileges=privs,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class TableSnapshot:
    """Normalized snapshot of a PostgreSQL table and all attached schema objects."""

    name: str
    schema: str | None = None
    columns: tuple[ColumnSnapshot, ...] = ()
    primary_key_columns: tuple[str, ...] = ()
    primary_key_name: str | None = None
    foreign_keys: tuple[FkSnapshot, ...] = ()
    unique_constraints: tuple[UniqueSnapshot, ...] = ()
    checks: tuple[CheckSnapshot, ...] = ()
    temporal_constraints: tuple[TemporalSnapshot, ...] = ()
    excludes: tuple[ExcludeSnapshot, ...] = ()
    indexes: tuple[IndexSnapshot, ...] = ()
    partition_by: PartitionSnapshot | None = None
    unlogged: bool = False
    storage_params: tuple[tuple[str, str], ...] = ()
    type_seeds: tuple[tuple[str, str], ...] = ()
    comment: str | None = None
    rls_enabled: bool = False
    rls_forced: bool = False
    policies: tuple[PolicySnapshot, ...] = ()
    preserved_constraints: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.primary_key_columns and self.columns:
            pk_cols = tuple(c.name for c in self.columns if c.primary_key)
            if pk_cols:
                object.__setattr__(self, "primary_key_columns", pk_cols)
        if self.storage_params:
            norm = tuple(sorted((k.lower(), v) for k, v in self.storage_params))
            object.__setattr__(self, "storage_params", norm)

    def column_map(self) -> frozendict[str, ColumnSnapshot]:
        return frozendict({c.name: c for c in self.columns})

    def pk_columns(self) -> tuple[str, ...]:
        return self.primary_key_columns

    def to_dict(self) -> dict[str, JsonValue]:
        entries: list[tuple[str, JsonValue]] = [
            ("name", to_json_value(self.name)),
            ("columns", [c.to_dict() for c in self.columns]),
            ("primary_key_columns", to_json_value(self.primary_key_columns)),
            ("foreign_keys", [fk.to_dict() for fk in self.foreign_keys]),
            ("unique_constraints", [uq.to_dict() for uq in self.unique_constraints]),
            ("checks", [ck.to_dict() for ck in self.checks]),
            ("temporal_constraints", [tc.to_dict() for tc in self.temporal_constraints]),
            ("indexes", [ix.to_dict() for ix in self.indexes]),
            ("partition_by", self.partition_by.to_dict() if self.partition_by else None),
            ("unlogged", to_json_value(self.unlogged)),
        ]
        if self.schema is not None:
            entries.append(("schema", to_json_value(self.schema)))
        if self.primary_key_name is not None:
            entries.append(("primary_key_name", to_json_value(self.primary_key_name)))
        if self.excludes:
            entries.append(("excludes", [ex.to_dict() for ex in self.excludes]))
        if self.storage_params:
            entries.append(("storage_params", [[k, v] for k, v in self.storage_params]))
        if self.type_seeds:
            entries.append(("type_seeds", [[k, v] for k, v in self.type_seeds]))
        if self.comment is not None:
            entries.append(("comment", to_json_value(self.comment)))
        if self.rls_enabled:
            entries.append(("rls_enabled", True))
        if self.rls_forced:
            entries.append(("rls_forced", True))
        if self.policies:
            entries.append(("policies", [p.to_dict() for p in self.policies]))
        if self.preserved_constraints:
            entries.append(("preserved_constraints", list(self.preserved_constraints)))
        return dict(entries)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> TableSnapshot:
        raw_part = data.get("partition_by")
        part: PartitionSnapshot | None = None
        if raw_part is not None:
            if not isinstance(raw_part, Mapping):
                raise TypeError("Expected mapping for 'partition_by'")
            part = PartitionSnapshot.from_dict(raw_part)
        raw_seeds = data.get("type_seeds", ())
        raw_sp = data.get("storage_params", ())
        raw_pk = data.get("primary_key_columns", ())
        raw_pres = data.get("preserved_constraints", ())
        return cls(
            name=str(require_key(data, "name")),
            schema=opt_str(data.get("schema")),
            columns=tuple(
                ColumnSnapshot.from_dict(x)
                for x in expect_mapping_seq(data.get("columns", ()), "columns")
            ),
            primary_key_columns=expect_str_seq(raw_pk, "primary_key_columns") if raw_pk else (),
            primary_key_name=opt_str(data.get("primary_key_name")),
            foreign_keys=tuple(
                FkSnapshot.from_dict(x)
                for x in expect_mapping_seq(data.get("foreign_keys", ()), "foreign_keys")
            ),
            unique_constraints=tuple(
                UniqueSnapshot.from_dict(x)
                for x in expect_mapping_seq(
                    data.get("unique_constraints", ()), "unique_constraints"
                )
            ),
            checks=tuple(
                CheckSnapshot.from_dict(x)
                for x in expect_mapping_seq(data.get("checks", ()), "checks")
            ),
            temporal_constraints=tuple(
                TemporalSnapshot.from_dict(x)
                for x in expect_mapping_seq(
                    data.get("temporal_constraints", ()), "temporal_constraints"
                )
            ),
            excludes=tuple(
                ExcludeSnapshot.from_dict(x)
                for x in expect_mapping_seq(data.get("excludes", ()), "excludes")
            ),
            indexes=tuple(
                IndexSnapshot.from_dict(x)
                for x in expect_mapping_seq(data.get("indexes", ()), "indexes")
            ),
            partition_by=part,
            unlogged=bool(data.get("unlogged", False)),
            storage_params=expect_str_pairs(raw_sp, "storage_params") if raw_sp else (),
            type_seeds=expect_str_pairs(raw_seeds, "type_seeds") if raw_seeds else (),
            comment=opt_str(data.get("comment")),
            rls_enabled=bool(data.get("rls_enabled", False)),
            rls_forced=bool(data.get("rls_forced", False)),
            policies=_parse_policy_entries(data.get("policies", ())),
            preserved_constraints=(
                expect_str_seq(raw_pres, "preserved_constraints") if raw_pres else ()
            ),
        )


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
class SchemaSnapshot:
    """Normalized snapshot of one or more managed PostgreSQL schemas."""

    schema: str
    tables: Mapping[str, TableSnapshot] = field(default_factory=frozendict)
    schemas: tuple[str, ...] = ()
    extensions: tuple[str, ...] = ()
    roles: tuple[RoleSnapshot, ...] = ()
    grants: tuple[GrantSnapshot, ...] = ()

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
        return compute_schema_canonical_hash(self)

    def to_dict(self) -> dict[str, JsonValue]:
        entries: list[tuple[str, JsonValue]] = [
            ("schema", to_json_value(self.schema)),
            ("schemas", to_json_value(self.schemas)),
            ("tables", {k: v.to_dict() for k, v in sorted(self.tables.items())}),
            ("extensions", to_json_value(self.extensions)),
        ]
        if self.roles:
            entries.append(("roles", [r.to_dict() for r in self.roles]))
        if self.grants:
            entries.append(("grants", [g.to_dict() for g in self.grants]))
        return dict(entries)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> SchemaSnapshot:
        raw_tables = data.get("tables", {})
        if not isinstance(raw_tables, Mapping):
            raise TypeError("Expected mapping for 'tables'")
        tables: dict[str, TableSnapshot] = {}
        for key, val in raw_tables.items():
            if not isinstance(val, Mapping):
                raise TypeError(f'Expected mapping for "tables[{key!r}]"')
            tables[str(key)] = TableSnapshot.from_dict(val)
        raw_schemas = data.get("schemas", ())
        raw_exts = data.get("extensions", ())
        return cls(
            schema=str(require_key(data, "schema")),
            schemas=expect_str_seq(raw_schemas, "schemas") if raw_schemas else (),
            tables=tables,
            extensions=expect_str_seq(raw_exts, "extensions") if raw_exts else (),
            roles=tuple(
                RoleSnapshot.from_dict(x)
                for x in expect_mapping_seq(data.get("roles", ()), "roles")
            ),
            grants=tuple(
                GrantSnapshot.from_dict(x)
                for x in expect_mapping_seq(data.get("grants", ()), "grants")
            ),
        )
