"""Column-level migration operations (add, drop, rename, alter type/expr/default/not-null)."""

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import ClassVar

from pgdorm.migrate._catalog import ColumnSnapshot, MigrationHazard, MigrationStep
from pgdorm.migrate._plan._op_base import (
    ColRef,
    OpContext,
    OperationDependency,
    TableRef,
    _TableOp,
    check_ident_length,
    dep,
    extract_referenced_cols,
    is_volatile_default,
    lookup_table_snapshot,
    non_ident_hazards,
    resolve_col_ref,
    resolve_table_ref,
    set_fields,
)
from pgdorm.migrate._plan._table_sql import _format_col_sql
from pgdorm.migrate.enums import DependencyState, HazardLevel
from pgdorm.query._internal import CompiledDdl


def _max_hazard(hazards: tuple[MigrationHazard, ...], default: HazardLevel) -> HazardLevel:
    non_id = non_ident_hazards(hazards)
    return max((h.level for h in non_id), default=default)


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AddColumn(_TableOp):
    """Add a column to an existing table."""

    op_kind: ClassVar[str] = "add_column"
    column: ColumnSnapshot

    def __init__(self, *, table: TableRef, column: ColumnSnapshot) -> None:
        set_fields(self, table=resolve_table_ref(table), column=column)

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        out: list[MigrationHazard] = list(check_ident_length(self.column.name, table=self.table))
        if is_new_table:
            return tuple(out)
        c = self.column
        if c.identity:
            out.append(
                MigrationHazard(
                    level=HazardLevel.BREAKING,
                    code="add_identity_column_rewrite",
                    message=f"Adding IDENTITY column '{c.name}' rewrites '{self.table}'",
                    table=self.table,
                    column=c.name,
                )
            )
        elif c.generated_expr is not None:
            if c.generated_stored:
                out.append(
                    MigrationHazard(
                        level=HazardLevel.BREAKING,
                        code="stored_generated_column_rewrite",
                        message=(
                            f"Adding STORED generated column '{c.name}' rewrites '{self.table}'"
                        ),
                        table=self.table,
                        column=c.name,
                    )
                )
        elif not c.nullable and c.default_sql is None:
            out.append(
                MigrationHazard(
                    level=HazardLevel.BREAKING,
                    code="add_not_null_without_default",
                    message=(
                        f"Adding NOT NULL column '{c.name}' without DEFAULT fails on "
                        f"non-empty '{self.table}'"
                    ),
                    table=self.table,
                    column=c.name,
                )
            )
        elif is_volatile_default(c.default_sql):
            out.append(
                MigrationHazard(
                    level=HazardLevel.BREAKING,
                    code="volatile_column_default_rewrite",
                    message=f"Volatile DEFAULT on '{c.name}' rewrites '{self.table}'",
                    table=self.table,
                    column=c.name,
                )
            )
        return tuple(out)

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset({dep("col", ctx.schema, ctx.table, self.column.name)})

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        deps = {
            dep("table", ctx.schema, ctx.table),
            dep("col", ctx.schema, ctx.table, self.column.name, DependencyState.ABSENT),
        }
        if self.column.generated_expr:
            for ref_col in extract_referenced_cols(self.column.generated_expr, ctx.known_cols()):
                if ref_col != self.column.name:
                    deps.add(dep("col", ctx.schema, ctx.table, ref_col))
                    deps.add(dep("col_type", ctx.schema, ctx.table, ref_col))
        return frozenset(deps)

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        ddl = CompiledDdl.add_column(ctx.schema, ctx.table, _format_col_sql(self.column))
        hz = _max_hazard(self.hazards(is_new_table=ctx.is_new_table), HazardLevel.SAFE)
        yield ctx.step(
            ddl,
            f"Add column {ctx.table}.{self.column.name}",
            hazard_level=hz,
            retry_on_lock_timeout=not ctx.is_new_table,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class DropColumn(_TableOp):
    """Drop an existing column (`ALTER TABLE ... DROP COLUMN IF EXISTS`)."""

    op_kind: ClassVar[str] = "drop_column"
    column: str

    def __init__(self, *, table: TableRef, column: ColRef) -> None:
        tbl = resolve_table_ref(table)
        set_fields(self, table=tbl, column=resolve_col_ref(column, table_ref=tbl))

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        return (
            MigrationHazard(
                level=HazardLevel.DESTRUCTIVE,
                code="drop_column",
                message=(
                    f"Dropping column '{self.column}' on '{self.table}' permanently deletes data"
                ),
                table=self.table,
                column=self.column,
            ),
        )

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        deps = {dep("col", ctx.schema, ctx.table, self.column, DependencyState.ABSENT)}
        tbl = lookup_table_snapshot(ctx.current, ctx.schema, ctx.table)
        col_snap = tbl.column_map().get(self.column) if tbl is not None else None
        if tbl is not None and col_snap is not None and col_snap.generated_expr:
            known = {c.name for c in tbl.columns}
            for ref_col in extract_referenced_cols(col_snap.generated_expr, known):
                if ref_col != self.column:
                    deps.add(dep("gen_dep", ctx.schema, ctx.table, ref_col, DependencyState.ABSENT))
        return frozenset(deps)

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset(
            {
                dep("table", ctx.schema, ctx.table),
                dep("col_dep", ctx.schema, ctx.table, self.column, DependencyState.ABSENT),
                dep("gen_dep", ctx.schema, ctx.table, self.column, DependencyState.ABSENT),
            }
        )

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        yield ctx.step(
            CompiledDdl.drop_column(ctx.schema, ctx.table, self.column, if_exists=True),
            f"Drop column {ctx.table}.{self.column}",
            hazard_level=HazardLevel.DESTRUCTIVE,
            idempotent_if_exists=True,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RenameColumn(_TableOp):
    """Rename a column (`ALTER TABLE ... RENAME COLUMN ... TO ...`)."""

    op_kind: ClassVar[str] = "rename_column"
    old_name: str
    new_name: str
    schema: str | None = field(default=None, metadata={"omit_default": True})

    def __init__(
        self,
        *,
        table: TableRef,
        old_name: ColRef,
        new_name: str,
        schema: str | None = None,
    ) -> None:
        tbl = resolve_table_ref(table)
        clean = new_name.strip()
        if not clean:
            raise ValueError("RenameColumn requires a non-empty `new_name`")
        set_fields(
            self,
            table=tbl,
            old_name=resolve_col_ref(old_name, table_ref=tbl),
            new_name=clean,
            schema=schema,
        )

    def _explicit_schema(self) -> str | None:
        return self.schema

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        return (
            *check_ident_length(self.new_name, table=self.table),
            MigrationHazard(
                level=HazardLevel.BREAKING,
                code="rename_column",
                message=f"Renaming column '{self.old_name}' to '{self.new_name}' on '{self.table}'",
                table=self.table,
                column=self.old_name,
            ),
        )

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset({dep("col", ctx.schema, ctx.table, self.new_name)})

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset(
            {dep("table", ctx.schema, ctx.table), dep("col", ctx.schema, ctx.table, self.old_name)}
        )

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        yield ctx.step(
            CompiledDdl.rename_column(ctx.schema, ctx.table, self.old_name, self.new_name),
            f"Rename column {ctx.table}.{self.old_name} to {self.new_name}",
            hazard_level=HazardLevel.BREAKING,
        )
