"""Resolved table-constraint and Rust FFI IR specification dataclasses."""

from dataclasses import dataclass

from pgdorm.enums import IndexOrder, OnCommit, OnDelete, PartitionStrategy, _require_enum
from pgdorm.model._columns import ColBase
from pgdorm.model._field_specs import GeneratedSpec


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


@dataclass(frozen=True, kw_only=True, slots=True)
class ResolvedIndex:
    name: str
    columns: tuple[str, ...]
    column_orders: tuple[IndexOrder, ...] = ()
    unique: bool = False
    nulls_not_distinct: bool = False
    where_sql: str | None = None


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
    checks: tuple[ResolvedCheck, ...] = ()
    preserved_constraints: tuple[str, ...] = ()
    partition_by: PartitionBy | None = None
    temp_mode: OnCommit | None = None
