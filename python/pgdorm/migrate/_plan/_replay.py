"""Pure-Python deterministic replay of `Migration` chains into a `SchemaSnapshot`."""

from collections.abc import Sequence
from dataclasses import replace
from typing import assert_never

from pgdorm.migrate._catalog import GrantSnapshot, RoleSnapshot, SchemaSnapshot
from pgdorm.migrate._plan._manifest import Migration
from pgdorm.migrate._plan._ops import (
    AddCheck,
    AddColumn,
    AddExclude,
    AddForeignKey,
    AddPrimaryKey,
    AddTemporalConstraint,
    AddUnique,
    AlterColumnExpression,
    AlterColumnType,
    AlterConstraintEnforced,
    AlterDefaultPrivileges,
    AnalyzeTable,
    CreateAppendOnlyTrigger,
    CreateCollation,
    CreateExtension,
    CreateIndex,
    CreatePartitions,
    CreatePolicy,
    CreateRole,
    CreateSchema,
    CreateTable,
    DisableRls,
    DropAppendOnlyTrigger,
    DropCollation,
    DropColumn,
    DropColumnDefault,
    DropConstraint,
    DropIndex,
    DropNotNull,
    DropPolicy,
    DropSchema,
    DropTable,
    EnableRls,
    ForceRls,
    GrantRole,
    GrantSchema,
    GrantSchemaSequences,
    GrantTable,
    MigrationOp,
    ReindexIndex,
    RenameColumn,
    RenameConstraint,
    RenameIndex,
    RenameTable,
    RepackTable,
    RevokeRole,
    RevokeSchema,
    RevokeSchemaSequences,
    RevokeTable,
    RunPython,
    SetColumnDefault,
    SetComment,
    SetNotNull,
    SyncTypeTable,
    ValidateConstraint,
)
from pgdorm.migrate._plan._replay_ops import (
    apply_constraint_op,
    apply_index_or_meta_op,
    apply_rbac_op,
)
from pgdorm.migrate._plan._replay_state import (
    ReplayState,
    apply_column_op,
    drop_schema_state,
    drop_table_state,
    rename_table_state,
)


def _apply_create_table(state: ReplayState, op: CreateTable) -> None:
    eff = op.table.schema or state.default_schema
    state.schemas.add(eff)
    tbl = replace(op.table, schema=eff)
    if op.defer_fks:
        deferred = frozenset(op.defer_fks)
        tbl = replace(
            tbl,
            foreign_keys=tuple(fk for fk in tbl.foreign_keys if fk.name not in deferred),
        )
    state.tables[(eff, op.table.name)] = tbl


def _apply_op(state: ReplayState, op: MigrationOp) -> None:
    match op:
        case CreateExtension():
            state.extensions.add(op.name)
        case CreateSchema():
            state.schemas.add(op.schema)
        case DropSchema():
            drop_schema_state(state, op.schema)
        case CreateTable():
            _apply_create_table(state, op)
        case DropTable():
            drop_table_state(state, op)
        case RenameTable():
            rename_table_state(state, op)
        case (
            AddColumn()
            | DropColumn()
            | RenameColumn()
            | AlterColumnType()
            | AlterColumnExpression()
            | SetColumnDefault()
            | DropColumnDefault()
            | SetNotNull()
            | DropNotNull()
        ):
            apply_column_op(state, op)
        case (
            AddForeignKey()
            | AddCheck()
            | AddUnique()
            | AddPrimaryKey()
            | AddTemporalConstraint()
            | AddExclude()
            | AlterConstraintEnforced()
            | ValidateConstraint()
            | DropConstraint()
            | RenameConstraint()
        ):
            apply_constraint_op(state, op)
        case (
            CreateIndex()
            | DropIndex()
            | RenameIndex()
            | SetComment()
            | SyncTypeTable()
            | EnableRls()
            | ForceRls()
            | DisableRls()
            | CreatePolicy()
            | DropPolicy()
        ):
            apply_index_or_meta_op(state, op)
        case (
            CreateRole()
            | GrantSchema()
            | RevokeSchema()
            | GrantTable()
            | RevokeTable()
            | GrantSchemaSequences()
            | RevokeSchemaSequences()
            | AlterDefaultPrivileges()
        ):
            apply_rbac_op(state, op)
        case (
            CreateAppendOnlyTrigger()
            | DropAppendOnlyTrigger()
            | CreatePartitions()
            | ReindexIndex()
            | RepackTable()
            | CreateCollation()
            | DropCollation()
            | AnalyzeTable()
            | GrantRole()
            | RevokeRole()
            | RunPython()
        ):
            return
        case _ as unreachable:  # pragma: no cover - exhaustive MigrationOp union
            assert_never(unreachable)


def replay_migrations_to_snapshot(
    migrations: Sequence[Migration],
    *,
    schema: str = "public",
    schemas: Sequence[str] = (),
) -> SchemaSnapshot:
    """Replay a committed `Migration` sequence from empty into a canonical `SchemaSnapshot`."""
    state = ReplayState(default_schema=schema, schemas=())
    for migration in migrations:
        for op in migration.ops:
            _apply_op(state, op)

    created_schemas = tuple(sorted(state.schemas | {sch for sch, _ in state.tables}))
    key_schemas = set(created_schemas) | set(schemas)
    multi = len(key_schemas) > 1
    emit_schemas = (
        created_schemas
        if len(created_schemas) > 1 or (bool(created_schemas) and created_schemas[0] != "public")
        else ()
    )
    table_snaps = {
        (f"{sch}.{tbl.name}" if multi else tbl.name): tbl
        for (sch, _), tbl in sorted(state.tables.items())
    }
    role_snaps = tuple(RoleSnapshot(name=r) for r in sorted(state.roles))
    grant_snaps = tuple(
        GrantSnapshot(
            role=role,
            target_kind=kind,
            schema=sch,
            table=tbl,
            privileges=tuple(sorted(privs)),
        )
        for (role, kind, sch, tbl), privs in sorted(
            state.grants.items(),
            key=lambda item: (item[0][0], item[0][1].value, item[0][2], item[0][3] or ""),
        )
        if privs
    )
    return SchemaSnapshot(
        schema=schema,
        schemas=emit_schemas,
        tables=table_snaps,
        extensions=tuple(sorted(state.extensions)),
        roles=role_snaps,
        grants=grant_snaps,
    )
