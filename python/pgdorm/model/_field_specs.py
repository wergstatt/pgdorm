from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Literal

from pgdorm.enums import OnDelete, UniqueNulls, _require_opt_enum
from pgdorm.model._types import (
    UNSET,
    PgValue,
    SchemaLintError,
    TableRef,
    UnsetType,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class GeneratedSpec:
    expr_sql: str
    stored: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class ForeignKeySpec:
    ref_table: str
    ref_column: str
    ref_schema: str | None = None
    on_delete: OnDelete | None = None
    auto_index: bool = True
    deferrable: bool = False
    initially_deferred: bool = False
    enforced: bool = True
    ref_type_table: TableRef | None = None

    def __post_init__(self) -> None:
        _require_opt_enum(self.on_delete, OnDelete, param="on_delete")
        if self.initially_deferred and not self.deferrable:
            raise SchemaLintError(
                "ForeignKey with initially_deferred=True must also set deferrable=True."
            )


@dataclass(frozen=True, kw_only=True, slots=True)
class SelfForeignKeySpec:
    ref_column: str | None = None
    on_delete: OnDelete | None = None
    auto_index: bool = True
    deferrable: bool = False
    initially_deferred: bool = False
    enforced: bool = True

    def __post_init__(self) -> None:
        _require_opt_enum(self.on_delete, OnDelete, param="on_delete")
        if self.initially_deferred and not self.deferrable:
            raise SchemaLintError(
                "ForeignKey with initially_deferred=True must also set deferrable=True."
            )


type StampRole = Literal["created", "updated"]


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
    nulls: UniqueNulls | None = None
    index: bool = False
    max_length: int | None = None
    numeric_precision: int | None = None
    numeric_scale: int | None = None
    server_managed: bool = False
    secret: bool = False
    default: PgValue | UnsetType = UNSET
    default_factory: Callable[[], PgValue] | None = None
    default_sql: str | None = None
    fk: ForeignKeySpec | None = None
    self_fk: SelfForeignKeySpec | None = None
    generated: GeneratedSpec | None = None
    discriminator: DiscriminatorSpec | None = None
    # `pg.created_at()` / `pg.updated_at()`: server clock on INSERT, compiler-touched on UPDATE.
    stamp: StampRole | None = None
    comment: str | None = None
