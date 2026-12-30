"""CHECK, EXCLUDE, and TEMPORAL constraint addition operations."""

from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from typing import ClassVar

from pgdorm.migrate._catalog import (
    CheckSnapshot,
    ConstraintPrecheckSpec,
    ExcludeSnapshot,
    MigrationHazard,
    MigrationStep,
    TemporalSnapshot,
)
from pgdorm.migrate._plan._op_base import (
    OpContext,
    OperationDependency,
    TableRef,
    _TableOp,
    check_ident_length,
    dep,
    extract_referenced_cols,
    resolve_table_ref,
    set_fields,
    validate_sql_fragment,
)
from pgdorm.migrate._plan._ops_con_coerce import _coerce_check, _coerce_exclude
from pgdorm.migrate.enums import DependencyState, HazardLevel, LockMode
from pgdorm.model import Check, Exclude
from pgdorm.query._internal import CompiledDdl


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AddCheck(_TableOp):
    """Add a CHECK constraint (online two-phase NOT VALID + VALIDATE when enforced)."""

    op_kind: ClassVar[str] = "add_check"
    check: CheckSnapshot
    name: str | None = field(default=None, metadata={"omit_default": True})

    def __init__(
        self, *, table: TableRef, check: CheckSnapshot | Check, name: str | None = None
    ) -> None:
        tbl = resolve_table_ref(table)
        set_fields(self, table=tbl, check=_coerce_check(tbl, check, name), name=None)

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        return check_ident_length(self.check.name, table=self.table)

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset({dep("constraint", ctx.schema, ctx.table, self.check.name)})

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        ref_cols = extract_referenced_cols(self.check.expr_sql, ctx.known_cols())
        return frozenset(
            {
                dep("table", ctx.schema, ctx.table),
                dep("constraint", ctx.schema, ctx.table, self.check.name, DependencyState.ABSENT),
                *(dep("col", ctx.schema, ctx.table, c) for c in ref_cols),
                *(dep("col_type", ctx.schema, ctx.table, c) for c in ref_cols),
            }
        )

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        validate_sql_fragment(self.check.expr_sql, label="CHECK")
        two_phase = ctx.online and not ctx.is_new_table and self.check.enforced
        add_ddl = CompiledDdl.add_check(
            ctx.schema,
            ctx.table,
            self.check.name,
            self.check.expr_sql,
            not_valid=two_phase,
            enforced=self.check.enforced,
        )
        add_step = ctx.step(
            add_ddl,
            f"Add check constraint {self.check.name} on {ctx.table}",
            lock_mode=LockMode.SHARE_ROW_EXCLUSIVE,
            hazard_level=HazardLevel.LOCK_SENSITIVE if two_phase else HazardLevel.SAFE,
            retry_on_lock_timeout=two_phase,
        )
        if two_phase:
            spec = ConstraintPrecheckSpec(
                kind="check",
                schema=ctx.schema,
                table=ctx.table,
                constraint_name=self.check.name,
                check_expr_sql=self.check.expr_sql,
            )
            yield replace(
                add_step,
                precheck=spec,
                adds_constraint=(ctx.schema, ctx.table, self.check.name),
            )
            yield replace(
                ctx.separate_step(
                    CompiledDdl.validate_constraint(ctx.schema, ctx.table, self.check.name),
                    f"Validate check constraint {self.check.name} on {ctx.table}",
                    op_kind="validate_constraint",
                ),
                cleanup_constraint=(ctx.schema, ctx.table, self.check.name),
            )
            return
        yield add_step


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AddExclude(_TableOp):
    """Add an EXCLUDE constraint."""

    op_kind: ClassVar[str] = "add_exclude"
    exclude: ExcludeSnapshot
    name: str | None = field(default=None, metadata={"omit_default": True})

    def __init__(
        self, *, table: TableRef, exclude: ExcludeSnapshot | Exclude, name: str | None = None
    ) -> None:
        tbl = resolve_table_ref(table)
        set_fields(self, table=tbl, exclude=_coerce_exclude(tbl, exclude, name), name=None)

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        return check_ident_length(self.exclude.name, table=self.table)

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset({dep("constraint", ctx.schema, ctx.table, self.exclude.name)})

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        cols = {c for c, _ in self.exclude.elements}
        if self.exclude.where_sql:
            cols.update(extract_referenced_cols(self.exclude.where_sql, ctx.known_cols()))
        return frozenset(
            {
                dep("extensions", "", ""),
                dep("table", ctx.schema, ctx.table),
                dep("constraint", ctx.schema, ctx.table, self.exclude.name, DependencyState.ABSENT),
                *(dep("col", ctx.schema, ctx.table, c) for c in cols),
                *(dep("col_type", ctx.schema, ctx.table, c) for c in cols),
            }
        )

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        if self.exclude.where_sql is not None:
            validate_sql_fragment(self.exclude.where_sql, label="EXCLUDE")
        using = (
            str(self.exclude.using.value)
            if hasattr(self.exclude.using, "value")
            else str(self.exclude.using)
        )
        ddl = CompiledDdl.add_exclude(
            ctx.schema,
            ctx.table,
            self.exclude.name,
            using,
            self.exclude.elements,
            where_sql=self.exclude.where_sql,
        )
        yield ctx.step(
            ddl,
            f"Add exclude constraint {self.exclude.name} on {ctx.table}",
            retry_on_lock_timeout=not ctx.is_new_table,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AddTemporalConstraint(_TableOp):
    """Add a PG 18+ WITHOUT OVERLAPS temporal PRIMARY KEY or UNIQUE constraint."""

    op_kind: ClassVar[str] = "add_temporal_constraint"
    temporal: TemporalSnapshot

    def __init__(self, *, table: TableRef, temporal: TemporalSnapshot) -> None:
        set_fields(self, table=resolve_table_ref(table), temporal=temporal)

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        return check_ident_length(self.temporal.name, table=self.table)

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        cols = ",".join((*self.temporal.columns, self.temporal.range_column))
        return frozenset({dep("unique", ctx.schema, ctx.table, cols)})

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        cols = (*self.temporal.columns, self.temporal.range_column)
        return frozenset(
            {
                dep("extensions", "", ""),
                dep("table", ctx.schema, ctx.table),
                dep(
                    "constraint",
                    ctx.schema,
                    ctx.table,
                    self.temporal.name,
                    DependencyState.ABSENT,
                ),
                *(dep("col", ctx.schema, ctx.table, c) for c in cols),
                *(dep("col_type", ctx.schema, ctx.table, c) for c in cols),
            }
        )

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        ddl = CompiledDdl.add_temporal_constraint(
            ctx.schema,
            ctx.table,
            self.temporal.name,
            (*self.temporal.columns, self.temporal.range_column),
            is_pk=self.temporal.is_primary_key,
        )
        yield ctx.step(
            ddl,
            f"Add temporal constraint {self.temporal.name} on {ctx.table}",
            retry_on_lock_timeout=not ctx.is_new_table,
        )
