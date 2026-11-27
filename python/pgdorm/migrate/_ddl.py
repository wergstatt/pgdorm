from collections.abc import Sequence
from typing import Any, assert_never
from uuid import UUID

from pgdorm._pgdorm import RustCompiledDdl, RustCompiledQuery
from pgdorm.migrate._hazards import analyze_op_hazards, is_safe_type_widening
from pgdorm.migrate._models import (
    ColumnSnapshot,
    FkSnapshot,
    HazardLevel,
    LockMode,
    MigrationHazard,
    MigrationPlan,
    MigrationStep,
    SchemaSnapshot,
    clamp_pg_ident,
    normalize_pg_type,
)
from pgdorm.migrate._ops import (
    AddCheck,
    AddColumn,
    AddForeignKey,
    AddUnique,
    AlterColumnType,
    AnalyzeTable,
    CreateIndex,
    CreatePolicy,
    CreateSchema,
    CreateTable,
    DropColumn,
    DropColumnDefault,
    DropConstraint,
    DropIndex,
    DropNotNull,
    DropSchema,
    DropTable,
    EnableRls,
    GrantSchema,
    MigrationOp,
    RenameColumn,
    RenameTable,
    RunPython,
    SetColumnDefault,
    SetNotNull,
    SyncTypeTable,
    ValidateConstraint,
    compute_checksum,
    op_target_table,
)

_NORM_TO_WIRE_TYPE = {
    "smallint": "int2",
    "integer": "int4",
    "bigint": "int8",
    "uuid": "uuid",
    "text": "text",
}


def _col_spec(
    col: ColumnSnapshot,
) -> tuple[str, str, bool, bool, str | None, str | None, bool]:
    return (
        col.name,
        col.pg_type,
        col.nullable,
        col.identity,
        col.default_sql,
        col.generated_expr,
        col.generated_stored,
    )


def _fk_spec(
    fk: FkSnapshot,
) -> tuple[str, list[str], str | None, str, list[str], str | None]:
    return (
        fk.name,
        list(fk.columns),
        fk.ref_schema,
        fk.ref_table,
        list(fk.ref_columns),
        fk.on_delete,
    )


def _parse_seed_pk(raw: str, pg_type: str) -> Any:
    if pg_type in ("smallint", "integer", "bigint"):
        return int(raw)
    if pg_type == "uuid":
        return UUID(raw)
    return raw


def _max_hazard_level(hazards: tuple[MigrationHazard, ...]) -> HazardLevel:
    return max((h.level for h in hazards), default=HazardLevel.SAFE)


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
                MigrationStep(
                    ddl=RustCompiledDdl.create_schema(op.schema, if_not_exists=op.if_not_exists),
                    description=f"Create schema {op.schema}",
                    op_kind=op.op_kind,
                    target_table=None,
                    transactional=True,
                    lock_mode=LockMode.NONE,
                    hazard_level=HazardLevel.SAFE,
                ),
            )

        case DropSchema():
            return (
                MigrationStep(
                    ddl=RustCompiledDdl.drop_schema(
                        op.schema, if_exists=op.if_exists, cascade=op.cascade
                    ),
                    description=f"Drop schema {op.schema}",
                    op_kind=op.op_kind,
                    target_table=None,
                    transactional=True,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.DESTRUCTIVE,
                    retry_on_lock_timeout=True,
                ),
            )

        case CreateTable():
            tbl = op.table
            defer = frozenset(op.defer_fks)
            table_ddl = RustCompiledDdl.create_table(
                schema,
                tbl.name,
                [_col_spec(c) for c in tbl.columns],
                [c.name for c in tbl.columns if c.primary_key],
                [(uq.name, list(uq.columns)) for uq in tbl.unique_constraints],
                [
                    (tc.name, list(tc.columns), tc.range_column, tc.is_primary_key)
                    for tc in tbl.temporal_constraints
                ],
                [_fk_spec(fk) for fk in tbl.foreign_keys if fk.name not in defer],
                [(chk.name, chk.expr_sql) for chk in tbl.checks],
                (
                    (tbl.partition_by.strategy, list(tbl.partition_by.columns))
                    if tbl.partition_by is not None
                    else None
                ),
            )
            ddls = [
                table_ddl,
                *(
                    RustCompiledDdl.create_index(
                        schema,
                        tbl.name,
                        idx.name,
                        list(idx.columns),
                        unique=idx.unique,
                        concurrently=False,
                        where_sql=idx.where_sql,
                    )
                    for idx in tbl.indexes
                ),
            ]
            return tuple(
                MigrationStep(
                    ddl=ddl,
                    description=f"Create table {tbl.name}",
                    op_kind=op.op_kind,
                    target_table=tbl.name,
                    transactional=True,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.SAFE,
                )
                for ddl in ddls
            )

        case DropTable():
            return (
                MigrationStep(
                    ddl=RustCompiledDdl.drop_table(schema, op.table, cascade=op.cascade),
                    description=f"Drop table {op.table}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    transactional=True,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.DESTRUCTIVE,
                    retry_on_lock_timeout=True,
                ),
            )

        case RenameTable():
            return (
                MigrationStep(
                    ddl=RustCompiledDdl.rename_table(schema, op.old_name, op.new_name),
                    description=f"Rename table {op.old_name} -> {op.new_name}",
                    op_kind=op.op_kind,
                    target_table=op.old_name,
                    transactional=True,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.BREAKING,
                    retry_on_lock_timeout=True,
                ),
            )

        case AddColumn():
            col = op.column
            step_level = (
                HazardLevel.SAFE
                if is_new_table
                else _max_hazard_level(
                    tuple(h for h in op_hazards if h.code != "identifier_too_long")
                )
            )
            return (
                MigrationStep(
                    ddl=RustCompiledDdl.add_column(schema, op.table, _col_spec(col)),
                    description=f"Add column {op.table}.{col.name}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    transactional=True,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=step_level,
                    retry_on_lock_timeout=not is_new_table,
                ),
            )

        case DropColumn():
            return (
                MigrationStep(
                    ddl=RustCompiledDdl.drop_column(schema, op.table, op.column),
                    description=f"Drop column {op.table}.{op.column}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    transactional=True,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.DESTRUCTIVE,
                    retry_on_lock_timeout=True,
                ),
            )

        case RenameColumn():
            return (
                MigrationStep(
                    ddl=RustCompiledDdl.rename_column(schema, op.table, op.old_name, op.new_name),
                    description=f"Rename column {op.table}.{op.old_name} -> {op.new_name}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    transactional=True,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.BREAKING,
                    retry_on_lock_timeout=True,
                ),
            )

        case AlterColumnType():
            new_ty = normalize_pg_type(op.new_type)
            level = (
                HazardLevel.LOCK_SENSITIVE
                if is_safe_type_widening(op.old_type, new_ty)
                else HazardLevel.DESTRUCTIVE
            )
            return (
                MigrationStep(
                    ddl=RustCompiledDdl.alter_column_type(
                        schema, op.table, op.column, new_ty, using_sql=op.using_sql
                    ),
                    description=f"Alter column type {op.table}.{op.column} -> {new_ty}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    transactional=True,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=level,
                    retry_on_lock_timeout=True,
                ),
            )

        case SetColumnDefault():
            return (
                MigrationStep(
                    ddl=RustCompiledDdl.set_column_default(
                        schema, op.table, op.column, op.default_sql
                    ),
                    description=f"Set default on {op.table}.{op.column}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    transactional=True,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.SAFE,
                    retry_on_lock_timeout=not is_new_table,
                ),
            )

        case DropColumnDefault():
            return (
                MigrationStep(
                    ddl=RustCompiledDdl.drop_column_default(schema, op.table, op.column),
                    description=f"Drop default on {op.table}.{op.column}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    transactional=True,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.SAFE,
                    retry_on_lock_timeout=not is_new_table,
                ),
            )

        case SetNotNull():
            cname = op.constraint_name or clamp_pg_ident(f"{op.table}_{op.column}_not_null")
            if online and not is_new_table:
                # PG 18 native 2-phase online NOT NULL in SEPARATE transactions!
                return (
                    MigrationStep(
                        ddl=RustCompiledDdl.add_not_null_not_valid(
                            schema, op.table, op.column, cname
                        ),
                        description=f"Add PG 18 NOT NULL NOT VALID on {op.table}.{op.column}",
                        op_kind=op.op_kind,
                        target_table=op.table,
                        transactional=True,
                        lock_mode=LockMode.ACCESS_EXCLUSIVE,
                        hazard_level=HazardLevel.LOCK_SENSITIVE,
                        retry_on_lock_timeout=True,
                    ),
                    MigrationStep(
                        ddl=RustCompiledDdl.validate_constraint(schema, op.table, cname),
                        description=f"Validate NOT NULL constraint {cname} on {op.table}",
                        op_kind="validate_constraint",
                        target_table=op.table,
                        transactional=True,
                        separate_tx=True,
                        lock_mode=LockMode.SHARE_UPDATE_EXCLUSIVE,
                        hazard_level=HazardLevel.SAFE,
                    ),
                )
            return (
                MigrationStep(
                    ddl=RustCompiledDdl.set_not_null(schema, op.table, op.column),
                    description=f"Set NOT NULL on {op.table}.{op.column}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    transactional=True,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.SAFE,
                ),
            )

        case DropNotNull():
            return (
                MigrationStep(
                    ddl=RustCompiledDdl.drop_not_null(schema, op.table, op.column),
                    description=f"Drop NOT NULL on {op.table}.{op.column}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    transactional=True,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.LOCK_SENSITIVE,
                    retry_on_lock_timeout=True,
                ),
            )

        case AddForeignKey():
            if online and not is_new_table:
                return (
                    MigrationStep(
                        ddl=RustCompiledDdl.add_foreign_key(
                            schema, op.table, _fk_spec(op.fk), not_valid=True
                        ),
                        description=f"Add NOT VALID FK {op.fk.name} on {op.table}",
                        op_kind=op.op_kind,
                        target_table=op.table,
                        transactional=True,
                        lock_mode=LockMode.SHARE_ROW_EXCLUSIVE,
                        hazard_level=HazardLevel.LOCK_SENSITIVE,
                        retry_on_lock_timeout=True,
                    ),
                    MigrationStep(
                        ddl=RustCompiledDdl.validate_constraint(schema, op.table, op.fk.name),
                        description=f"Validate FK {op.fk.name} on {op.table}",
                        op_kind="validate_constraint",
                        target_table=op.table,
                        transactional=True,
                        separate_tx=True,
                        lock_mode=LockMode.SHARE_UPDATE_EXCLUSIVE,
                        hazard_level=HazardLevel.SAFE,
                    ),
                )
            return (
                MigrationStep(
                    ddl=RustCompiledDdl.add_foreign_key(
                        schema, op.table, _fk_spec(op.fk), not_valid=False
                    ),
                    description=f"Add FK {op.fk.name} on {op.table}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    transactional=True,
                    lock_mode=LockMode.SHARE_ROW_EXCLUSIVE,
                    hazard_level=HazardLevel.SAFE,
                ),
            )

        case AddCheck():
            if online and not is_new_table:
                return (
                    MigrationStep(
                        ddl=RustCompiledDdl.add_check(
                            schema, op.table, op.check.name, op.check.expr_sql, not_valid=True
                        ),
                        description=f"Add NOT VALID CHECK {op.check.name} on {op.table}",
                        op_kind=op.op_kind,
                        target_table=op.table,
                        transactional=True,
                        lock_mode=LockMode.SHARE_ROW_EXCLUSIVE,
                        hazard_level=HazardLevel.LOCK_SENSITIVE,
                        retry_on_lock_timeout=True,
                    ),
                    MigrationStep(
                        ddl=RustCompiledDdl.validate_constraint(schema, op.table, op.check.name),
                        description=f"Validate CHECK {op.check.name} on {op.table}",
                        op_kind="validate_constraint",
                        target_table=op.table,
                        transactional=True,
                        separate_tx=True,
                        lock_mode=LockMode.SHARE_UPDATE_EXCLUSIVE,
                        hazard_level=HazardLevel.SAFE,
                    ),
                )
            return (
                MigrationStep(
                    ddl=RustCompiledDdl.add_check(
                        schema, op.table, op.check.name, op.check.expr_sql, not_valid=False
                    ),
                    description=f"Add CHECK {op.check.name} on {op.table}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    transactional=True,
                    lock_mode=LockMode.SHARE_ROW_EXCLUSIVE,
                    hazard_level=HazardLevel.SAFE,
                ),
            )

        case AddUnique():
            if online and not is_new_table:
                # Online 2-phase UNIQUE: concurrent unique index, then instant metadata attach!
                return (
                    MigrationStep(
                        ddl=RustCompiledDdl.create_index(
                            schema,
                            op.table,
                            op.unique.name,
                            list(op.unique.columns),
                            unique=True,
                            concurrently=True,
                        ),
                        description=f"Build unique index CONCURRENTLY {op.unique.name}",
                        op_kind="create_index",
                        target_table=op.table,
                        transactional=False,
                        lock_mode=LockMode.SHARE_UPDATE_EXCLUSIVE,
                        hazard_level=HazardLevel.SAFE,
                    ),
                    MigrationStep(
                        ddl=RustCompiledDdl.add_unique_using_index(
                            schema, op.table, op.unique.name, op.unique.name
                        ),
                        description=f"Attach UNIQUE constraint {op.unique.name} via index",
                        op_kind=op.op_kind,
                        target_table=op.table,
                        transactional=True,
                        lock_mode=LockMode.ACCESS_EXCLUSIVE,
                        hazard_level=HazardLevel.LOCK_SENSITIVE,
                        retry_on_lock_timeout=True,
                    ),
                )
            return (
                MigrationStep(
                    ddl=RustCompiledDdl.add_unique(
                        schema, op.table, op.unique.name, list(op.unique.columns)
                    ),
                    description=f"Add UNIQUE constraint {op.unique.name}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    transactional=True,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.SAFE,
                ),
            )

        case DropConstraint():
            return (
                MigrationStep(
                    ddl=RustCompiledDdl.drop_constraint(schema, op.table, op.name),
                    description=f"Drop constraint {op.name} on {op.table}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    transactional=True,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.LOCK_SENSITIVE,
                    retry_on_lock_timeout=True,
                ),
            )

        case ValidateConstraint():
            return (
                MigrationStep(
                    ddl=RustCompiledDdl.validate_constraint(schema, op.table, op.name),
                    description=f"Validate constraint {op.name} on {op.table}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    transactional=True,
                    separate_tx=True,
                    lock_mode=LockMode.SHARE_UPDATE_EXCLUSIVE,
                    hazard_level=HazardLevel.SAFE,
                ),
            )

        case CreateIndex():
            # PG rejects CONCURRENTLY on partitioned parent tables (`relkind = 'p'`).
            use_concurrent = online and not is_new_table and not op.partitioned
            return (
                MigrationStep(
                    ddl=RustCompiledDdl.create_index(
                        schema,
                        op.table,
                        op.index.name,
                        list(op.index.columns),
                        unique=op.index.unique,
                        concurrently=use_concurrent,
                        where_sql=op.index.where_sql,
                    ),
                    description=f"Create index {op.index.name} on {op.table}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    transactional=not use_concurrent,
                    lock_mode=(
                        LockMode.SHARE_UPDATE_EXCLUSIVE if use_concurrent else LockMode.SHARE
                    ),
                    hazard_level=HazardLevel.SAFE,
                ),
            )

        case DropIndex():
            use_concurrent = online and not op.partitioned
            return (
                MigrationStep(
                    ddl=RustCompiledDdl.drop_index(schema, op.name, concurrently=use_concurrent),
                    description=f"Drop index {op.name}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    transactional=not use_concurrent,
                    lock_mode=(
                        LockMode.SHARE_UPDATE_EXCLUSIVE
                        if use_concurrent
                        else LockMode.ACCESS_EXCLUSIVE
                    ),
                    hazard_level=HazardLevel.LOCK_SENSITIVE,
                    retry_on_lock_timeout=not use_concurrent,
                ),
            )

        case SyncTypeTable():
            if not op.seeds:
                return ()
            wire_ty = _NORM_TO_WIRE_TYPE.get(op.pk_pg_type, op.pk_pg_type)
            typed_seeds = [(_parse_seed_pk(k, op.pk_pg_type), v) for k, v in op.seeds]
            compiled = RustCompiledQuery.compile_type_table_seed(
                schema, op.table, op.pk_column, wire_ty, typed_seeds
            )
            return (
                MigrationStep(
                    compiled_query=compiled,
                    description=f"Sync TypeTable seeds for {op.table}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    transactional=True,
                    lock_mode=LockMode.NONE,
                    hazard_level=HazardLevel.SAFE,
                ),
            )

        case AnalyzeTable():
            return (
                MigrationStep(
                    ddl=RustCompiledDdl.analyze_table(schema, op.table),
                    description=f"Analyze {op.table}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    transactional=True,
                    lock_mode=LockMode.SHARE_UPDATE_EXCLUSIVE,
                    hazard_level=HazardLevel.SAFE,
                    retry_on_lock_timeout=True,
                ),
            )

        case EnableRls():
            steps = [
                MigrationStep(
                    ddl=RustCompiledDdl.enable_rls(schema, op.table, force=False),
                    description=f"Enable RLS on {op.table}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    transactional=True,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.LOCK_SENSITIVE,
                    retry_on_lock_timeout=True,
                )
            ]
            if op.force:
                steps.append(
                    MigrationStep(
                        ddl=RustCompiledDdl.enable_rls(schema, op.table, force=True),
                        description=f"Force RLS on {op.table}",
                        op_kind=op.op_kind,
                        target_table=op.table,
                        transactional=True,
                        lock_mode=LockMode.ACCESS_EXCLUSIVE,
                        hazard_level=HazardLevel.LOCK_SENSITIVE,
                        retry_on_lock_timeout=True,
                    )
                )
            return tuple(steps)

        case CreatePolicy():
            return (
                MigrationStep(
                    ddl=RustCompiledDdl.create_policy(
                        schema,
                        op.table,
                        op.name,
                        op.using_sql,
                        with_check_sql=op.with_check_sql,
                    ),
                    description=f"Create RLS policy {op.name} on {op.table}",
                    op_kind=op.op_kind,
                    target_table=op.table,
                    transactional=True,
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.LOCK_SENSITIVE,
                    retry_on_lock_timeout=True,
                ),
            )

        case GrantSchema():
            return (
                MigrationStep(
                    ddl=RustCompiledDdl.grant_schema(op.schema, op.role, op.scope),
                    description=f"Grant {op.scope} on {op.schema} to {op.role}",
                    op_kind=op.op_kind,
                    target_table=None,
                    transactional=True,
                    lock_mode=LockMode.NONE,
                    hazard_level=HazardLevel.SAFE,
                ),
            )

        case RunPython():
            return (
                MigrationStep(
                    description=f"Run Python migration {op.name}",
                    op_kind=op.op_kind,
                    target_table=op.target_table,
                    transactional=True,
                    separate_tx=True,
                    lock_mode=LockMode.NONE,
                    hazard_level=HazardLevel.SAFE,
                    python_fn_name=op.name,
                    python_fn=op.fn,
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
