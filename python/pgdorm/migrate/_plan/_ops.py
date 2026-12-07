import hashlib
import json
from collections.abc import Sequence
from uuid import UUID

from pgdorm.migrate._catalog import SchemaSnapshot, dataclass_to_json_dict
from pgdorm.migrate._plan._ops_column import (
    AddColumn,
    AddColumnIdentity,
    AlterColumnExpression,
    AlterColumnType,
    DropColumn,
    DropColumnDefault,
    DropColumnIdentity,
    DropNotNull,
    RestartIdentity,
    SetColumnDefault,
    SetNotNull,
)
from pgdorm.migrate._plan._ops_constraint import (
    AddCheck,
    AddForeignKey,
    AddPrimaryKey,
    AddTemporalConstraint,
    AddUnique,
    AlterConstraintEnforced,
    CreateIndex,
    DropConstraint,
    DropIndex,
    ValidateConstraint,
)
from pgdorm.migrate._plan._ops_misc import (
    AnalyzeTable,
    BackfillEnumFk,
    CreateExtension,
    CreatePolicy,
    DropSequence,
    EnableRls,
    GrantSchema,
    RepackTable,
    RunPython,
    SetComment,
    SetTablePersistence,
    SyncTypeTable,
)
from pgdorm.migrate._plan._ops_programmable import (
    CreateMaterializedView,
    CreateOrReplaceFunction,
    CreateOrReplaceTrigger,
    CreateOrReplaceView,
    DropFunction,
    DropMaterializedView,
    DropTrigger,
    DropView,
)
from pgdorm.migrate._plan._ops_table import (
    CreateSchema,
    CreateTable,
    DropSchema,
    DropTable,
    RenameColumn,
    RenameConstraint,
    RenameIndex,
    RenameTable,
)
from pgdorm.model import JsonObject

# fmt: on

type MigrationOp = (
    CreateExtension
    | CreateSchema
    | DropSchema
    | DropSequence
    | CreateTable
    | DropTable
    | RenameTable
    | SetTablePersistence
    | SetComment
    | AddColumn
    | DropColumn
    | RenameColumn
    | AlterColumnType
    | AlterColumnExpression
    | AddColumnIdentity
    | DropColumnIdentity
    | AddTemporalConstraint
    | SetColumnDefault
    | DropColumnDefault
    | SetNotNull
    | DropNotNull
    | AddForeignKey
    | AddCheck
    | AddUnique
    | AddPrimaryKey
    | AlterConstraintEnforced
    | RestartIdentity
    | DropConstraint
    | RenameConstraint
    | ValidateConstraint
    | CreateIndex
    | DropIndex
    | RenameIndex
    | SyncTypeTable
    | BackfillEnumFk
    | AnalyzeTable
    | RepackTable
    | EnableRls
    | CreatePolicy
    | GrantSchema
    | CreateOrReplaceFunction
    | DropFunction
    | CreateOrReplaceView
    | DropView
    | CreateMaterializedView
    | DropMaterializedView
    | CreateOrReplaceTrigger
    | DropTrigger
    | RunPython
)


def op_target_table(op: MigrationOp) -> str | None:
    """Return the primary table affected by a `MigrationOp`."""
    return op.target_table


def op_to_dict(op: MigrationOp) -> JsonObject:
    if isinstance(op, RunPython):
        fn = op.fn
        fn_ref = f"{getattr(fn, '__module__', '')}.{getattr(fn, '__qualname__', repr(fn))}"
        return {"op": op.op_kind, "name": op.name, "fn": fn_ref, "target_table": op.target_table}
    return {"op": op.op_kind, **dataclass_to_json_dict(op)}


def compute_checksum(version: str, ops: Sequence[MigrationOp]) -> UUID:
    payload = {"version": version, "ops": [op_to_dict(o) for o in ops]}
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return UUID(bytes=hashlib.md5(raw, usedforsecurity=False).digest())


def apply_op(snapshot: SchemaSnapshot, op: MigrationOp) -> SchemaSnapshot:
    """Pure in-memory schema replay applying one `MigrationOp` with strict preconditions (`JQ2`)."""
    return op.apply(snapshot)


def apply_ops(snapshot: SchemaSnapshot, ops: Sequence[MigrationOp]) -> SchemaSnapshot:
    """Apply an ordered sequence of `MigrationOp`s to `snapshot` in memory."""
    cur = snapshot
    for op in ops:
        cur = op.apply(cur)
    return cur
