from collections.abc import Sequence
from typing import assert_never

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.migrate._catalog import (
    HazardLevel,
    LockMode,
    MigrationHazard,
    MigrationStep,
    PythonAction,
    SchemaSnapshot,
)
from pgdorm.migrate._plan._ddl_ops import (
    compile_add_check,
    compile_add_column,
    compile_add_foreign_key,
    compile_add_unique,
    compile_alter_column_type,
    compile_create_index,
    compile_create_table,
    compile_drop_index,
    compile_enable_rls,
    compile_set_not_null,
    compile_sync_type_table,
    ddl_step,
)
from pgdorm.migrate._plan._hazards import analyze_op_hazards
from pgdorm.migrate._plan._ops import (
    AddCheck,
    AddColumn,
    AddColumnIdentity,
    AddForeignKey,
    AddPrimaryKey,
    AddTemporalConstraint,
    AddUnique,
    AlterColumnExpression,
    AlterColumnType,
    AnalyzeTable,
    CreateIndex,
    CreatePolicy,
    CreateSchema,
    CreateTable,
    DropColumn,
    DropColumnDefault,
    DropColumnIdentity,
    DropConstraint,
    DropIndex,
    DropNotNull,
    DropSchema,
    DropTable,
    EnableRls,
    GrantSchema,
    MigrationOp,
    MigrationPlan,
    RenameColumn,
    RenameTable,
    RestartIdentity,
    RunPython,
    SetColumnDefault,
    SetNotNull,
    SyncTypeTable,
    ValidateConstraint,
    compute_checksum,
    op_target_table,
)


def compile_op_steps(
    op: MigrationOp,
    *,
    schema: str,
    online: bool,
    is_new_table: bool,
    op_hazards: tuple[MigrationHazard, ...],
) -> tuple[MigrationStep, ...]:
    """Pure exhaustive compiler turning one `MigrationOp` into sealed Rust DDL/query steps."""
    match op:
        case CreateSchema():
            return (
                ddl_step(
                    RustCompiledDdl.create_schema(op.schema, if_not_exists=op.if_not_exists),
                    description=f"Create schema {op.schema}",
                    op_kind=op.op_kind,
                    target_table=None,
                    lock_mode=LockMode.NONE,
                ),
            )

        case DropSchema():
            return (
                ddl_step(
                    RustCompiledDdl.drop_schema(
                        op.schema, if_exists=op.if_exists, cascade=op.cascade
                    ),
                    description=f"Drop schema {op.schema}",
                    op_kind=op.op_kind,
                    target_table=None,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.DESTRUCTIVE,
                    retry_on_lock_timeout=True,
                ),
            )

        case CreateTable():
            return compile_create_table(op, schema=schema)

        case DropTable():
            return (
                ddl_step(
                    RustCompiledDdl.drop_table(schema, op.table, cascade=op.cascade),
                    description=f"Drop table {op.table}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.DESTRUCTIVE,
                    retry_on_lock_timeout=True,
                ),
            )

        case RenameTable():
            return (
                ddl_step(
                    RustCompiledDdl.rename_table(schema, op.old_name, op.new_name),
                    description=f"Rename table {op.old_name} -> {op.new_name}",
                    op_kind=op.op_kind,
                    target_table=op.old_name,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.BREAKING,
                    retry_on_lock_timeout=True,
                ),
            )

        case AddColumn():
            return compile_add_column(
                op, schema=schema, is_new_table=is_new_table, op_hazards=op_hazards
            )

        case DropColumn():
            return (
                ddl_step(
                    RustCompiledDdl.drop_column(schema, op.table, op.column),
                    description=f"Drop column {op.table}.{op.column}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.DESTRUCTIVE,
                    retry_on_lock_timeout=True,
                ),
            )

        case RenameColumn():
            return (
                ddl_step(
                    RustCompiledDdl.rename_column(schema, op.table, op.old_name, op.new_name),
                    description=f"Rename column {op.table}.{op.old_name} -> {op.new_name}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.BREAKING,
                    retry_on_lock_timeout=True,
                ),
            )

        case AlterColumnType():
            return compile_alter_column_type(op, schema=schema)

        case AlterColumnExpression():
            return (
                ddl_step(
                    RustCompiledDdl.alter_column_expression(
                        schema, op.table, op.column, op.new_expr
                    ),
                    description=f"Alter generated expression on {op.table}.{op.column}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.BREAKING if op.stored else HazardLevel.SAFE,
                    retry_on_lock_timeout=True,
                ),
            )

        case AddColumnIdentity():
            return (
                ddl_step(
                    RustCompiledDdl.add_column_identity(schema, op.table, op.column),
                    description=f"Add identity on {op.table}.{op.column}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    retry_on_lock_timeout=True,
                ),
            )

        case DropColumnIdentity():
            return (
                ddl_step(
                    RustCompiledDdl.drop_column_identity(schema, op.table, op.column),
                    description=f"Drop identity on {op.table}.{op.column}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    retry_on_lock_timeout=True,
                ),
            )

        case AddTemporalConstraint():
            tc = op.temporal
            return (
                ddl_step(
                    RustCompiledDdl.add_temporal_constraint(
                        schema,
                        op.table,
                        tc.name,
                        list(tc.columns),
                        tc.range_column,
                        tc.is_primary_key,
                    ),
                    description=f"Add temporal constraint {tc.name} on {op.table}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    retry_on_lock_timeout=True,
                ),
            )

        case SetColumnDefault():
            return (
                ddl_step(
                    RustCompiledDdl.set_column_default(schema, op.table, op.column, op.default_sql),
                    description=f"Set default on {op.table}.{op.column}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    retry_on_lock_timeout=not is_new_table,
                ),
            )

        case DropColumnDefault():
            return (
                ddl_step(
                    RustCompiledDdl.drop_column_default(schema, op.table, op.column),
                    description=f"Drop default on {op.table}.{op.column}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    retry_on_lock_timeout=not is_new_table,
                ),
            )

        case SetNotNull():
            return compile_set_not_null(op, schema=schema, online=online, is_new_table=is_new_table)

        case DropNotNull():
            return (
                ddl_step(
                    RustCompiledDdl.drop_not_null(schema, op.table, op.column),
                    description=f"Drop NOT NULL on {op.table}.{op.column}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.LOCK_SENSITIVE,
                    retry_on_lock_timeout=True,
                ),
            )

        case AddForeignKey():
            return compile_add_foreign_key(
                op, schema=schema, online=online, is_new_table=is_new_table
            )

        case AddCheck():
            return compile_add_check(op, schema=schema, online=online, is_new_table=is_new_table)

        case AddUnique():
            return compile_add_unique(op, schema=schema, online=online, is_new_table=is_new_table)

        case AddPrimaryKey():
            return (
                ddl_step(
                    RustCompiledDdl.add_primary_key(schema, op.table, op.name, list(op.columns)),
                    description=f"Add PRIMARY KEY {op.name} on {op.table}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.LOCK_SENSITIVE,
                    retry_on_lock_timeout=not is_new_table,
                ),
            )

        case RestartIdentity():
            return (
                ddl_step(
                    RustCompiledDdl.restart_identity(schema, op.table, op.column, op.start_with),
                    description=f"Restart identity {op.table}.{op.column} at {op.start_with}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    retry_on_lock_timeout=not is_new_table,
                ),
            )

        case DropConstraint():
            return (
                ddl_step(
                    RustCompiledDdl.drop_constraint(schema, op.table, op.name),
                    description=f"Drop constraint {op.name} on {op.table}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.LOCK_SENSITIVE,
                    retry_on_lock_timeout=True,
                ),
            )

        case ValidateConstraint():
            return (
                ddl_step(
                    RustCompiledDdl.validate_constraint(schema, op.table, op.name),
                    description=f"Validate constraint {op.name} on {op.table}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    separate_tx=True,
                    lock_mode=LockMode.SHARE_UPDATE_EXCLUSIVE,
                ),
            )

        case CreateIndex():
            return compile_create_index(op, schema=schema, online=online, is_new_table=is_new_table)

        case DropIndex():
            return compile_drop_index(op, schema=schema, online=online)

        case SyncTypeTable():
            return compile_sync_type_table(op, schema=schema)

        case AnalyzeTable():
            return (
                ddl_step(
                    RustCompiledDdl.analyze_table(schema, op.table),
                    description=f"Analyze {op.table}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    lock_mode=LockMode.SHARE_UPDATE_EXCLUSIVE,
                    retry_on_lock_timeout=True,
                ),
            )

        case EnableRls():
            return compile_enable_rls(op, schema=schema)

        case CreatePolicy():
            return (
                ddl_step(
                    RustCompiledDdl.create_policy(
                        schema,
                        op.table,
                        op.name,
                        op.using_sql,
                        with_check_sql=op.with_check_sql,
                    ),
                    description=f"Create RLS policy {op.name} on {op.table}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.LOCK_SENSITIVE,
                    retry_on_lock_timeout=True,
                ),
            )

        case GrantSchema():
            return (
                ddl_step(
                    RustCompiledDdl.grant_schema(op.schema, op.role, op.scope),
                    description=f"Grant {op.scope} on {op.schema} to {op.role}",
                    op_kind=op.op_kind,
                    target_table=None,
                    lock_mode=LockMode.NONE,
                ),
            )

        case RunPython():
            return (
                MigrationStep(
                    action=PythonAction(name=op.name, fn=op.fn),
                    description=f"Run Python migration {op.name}",
                    op_kind=op.op_kind,
                    target_table=op.target_table,
                    separate_tx=True,
                    lock_mode=LockMode.NONE,
                ),
            )

        case _:
            assert_never(op)


def compile_plan(
    ops: Sequence[MigrationOp],
    *,
    schema: str,
    version: str = "plan",
    name: str = "adhoc",
    online: bool = True,
    target_snapshot: SchemaSnapshot | None = None,
) -> MigrationPlan:
    """Compile typed `MigrationOp`s into PG 18 online lock-safe `MigrationStep`s + hazards."""
    steps: list[MigrationStep] = []
    hazards: list[MigrationHazard] = []
    new_tables: set[str] = set()

    for op in ops:
        if isinstance(op, CreateTable):
            new_tables.add(op.table.name)
        target = op_target_table(op)
        is_new = target is not None and target in new_tables
        op_hazards = analyze_op_hazards(op, is_new_table=is_new)
        hazards.extend(op_hazards)
        steps.extend(
            compile_op_steps(
                op, schema=schema, online=online, is_new_table=is_new, op_hazards=op_hazards
            )
        )
        if isinstance(op, RenameTable) and op.old_name in new_tables:
            new_tables.remove(op.old_name)
            new_tables.add(op.new_name)

    return MigrationPlan(
        version=version,
        name=name,
        ops=tuple(ops),
        steps=tuple(steps),
        hazards=tuple(hazards),
        checksum=compute_checksum(version, name, ops),
        target_snapshot=target_snapshot,
    )
