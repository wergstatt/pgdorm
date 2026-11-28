from uuid import UUID

from pgdorm._pgdorm import RustCompiledDdl, RustCompiledQuery
from pgdorm.migrate._catalog import (
    ColumnSnapshot,
    DdlAction,
    FkSnapshot,
    HazardLevel,
    LockMode,
    MigrationHazard,
    MigrationStep,
    QueryAction,
    clamp_pg_ident,
    normalize_pg_type,
)
from pgdorm.migrate._plan._hazards import is_safe_type_widening
from pgdorm.migrate._plan._ops import (
    AddCheck,
    AddColumn,
    AddForeignKey,
    AddUnique,
    AlterColumnType,
    CreateIndex,
    CreateTable,
    DropIndex,
    EnableRls,
    SetNotNull,
    SyncTypeTable,
)

_NORM_TO_WIRE_TYPE = {
    "smallint": "int2",
    "integer": "int4",
    "bigint": "int8",
    "uuid": "uuid",
    "text": "text",
}


def col_spec(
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


def fk_spec(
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


def _parse_seed_pk(raw: str, pg_type: str) -> int | UUID | str:
    if pg_type in ("smallint", "integer", "bigint"):
        return int(raw)
    if pg_type == "uuid":
        return UUID(raw)
    return raw


def _max_hazard_level(hazards: tuple[MigrationHazard, ...]) -> HazardLevel:
    return max((h.level for h in hazards), default=HazardLevel.SAFE)


def ddl_step(
    ddl: RustCompiledDdl,
    *,
    description: str,
    op_kind: str,
    target_table: str | None,
    lock_mode: LockMode,
    hazard_level: HazardLevel = HazardLevel.SAFE,
    transactional: bool = True,
    separate_tx: bool = False,
    retry_on_lock_timeout: bool = False,
) -> MigrationStep:
    return MigrationStep(
        action=DdlAction(ddl=ddl),
        description=description,
        op_kind=op_kind,
        target_table=target_table,
        transactional=transactional,
        separate_tx=separate_tx,
        lock_mode=lock_mode,
        hazard_level=hazard_level,
        retry_on_lock_timeout=retry_on_lock_timeout,
    )


def compile_create_table(op: CreateTable, *, schema: str) -> tuple[MigrationStep, ...]:
    tbl = op.table
    eff_schema = tbl.schema or schema
    defer = frozenset(op.defer_fks)
    table_ddl = RustCompiledDdl.create_table(
        eff_schema,
        tbl.name,
        [col_spec(c) for c in tbl.columns],
        list(tbl.pk_columns()),
        [(uq.name, list(uq.columns)) for uq in tbl.unique_constraints],
        [
            (tc.name, list(tc.columns), tc.range_column, tc.is_primary_key)
            for tc in tbl.temporal_constraints
        ],
        [fk_spec(fk) for fk in tbl.foreign_keys if fk.name not in defer],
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
                eff_schema,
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
        ddl_step(
            ddl,
            description=f"Create table {tbl.name}",
            op_kind=op.op_kind,
            target_table=tbl.name,
            lock_mode=LockMode.ACCESS_EXCLUSIVE,
        )
        for ddl in ddls
    )


def compile_add_column(
    op: AddColumn,
    *,
    schema: str,
    is_new_table: bool,
    op_hazards: tuple[MigrationHazard, ...],
) -> tuple[MigrationStep, ...]:
    col = op.column
    step_level = (
        HazardLevel.SAFE
        if is_new_table
        else _max_hazard_level(tuple(h for h in op_hazards if h.code != "identifier_too_long"))
    )
    return (
        ddl_step(
            RustCompiledDdl.add_column(schema, op.table, col_spec(col)),
            description=f"Add column {op.table}.{col.name}",
            op_kind=op.op_kind,
            target_table=op.table,
            lock_mode=LockMode.ACCESS_EXCLUSIVE,
            hazard_level=step_level,
            retry_on_lock_timeout=not is_new_table,
        ),
    )


def compile_alter_column_type(op: AlterColumnType, *, schema: str) -> tuple[MigrationStep, ...]:
    new_ty = normalize_pg_type(op.new_type)
    level = (
        HazardLevel.LOCK_SENSITIVE
        if is_safe_type_widening(op.old_type, new_ty)
        else HazardLevel.DESTRUCTIVE
    )
    return (
        ddl_step(
            RustCompiledDdl.alter_column_type(
                schema, op.table, op.column, new_ty, using_sql=op.using_sql
            ),
            description=f"Alter column type {op.table}.{op.column} -> {new_ty}",
            op_kind=op.op_kind,
            target_table=op.table,
            lock_mode=LockMode.ACCESS_EXCLUSIVE,
            hazard_level=level,
            retry_on_lock_timeout=True,
        ),
    )


def compile_set_not_null(
    op: SetNotNull, *, schema: str, online: bool, is_new_table: bool
) -> tuple[MigrationStep, ...]:
    cname = op.constraint_name or clamp_pg_ident(f"{op.table}_{op.column}_not_null")
    if online and not is_new_table:
        # PG 18 native 2-phase online NOT NULL in SEPARATE transactions!
        return (
            ddl_step(
                RustCompiledDdl.add_not_null_not_valid(schema, op.table, op.column, cname),
                description=f"Add PG 18 NOT NULL NOT VALID on {op.table}.{op.column}",
                op_kind=op.op_kind,
                target_table=op.table,
                lock_mode=LockMode.ACCESS_EXCLUSIVE,
                hazard_level=HazardLevel.LOCK_SENSITIVE,
                retry_on_lock_timeout=True,
            ),
            ddl_step(
                RustCompiledDdl.validate_constraint(schema, op.table, cname),
                description=f"Validate NOT NULL constraint {cname} on {op.table}",
                op_kind="validate_constraint",
                target_table=op.table,
                separate_tx=True,
                lock_mode=LockMode.SHARE_UPDATE_EXCLUSIVE,
            ),
        )
    return (
        ddl_step(
            RustCompiledDdl.set_not_null(schema, op.table, op.column),
            description=f"Set NOT NULL on {op.table}.{op.column}",
            op_kind=op.op_kind,
            target_table=op.table,
            lock_mode=LockMode.ACCESS_EXCLUSIVE,
        ),
    )


def compile_add_foreign_key(
    op: AddForeignKey, *, schema: str, online: bool, is_new_table: bool
) -> tuple[MigrationStep, ...]:
    if online and not is_new_table:
        return (
            ddl_step(
                RustCompiledDdl.add_foreign_key(schema, op.table, fk_spec(op.fk), not_valid=True),
                description=f"Add NOT VALID FK {op.fk.name} on {op.table}",
                op_kind=op.op_kind,
                target_table=op.table,
                lock_mode=LockMode.SHARE_ROW_EXCLUSIVE,
                hazard_level=HazardLevel.LOCK_SENSITIVE,
                retry_on_lock_timeout=True,
            ),
            ddl_step(
                RustCompiledDdl.validate_constraint(schema, op.table, op.fk.name),
                description=f"Validate FK {op.fk.name} on {op.table}",
                op_kind="validate_constraint",
                target_table=op.table,
                separate_tx=True,
                lock_mode=LockMode.SHARE_UPDATE_EXCLUSIVE,
            ),
        )
    return (
        ddl_step(
            RustCompiledDdl.add_foreign_key(schema, op.table, fk_spec(op.fk), not_valid=False),
            description=f"Add FK {op.fk.name} on {op.table}",
            op_kind=op.op_kind,
            target_table=op.table,
            lock_mode=LockMode.SHARE_ROW_EXCLUSIVE,
        ),
    )


def compile_add_check(
    op: AddCheck, *, schema: str, online: bool, is_new_table: bool
) -> tuple[MigrationStep, ...]:
    if online and not is_new_table:
        return (
            ddl_step(
                RustCompiledDdl.add_check(
                    schema, op.table, op.check.name, op.check.expr_sql, not_valid=True
                ),
                description=f"Add NOT VALID CHECK {op.check.name} on {op.table}",
                op_kind=op.op_kind,
                target_table=op.table,
                lock_mode=LockMode.SHARE_ROW_EXCLUSIVE,
                hazard_level=HazardLevel.LOCK_SENSITIVE,
                retry_on_lock_timeout=True,
            ),
            ddl_step(
                RustCompiledDdl.validate_constraint(schema, op.table, op.check.name),
                description=f"Validate CHECK {op.check.name} on {op.table}",
                op_kind="validate_constraint",
                target_table=op.table,
                separate_tx=True,
                lock_mode=LockMode.SHARE_UPDATE_EXCLUSIVE,
            ),
        )
    return (
        ddl_step(
            RustCompiledDdl.add_check(
                schema, op.table, op.check.name, op.check.expr_sql, not_valid=False
            ),
            description=f"Add CHECK {op.check.name} on {op.table}",
            op_kind=op.op_kind,
            target_table=op.table,
            lock_mode=LockMode.SHARE_ROW_EXCLUSIVE,
        ),
    )


def compile_add_unique(
    op: AddUnique, *, schema: str, online: bool, is_new_table: bool
) -> tuple[MigrationStep, ...]:
    if online and not is_new_table and not op.transactional_only:
        # Online 2-phase UNIQUE: concurrent unique index, then instant metadata attach!
        return (
            ddl_step(
                RustCompiledDdl.create_index(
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
            ),
            ddl_step(
                RustCompiledDdl.add_unique_using_index(
                    schema, op.table, op.unique.name, op.unique.name
                ),
                description=f"Attach UNIQUE constraint {op.unique.name} via index",
                op_kind=op.op_kind,
                target_table=op.table,
                separate_tx=True,
                lock_mode=LockMode.ACCESS_EXCLUSIVE,
                hazard_level=HazardLevel.LOCK_SENSITIVE,
                retry_on_lock_timeout=True,
            ),
        )
    return (
        ddl_step(
            RustCompiledDdl.add_unique(schema, op.table, op.unique.name, list(op.unique.columns)),
            description=f"Add UNIQUE constraint {op.unique.name}",
            op_kind=op.op_kind,
            target_table=op.table,
            lock_mode=LockMode.ACCESS_EXCLUSIVE,
        ),
    )


def compile_create_index(
    op: CreateIndex, *, schema: str, online: bool, is_new_table: bool
) -> tuple[MigrationStep, ...]:
    # PG rejects CONCURRENTLY on partitioned parent tables (`relkind = 'p'`).
    use_concurrent = online and not is_new_table and not op.partitioned
    return (
        ddl_step(
            RustCompiledDdl.create_index(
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
            lock_mode=(LockMode.SHARE_UPDATE_EXCLUSIVE if use_concurrent else LockMode.SHARE),
        ),
    )


def compile_drop_index(op: DropIndex, *, schema: str, online: bool) -> tuple[MigrationStep, ...]:
    use_concurrent = online and not op.partitioned
    return (
        ddl_step(
            RustCompiledDdl.drop_index(schema, op.name, concurrently=use_concurrent),
            description=f"Drop index {op.name}",
            op_kind=op.op_kind,
            target_table=op.table,
            transactional=not use_concurrent,
            lock_mode=(
                LockMode.SHARE_UPDATE_EXCLUSIVE if use_concurrent else LockMode.ACCESS_EXCLUSIVE
            ),
            hazard_level=HazardLevel.LOCK_SENSITIVE,
            retry_on_lock_timeout=not use_concurrent,
        ),
    )


def compile_sync_type_table(op: SyncTypeTable, *, schema: str) -> tuple[MigrationStep, ...]:
    if not op.seeds:
        return ()
    wire_ty = _NORM_TO_WIRE_TYPE.get(op.pk_pg_type, op.pk_pg_type)
    typed_seeds = [(_parse_seed_pk(k, op.pk_pg_type), v) for k, v in op.seeds]
    compiled = RustCompiledQuery.compile_type_table_seed(
        schema, op.table, op.pk_column, wire_ty, typed_seeds
    )
    return (
        MigrationStep(
            action=QueryAction(query=compiled),
            description=f"Sync TypeTable seeds for {op.table}",
            op_kind=op.op_kind,
            target_table=op.table,
            lock_mode=LockMode.NONE,
        ),
    )


def compile_enable_rls(op: EnableRls, *, schema: str) -> tuple[MigrationStep, ...]:
    steps = [
        ddl_step(
            RustCompiledDdl.enable_rls(schema, op.table, force=False),
            description=f"Enable RLS on {op.table}",
            op_kind=op.op_kind,
            target_table=op.table,
            lock_mode=LockMode.ACCESS_EXCLUSIVE,
            hazard_level=HazardLevel.LOCK_SENSITIVE,
            retry_on_lock_timeout=True,
        )
    ]
    if op.force:
        steps.append(
            ddl_step(
                RustCompiledDdl.enable_rls(schema, op.table, force=True),
                description=f"Force RLS on {op.table}",
                op_kind=op.op_kind,
                target_table=op.table,
                lock_mode=LockMode.ACCESS_EXCLUSIVE,
                hazard_level=HazardLevel.LOCK_SENSITIVE,
                retry_on_lock_timeout=True,
            )
        )
    return tuple(steps)
