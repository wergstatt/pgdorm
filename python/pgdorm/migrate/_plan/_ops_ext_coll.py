"""Extension, collation, and append-only trigger migration operations."""

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import ClassVar

from pgdorm.migrate._catalog import MigrationHazard, MigrationStep
from pgdorm.migrate._plan._op_base import (
    OpContext,
    OperationDependency,
    _OpBase,
    check_ident_length,
    dep,
)
from pgdorm.migrate._plan._ops_triggers import (
    CreateAppendOnlyTrigger,
    DropAppendOnlyTrigger,
)
from pgdorm.migrate.enums import CollationProvider, HazardLevel, LockMode
from pgdorm.query._internal import CollationDdlOptions, CompiledDdl


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateExtension(_OpBase):
    """Install a PostgreSQL extension (`CREATE EXTENSION IF NOT EXISTS`)."""

    op_kind: ClassVar[str] = "create_extension"
    name: str
    schema: str = "public"

    def __post_init__(self) -> None:
        clean = self.name.strip()
        if not clean:
            raise ValueError("CreateExtension requires a non-empty extension name")
        object.__setattr__(self, "name", clean)
        if not self.schema:
            object.__setattr__(self, "schema", "public")

    def _explicit_schema(self) -> str | None:
        return self.schema or "public"

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        return check_ident_length(self.name)

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset({dep("extensions", "", "")})

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        if self.schema and self.schema != "public":
            return frozenset({dep("schema", self.schema, "")})
        return frozenset()

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        yield ctx.step(
            CompiledDdl.create_extension(self.name, schema=ctx.schema, if_not_exists=True),
            f"Create extension {self.name}",
            lock_mode=LockMode.NONE,
            retry_on_lock_timeout=False,
            idempotent_if_exists=True,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateCollation(_OpBase):
    """Create a custom PostgreSQL collation (`CREATE COLLATION [IF NOT EXISTS]`)."""

    op_kind: ClassVar[str] = "create_collation"
    name: str
    locale: str
    schema: str | None = field(default=None, metadata={"omit_default": True})
    provider: CollationProvider = CollationProvider.ICU
    deterministic: bool = True
    if_not_exists: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.provider, CollationProvider):
            msg = f"provider must be a CollationProvider, got {type(self.provider).__name__}"
            raise TypeError(msg)

    def _explicit_schema(self) -> str | None:
        return self.schema

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        return check_ident_length(self.name)

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset({dep("collation", ctx.schema, "", self.name)})

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        if self.schema is not None:
            return frozenset({dep("schema", self.schema, "")})
        return frozenset()

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        ddl = CompiledDdl.create_collation(
            ctx.schema,
            self.name,
            options=CollationDdlOptions(
                provider=self.provider.value,
                locale=self.locale,
                deterministic=self.deterministic,
                if_not_exists=self.if_not_exists,
            ),
        )
        yield ctx.step(
            ddl,
            f"Create collation {ctx.schema}.{self.name}",
            lock_mode=LockMode.NONE,
            retry_on_lock_timeout=False,
            idempotent_if_exists=self.if_not_exists,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class DropCollation(_OpBase):
    """Drop a PostgreSQL collation."""

    op_kind: ClassVar[str] = "drop_collation"
    name: str
    schema: str | None = field(default=None, metadata={"omit_default": True})
    if_exists: bool = True
    cascade: bool = False

    def _explicit_schema(self) -> str | None:
        return self.schema

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        return (
            MigrationHazard(
                level=HazardLevel.DESTRUCTIVE,
                code="drop_collation",
                message=f"Dropping collation '{self.name}' may drop dependent objects if CASCADE",
            ),
        )

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        ddl = CompiledDdl.drop_collation(
            ctx.schema, self.name, if_exists=self.if_exists, cascade=self.cascade
        )
        yield ctx.step(
            ddl,
            f"Drop collation {ctx.schema}.{self.name}",
            hazard_level=HazardLevel.DESTRUCTIVE,
            idempotent_if_exists=self.if_exists,
        )


__all__ = [
    "CreateAppendOnlyTrigger",
    "CreateCollation",
    "CreateExtension",
    "DropAppendOnlyTrigger",
    "DropCollation",
]
