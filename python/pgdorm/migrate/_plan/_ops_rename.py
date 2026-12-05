from dataclasses import dataclass, replace
from typing import ClassVar

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.migrate._catalog import (
    HazardLevel,
    LockMode,
    MigrationError,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
)
from pgdorm.migrate._plan._op_base import (
    CompileContext,
    OperationDependency,
    _TableOp,
    dep,
    ident_len_hazards,
    require_table,
    with_table,
)
from pgdorm.migrate.enums import DependencyState


@dataclass(frozen=True, kw_only=True, slots=True)
class RenameConstraint(_TableOp):
    op_kind: ClassVar[str] = "rename_constraint"
    table: str
    old_name: str
    new_name: str

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        matched = False
        pk_name = tbl.primary_key_name
        if pk_name == self.old_name:
            pk_name = self.new_name
            matched = True
        fks = tuple(
            replace(f, name=self.new_name) if f.name == self.old_name else f
            for f in tbl.foreign_keys
        )
        uqs = tuple(
            replace(u, name=self.new_name) if u.name == self.old_name else u
            for u in tbl.unique_constraints
        )
        chks = tuple(
            replace(c, name=self.new_name) if c.name == self.old_name else c for c in tbl.checks
        )
        tcs = tuple(
            replace(t, name=self.new_name) if t.name == self.old_name else t
            for t in tbl.temporal_constraints
        )
        cols = tuple(
            replace(c, not_null_constraint=self.new_name)
            if c.not_null_constraint == self.old_name
            else c
            for c in tbl.columns
        )
        matched = (
            matched
            or fks != tbl.foreign_keys
            or uqs != tbl.unique_constraints
            or chks != tbl.checks
            or tcs != tbl.temporal_constraints
            or cols != tbl.columns
        )
        if not matched:
            raise MigrationError(
                f"Cannot apply rename_constraint: constraint {self.old_name!r} not found on "
                f"{self.table!r}"
            )
        return with_table(
            snapshot,
            replace(
                tbl,
                columns=cols,
                primary_key_name=pk_name,
                foreign_keys=fks,
                unique_constraints=uqs,
                checks=chks,
                temporal_constraints=tcs,
            ),
        )

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.new_name, self.table)

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        return frozenset(
            {
                dep("constraint", schema, self.table, self.old_name, state=DependencyState.ABSENT),
                dep("constraint", schema, self.table, self.new_name),
            }
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        return frozenset({dep("table", schema, self.table)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.rename_constraint(
            ctx.schema, self.table, self.old_name, self.new_name
        )
        return (
            self._step(
                ddl,
                f"Rename constraint {self.old_name} to {self.new_name} on {self.table}",
                lock=LockMode.ACCESS_EXCLUSIVE,
                hazard=HazardLevel.LOCK_SENSITIVE,
                retry=True,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class RenameIndex(_TableOp):
    op_kind: ClassVar[str] = "rename_index"
    table: str
    old_name: str
    new_name: str

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        new_idxs = tuple(
            replace(i, name=self.new_name) if i.name == self.old_name else i for i in tbl.indexes
        )
        if new_idxs == tbl.indexes:
            raise MigrationError(
                f"Cannot apply rename_index: index {self.old_name!r} not found on {self.table!r}"
            )
        return with_table(snapshot, replace(tbl, indexes=new_idxs))

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.new_name, self.table)

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        return frozenset(
            {
                dep("index", schema, self.table, self.old_name, state=DependencyState.ABSENT),
                dep("index", schema, self.table, self.new_name),
            }
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        return frozenset({dep("table", schema, self.table)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.rename_index(ctx.schema, self.old_name, self.new_name)
        return (
            self._step(
                ddl,
                f"Rename index {self.old_name} to {self.new_name} on {self.table}",
                lock=LockMode.ACCESS_EXCLUSIVE,
                hazard=HazardLevel.LOCK_SENSITIVE,
                retry=True,
            ),
        )
