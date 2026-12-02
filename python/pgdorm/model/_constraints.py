from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Literal, Protocol

from pgdorm.model._expr_ops import OrderSpec
from pgdorm.model._types import (
    UNSET,
    PgValue,
    ReferentialAction,
    SchemaLintError,
    TableRef,
    UnsetType,
)


class _NamedCol(Protocol):
    @property
    def name(self) -> str: ...


def _col_names(columns: tuple[str | _NamedCol, ...]) -> tuple[str, ...]:
    return tuple(c if isinstance(c, str) else c.name for c in columns)


@dataclass(frozen=True, kw_only=True, slots=True)
class GeneratedSpec:
    expr_sql: str
    stored: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class Check:
    expr_sql: str
    name: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class PartitionBy:
    strategy: Literal["range", "list", "hash"]
    columns: tuple[str, ...]

    @classmethod
    def range(cls, *columns: str | _NamedCol) -> PartitionBy:
        return cls(strategy="range", columns=_col_names(columns))

    @classmethod
    def list(cls, *columns: str | _NamedCol) -> PartitionBy:
        return cls(strategy="list", columns=_col_names(columns))

    @classmethod
    def hash(cls, *columns: str | _NamedCol) -> PartitionBy:
        return cls(strategy="hash", columns=_col_names(columns))


@dataclass(frozen=True, kw_only=True, slots=True)
class ForeignKeySpec:
    ref_table: str
    ref_column: str
    ref_schema: str | None = None
    on_delete: ReferentialAction | None = None
    auto_index: bool = True
    deferrable: bool = False
    initially_deferred: bool = False

    def __post_init__(self) -> None:
        if self.initially_deferred and not self.deferrable:
            raise SchemaLintError(
                "ForeignKey with initially_deferred=True must also set deferrable=True."
            )


@dataclass(frozen=True, kw_only=True, slots=True)
class DiscriminatorSpec:
    type_table: TableRef
    ref_column: str
    enum_type: type[Enum]
    pg_type: str


@dataclass(frozen=True, kw_only=True, slots=True)
class _FieldSpec:
    primary_key: bool = False
    identity: bool = False
    unique: bool = False
    server_managed: bool = False
    secret: bool = False
    default: PgValue | UnsetType = UNSET
    default_factory: Callable[[], PgValue] | None = None
    default_sql: str | None = None
    fk: ForeignKeySpec | None = None
    generated: GeneratedSpec | None = None
    discriminator: DiscriminatorSpec | None = None


type ColRefArg = str | _NamedCol | _FieldSpec


@dataclass(frozen=True, kw_only=True, slots=True)
class _IndexOrder:
    col_ref: ColRefArg
    desc: bool = False
    nulls_first: bool = False
    nulls_last: bool = False


type IndexColArg = ColRefArg | _IndexOrder | OrderSpec


def canonical_index_order(*, desc: bool, nulls_first: bool, nulls_last: bool) -> str:
    if nulls_first and nulls_last:
        raise ValueError("Index column cannot specify both nulls_first=True and nulls_last=True.")
    if desc:
        return "DESC NULLS LAST" if nulls_last else "DESC"
    return "ASC NULLS FIRST" if nulls_first else ""


@dataclass(frozen=True, kw_only=True, slots=True)
class SetNull:
    col_refs: tuple[ColRefArg, ...]

    def __init__(self, *cols: ColRefArg) -> None:
        object.__setattr__(self, "col_refs", cols)


@dataclass(frozen=True, kw_only=True, slots=True)
class ForeignKey:
    local_refs: tuple[ColRefArg, ...]
    ref_cols: tuple[ColRefArg, ...]
    on_delete: ReferentialAction | SetNull | None = None
    auto_index: bool = True
    name: str | None = None
    deferrable: bool = False
    initially_deferred: bool = False

    def __post_init__(self) -> None:
        if self.initially_deferred and not self.deferrable:
            raise SchemaLintError(
                "ForeignKey with initially_deferred=True must also set deferrable=True."
            )


@dataclass(frozen=True, kw_only=True, slots=True)
class PrimaryKey:
    col_refs: tuple[ColRefArg, ...]

    def __init__(self, first: ColRefArg, *rest: ColRefArg) -> None:
        object.__setattr__(self, "col_refs", (first, *rest))


@dataclass(frozen=True, kw_only=True, slots=True)
class Unique:
    col_refs: tuple[ColRefArg, ...]
    name: str | None = None

    def __init__(self, first: ColRefArg, *rest: ColRefArg, name: str | None = None) -> None:
        object.__setattr__(self, "col_refs", (first, *rest))
        object.__setattr__(self, "name", name)


@dataclass(frozen=True, kw_only=True, slots=True)
class Index:
    """Declarative table-level B-tree index (composite, unique, sort order, and `where=`)."""

    col_refs: tuple[IndexColArg, ...]
    name: str | None = None
    unique: bool = False
    where_sql: str | None = None

    def __init__(
        self,
        first: IndexColArg,
        *rest: IndexColArg,
        name: str | None = None,
        unique: bool = False,
        where: str | None = None,
    ) -> None:
        object.__setattr__(self, "col_refs", (first, *rest))
        object.__setattr__(self, "name", name)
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
    name: str | None = None

    def __init__(self, first: ColRefArg, *rest: ColRefArg, name: str | None = None) -> None:
        object.__setattr__(self, "col_refs", (first, *rest))
        object.__setattr__(self, "name", name)


@dataclass(frozen=True, kw_only=True, slots=True)
class TemporalUnique:
    col_refs: tuple[ColRefArg, ...]
    name: str | None = None

    def __init__(self, first: ColRefArg, *rest: ColRefArg, name: str | None = None) -> None:
        object.__setattr__(self, "col_refs", (first, *rest))
        object.__setattr__(self, "name", name)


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
    on_delete: str | None = None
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
    column_orders: tuple[str, ...] = ()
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
    temp_mode: Literal["delete_rows", "drop"] | None = None
