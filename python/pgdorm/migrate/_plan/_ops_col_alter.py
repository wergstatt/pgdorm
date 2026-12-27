"""Column alteration migration operations (type, expression, default, NOT NULL)."""

from dataclasses import dataclass
from typing import ClassVar

from pgdorm.migrate._catalog import DdlAction, MigrationHazard, MigrationStep, SchemaSnapshot
from pgdorm.migrate._plan._op_base import (
    ColRef,
    OperationDependency,
    TableRef,
    check_ident_length,
    dep,
    extract_referenced_cols,
    is_safe_type_widening,
    known_cols_for,
    resolve_col_ref,
    resolve_op_target,
    resolve_table_ref,
    set_fields,
    validate_sql_fragment,
)
from pgdorm.migrate._plan._ops_columns import _max_hazard
from pgdorm.migrate.enums import DependencyState, HazardLevel, LockMode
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


def _col_step(
    op_kind: str,
    description: str,
    ddl: CompiledDdl,
    *,
    hazard_level: HazardLevel,
    retry_on_lock_timeout: bool,
    target_table: str,
    target_schema: str,
) -> tuple[MigrationStep, ...]:
    return (
        MigrationStep(
            op_kind=op_kind,
            description=description,
            action=DdlAction(ddl=ddl),
            lock_mode=LockMode.ACCESS_EXCLUSIVE,
            hazard_level=hazard_level,
            transactional=True,
            retry_on_lock_timeout=retry_on_lock_timeout,
            target_table=target_table,
            target_schema=target_schema,
        ),
    )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AlterColumnType:
    """Change a column's PostgreSQL data type."""

    op_kind: ClassVar[str] = "alter_column_type"
    table: str
    column: str
    new_type: str
    old_type: str | None = None
    using_sql: str | None = None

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

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(self.table, default_schema, current=current)
        return frozenset({dep("col_type", sch, bare, self.column)})

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        sch, bare = resolve_op_target(self.table, default_schema)
        return frozenset(
            {
                dep("table", sch, bare),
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
        del online
        sch, bare = resolve_op_target(self.table, default_schema, current=current, target=target)
        ty_sql = self.new_type.upper() if self.new_type.lower() == "text" else self.new_type
        ddl = CompiledDdl.alter_column_type(
            sch, bare, self.column, ty_sql, using_sql=self.using_sql
        )
        hz = _max_hazard(self.hazards(is_new_table=is_new_table), HazardLevel.LOCK_SENSITIVE)
        return _col_step(
            self.op_kind,
            f"Alter column type {bare}.{self.column} -> {self.new_type}",
            ddl,
            hazard_level=hz,
            retry_on_lock_timeout=not is_new_table,
            target_table=self.table,
            target_schema=sch,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AlterColumnExpression:
    """Alter the generation expression of a generated column (`SET EXPRESSION AS (...)`)."""

    op_kind: ClassVar[str] = "alter_column_expression"
    table: str
    column: str
    new_expr: str
    old_expr: str | None = None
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

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del default_schema, current
        return frozenset()

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(self.table, default_schema)
        deps = {dep("table", sch, bare)}
        kcols = known_cols_for(known_cols_by_table, sch, bare)
        for ref_col in extract_referenced_cols(self.new_expr, kcols):
            if ref_col != self.column:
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
        ddl = CompiledDdl.alter_column_expression(sch, bare, self.column, self.new_expr)
        hz = _max_hazard(self.hazards(is_new_table=is_new_table), HazardLevel.SAFE)
        return _col_step(
            self.op_kind,
            f"Alter generated expression on {bare}.{self.column}",
            ddl,
            hazard_level=hz,
            retry_on_lock_timeout=not is_new_table,
            target_table=self.table,
            target_schema=sch,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class SetColumnDefault:
    """Set a column DEFAULT expression."""

    op_kind: ClassVar[str] = "set_column_default"
    table: str
    column: str
    default_sql: str

    def __init__(self, *, table: TableRef, column: ColRef, default_sql: str) -> None:
        tbl = resolve_table_ref(table)
        validate_sql_fragment(default_sql, label="DEFAULT")
        set_fields(
            self, table=tbl, column=resolve_col_ref(column, table_ref=tbl), default_sql=default_sql
        )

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
        ddl = CompiledDdl.set_column_default(sch, bare, self.column, self.default_sql)
        return _col_step(
            self.op_kind,
            f"Set default on {bare}.{self.column}",
            ddl,
            hazard_level=HazardLevel.SAFE,
            retry_on_lock_timeout=not is_new_table,
            target_table=self.table,
            target_schema=sch,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class DropColumnDefault:
    """Drop a column DEFAULT expression."""

    op_kind: ClassVar[str] = "drop_column_default"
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
        sch, bare = resolve_op_target(self.table, default_schema, current=current)
        return frozenset({dep("default", sch, bare, self.column, DependencyState.ABSENT)})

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
        ddl = CompiledDdl.drop_column_default(sch, bare, self.column)
        return _col_step(
            self.op_kind,
            f"Drop default on {bare}.{self.column}",
            ddl,
            hazard_level=HazardLevel.SAFE,
            retry_on_lock_timeout=not is_new_table,
            target_table=self.table,
            target_schema=sch,
        )


__all__ = [
    "AlterColumnExpression",
    "AlterColumnType",
    "DropColumnDefault",
    "DropNotNull",
    "SetColumnDefault",
    "SetNotNull",
]
