"""Column alteration migration operations (type, expression, default, NOT NULL)."""

from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from typing import ClassVar

from pgdorm.migrate._catalog import ConstraintPrecheckSpec, MigrationHazard, MigrationStep
from pgdorm.migrate._plan._op_base import (
    ColRef,
    OpContext,
    OperationDependency,
    TableRef,
    _TableOp,
    check_ident_length,
    dep,
    extract_referenced_cols,
    is_safe_type_widening,
    resolve_col_ref,
    resolve_table_ref,
    set_fields,
    validate_sql_fragment,
)
from pgdorm.migrate._plan._ops_columns import _max_hazard
from pgdorm.migrate.enums import DependencyState, HazardLevel
from pgdorm.query._internal import CompiledDdl


@dataclass(frozen=True, kw_only=True, slots=True)
class _ColumnOp(_TableOp):
    """Base for single-column table alterations (`table` + `column`)."""

    column: str

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset(
            {dep("table", ctx.schema, ctx.table), dep("col", ctx.schema, ctx.table, self.column)}
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class SetNotNull(_ColumnOp):
    """Enforce NOT NULL on a column (PG 18+ two-phase NOT VALID + VALIDATE when online)."""

    op_kind: ClassVar[str] = "set_not_null"
    constraint_name: str | None = field(default=None, metadata={"omit_default": True})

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
        if self.constraint_name:
            return check_ident_length(self.constraint_name, table=self.table)
        return ()

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        if ctx.online and not ctx.is_new_table:
            cname = self.constraint_name or f"{ctx.table}_{self.column}_not_null"
            spec = ConstraintPrecheckSpec(
                kind="not_null",
                schema=ctx.schema,
                table=ctx.table,
                constraint_name=cname,
                columns=(self.column,),
            )
            yield replace(
                ctx.step(
                    CompiledDdl.set_not_null(
                        ctx.schema, ctx.table, self.column, constraint_name=cname, not_valid=True
                    ),
                    f"Add NOT NULL NOT VALID on {ctx.table}.{self.column}",
                    hazard_level=HazardLevel.LOCK_SENSITIVE,
                ),
                precheck=spec,
                adds_constraint=(ctx.schema, ctx.table, cname),
            )
            yield replace(
                ctx.separate_step(
                    CompiledDdl.validate_constraint(ctx.schema, ctx.table, cname),
                    f"Validate NOT NULL constraint {cname} on {ctx.table}",
                    op_kind="validate_constraint",
                ),
                cleanup_constraint=(ctx.schema, ctx.table, cname),
            )
            return
        yield ctx.step(
            CompiledDdl.set_not_null(ctx.schema, ctx.table, self.column, not_valid=False),
            f"Set NOT NULL on {ctx.table}.{self.column}",
            retry_on_lock_timeout=False,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class DropNotNull(_ColumnOp):
    """Remove NOT NULL constraint from a column."""

    op_kind: ClassVar[str] = "drop_not_null"

    def __init__(self, *, table: TableRef, column: ColRef) -> None:
        tbl = resolve_table_ref(table)
        set_fields(self, table=tbl, column=resolve_col_ref(column, table_ref=tbl))

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        yield ctx.step(
            CompiledDdl.drop_not_null(ctx.schema, ctx.table, self.column),
            f"Drop NOT NULL on {ctx.table}.{self.column}",
            hazard_level=HazardLevel.LOCK_SENSITIVE,
            retry_on_lock_timeout=not ctx.is_new_table,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class DropIdentity(_ColumnOp):
    """Remove `GENERATED ... AS IDENTITY` from a column."""

    op_kind: ClassVar[str] = "drop_identity"
    if_exists: bool = False

    def __init__(self, *, table: TableRef, column: ColRef, if_exists: bool = False) -> None:
        tbl = resolve_table_ref(table)
        set_fields(
            self,
            table=tbl,
            column=resolve_col_ref(column, table_ref=tbl),
            if_exists=if_exists,
        )

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        yield ctx.step(
            CompiledDdl.drop_identity(ctx.schema, ctx.table, self.column, if_exists=self.if_exists),
            f"Drop identity on {ctx.table}.{self.column}",
            hazard_level=HazardLevel.LOCK_SENSITIVE,
            retry_on_lock_timeout=not ctx.is_new_table,
            idempotent_if_exists=self.if_exists,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AlterColumnType(_ColumnOp):
    """Change a column's PostgreSQL data type."""

    op_kind: ClassVar[str] = "alter_column_type"
    new_type: str
    old_type: str | None = field(default=None, metadata={"omit_default": True})
    using_sql: str | None = field(default=None, metadata={"omit_default": True})

    def __init__(
        self,
        *,
        table: TableRef,
        column: ColRef,
        new_type: str,
        old_type: str | None = None,
        using_sql: str | None = None,
    ) -> None:
        tbl = resolve_table_ref(table)
        if using_sql is not None:
            validate_sql_fragment(using_sql, label="USING")
        set_fields(
            self,
            table=tbl,
            column=resolve_col_ref(column, table_ref=tbl),
            new_type=new_type,
            old_type=old_type,
            using_sql=using_sql,
        )

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        if is_new_table or is_safe_type_widening(self.old_type, self.new_type):
            return ()
        return (
            MigrationHazard(
                level=HazardLevel.DESTRUCTIVE,
                code="alter_column_type_rewrite",
                message=(
                    f"Altering '{self.table}.{self.column}' from '{self.old_type}' "
                    f"to '{self.new_type}' rewrites the table under ACCESS EXCLUSIVE lock"
                ),
                table=self.table,
                column=self.column,
            ),
        )

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset({dep("col_type", ctx.schema, ctx.table, self.column)})

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset(
            {
                dep("table", ctx.schema, ctx.table),
                dep("col_dep", ctx.schema, ctx.table, self.column, DependencyState.ABSENT),
                dep("default", ctx.schema, ctx.table, self.column, DependencyState.ABSENT),
                dep("gen_dep", ctx.schema, ctx.table, self.column, DependencyState.ABSENT),
            }
        )

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        ty_sql = self.new_type.upper() if self.new_type.lower() == "text" else self.new_type
        ddl = CompiledDdl.alter_column_type(
            ctx.schema, ctx.table, self.column, ty_sql, using_sql=self.using_sql
        )
        hz = _max_hazard(self.hazards(is_new_table=ctx.is_new_table), HazardLevel.LOCK_SENSITIVE)
        yield ctx.step(
            ddl,
            f"Alter column type {ctx.table}.{self.column} -> {self.new_type}",
            hazard_level=hz,
            retry_on_lock_timeout=not ctx.is_new_table,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AlterColumnExpression(_ColumnOp):
    """Alter the generation expression of a generated column (`SET EXPRESSION AS (...)`)."""

    op_kind: ClassVar[str] = "alter_column_expression"
    new_expr: str
    old_expr: str | None = field(default=None, metadata={"omit_default": True})
    stored: bool = False

    def __init__(
        self,
        *,
        table: TableRef,
        column: ColRef,
        new_expr: str,
        old_expr: str | None = None,
        stored: bool = False,
    ) -> None:
        tbl = resolve_table_ref(table)
        validate_sql_fragment(new_expr, label="GENERATED")
        set_fields(
            self,
            table=tbl,
            column=resolve_col_ref(column, table_ref=tbl),
            new_expr=new_expr,
            old_expr=old_expr,
            stored=stored,
        )

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        if is_new_table or not self.stored:
            return ()
        return (
            MigrationHazard(
                level=HazardLevel.BREAKING,
                code="stored_generated_column_rewrite",
                message=f"Altering STORED generated column '{self.column}' rewrites '{self.table}'",
                table=self.table,
                column=self.column,
            ),
        )

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        deps = {dep("table", ctx.schema, ctx.table)}
        for ref_col in extract_referenced_cols(self.new_expr, ctx.known_cols()):
            if ref_col != self.column:
                deps.add(dep("col", ctx.schema, ctx.table, ref_col))
                deps.add(dep("col_type", ctx.schema, ctx.table, ref_col))
        return frozenset(deps)

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        ddl = CompiledDdl.alter_column_expression(ctx.schema, ctx.table, self.column, self.new_expr)
        hz = _max_hazard(self.hazards(is_new_table=ctx.is_new_table), HazardLevel.SAFE)
        yield ctx.step(
            ddl,
            f"Alter generated expression on {ctx.table}.{self.column}",
            hazard_level=hz,
            retry_on_lock_timeout=not ctx.is_new_table,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class SetColumnDefault(_ColumnOp):
    """Set a column DEFAULT expression."""

    op_kind: ClassVar[str] = "set_column_default"
    default_sql: str

    def __init__(self, *, table: TableRef, column: ColRef, default_sql: str) -> None:
        tbl = resolve_table_ref(table)
        validate_sql_fragment(default_sql, label="DEFAULT")
        set_fields(
            self, table=tbl, column=resolve_col_ref(column, table_ref=tbl), default_sql=default_sql
        )

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset(
            {
                dep("table", ctx.schema, ctx.table),
                dep("col", ctx.schema, ctx.table, self.column),
                dep("col_type", ctx.schema, ctx.table, self.column),
            }
        )

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        yield ctx.step(
            CompiledDdl.set_column_default(ctx.schema, ctx.table, self.column, self.default_sql),
            f"Set default on {ctx.table}.{self.column}",
            retry_on_lock_timeout=not ctx.is_new_table,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class DropColumnDefault(_ColumnOp):
    """Drop a column DEFAULT expression."""

    op_kind: ClassVar[str] = "drop_column_default"

    def __init__(self, *, table: TableRef, column: ColRef) -> None:
        tbl = resolve_table_ref(table)
        set_fields(self, table=tbl, column=resolve_col_ref(column, table_ref=tbl))

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset(
            {dep("default", ctx.schema, ctx.table, self.column, DependencyState.ABSENT)}
        )

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        yield ctx.step(
            CompiledDdl.drop_column_default(ctx.schema, ctx.table, self.column),
            f"Drop default on {ctx.table}.{self.column}",
            retry_on_lock_timeout=not ctx.is_new_table,
        )
