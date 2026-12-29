"""Resolved table constraint, index, and DDL IR specification dataclasses."""

from dataclasses import dataclass
from enum import IntEnum

from pgdorm.enums import GeneratedMode, IndexMethod, IndexOrder, OnCommit, OnDelete
from pgdorm.model._expr import ExprNode
from pgdorm.model._rules._partitions import PartitionBy
from pgdorm.model._rules._rbac import ResolvedPolicy


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class ResolvedForeignKey:
    name: str | None
    columns: tuple[str, ...]
    ref_schema: str | None
    ref_table: str
    ref_columns: tuple[str, ...]
    on_delete: OnDelete | str | None = OnDelete.RESTRICT
    on_delete_columns: tuple[str, ...] = ()
    deferrable: bool = False
    initially_deferred: bool = False
    auto_index: bool = True
    enforced: bool = True
    period: bool = False


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class ResolvedUnique:
    name: str
    columns: tuple[str, ...]
    nulls_not_distinct: bool = False
    without_overlaps: bool = False


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class ResolvedIndex:
    name: str
    columns: tuple[str, ...]
    unique: bool = False
    nulls_not_distinct: bool = False
    using: IndexMethod | str = IndexMethod.BTREE
    where_sql: str | None = None
    where_expr: ExprNode | None = None
    column_orders: tuple[IndexOrder | str, ...] = ()
    opclasses: tuple[str | None, ...] = ()
    exprs: tuple[str | None, ...] = ()
    include: tuple[str, ...] = ()
    storage_params: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class ResolvedTemporal:
    name: str
    columns: tuple[str, ...]
    range_column: str = ""
    is_primary_key: bool = False
    kind: str = "unique"
    ref_schema: str | None = None
    ref_table: str = ""
    ref_columns: tuple[str, ...] = ()
    on_delete: OnDelete | None = None
    on_delete_columns: tuple[str, ...] = ()
    deferrable: bool = False
    initially_deferred: bool = False
    enforced: bool = True


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class ResolvedExclude:
    name: str
    using: IndexMethod | str = IndexMethod.GIST
    elements: tuple[tuple[str, str], ...] = ()
    where_sql: str | None = None
    where_expr: ExprNode | None = None


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class ResolvedCheck:
    name: str = ""
    expr_sql: str
    enforced: bool = True
    not_valid: bool = False
    expr: ExprNode | None = None


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class DiscriminatedRootInfo:
    discriminator_col: str
    type_table: type[IntEnum]


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class ColumnIrSpec:
    name: str
    pg_type: str
    nullable: bool = False
    primary_key: bool = False
    identity: bool = False
    identity_always: bool = False
    unique: bool = False
    unique_name: str | None = None
    nulls_not_distinct: bool = False
    not_null_name: str | None = None
    default_sql: str | None = None
    generated_expr_sql: str | None = None
    generated_mode: GeneratedMode = GeneratedMode.VIRTUAL
    collation: str | None = None
    comment: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class TableIrSpec:
    schema: str | None
    name: str
    columns: tuple[ColumnIrSpec, ...]
    pk_order: tuple[str, ...] = ()
    pk_name: str | None = None
    pk_without_overlaps: bool = False
    foreign_keys: tuple[ResolvedForeignKey, ...] = ()
    unique_constraints: tuple[ResolvedUnique, ...] = ()
    indexes: tuple[ResolvedIndex, ...] = ()
    temporal_constraints: tuple[ResolvedTemporal, ...] = ()
    excludes: tuple[ResolvedExclude, ...] = ()
    checks: tuple[ResolvedCheck, ...] = ()
    partition_by: PartitionBy | None = None
    external_partition: bool = False
    temp_mode: OnCommit | None = None
    unlogged: bool = False
    storage_params: tuple[tuple[str, str], ...] = ()
    append_only: bool = False
    comment: str | None = None
    preserved_constraints: tuple[str, ...] = ()
    rls_enabled: bool = False
    rls_forced: bool = False
    policies: tuple[ResolvedPolicy, ...] = ()
