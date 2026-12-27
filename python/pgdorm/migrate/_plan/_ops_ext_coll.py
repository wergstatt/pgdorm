"""Extension, collation, and append-only trigger migration operations."""

from dataclasses import dataclass
from typing import ClassVar

from pgdorm.migrate._catalog import (
    DdlAction,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
)
from pgdorm.migrate._plan._op_base import (
    OperationDependency,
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
class CreateExtension:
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

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return check_ident_length(self.name)

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del default_schema, current
        return frozenset({dep("extensions", "", "")})

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del default_schema, known_cols_by_table
        if self.schema and self.schema != "public":
            return frozenset({dep("schema", self.schema, "")})
        return frozenset()

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        del default_schema, online, is_new_table, current, target
        sch = self.schema or "public"
        ddl = CompiledDdl.create_extension(self.name, schema=sch, if_not_exists=True)
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Create extension {self.name}",
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.NONE,
                hazard_level=HazardLevel.SAFE,
                transactional=True,
                retry_on_lock_timeout=False,
                idempotent_if_exists=True,
                target_schema=sch,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateCollation:
    """Create a custom PostgreSQL collation (`CREATE COLLATION [IF NOT EXISTS]`)."""

    op_kind: ClassVar[str] = "create_collation"
    name: str
    locale: str
    schema: str | None = None
    provider: CollationProvider = CollationProvider.ICU
    deterministic: bool = True
    if_not_exists: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.provider, CollationProvider):
            msg = f"provider must be a CollationProvider, got {type(self.provider).__name__}"
            raise TypeError(msg)

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return check_ident_length(self.name)

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del current
        sch = self.schema or default_schema
        return frozenset({dep("collation", sch, "", self.name)})

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del default_schema, known_cols_by_table
        if self.schema is not None:
            return frozenset({dep("schema", self.schema, "")})
        return frozenset()

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        del online, is_new_table, current, target
        sch = self.schema or default_schema
        ddl = CompiledDdl.create_collation(
            sch,
            self.name,
            options=CollationDdlOptions(
                provider=self.provider.value,
                locale=self.locale,
                deterministic=self.deterministic,
                if_not_exists=self.if_not_exists,
            ),
        )
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Create collation {sch}.{self.name}",
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.NONE,
                hazard_level=HazardLevel.SAFE,
                transactional=True,
                retry_on_lock_timeout=False,
                idempotent_if_exists=self.if_not_exists,
                target_schema=sch,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class DropCollation:
    """Drop a PostgreSQL collation."""

    op_kind: ClassVar[str] = "drop_collation"
    name: str
    schema: str | None = None
    if_exists: bool = True
    cascade: bool = False

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return (
            MigrationHazard(
                level=HazardLevel.DESTRUCTIVE,
                code="drop_collation",
                message=f"Dropping collation '{self.name}' may drop dependent objects if CASCADE",
            ),
        )

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del default_schema, current
        return frozenset()

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del default_schema, known_cols_by_table
        return frozenset()

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        del online, is_new_table, current, target
        sch = self.schema or default_schema
        ddl = CompiledDdl.drop_collation(
            sch, self.name, if_exists=self.if_exists, cascade=self.cascade
        )
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Drop collation {sch}.{self.name}",
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.ACCESS_EXCLUSIVE,
                hazard_level=HazardLevel.DESTRUCTIVE,
                transactional=True,
                retry_on_lock_timeout=True,
                idempotent_if_exists=self.if_exists,
                target_schema=sch,
            ),
        )


__all__ = [
    "CreateAppendOnlyTrigger",
    "CreateCollation",
    "CreateExtension",
    "DropAppendOnlyTrigger",
    "DropCollation",
]
