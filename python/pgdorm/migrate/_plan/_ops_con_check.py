"""CHECK, EXCLUDE, and TEMPORAL constraint addition operations."""

from dataclasses import dataclass
from typing import ClassVar

from pgdorm.migrate._catalog import (
    CheckSnapshot,
    DdlAction,
    ExcludeSnapshot,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    TemporalSnapshot,
)
from pgdorm.migrate._plan._op_base import (
    OperationDependency,
    TableRef,
    check_ident_length,
    dep,
    extract_referenced_cols,
    known_cols_for,
    resolve_op_target,
    resolve_table_ref,
    validate_sql_fragment,
)
from pgdorm.migrate._plan._ops_constraints import _coerce_check, _coerce_exclude
from pgdorm.migrate.enums import DependencyState, HazardLevel, LockMode
from pgdorm.model import Check, Exclude
from pgdorm.query._internal import CompiledDdl


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AddCheck:
    """Add a CHECK constraint (online two-phase NOT VALID + VALIDATE when enforced)."""

    op_kind: ClassVar[str] = "add_check"
    table: str
    check: CheckSnapshot
    name: str | None = None

    def __init__(
        self, *, table: TableRef, check: CheckSnapshot | Check, name: str | None = None
    ) -> None:
        tbl = resolve_table_ref(table)
        object.__setattr__(self, "table", tbl)
        object.__setattr__(self, "check", _coerce_check(tbl, check, name))
        object.__setattr__(self, "name", None)

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return check_ident_length(self.check.name, table=self.table)

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(self.table, default_schema, current=current)
        return frozenset({dep("constraint", sch, bare, self.check.name)})

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(self.table, default_schema)
        kcols = known_cols_for(known_cols_by_table, sch, bare)
        ref_cols = extract_referenced_cols(self.check.expr_sql, kcols)
        return frozenset(
            {
                dep("table", sch, bare),
                dep("constraint", sch, bare, self.check.name, DependencyState.ABSENT),
                *(dep("col", sch, bare, c) for c in ref_cols),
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
        validate_sql_fragment(self.check.expr_sql, label="CHECK")
        sch, bare = resolve_op_target(self.table, default_schema, current=current, target=target)
        two_phase = online and not is_new_table and self.check.enforced
        add_ddl = CompiledDdl.add_check(
            sch,
            bare,
            self.check.name,
            self.check.expr_sql,
            not_valid=two_phase,
            enforced=self.check.enforced,
        )
        add_step = MigrationStep(
            op_kind=self.op_kind,
            description=f"Add check constraint {self.check.name} on {bare}",
            action=DdlAction(ddl=add_ddl),
            lock_mode=LockMode.SHARE_ROW_EXCLUSIVE,
            hazard_level=HazardLevel.LOCK_SENSITIVE if two_phase else HazardLevel.SAFE,
            transactional=True,
            retry_on_lock_timeout=two_phase,
            target_table=self.table,
            target_schema=sch,
        )
        if not two_phase:
            return (add_step,)
        val_ddl = CompiledDdl.validate_constraint(sch, bare, self.check.name)
        return (
            add_step,
            MigrationStep(
                op_kind="validate_constraint",
                description=f"Validate check constraint {self.check.name} on {bare}",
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


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AddExclude:
    """Add an EXCLUDE constraint."""

    op_kind: ClassVar[str] = "add_exclude"
    table: str
    exclude: ExcludeSnapshot
    name: str | None = None

    def __init__(
        self, *, table: TableRef, exclude: ExcludeSnapshot | Exclude, name: str | None = None
    ) -> None:
        tbl = resolve_table_ref(table)
        object.__setattr__(self, "table", tbl)
        object.__setattr__(self, "exclude", _coerce_exclude(tbl, exclude, name))
        object.__setattr__(self, "name", None)

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return check_ident_length(self.exclude.name, table=self.table)

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(self.table, default_schema, current=current)
        return frozenset({dep("constraint", sch, bare, self.exclude.name)})

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(self.table, default_schema)
        kcols = known_cols_for(known_cols_by_table, sch, bare)
        cols = {c for c, _ in self.exclude.elements}
        if self.exclude.where_sql:
            cols.update(extract_referenced_cols(self.exclude.where_sql, kcols))
        return frozenset(
            {
                dep("extensions", "", ""),
                dep("table", sch, bare),
                dep("constraint", sch, bare, self.exclude.name, DependencyState.ABSENT),
                *(dep("col", sch, bare, c) for c in cols),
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
        del online
        if self.exclude.where_sql is not None:
            validate_sql_fragment(self.exclude.where_sql, label="EXCLUDE")
        sch, bare = resolve_op_target(self.table, default_schema, current=current, target=target)
        using = (
            str(self.exclude.using.value)
            if hasattr(self.exclude.using, "value")
            else str(self.exclude.using)
        )
        ddl = CompiledDdl.add_exclude(
            sch,
            bare,
            self.exclude.name,
            using,
            self.exclude.elements,
            where_sql=self.exclude.where_sql,
        )
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Add exclude constraint {self.exclude.name} on {bare}",
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.ACCESS_EXCLUSIVE,
                hazard_level=HazardLevel.SAFE,
                transactional=True,
                retry_on_lock_timeout=not is_new_table,
                target_table=self.table,
                target_schema=sch,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AddTemporalConstraint:
    """Add a PG 18+ WITHOUT OVERLAPS temporal PRIMARY KEY or UNIQUE constraint."""

    op_kind: ClassVar[str] = "add_temporal_constraint"
    table: str
    temporal: TemporalSnapshot

    def __init__(self, *, table: TableRef, temporal: TemporalSnapshot) -> None:
        object.__setattr__(self, "table", resolve_table_ref(table))
        object.__setattr__(self, "temporal", temporal)

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return check_ident_length(self.temporal.name, table=self.table)

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(self.table, default_schema, current=current)
        return frozenset(
            {
                dep(
                    "unique",
                    sch,
                    bare,
                    ",".join((*self.temporal.columns, self.temporal.range_column)),
                )
            }
        )

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        sch, bare = resolve_op_target(self.table, default_schema)
        cols = (*self.temporal.columns, self.temporal.range_column)
        return frozenset(
            {
                dep("extensions", "", ""),
                dep("table", sch, bare),
                dep("constraint", sch, bare, self.temporal.name, DependencyState.ABSENT),
                *(dep("col", sch, bare, c) for c in cols),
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
        del online
        sch, bare = resolve_op_target(self.table, default_schema, current=current, target=target)
        ddl = CompiledDdl.add_temporal_constraint(
            sch,
            bare,
            self.temporal.name,
            (*self.temporal.columns, self.temporal.range_column),
            is_pk=self.temporal.is_primary_key,
        )
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Add temporal constraint {self.temporal.name} on {bare}",
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.ACCESS_EXCLUSIVE,
                hazard_level=HazardLevel.SAFE,
                transactional=True,
                retry_on_lock_timeout=not is_new_table,
                target_table=self.table,
                target_schema=sch,
            ),
        )
