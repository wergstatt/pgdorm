"""Constraint drop, rename, validation, and enforcement toggle migration operations."""

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import ClassVar

from pgdorm.migrate._catalog import MigrationHazard, MigrationStep, TableSnapshot
from pgdorm.migrate._plan._op_base import (
    OpContext,
    OperationDependency,
    TableRef,
    _TableOp,
    check_ident_length,
    dep,
    extract_referenced_cols,
    lookup_table_snapshot,
    resolve_table_ref,
    set_fields,
)
from pgdorm.migrate.enums import ConstraintKind, DependencyState, HazardLevel
from pgdorm.query._internal import CompiledDdl

_CONSTRAINT_KIND_LABEL: dict[ConstraintKind, str] = {
    ConstraintKind.FK: "FOREIGN KEY",
    ConstraintKind.PK: "PRIMARY KEY",
    ConstraintKind.UNIQUE: "UNIQUE",
    ConstraintKind.CHECK: "CHECK",
    ConstraintKind.TEMPORAL: "TEMPORAL",
    ConstraintKind.EXCLUDE: "EXCLUDE",
    ConstraintKind.UNKNOWN: "",
}


def _dropped_exclude_cols(tbl: TableSnapshot, name: str, known: set[str]) -> set[str]:
    cols: set[str] = set()
    for ex in tbl.excludes:
        if ex.name != name:
            continue
        cols.update(c for c, _ in ex.elements)
        if ex.where_sql:
            cols.update(extract_referenced_cols(ex.where_sql, known))
    return cols


def _dropped_constraint_cols(
    tbl: TableSnapshot | None,
    name: str,
    default_schema: str,
) -> tuple[set[str], set[tuple[str, str]]]:
    if tbl is None:
        return set(), set()
    known = {c.name for c in tbl.columns}
    fk_matches = [fk for fk in tbl.foreign_keys if fk.name == name]
    fk_refs = {(fk.ref_schema or default_schema, fk.ref_table) for fk in fk_matches}
    cols: set[str] = {c for fk in fk_matches for c in fk.columns}
    cols.update(c for uq in tbl.unique_constraints if uq.name == name for c in uq.columns)
    cols.update(
        c
        for ck in tbl.checks
        if ck.name == name
        for c in extract_referenced_cols(ck.expr_sql, known)
    )
    cols.update(
        c
        for tc in tbl.temporal_constraints
        if tc.name == name
        for c in (*tc.columns, tc.range_column)
    )
    cols.update(_dropped_exclude_cols(tbl, name, known))
    return cols, fk_refs


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class DropConstraint(_TableOp):
    """Drop a table constraint (`ALTER TABLE ... DROP CONSTRAINT IF EXISTS`)."""

    op_kind: ClassVar[str] = "drop_constraint"
    name: str
    schema: str | None = field(default=None, metadata={"omit_default": True})
    constraint_kind: ConstraintKind = ConstraintKind.UNKNOWN

    def __init__(
        self,
        *,
        table: TableRef,
        name: str,
        schema: str | None = None,
        constraint_kind: ConstraintKind = ConstraintKind.UNKNOWN,
    ) -> None:
        if not isinstance(constraint_kind, ConstraintKind):
            msg = (
                "DropConstraint.constraint_kind must be a ConstraintKind, "
                f"got {type(constraint_kind).__name__}"
            )
            raise TypeError(msg)
        set_fields(
            self,
            table=resolve_table_ref(table),
            name=name,
            schema=schema,
            constraint_kind=constraint_kind,
        )

    def _explicit_schema(self) -> str | None:
        return self.schema

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        label = _CONSTRAINT_KIND_LABEL.get(self.constraint_kind, "")
        kind_part = f"{label} constraint" if label else "constraint"
        return (
            MigrationHazard(
                level=HazardLevel.BREAKING,
                code="drop_constraint",
                message=f"Dropping {kind_part} '{self.name}' on '{self.table}' weakens invariants",
                table=self.table,
            ),
        )

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        deps = {dep("constraint", ctx.schema, ctx.table, self.name, DependencyState.ABSENT)}
        tbl = lookup_table_snapshot(ctx.current, ctx.schema, ctx.table)
        if self.constraint_kind is ConstraintKind.PK or (
            tbl is not None and tbl.primary_key_name == self.name
        ):
            deps.add(dep("pk", ctx.schema, ctx.table, state=DependencyState.ABSENT))
        cols, fk_refs = _dropped_constraint_cols(tbl, self.name, ctx.default_schema)
        for col_name in cols:
            deps.add(dep("col_dep", ctx.schema, ctx.table, col_name, DependencyState.ABSENT))
        for ref_sch, ref_tbl in fk_refs:
            deps.add(dep("incoming_fk", ref_sch, ref_tbl, state=DependencyState.ABSENT))
        return frozenset(deps)

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        if self.constraint_kind in (
            ConstraintKind.PK,
            ConstraintKind.UNIQUE,
            ConstraintKind.TEMPORAL,
        ):
            return frozenset(
                {dep("incoming_fk", ctx.schema, ctx.table, state=DependencyState.ABSENT)}
            )
        return frozenset()

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        yield ctx.step(
            CompiledDdl.drop_constraint(ctx.schema, ctx.table, self.name, if_exists=True),
            f"Drop constraint {self.name} on {ctx.table}",
            hazard_level=HazardLevel.BREAKING,
            idempotent_if_exists=True,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RenameConstraint(_TableOp):
    """Rename an existing constraint (`ALTER TABLE ... RENAME CONSTRAINT ... TO ...`)."""

    op_kind: ClassVar[str] = "rename_constraint"
    old_name: str
    new_name: str

    def __init__(self, *, table: TableRef, old_name: str, new_name: str) -> None:
        set_fields(self, table=resolve_table_ref(table), old_name=old_name, new_name=new_name)

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        return check_ident_length(self.new_name, table=self.table)

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset(
            {
                dep("constraint", ctx.schema, ctx.table, self.old_name, DependencyState.ABSENT),
                dep("constraint", ctx.schema, ctx.table, self.new_name),
            }
        )

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        yield ctx.step(
            CompiledDdl.rename_constraint(ctx.schema, ctx.table, self.old_name, self.new_name),
            f"Rename constraint {self.old_name} to {self.new_name} on {ctx.table}",
            hazard_level=HazardLevel.LOCK_SENSITIVE,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class ValidateConstraint(_TableOp):
    """Validate an existing `NOT VALID` constraint under `SHARE UPDATE EXCLUSIVE` lock."""

    op_kind: ClassVar[str] = "validate_constraint"
    name: str

    def __init__(self, *, table: TableRef, name: str) -> None:
        set_fields(self, table=resolve_table_ref(table), name=name)

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset(
            {
                dep("table", ctx.schema, ctx.table),
                dep("constraint", ctx.schema, ctx.table, self.name),
            }
        )

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        yield ctx.separate_step(
            CompiledDdl.validate_constraint(ctx.schema, ctx.table, self.name),
            f"Validate constraint {self.name} on {ctx.table}",
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AlterConstraintEnforced(_TableOp):
    """Toggle PG 18+ `ENFORCED` / `NOT ENFORCED` on an existing CHECK or FK constraint."""

    op_kind: ClassVar[str] = "alter_constraint_enforced"
    name: str
    enforced: bool

    def __init__(self, *, table: TableRef, name: str, enforced: bool) -> None:
        set_fields(self, table=resolve_table_ref(table), name=name, enforced=enforced)

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        if is_new_table or self.enforced:
            return ()
        return (
            MigrationHazard(
                level=HazardLevel.BREAKING,
                code="disable_constraint_enforcement",
                message=f"Marking constraint '{self.name}' NOT ENFORCED disables enforcement",
                table=self.table,
            ),
        )

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset(
            {
                dep("table", ctx.schema, ctx.table),
                dep("constraint", ctx.schema, ctx.table, self.name),
            }
        )

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        clause = "ENFORCED" if self.enforced else "NOT ENFORCED"
        ddl = CompiledDdl.alter_constraint_enforced(
            ctx.schema, ctx.table, self.name, enforced=self.enforced
        )
        hz = HazardLevel.LOCK_SENSITIVE if self.enforced else HazardLevel.BREAKING
        yield ctx.step(
            ddl,
            f"Alter constraint {self.name} {clause} on {ctx.table}",
            hazard_level=HazardLevel.SAFE if ctx.is_new_table else hz,
            retry_on_lock_timeout=not ctx.is_new_table,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AlterConstraintDeferrable(_TableOp):
    """Alter `[NOT] DEFERRABLE [INITIALLY DEFERRED|IMMEDIATE]` on an existing FK without re-scan."""

    op_kind: ClassVar[str] = "alter_constraint_deferrable"
    name: str
    deferrable: bool
    initially_deferred: bool = False

    def __init__(
        self,
        *,
        table: TableRef,
        name: str,
        deferrable: bool,
        initially_deferred: bool = False,
    ) -> None:
        if not deferrable and initially_deferred:
            raise ValueError("initially_deferred=True requires deferrable=True")
        set_fields(
            self,
            table=resolve_table_ref(table),
            name=name,
            deferrable=deferrable,
            initially_deferred=initially_deferred,
        )

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset(
            {
                dep("table", ctx.schema, ctx.table),
                dep("constraint", ctx.schema, ctx.table, self.name),
            }
        )

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        if self.deferrable:
            clause = (
                "DEFERRABLE INITIALLY DEFERRED"
                if self.initially_deferred
                else "DEFERRABLE INITIALLY IMMEDIATE"
            )
        else:
            clause = "NOT DEFERRABLE"
        ddl = CompiledDdl.alter_constraint_deferrable(
            ctx.schema,
            ctx.table,
            self.name,
            deferrable=self.deferrable,
            initially_deferred=self.initially_deferred,
        )
        yield ctx.step(
            ddl,
            f"Alter constraint {self.name} {clause} on {ctx.table}",
            hazard_level=HazardLevel.SAFE,
            retry_on_lock_timeout=not ctx.is_new_table,
        )
