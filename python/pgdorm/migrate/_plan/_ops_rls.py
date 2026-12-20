"""Row-level security (RLS) toggle and policy drop migration operations."""

from dataclasses import dataclass
from typing import ClassVar

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.migrate._catalog import (
    HazardLevel,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
)
from pgdorm.migrate._plan._op_base import (
    CompileContext,
    OperationDependency,
    TableRef,
    _TableOp,
    dep,
    dep_absent,
    hazard,
    split_table,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class EnableRls(_TableOp):
    op_kind: ClassVar[str] = "enable_rls"
    table: TableRef
    force: bool = True

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        out = {dep("rls", eff, bare)}
        if self.force:
            out.add(dep("rls_force", eff, bare))
        return frozenset(out)

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        return frozenset(
            {
                dep("table", eff, bare),
                dep("rbac_grants", eff, ""),
                dep("rbac_grants", eff, bare),
            }
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema)
        steps = [
            self._step(
                RustCompiledDdl.enable_rls(eff, bare, force=False),
                f"Enable RLS on {bare}",
                hazard=HazardLevel.LOCK_SENSITIVE,
                retry=True,
            )
        ]
        if self.force:
            steps.append(
                self._step(
                    RustCompiledDdl.enable_rls(eff, bare, force=True),
                    f"Force RLS on {bare}",
                    hazard=HazardLevel.LOCK_SENSITIVE,
                    retry=True,
                )
            )
        return tuple(steps)


@dataclass(frozen=True, kw_only=True, slots=True)
class ForceRls(_TableOp):
    op_kind: ClassVar[str] = "force_rls"
    table: TableRef
    force: bool = True

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        return frozenset(
            {dep("rls_force", eff, bare) if self.force else dep_absent("rls_force", eff, bare)}
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        if self.force:
            return frozenset(
                {
                    dep("table", eff, bare),
                    dep("rls", eff, bare),
                    dep("rbac_grants", eff, ""),
                    dep("rbac_grants", eff, bare),
                }
            )
        return frozenset({dep("table", eff, bare)})

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        if self.force:
            return ()
        tname = self._table_str()
        return (
            hazard(
                HazardLevel.BREAKING,
                "no_force_rls",
                tname,
                f"Removing FORCE ROW LEVEL SECURITY on {tname!r} lets table owners bypass RLS.",
                "Verify tenant isolation or pass allow_breaking=True.",
            ),
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema)
        if self.force:
            return (
                self._step(
                    RustCompiledDdl.enable_rls(eff, bare, force=True),
                    f"Force RLS on {bare}",
                    hazard=HazardLevel.LOCK_SENSITIVE,
                    retry=True,
                ),
            )
        return (
            self._step(
                RustCompiledDdl.disable_rls(eff, bare, no_force=True),
                f"Remove FORCE RLS on {bare}",
                hazard=HazardLevel.BREAKING,
                retry=True,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class DisableRls(_TableOp):
    op_kind: ClassVar[str] = "disable_rls"
    table: TableRef
    no_force: bool = True

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        out: set[OperationDependency] = {dep_absent("rls", eff, bare)}
        if self.no_force:
            out.add(dep_absent("rls_force", eff, bare))
        return frozenset(out)

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        return frozenset({dep("table", eff, bare), dep_absent("policy", eff, bare)})

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        tname = self._table_str()
        return (
            hazard(
                HazardLevel.BREAKING,
                "disable_rls",
                tname,
                f"Disabling row-level security on {tname!r} exposes previously filtered rows.",
                "Verify tenant isolation or pass allow_breaking=True.",
            ),
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema)
        steps: list[MigrationStep] = []
        if self.no_force:
            steps.append(
                self._step(
                    RustCompiledDdl.disable_rls(eff, bare, no_force=True),
                    f"Remove FORCE RLS on {bare}",
                    hazard=HazardLevel.BREAKING,
                    retry=True,
                )
            )
        steps.append(
            self._step(
                RustCompiledDdl.disable_rls(eff, bare, no_force=False),
                f"Disable RLS on {bare}",
                hazard=HazardLevel.BREAKING,
                retry=True,
            )
        )
        return tuple(steps)


@dataclass(frozen=True, kw_only=True, slots=True)
class DropPolicy(_TableOp):
    op_kind: ClassVar[str] = "drop_policy"
    table: TableRef
    name: str
    if_exists: bool = True

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        return frozenset(
            {
                dep_absent("policy", eff, bare, self.name),
                dep_absent("policy", eff, bare),
            }
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        return frozenset(
            {
                dep("table", eff, bare),
                dep("rbac_grants", eff, ""),
                dep("rbac_grants", eff, bare),
            }
        )

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        tname = self._table_str()
        return (
            hazard(
                HazardLevel.BREAKING,
                "drop_policy",
                tname,
                f"Dropping RLS policy {self.name!r} on {tname!r} changes row visibility.",
                "Verify tenant isolation or pass allow_breaking=True.",
            ),
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema)
        ddl = RustCompiledDdl.drop_policy(eff, bare, self.name, if_exists=self.if_exists)
        return (
            self._step(
                ddl,
                f"Drop RLS policy {self.name} on {bare}",
                hazard=HazardLevel.BREAKING,
                retry=True,
            ),
        )
