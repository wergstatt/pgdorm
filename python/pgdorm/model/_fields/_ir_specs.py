"""Resolved table-constraint and Rust FFI IR specification dataclasses."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from pgdorm._pgdorm import RustExpr
from pgdorm.enums import (
    IndexMethod,
    IndexOrder,
    OnCommit,
    OnDelete,
    PartitionStrategy,
    PolicyCmd,
    _require_enum,
)
from pgdorm.model._expr import GeneratedSpec
from pgdorm.model._fields._columns import ColBase


@dataclass(frozen=True, kw_only=True, slots=True)
class PartitionBy:
    strategy: PartitionStrategy
    columns: tuple[str, ...]

    def __post_init__(self) -> None:
        _require_enum(self.strategy, PartitionStrategy, param="strategy")

    @staticmethod
    def _extract_col_names(columns: tuple[ColBase, ...]) -> tuple[str, ...]:
        names: list[str] = []
        for col in columns:
            if not isinstance(col, ColBase):
                raise TypeError(
                    f"pg.PartitionBy expects Col descriptors (e.g. cls.ts), "
                    f"got {type(col).__name__}"
                )
            names.append(col.name)
        return tuple(names)

    @classmethod
    def range(cls, *columns: ColBase) -> PartitionBy:
        return cls(strategy=PartitionStrategy.RANGE, columns=cls._extract_col_names(columns))

    @classmethod
    def list(cls, *columns: ColBase) -> PartitionBy:
        return cls(strategy=PartitionStrategy.LIST, columns=cls._extract_col_names(columns))

    @classmethod
    def hash(cls, *columns: ColBase) -> PartitionBy:
        return cls(strategy=PartitionStrategy.HASH, columns=cls._extract_col_names(columns))


@dataclass(frozen=True, kw_only=True, slots=True)
class DdlFkSpec:
    name: str
    columns: Sequence[str]
    ref_schema: str | None = None
    ref_table: str
    ref_columns: Sequence[str]
    on_delete: OnDelete | None = None
    on_delete_columns: Sequence[str] = ()
    deferrable: bool = False
    initially_deferred: bool = False
    enforced: bool = True
    period: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class ResolvedForeignKey:
    name: str | None = None
    columns: tuple[str, ...]
    ref_schema: str | None = None
    ref_table: str
    ref_columns: tuple[str, ...]
    on_delete: OnDelete | None = None
    on_delete_columns: tuple[str, ...] = ()
    auto_index: bool = True
    deferrable: bool = False
    initially_deferred: bool = False
    enforced: bool = True
    period: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class ResolvedUnique:
    name: str | None = None
    columns: tuple[str, ...]
    nulls_not_distinct: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class ResolvedTemporal:
    name: str | None = None
    columns: tuple[str, ...]
    range_column: str
    is_primary_key: bool


@dataclass(frozen=True, kw_only=True, slots=True)
class ResolvedCheck:
    name: str | None = None
    expr_sql: str
    enforced: bool = True
    expr: RustExpr | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class ResolvedIndex:
    name: str
    columns: tuple[str, ...]
    column_orders: tuple[IndexOrder, ...] = ()
    unique: bool = False
    nulls_not_distinct: bool = False
    where_sql: str | None = None
    using: IndexMethod | str = IndexMethod.BTREE
    opclasses: tuple[str | None, ...] = ()
    include: tuple[str, ...] = ()
    exprs: tuple[str | None, ...] = ()
    storage_params: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class ResolvedExclude:
    name: str
    using: IndexMethod | str = IndexMethod.GIST
    elements: tuple[tuple[str, str], ...]
    where_sql: str | None = None
    where_expr: RustExpr | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class PolicySubqueryCheck:
    """Subquery reference metadata extracted from a declarative `pg.Policy` predicate."""

    schema: str | None = None
    table: str
    filtered_cols: tuple[str, ...] = ()
    is_correlated: bool = False
    allow_seq_scan_reason: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class ResolvedPolicy:
    """Compiled declarative RLS policy attached to a `pg.Table`."""

    name: str
    cmd: PolicyCmd = PolicyCmd.ALL
    permissive: bool = True
    roles: tuple[str, ...] = ()
    using_sql: str | None = None
    with_check_sql: str | None = None
    using_expr: RustExpr | None = None
    with_check_expr: RustExpr | None = None
    subquery_checks: tuple[PolicySubqueryCheck, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class ColumnIrSpec:
    name: str
    pg_type: str
    nullable: bool
    primary_key: bool
    unique: bool
    nulls_not_distinct: bool = False
    identity: bool
    is_discriminator: bool = False
    default_sql: str | None = None
    generated: GeneratedSpec | None = None
    collation: str | None = None
    comment: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class TableIrSpec:
    schema: str | None
    name: str
    columns: tuple[ColumnIrSpec, ...]
    pk_order: tuple[str, ...] = ()
    foreign_keys: tuple[ResolvedForeignKey, ...] = ()
    unique_constraints: tuple[ResolvedUnique, ...] = ()
    indexes: tuple[ResolvedIndex, ...] = ()
    temporal_constraints: tuple[ResolvedTemporal, ...] = ()
    excludes: tuple[ResolvedExclude, ...] = ()
    checks: tuple[ResolvedCheck, ...] = ()
    preserved_constraints: tuple[str, ...] = ()
    partition_by: PartitionBy | None = None
    external_partition: bool = False
    temp_mode: OnCommit | None = None
    unlogged: bool = False
    comment: str | None = None


def build_table_ir_spec(
    cls: Any,  # typing-boundary: Table class reference
    disc_col: str | None,
    inh_checks: tuple[ResolvedCheck, ...] | list[ResolvedCheck],
) -> TableIrSpec:
    cols_spec = tuple(
        ColumnIrSpec(
            name=c.name,
            pg_type=c.pg_type,
            nullable=c.nullable,
            primary_key=c.primary_key,
            unique=c.unique,
            nulls_not_distinct=c.nulls_not_distinct,
            identity=c.identity,
            is_discriminator=c.name == disc_col,
            default_sql=c.default_sql,
            generated=c.generated,
            collation=c.collation,
            comment=c.comment,
        )
        for name in cls.__pg_own_columns__
        for c in (cls.__pg_columns__[name],)
    )
    array_dim_checks = tuple(
        ResolvedCheck(
            name=f"ck_{cls.__pg_table__}_{c.name}_ndims",
            expr_sql=f"array_ndims({c.name}) IS NULL OR array_ndims({c.name}) = {dims}",
        )
        for name in cls.__pg_own_columns__
        for c in (cls.__pg_columns__[name],)
        for dims in ((len(c.pg_type) - len(c.pg_type.rstrip("[]"))) // 2,)
        if dims >= 2
    )
    return TableIrSpec(
        schema=cls.__pg_schema__,
        name=cls.__pg_table__,
        columns=cols_spec,
        pk_order=cls.__pg_pk_order__,
        foreign_keys=cls.__pg_resolved_fks__,
        unique_constraints=cls.__pg_resolved_uniques__,
        indexes=cls.__pg_resolved_indexes__,
        temporal_constraints=cls.__pg_resolved_temporal__,
        excludes=cls.__pg_resolved_excludes__,
        checks=(*inh_checks, *array_dim_checks),
        preserved_constraints=cls.__pg_preserved_constraints__,
        partition_by=cls.__pg_partition_by__,
        external_partition=cls.__pg_external_partition__ is not None,
        temp_mode=cls.__pg_temp_mode__,
        unlogged=cls.__pg_unlogged__,
        comment=cls.__pg_comment__,
    )
