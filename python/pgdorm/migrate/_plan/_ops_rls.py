"""Row-Level Security table toggle operations (`EnableRls`, `ForceRls`, `DisableRls`)."""

from dataclasses import dataclass
from typing import ClassVar

from pgdorm.migrate._catalog import DdlAction, MigrationHazard, MigrationStep, SchemaSnapshot
from pgdorm.migrate._plan._op_base import (
    OperationDependency,
    TableRef,
    dep,
    resolve_op_target,
    resolve_table_ref,
    set_fields,
)
from pgdorm.migrate.enums import DependencyState, HazardLevel, LockMode
from pgdorm.query._internal import CompiledDdl


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class EnableRls:
    """Enable (and optionally force) Row-Level Security on a table."""

    op_kind: ClassVar[str] = "enable_rls"
    table: str
    force: bool = False

    def __init__(self, *, table: TableRef, force: bool = False) -> None:
        set_fields(self, table=resolve_table_ref(table), force=force)

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return ()

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(self.table, default_schema, current=current)
        deps = {dep("rls", sch, bare)}
        if self.force:
            deps.add(dep("rls_force", sch, bare))
        return frozenset(deps)

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        sch, bare = resolve_op_target(self.table, default_schema)
        return frozenset(
            {
                dep("table", sch, bare),
                dep("rbac_grants", sch, ""),
                dep("rbac_grants", sch, bare),
            }
        )

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        del online, is_new_table
        sch, bare = resolve_op_target(self.table, default_schema, current=current, target=target)
        steps = [
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Enable RLS on {bare}",
                action=DdlAction(ddl=CompiledDdl.enable_rls(sch, bare, force=False)),
                lock_mode=LockMode.ACCESS_EXCLUSIVE,
                hazard_level=HazardLevel.LOCK_SENSITIVE,
                transactional=True,
                retry_on_lock_timeout=True,
                target_table=self.table,
                target_schema=sch,
            )
        ]
        if self.force:
            steps.append(
                MigrationStep(
                    op_kind="force_rls",
                    description=f"Force RLS on {bare}",
                    action=DdlAction(ddl=CompiledDdl.enable_rls(sch, bare, force=True)),
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.LOCK_SENSITIVE,
                    transactional=True,
                    retry_on_lock_timeout=True,
                    target_table=self.table,
                    target_schema=sch,
                )
            )
        return tuple(steps)


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class ForceRls:
    """Toggle `FORCE ROW LEVEL SECURITY` / `NO FORCE ROW LEVEL SECURITY`."""

    op_kind: ClassVar[str] = "force_rls"
    table: str
    force: bool = True

    def __init__(self, *, table: TableRef, force: bool = True) -> None:
        set_fields(self, table=resolve_table_ref(table), force=force)

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        if not self.force:
            return (
                MigrationHazard(
                    level=HazardLevel.BREAKING,
                    code="no_force_rls",
                    message=(
                        f"Removing FORCE ROW LEVEL SECURITY on '{self.table}' "
                        "lets table owner bypass RLS"
                    ),
                    table=self.table,
                ),
            )
        return ()

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(self.table, default_schema, current=current)
        state = DependencyState.PRESENT if self.force else DependencyState.ABSENT
        return frozenset({dep("rls_force", sch, bare, state=state)})

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        sch, bare = resolve_op_target(self.table, default_schema)
        if not self.force:
            return frozenset({dep("table", sch, bare)})
        return frozenset(
            {
                dep("table", sch, bare),
                dep("rls", sch, bare),
                dep("rbac_grants", sch, ""),
                dep("rbac_grants", sch, bare),
            }
        )

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        del online, is_new_table
        sch, bare = resolve_op_target(self.table, default_schema, current=current, target=target)
        ddl = (
            CompiledDdl.enable_rls(sch, bare, force=True)
            if self.force
            else CompiledDdl.disable_rls(sch, bare, no_force=True)
        )
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"{'Force' if self.force else 'Unforce'} RLS on {bare}",
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.ACCESS_EXCLUSIVE,
                hazard_level=HazardLevel.LOCK_SENSITIVE if self.force else HazardLevel.BREAKING,
                transactional=True,
                retry_on_lock_timeout=True,
                target_table=self.table,
                target_schema=sch,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class DisableRls:
    """Disable Row-Level Security (and optionally clear `FORCE` first)."""

    op_kind: ClassVar[str] = "disable_rls"
    table: str
    no_force: bool = True

    def __init__(self, *, table: TableRef, no_force: bool = True) -> None:
        set_fields(self, table=resolve_table_ref(table), no_force=no_force)

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return (
            MigrationHazard(
                level=HazardLevel.BREAKING,
                code="disable_rls",
                message=f"Disabling Row-Level Security on '{self.table}' exposes all rows",
                table=self.table,
            ),
        )

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(self.table, default_schema, current=current)
        deps = {dep("rls", sch, bare, state=DependencyState.ABSENT)}
        if self.no_force:
            deps.add(dep("rls_force", sch, bare, state=DependencyState.ABSENT))
        return frozenset(deps)

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        sch, bare = resolve_op_target(self.table, default_schema)
        return frozenset(
            {
                dep("table", sch, bare),
                dep("policy", sch, bare, state=DependencyState.ABSENT),
            }
        )

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        del online, is_new_table
        sch, bare = resolve_op_target(self.table, default_schema, current=current, target=target)
        steps: list[MigrationStep] = []
        if self.no_force:
            steps.append(
                MigrationStep(
                    op_kind=self.op_kind,
                    description=f"Unforce RLS on {bare}",
                    action=DdlAction(ddl=CompiledDdl.disable_rls(sch, bare, no_force=True)),
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.BREAKING,
                    transactional=True,
                    retry_on_lock_timeout=True,
                    target_table=self.table,
                    target_schema=sch,
                )
            )
        steps.append(
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Disable RLS on {bare}",
                action=DdlAction(ddl=CompiledDdl.disable_rls(sch, bare, no_force=False)),
                lock_mode=LockMode.ACCESS_EXCLUSIVE,
                hazard_level=HazardLevel.BREAKING,
                transactional=True,
                retry_on_lock_timeout=True,
                target_table=self.table,
                target_schema=sch,
            )
        )
        return tuple(steps)
