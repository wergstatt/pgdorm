"""Column-level migration operations (add, drop, rename, alter type/expr/default/not-null)."""

from dataclasses import dataclass
from typing import ClassVar

from pgdorm.migrate._catalog import (
    ColumnSnapshot,
    DdlAction,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
)
from pgdorm.migrate._plan._op_base import (
    ColRef,
    OperationDependency,
    TableRef,
    check_ident_length,
    dep,
    extract_referenced_cols,
    is_volatile_default,
    known_cols_for,
    lookup_table_snapshot,
    non_ident_hazards,
    resolve_col_ref,
    resolve_op_target,
    resolve_table_ref,
)
from pgdorm.migrate._plan._table_sql import _format_col_sql
from pgdorm.migrate.enums import DependencyState, HazardLevel, LockMode
from pgdorm.query._internal import CompiledDdl


def _max_hazard(hazards: tuple[MigrationHazard, ...], default: HazardLevel) -> HazardLevel:
    non_id = non_ident_hazards(hazards)
    return max((h.level for h in non_id), default=default)


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AddColumn:
    """Add a column to an existing table."""

    op_kind: ClassVar[str] = "add_column"
    table: str
    column: ColumnSnapshot

    def __init__(self, *, table: TableRef, column: ColumnSnapshot) -> None:
        object.__setattr__(self, "table", resolve_table_ref(table))
        object.__setattr__(self, "column", column)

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

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(self.table, default_schema, current=current)
        return frozenset({dep("col", sch, bare, self.column.name)})

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(self.table, default_schema)
        deps = {
            dep("table", sch, bare),
            dep("col", sch, bare, self.column.name, DependencyState.ABSENT),
        }
        if self.column.generated_expr:
            kcols = known_cols_for(known_cols_by_table, sch, bare)
            for ref_col in extract_referenced_cols(self.column.generated_expr, kcols):
                if ref_col != self.column.name:
                    deps.add(dep("col", sch, bare, ref_col))
                    deps.add(dep("col_type", sch, bare, ref_col))
        return frozenset(deps)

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
        ddl = CompiledDdl.add_column(sch, bare, _format_col_sql(self.column))
        hz = _max_hazard(self.hazards(is_new_table=is_new_table), HazardLevel.SAFE)
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Add column {bare}.{self.column.name}",
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.ACCESS_EXCLUSIVE,
                hazard_level=hz,
                transactional=True,
                retry_on_lock_timeout=not is_new_table,
                target_table=self.table,
                target_schema=sch,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class DropColumn:
    """Drop an existing column (`ALTER TABLE ... DROP COLUMN IF EXISTS`)."""

    op_kind: ClassVar[str] = "drop_column"
    table: str
    column: str

    def __init__(self, *, table: TableRef, column: ColRef) -> None:
        tbl = resolve_table_ref(table)
        object.__setattr__(self, "table", tbl)
        object.__setattr__(self, "column", resolve_col_ref(column, table_ref=tbl))

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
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

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(self.table, default_schema, current=current)
        deps = {dep("col", sch, bare, self.column, DependencyState.ABSENT)}
        tbl = lookup_table_snapshot(current, sch, bare)
        col_snap = tbl.column_map().get(self.column) if tbl is not None else None
        if tbl is not None and col_snap is not None and col_snap.generated_expr:
            known = {c.name for c in tbl.columns}
            for ref_col in extract_referenced_cols(col_snap.generated_expr, known):
                if ref_col != self.column:
                    deps.add(dep("gen_dep", sch, bare, ref_col, DependencyState.ABSENT))
        return frozenset(deps)

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        sch, bare = resolve_op_target(self.table, default_schema)
        return frozenset(
            {
                dep("table", sch, bare),
                dep("col_dep", sch, bare, self.column, DependencyState.ABSENT),
                dep("gen_dep", sch, bare, self.column, DependencyState.ABSENT),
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
        ddl = CompiledDdl.drop_column(sch, bare, self.column, if_exists=True)
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Drop column {bare}.{self.column}",
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.ACCESS_EXCLUSIVE,
                hazard_level=HazardLevel.DESTRUCTIVE,
                transactional=True,
                retry_on_lock_timeout=True,
                idempotent_if_exists=True,
                target_table=self.table,
                target_schema=sch,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RenameColumn:
    """Rename a column (`ALTER TABLE ... RENAME COLUMN ... TO ...`)."""

    op_kind: ClassVar[str] = "rename_column"
    table: str
    old_name: str
    new_name: str
    schema: str | None = None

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
        object.__setattr__(self, "table", tbl)
        object.__setattr__(self, "old_name", resolve_col_ref(old_name, table_ref=tbl))
        object.__setattr__(self, "new_name", clean)
        object.__setattr__(self, "schema", schema)

    @property
    def target_table(self) -> str:
        if self.schema and "." not in self.table:
            return f"{self.schema}.{self.table}"
        return self.table

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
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

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(
            self.table, default_schema, explicit_schema=self.schema, current=current
        )
        return frozenset({dep("col", sch, bare, self.new_name)})

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        sch, bare = resolve_op_target(self.table, default_schema, explicit_schema=self.schema)
        return frozenset({dep("table", sch, bare), dep("col", sch, bare, self.old_name)})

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
        ddl = CompiledDdl.rename_column(sch, bare, self.old_name, self.new_name)
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Rename column {bare}.{self.old_name} to {self.new_name}",
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.ACCESS_EXCLUSIVE,
                hazard_level=HazardLevel.BREAKING,
                transactional=True,
                retry_on_lock_timeout=True,
                target_table=self.table,
                target_schema=sch,
            ),
        )
