import hashlib
import json
from collections.abc import Sequence
from uuid import UUID

from pgdorm.migrate._catalog import dataclass_to_json_dict
from pgdorm.migrate._plan._ops_col_attr import (
    AddColumnIdentity,
    AlterColumnExpression,
    AlterColumnType,
    DropColumnDefault,
    DropColumnIdentity,
    DropNotNull,
    RestartIdentity,
    SetColumnDefault,
    SetNotNull,
)
from pgdorm.migrate._plan._ops_col_attr import (
    IdentitySeqOptions as IdentitySeqOptions,
)
from pgdorm.migrate._plan._ops_column import AddColumn, DropColumn
from pgdorm.migrate._plan._ops_constraint import (
    AddCheck,
    AddForeignKey,
    AddPrimaryKey,
    AddTemporalConstraint,
    AddUnique,
)
from pgdorm.migrate._plan._ops_extension import CreateExtension
from pgdorm.migrate._plan._ops_function import (
    CreateOrReplaceFunction,
    CreateOrReplaceTrigger,
    DropFunction,
    DropTrigger,
)
from pgdorm.migrate._plan._ops_index import (
    AlterConstraintEnforced,
    CreateIndex,
    DropConstraint,
    DropIndex,
    ValidateConstraint,
)
from pgdorm.migrate._plan._ops_misc import (
    AnalyzeTable,
    CreatePolicy,
    DropSequence,
    EnableRls,
    GrantSchema,
    RunPython,
    SetComment,
    SetTablePersistence,
    SyncTypeTable,
)
from pgdorm.migrate._plan._ops_rename import RenameColumn, RenameConstraint, RenameIndex
from pgdorm.migrate._plan._ops_table import (
    CreateSchema,
    CreateTable,
    DropSchema,
    DropTable,
    RenameTable,
)
from pgdorm.migrate._plan._ops_view import (
    CreateMaterializedView,
    CreateOrReplaceView,
    DropMaterializedView,
    DropView,
)
from pgdorm.model import JsonObject

# fmt: off
__all__ = [
    "AddCheck", "AddColumn", "AddColumnIdentity", "AddForeignKey", "AddPrimaryKey",
    "AddTemporalConstraint", "AddUnique", "AlterColumnExpression", "AlterColumnType",
    "AlterConstraintEnforced", "AnalyzeTable", "CreateExtension", "CreateIndex",
    "CreateMaterializedView",
    "CreateOrReplaceFunction", "CreateOrReplaceTrigger", "CreateOrReplaceView", "CreatePolicy",
    "CreateSchema", "CreateTable", "DropColumn", "DropColumnDefault", "DropColumnIdentity",
    "DropConstraint", "DropFunction", "DropIndex", "DropMaterializedView", "DropNotNull",
    "DropSchema", "DropSequence", "DropTable", "DropTrigger", "DropView", "EnableRls",
    "GrantSchema",
    "MigrationOp", "RenameColumn", "RenameConstraint", "RenameIndex", "RenameTable",
    "RestartIdentity", "RunPython", "SetColumnDefault", "SetComment", "SetNotNull",
    "SetTablePersistence", "SyncTypeTable",
    "ValidateConstraint", "compute_checksum", "op_target_table", "op_to_dict",
]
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
    | AnalyzeTable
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
