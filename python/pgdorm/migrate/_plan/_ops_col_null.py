"""Column NOT NULL constraint migration operations (`SetNotNull`, `DropNotNull`)."""

from dataclasses import dataclass
from typing import ClassVar

from pgdorm.migrate._catalog import DdlAction, MigrationHazard, MigrationStep, SchemaSnapshot
from pgdorm.migrate._plan._op_base import (
    ColRef,
    OperationDependency,
    TableRef,
    check_ident_length,
    dep,
    resolve_col_ref,
    resolve_op_target,
    resolve_table_ref,
    set_fields,
)
from pgdorm.migrate.enums import HazardLevel, LockMode
from pgdorm.query._internal import CompiledDdl


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class SetNotNull:
    """Enforce NOT NULL on a column (PG 18+ two-phase NOT VALID + VALIDATE when online)."""

    op_kind: ClassVar[str] = "set_not_null"
    table: str
    column: str
    constraint_name: str | None = None

    def __init__(
        self, *, table: TableRef, column: ColRef, constraint_name: str | None = None
    ) -> None:
        tbl = resolve_table_ref(table)
        set_fields(
            self,
            table=tbl,
            column=resolve_col_ref(column, table_ref=tbl),
            constraint_name=constraint_name,
        )

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        if self.constraint_name:
            return check_ident_length(self.constraint_name, table=self.table)
        return ()

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del default_schema, current
        return frozenset()

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        sch, bare = resolve_op_target(self.table, default_schema)
        return frozenset({dep("table", sch, bare), dep("col", sch, bare, self.column)})

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        sch, bare = resolve_op_target(self.table, default_schema, current=current, target=target)
        if online and not is_new_table:
            cname = self.constraint_name or f"{bare}_{self.column}_not_null"
            add_ddl = CompiledDdl.set_not_null(
                sch, bare, self.column, constraint_name=cname, not_valid=True
            )
            val_ddl = CompiledDdl.validate_constraint(sch, bare, cname)
            return (
                MigrationStep(
                    op_kind=self.op_kind,
                    description=f"Add NOT NULL NOT VALID on {bare}.{self.column}",
                    action=DdlAction(ddl=add_ddl),
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.LOCK_SENSITIVE,
                    transactional=True,
                    retry_on_lock_timeout=True,
                    target_table=self.table,
                    target_schema=sch,
                ),
                MigrationStep(
                    op_kind="validate_constraint",
                    description=f"Validate NOT NULL constraint {cname} on {bare}",
                    action=DdlAction(ddl=val_ddl),
                    lock_mode=LockMode.SHARE_UPDATE_EXCLUSIVE,
                    hazard_level=HazardLevel.SAFE,
                    transactional=True,
                    separate_tx=True,
                    retry_on_lock_timeout=False,
                    target_table=self.table,
                    target_schema=sch,
                ),
            )
        ddl = CompiledDdl.set_not_null(sch, bare, self.column, not_valid=False)
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Set NOT NULL on {bare}.{self.column}",
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.ACCESS_EXCLUSIVE,
                hazard_level=HazardLevel.SAFE,
                transactional=True,
                retry_on_lock_timeout=False,
                target_table=self.table,
                target_schema=sch,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class DropNotNull:
    """Remove NOT NULL constraint from a column."""

    op_kind: ClassVar[str] = "drop_not_null"
    table: str
    column: str

    def __init__(self, *, table: TableRef, column: ColRef) -> None:
        tbl = resolve_table_ref(table)
        set_fields(self, table=tbl, column=resolve_col_ref(column, table_ref=tbl))

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return ()

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del default_schema, current
        return frozenset()

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        sch, bare = resolve_op_target(self.table, default_schema)
        return frozenset({dep("table", sch, bare), dep("col", sch, bare, self.column)})

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        del online
        sch, bare = resolve_op_target(self.table, default_schema, current=current, target=target)
        ddl = CompiledDdl.drop_not_null(sch, bare, self.column)
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Drop NOT NULL on {bare}.{self.column}",
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.ACCESS_EXCLUSIVE,
                hazard_level=HazardLevel.LOCK_SENSITIVE,
                transactional=True,
                retry_on_lock_timeout=not is_new_table,
                target_table=self.table,
                target_schema=sch,
            ),
        )
