"""Immutable snapshot dataclasses for indexes, partitions, policies, RBAC, and tables."""

from dataclasses import dataclass, field
from typing import Annotated

from pydantic import BeforeValidator

from pgdorm._compat import frozendict
from pgdorm.migrate._catalog._snap_parts import (
    CheckSnapshot,
    ColumnSnapshot,
    ExcludeSnapshot,
    FkSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
)
from pgdorm.migrate._catalog._snap_serde import (
    _SnapshotBase,
    coerce_index_using,
    enum_validator,
    validate_index_order,
    validate_index_using,
    validate_policy_entry,
)
from pgdorm.migrate.enums import (
    GrantTargetKind,
    IndexMethod,
    IndexOrder,
    PartitionStrategy,
    PolicyCmd,
    Privilege,
)
from pgdorm.model import validate_storage_param_key, validate_storage_param_value


@dataclass(frozen=True, kw_only=True, slots=True)
class IndexSnapshot(_SnapshotBase):
    """Normalized snapshot of a PostgreSQL index."""

    name: str
    columns: tuple[str, ...]
    unique: bool = False
    using: Annotated[IndexMethod | str, BeforeValidator(validate_index_using)] = IndexMethod.BTREE
    where_sql: str | None = None
    valid: bool = True
    nulls_not_distinct: bool = field(default=False, metadata={"omit_default": True})
    column_orders: tuple[Annotated[IndexOrder, BeforeValidator(validate_index_order)], ...] = field(
        default=(), metadata={"omit_default": True}
    )
    opclasses: tuple[str | None, ...] = field(default=(), metadata={"omit_default": True})
    exprs: tuple[str | None, ...] = field(default=(), metadata={"omit_default": True})
    include: tuple[str, ...] = field(default=(), metadata={"omit_default": True})
    storage_params: tuple[tuple[str, str], ...] = field(default=(), metadata={"omit_default": True})

    def __post_init__(self) -> None:
        object.__setattr__(self, "columns", tuple(self.columns))
        object.__setattr__(self, "using", coerce_index_using(self.using))
        for item in self.column_orders:
            if not isinstance(item, IndexOrder):
                msg = f"column_orders entries must be IndexOrder, got {type(item).__name__}"
                raise TypeError(msg)
        object.__setattr__(self, "column_orders", tuple(self.column_orders))
        object.__setattr__(self, "opclasses", tuple(self.opclasses))
        object.__setattr__(self, "exprs", tuple(self.exprs))
        object.__setattr__(self, "include", tuple(self.include))
        object.__setattr__(
            self,
            "storage_params",
            tuple(
                (validate_storage_param_key(k), validate_storage_param_value(v))
                for k, v in self.storage_params
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class PartitionSnapshot(_SnapshotBase):
    """Normalized snapshot of a partitioned table's strategy and key columns."""

    strategy: Annotated[PartitionStrategy, enum_validator(PartitionStrategy)]
    columns: tuple[str, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.strategy, PartitionStrategy):
            msg = f"strategy must be a PartitionStrategy, got {type(self.strategy).__name__}"
            raise TypeError(msg)
        object.__setattr__(self, "columns", tuple(self.columns))


@dataclass(frozen=True, kw_only=True, slots=True)
class PolicySnapshot(_SnapshotBase):
    """Normalized snapshot of a PostgreSQL Row-Level Security policy."""

    name: str
    permissive: bool = True
    cmd: Annotated[PolicyCmd, enum_validator(PolicyCmd, upper=True)] = PolicyCmd.ALL
    roles: tuple[str, ...] = ("PUBLIC",)
    using_sql: str | None = None
    with_check_sql: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.cmd, PolicyCmd):
            raise TypeError(f"cmd must be a PolicyCmd, got {type(self.cmd).__name__}")
        roles = tuple("PUBLIC" if r.strip().upper() == "PUBLIC" else r.strip() for r in self.roles)
        object.__setattr__(self, "roles", roles or ("PUBLIC",))


@dataclass(frozen=True, kw_only=True, slots=True)
class RoleSnapshot(_SnapshotBase):
    """Normalized snapshot of a managed database role and its memberships."""

    name: str
    members: tuple[str, ...] = field(default=(), metadata={"omit_default": True})

    def __post_init__(self) -> None:
        object.__setattr__(self, "members", tuple(sorted(set(self.members))))


@dataclass(frozen=True, kw_only=True, slots=True)
class GrantSnapshot(_SnapshotBase):
    """Normalized snapshot of a declarative privilege grant."""

    role: str
    target_kind: Annotated[GrantTargetKind, enum_validator(GrantTargetKind)]
    schema: str
    privileges: tuple[Annotated[Privilege, enum_validator(Privilege, upper=True)], ...] = ()
    table: str | None = field(default=None, metadata={"omit_default": True})
    columns: tuple[str, ...] = field(default=(), metadata={"omit_default": True})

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


@dataclass(frozen=True, kw_only=True, slots=True)
class TableSnapshot(_SnapshotBase):
    """Normalized snapshot of a PostgreSQL table and all attached schema objects."""

    name: str
    columns: tuple[ColumnSnapshot, ...] = ()
    primary_key_columns: tuple[str, ...] = ()
    foreign_keys: tuple[FkSnapshot, ...] = ()
    unique_constraints: tuple[UniqueSnapshot, ...] = ()
    checks: tuple[CheckSnapshot, ...] = ()
    temporal_constraints: tuple[TemporalSnapshot, ...] = ()
    indexes: tuple[IndexSnapshot, ...] = ()
    partition_by: PartitionSnapshot | None = None
    unlogged: bool = False
    append_only: bool = field(default=False, metadata={"omit_default": True})
    schema: str | None = field(default=None, metadata={"omit_default": True})
    primary_key_name: str | None = field(default=None, metadata={"omit_default": True})
    excludes: tuple[ExcludeSnapshot, ...] = field(default=(), metadata={"omit_default": True})
    storage_params: tuple[tuple[str, str], ...] = field(default=(), metadata={"omit_default": True})
    type_seeds: tuple[tuple[str, str], ...] = field(default=(), metadata={"omit_default": True})
    comment: str | None = field(default=None, metadata={"omit_default": True})
    rls_enabled: bool = field(default=False, metadata={"omit_default": True})
    rls_forced: bool = field(default=False, metadata={"omit_default": True})
    policies: tuple[Annotated[PolicySnapshot, BeforeValidator(validate_policy_entry)], ...] = field(
        default=(), metadata={"omit_default": True}
    )
    preserved_constraints: tuple[str, ...] = field(default=(), metadata={"omit_default": True})

    def __post_init__(self) -> None:
        if not self.primary_key_columns and self.columns:
            pk_cols = tuple(c.name for c in self.columns if c.primary_key)
            if pk_cols:
                object.__setattr__(self, "primary_key_columns", pk_cols)
        if self.storage_params:
            norm = tuple(
                sorted(
                    (validate_storage_param_key(k), validate_storage_param_value(v))
                    for k, v in self.storage_params
                )
            )
            object.__setattr__(self, "storage_params", norm)

    def column_map(self) -> frozendict[str, ColumnSnapshot]:
        return frozendict({c.name: c for c in self.columns})

    def pk_columns(self) -> tuple[str, ...]:
        return self.primary_key_columns
