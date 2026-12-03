from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from pgdorm.enums import (
    IndexOrder,
    OnCommit,
    OnDelete,
    PartitionStrategy,
    _require_enum,
    _require_opt_enum,
)
from pgdorm.model._expr_ops import OrderSpec
from pgdorm.model._field_specs import (
    DiscriminatorSpec,
    ForeignKeySpec,
    GeneratedSpec,
    SelfForeignKeySpec,
    _FieldSpec,
)
from pgdorm.model._types import SchemaLintError

__all__ = [
    "PLAIN_INHERITANCE",
    "Check",
    "ColRefArg",
    "ColumnIrSpec",
    "CtiDisjointSpec",
    "CtiSubtypeInfo",
    "DiscriminatedRootInfo",
    "DiscriminatorSpec",
    "ForeignKey",
    "ForeignKeySpec",
    "GeneratedSpec",
    "Index",
    "IndexColArg",
    "InheritanceInfo",
    "PartitionBy",
    "PlainInheritance",
    "PrimaryKey",
    "ResolvedCheck",
    "ResolvedForeignKey",
    "ResolvedIndex",
    "ResolvedTemporal",
    "ResolvedUnique",
    "SelfForeignKeySpec",
    "SetNull",
    "StiVariantInfo",
    "TableConstraint",
    "TableIrSpec",
    "TemporalPrimaryKey",
    "TemporalUnique",
    "Unique",
    "_FieldSpec",
    "_IndexOrder",
    "canonical_index_order",
    "fixed_variant",
]


class _NamedCol(Protocol):
    @property
    def name(self) -> str: ...


def _col_names(columns: tuple[str | _NamedCol, ...]) -> tuple[str, ...]:
    return tuple(c if isinstance(c, str) else c.name for c in columns)


@dataclass(frozen=True, kw_only=True, slots=True)
class Check:
    expr_sql: str

    def __init__(self, expr_sql: str) -> None:
        object.__setattr__(self, "expr_sql", expr_sql)


@dataclass(frozen=True, kw_only=True, slots=True)
class PartitionBy:
    strategy: PartitionStrategy
    columns: tuple[str, ...]

    def __post_init__(self) -> None:
        _require_enum(self.strategy, PartitionStrategy, param="strategy")

    @classmethod
    def range(cls, *columns: str | _NamedCol) -> PartitionBy:
        return cls(strategy=PartitionStrategy.RANGE, columns=_col_names(columns))

    @classmethod
    def list(cls, *columns: str | _NamedCol) -> PartitionBy:
        return cls(strategy=PartitionStrategy.LIST, columns=_col_names(columns))

    @classmethod
    def hash(cls, *columns: str | _NamedCol) -> PartitionBy:
        return cls(strategy=PartitionStrategy.HASH, columns=_col_names(columns))


type ColRefArg = str | _NamedCol | _FieldSpec


@dataclass(frozen=True, kw_only=True, slots=True)
class _IndexOrder:
    col_ref: ColRefArg
    desc: bool = False
    nulls_first: bool = False
    nulls_last: bool = False


type IndexColArg = ColRefArg | _IndexOrder | OrderSpec


def canonical_index_order(*, desc: bool, nulls_first: bool, nulls_last: bool) -> IndexOrder:
    if nulls_first and nulls_last:
        raise ValueError("Index column cannot specify both nulls_first=True and nulls_last=True.")
    if desc:
        return IndexOrder.DESC_NULLS_LAST if nulls_last else IndexOrder.DESC
    return IndexOrder.ASC_NULLS_FIRST if nulls_first else IndexOrder.ASC


@dataclass(frozen=True, kw_only=True, slots=True)
class SetNull:
    col_refs: tuple[ColRefArg, ...]

    def __init__(self, *cols: ColRefArg) -> None:
        object.__setattr__(self, "col_refs", cols)


@dataclass(frozen=True, kw_only=True, slots=True)
class ForeignKey:
    local_refs: tuple[ColRefArg, ...]
    ref_cols: tuple[ColRefArg, ...]
    on_delete: OnDelete | SetNull | None = None
    auto_index: bool = True
    deferrable: bool = False
    initially_deferred: bool = False

    def __init__(
        self,
        local_refs: tuple[ColRefArg, ...],
        ref_cols: tuple[ColRefArg, ...],
        *,
        on_delete: OnDelete | SetNull | None = None,
        auto_index: bool = True,
        deferrable: bool = False,
        initially_deferred: bool = False,
    ) -> None:
        if not isinstance(on_delete, SetNull):
            _require_opt_enum(on_delete, OnDelete, param="on_delete")
        if initially_deferred and not deferrable:
            raise SchemaLintError(
                "ForeignKey with initially_deferred=True must also set deferrable=True."
            )
        object.__setattr__(self, "local_refs", local_refs)
        object.__setattr__(self, "ref_cols", ref_cols)
        object.__setattr__(self, "on_delete", on_delete)
        object.__setattr__(self, "auto_index", auto_index)
        object.__setattr__(self, "deferrable", deferrable)
        object.__setattr__(self, "initially_deferred", initially_deferred)


@dataclass(frozen=True, kw_only=True, slots=True)
class PrimaryKey:
    col_refs: tuple[ColRefArg, ...]

    def __init__(self, first: ColRefArg, *rest: ColRefArg) -> None:
        object.__setattr__(self, "col_refs", (first, *rest))


@dataclass(frozen=True, kw_only=True, slots=True)
class Unique:
    col_refs: tuple[ColRefArg, ...]

    def __init__(self, first: ColRefArg, *rest: ColRefArg) -> None:
        object.__setattr__(self, "col_refs", (first, *rest))


@dataclass(frozen=True, kw_only=True, slots=True)
class Index:
    """Declarative table-level B-tree index (composite, unique, sort order, and `where=`)."""

    col_refs: tuple[IndexColArg, ...]
    unique: bool = False
    where_sql: str | None = None

    def __init__(
        self,
        first: IndexColArg,
        *rest: IndexColArg,
        unique: bool = False,
        where: str | None = None,
    ) -> None:
        object.__setattr__(self, "col_refs", (first, *rest))
        object.__setattr__(self, "unique", unique)
        object.__setattr__(self, "where_sql", where)

    @staticmethod
    def asc(col: ColRefArg, *, nulls_first: bool = False, nulls_last: bool = False) -> _IndexOrder:
        return _IndexOrder(col_ref=col, desc=False, nulls_first=nulls_first, nulls_last=nulls_last)

    @staticmethod
    def desc(col: ColRefArg, *, nulls_first: bool = False, nulls_last: bool = False) -> _IndexOrder:
        return _IndexOrder(col_ref=col, desc=True, nulls_first=nulls_first, nulls_last=nulls_last)


@dataclass(frozen=True, kw_only=True, slots=True)
class TemporalPrimaryKey:
    col_refs: tuple[ColRefArg, ...]

    def __init__(self, first: ColRefArg, *rest: ColRefArg) -> None:
        object.__setattr__(self, "col_refs", (first, *rest))


@dataclass(frozen=True, kw_only=True, slots=True)
class TemporalUnique:
    col_refs: tuple[ColRefArg, ...]

    def __init__(self, first: ColRefArg, *rest: ColRefArg) -> None:
        object.__setattr__(self, "col_refs", (first, *rest))


type TableConstraint = (
    PrimaryKey | Unique | Index | Check | ForeignKey | TemporalPrimaryKey | TemporalUnique
)


@dataclass(frozen=True, kw_only=True, slots=True)
class PlainInheritance:
    pass


@dataclass(frozen=True, kw_only=True, slots=True)
class DiscriminatedRootInfo:
    discriminator_col: str
    discriminator_spec: DiscriminatorSpec


@dataclass(frozen=True, kw_only=True, slots=True)
class StiVariantInfo[TableClsT]:
    root: TableClsT
    variant: Enum
    discriminator_col: str


@dataclass(frozen=True, kw_only=True, slots=True)
class CtiDisjointSpec:
    variant: Enum
    discriminator_col: str
    discriminator_spec: DiscriminatorSpec


@dataclass(frozen=True, kw_only=True, slots=True)
class CtiSubtypeInfo[TableClsT]:
    parent: TableClsT
    pk_name: str
    disjoint: CtiDisjointSpec | None = None


type InheritanceInfo[TableClsT] = (
    PlainInheritance | DiscriminatedRootInfo | StiVariantInfo[TableClsT] | CtiSubtypeInfo[TableClsT]
)

PLAIN_INHERITANCE = PlainInheritance()


def fixed_variant[TableT](info: InheritanceInfo[TableT]) -> tuple[str, Enum] | None:
    """Return `(discriminator_col, variant)` if this table fixes a single variant."""
    match info:
        case StiVariantInfo(discriminator_col=d, variant=v):
            return (d, v)
        case CtiSubtypeInfo(disjoint=CtiDisjointSpec(discriminator_col=d, variant=v)):
            return (d, v)
        case _:
            return None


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
    where_sql: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class ColumnIrSpec:
    name: str
    pg_type: str
    nullable: bool
    primary_key: bool
    unique: bool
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
