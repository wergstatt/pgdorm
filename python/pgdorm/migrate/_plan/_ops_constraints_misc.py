"""Constraint drop, rename, validation, and enforcement toggle migration operations."""

from dataclasses import dataclass
from typing import ClassVar

from pgdorm.migrate._catalog import (
    DdlAction,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    TableSnapshot,
)
from pgdorm.migrate._plan._op_base import (
    OperationDependency,
    TableRef,
    check_ident_length,
    dep,
    extract_referenced_cols,
    lookup_table_snapshot,
    resolve_op_target,
    resolve_table_ref,
)
from pgdorm.migrate.enums import ConstraintKind, DependencyState, HazardLevel, LockMode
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
class DropConstraint:
    """Drop a table constraint (`ALTER TABLE ... DROP CONSTRAINT IF EXISTS`)."""

    op_kind: ClassVar[str] = "drop_constraint"
    table: str
    name: str
    schema: str | None = None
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
        object.__setattr__(self, "table", resolve_table_ref(table))
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "schema", schema)
        object.__setattr__(self, "constraint_kind", constraint_kind)

    @property
    def target_table(self) -> str:
        if self.schema and "." not in self.table:
            return f"{self.schema}.{self.table}"
        return self.table

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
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

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(
            self.table, default_schema, explicit_schema=self.schema, current=current
        )
        deps = {dep("constraint", sch, bare, self.name, DependencyState.ABSENT)}
        tbl = lookup_table_snapshot(current, sch, bare)
        if self.constraint_kind is ConstraintKind.PK or (
            tbl is not None and tbl.primary_key_name == self.name
        ):
            deps.add(dep("pk", sch, bare, state=DependencyState.ABSENT))
        cols, fk_refs = _dropped_constraint_cols(tbl, self.name, default_schema)
        for col_name in cols:
            deps.add(dep("col_dep", sch, bare, col_name, DependencyState.ABSENT))
        for ref_sch, ref_tbl in fk_refs:
            deps.add(dep("incoming_fk", ref_sch, ref_tbl, state=DependencyState.ABSENT))
        return frozenset(deps)

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        sch, bare = resolve_op_target(self.table, default_schema, explicit_schema=self.schema)
        if self.constraint_kind in (
            ConstraintKind.PK,
            ConstraintKind.UNIQUE,
            ConstraintKind.TEMPORAL,
        ):
            return frozenset({dep("incoming_fk", sch, bare, state=DependencyState.ABSENT)})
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
        del online, is_new_table
        sch, bare = resolve_op_target(
            self.table, default_schema, explicit_schema=self.schema, current=current, target=target
        )
        ddl = CompiledDdl.drop_constraint(sch, bare, self.name, if_exists=True)
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Drop constraint {self.name} on {bare}",
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.ACCESS_EXCLUSIVE,
                hazard_level=HazardLevel.BREAKING,
                transactional=True,
                retry_on_lock_timeout=True,
                idempotent_if_exists=True,
                target_table=self.table,
                target_schema=sch,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RenameConstraint:
    """Rename an existing constraint (`ALTER TABLE ... RENAME CONSTRAINT ... TO ...`)."""

    op_kind: ClassVar[str] = "rename_constraint"
    table: str
    old_name: str
    new_name: str

    def __init__(self, *, table: TableRef, old_name: str, new_name: str) -> None:
        object.__setattr__(self, "table", resolve_table_ref(table))
        object.__setattr__(self, "old_name", old_name)
        object.__setattr__(self, "new_name", new_name)

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return check_ident_length(self.new_name, table=self.table)

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(self.table, default_schema, current=current)
        return frozenset(
            {
                dep("constraint", sch, bare, self.old_name, DependencyState.ABSENT),
                dep("constraint", sch, bare, self.new_name),
            }
        )

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        sch, bare = resolve_op_target(self.table, default_schema)
        return frozenset({dep("table", sch, bare)})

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
        ddl = CompiledDdl.rename_constraint(sch, bare, self.old_name, self.new_name)
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Rename constraint {self.old_name} to {self.new_name} on {bare}",
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.ACCESS_EXCLUSIVE,
                hazard_level=HazardLevel.LOCK_SENSITIVE,
                transactional=True,
                retry_on_lock_timeout=True,
                target_table=self.table,
                target_schema=sch,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class ValidateConstraint:
    """Validate an existing `NOT VALID` constraint under `SHARE UPDATE EXCLUSIVE` lock."""

    op_kind: ClassVar[str] = "validate_constraint"
    table: str
    name: str

    def __init__(self, *, table: TableRef, name: str) -> None:
        object.__setattr__(self, "table", resolve_table_ref(table))
        object.__setattr__(self, "name", name)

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
        return frozenset(
            {
                dep("table", sch, bare),
                dep("constraint", sch, bare, self.name),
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
        ddl = CompiledDdl.validate_constraint(sch, bare, self.name)
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Validate constraint {self.name} on {bare}",
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.SHARE_UPDATE_EXCLUSIVE,
                hazard_level=HazardLevel.SAFE,
                transactional=True,
                separate_tx=True,
                retry_on_lock_timeout=False,
                target_table=self.table,
                target_schema=sch,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AlterConstraintEnforced:
    """Toggle PG 18+ `ENFORCED` / `NOT ENFORCED` on an existing CHECK or FK constraint."""

    op_kind: ClassVar[str] = "alter_constraint_enforced"
    table: str
    name: str
    enforced: bool

    def __init__(self, *, table: TableRef, name: str, enforced: bool) -> None:
        object.__setattr__(self, "table", resolve_table_ref(table))
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "enforced", enforced)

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
        return frozenset({dep("table", sch, bare), dep("constraint", sch, bare, self.name)})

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
        clause = "ENFORCED" if self.enforced else "NOT ENFORCED"
        ddl = CompiledDdl.alter_constraint_enforced(sch, bare, self.name, enforced=self.enforced)
        hz = HazardLevel.LOCK_SENSITIVE if self.enforced else HazardLevel.BREAKING
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Alter constraint {self.name} {clause} on {bare}",
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.ACCESS_EXCLUSIVE,
                hazard_level=HazardLevel.SAFE if is_new_table else hz,
                transactional=True,
                retry_on_lock_timeout=not is_new_table,
                target_table=self.table,
                target_schema=sch,
            ),
        )
