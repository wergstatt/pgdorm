"""First-class view and materialized view `MigrationOp`s."""

from dataclasses import dataclass, replace
from typing import ClassVar

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.migrate._catalog import (
    HazardLevel,
    LockMode,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    ViewSnapshot,
    sql_body_sha256,
)
from pgdorm.migrate._plan._op_base import (
    CompileContext,
    OperationDependency,
    _BaseOp,
    dep,
    dep_absent,
)


def _is_query_body(definition: str) -> bool:
    first = definition.lstrip().split(None, 1)[0].lower() if definition.strip() else ""
    return first in ("select", "with", "values", "table")


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateOrReplaceView(_BaseOp):
    op_kind: ClassVar[str] = "create_or_replace_view"
    schema: str
    name: str
    definition: str
    body_sha256: str = ""

    def __post_init__(self) -> None:
        if not self.body_sha256 and self.definition:
            object.__setattr__(self, "body_sha256", sql_body_sha256(self.definition))

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        new_view = ViewSnapshot(
            schema=self.schema,
            name=self.name,
            definition=self.definition,
            materialized=False,
            body_sha256=self.body_sha256,
        )
        kept = [v for v in snapshot.views if v.key != new_view.key]
        kept.append(new_view)
        return replace(snapshot, views=tuple(sorted(kept, key=lambda v: v.key)))

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del schema, current
        return frozenset({dep("view", self.schema, "", self.name)})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del schema, known_cols_by_table
        if self.schema != "public":
            return frozenset({dep("schema", self.schema, "")})
        return frozenset()

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        del ctx
        stripped = self.definition.strip()
        ddl = (
            RustCompiledDdl.create_view(self.schema, self.name, stripped, or_replace=True)
            if _is_query_body(stripped)
            else RustCompiledDdl.legacy_routine(stripped)
        )
        return (
            self._step(
                ddl, f"Create or replace view {self.schema}.{self.name}", lock=LockMode.NONE
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class DropView(_BaseOp):
    op_kind: ClassVar[str] = "drop_view"
    schema: str
    name: str
    if_exists: bool = True
    cascade: bool = False

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        kept = tuple(v for v in snapshot.views if v.key != (self.schema, self.name))
        return replace(snapshot, views=kept)

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return (
            MigrationHazard(
                level=HazardLevel.DESTRUCTIVE,
                code="drop_view",
                message=f"Dropping view '{self.schema}.{self.name}'.",
                suggestion="Pass allow_destructive=True if dropping this view is intentional.",
            ),
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del schema, current
        return frozenset({dep_absent("view", self.schema, "", self.name)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        del ctx
        ddl = RustCompiledDdl.drop_view(
            self.schema, self.name, if_exists=self.if_exists, cascade=self.cascade
        )
        return (
            self._step(
                ddl,
                f"Drop view {self.schema}.{self.name}",
                lock=LockMode.ACCESS_EXCLUSIVE,
                hazard=HazardLevel.DESTRUCTIVE,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateMaterializedView(_BaseOp):
    op_kind: ClassVar[str] = "create_materialized_view"
    schema: str
    name: str
    definition: str
    with_data: bool = True
    if_not_exists: bool = False
    body_sha256: str = ""

    def __post_init__(self) -> None:
        if not self.body_sha256 and self.definition:
            object.__setattr__(self, "body_sha256", sql_body_sha256(self.definition))

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        new_view = ViewSnapshot(
            schema=self.schema,
            name=self.name,
            definition=self.definition,
            materialized=True,
            body_sha256=self.body_sha256,
        )
        kept = [v for v in snapshot.views if v.key != new_view.key]
        kept.append(new_view)
        return replace(snapshot, views=tuple(sorted(kept, key=lambda v: v.key)))

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del schema, current
        return frozenset({dep("view", self.schema, "", self.name)})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del schema, known_cols_by_table
        reqs = {dep_absent("view", self.schema, "", self.name)}
        if self.schema != "public":
            reqs.add(dep("schema", self.schema, ""))
        return frozenset(reqs)

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        del ctx
        stripped = self.definition.strip()
        ddl = (
            RustCompiledDdl.create_materialized_view(
                self.schema,
                self.name,
                stripped,
                with_data=self.with_data,
                if_not_exists=self.if_not_exists,
            )
            if _is_query_body(stripped)
            else RustCompiledDdl.legacy_routine(stripped)
        )
        return (
            self._step(
                ddl,
                f"Create materialized view {self.schema}.{self.name}",
                lock=LockMode.SHARE,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class DropMaterializedView(_BaseOp):
    op_kind: ClassVar[str] = "drop_materialized_view"
    schema: str
    name: str
    if_exists: bool = True
    cascade: bool = False

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        kept = tuple(v for v in snapshot.views if v.key != (self.schema, self.name))
        return replace(snapshot, views=kept)

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return (
            MigrationHazard(
                level=HazardLevel.DESTRUCTIVE,
                code="drop_materialized_view",
                message=f"Dropping materialized view '{self.schema}.{self.name}'.",
                suggestion="Pass allow_destructive=True if dropping this matview is intentional.",
            ),
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del schema, current
        return frozenset({dep_absent("view", self.schema, "", self.name)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        del ctx
        ddl = RustCompiledDdl.drop_materialized_view(
            self.schema, self.name, if_exists=self.if_exists, cascade=self.cascade
        )
        return (
            self._step(
                ddl,
                f"Drop materialized view {self.schema}.{self.name}",
                lock=LockMode.ACCESS_EXCLUSIVE,
                hazard=HazardLevel.DESTRUCTIVE,
            ),
        )
