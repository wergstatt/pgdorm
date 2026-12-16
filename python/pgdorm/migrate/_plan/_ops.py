import hashlib
import json
from collections.abc import Sequence
from uuid import UUID

from pgdorm.migrate._catalog import JsonDict, dataclass_to_json_dict
from pgdorm.migrate._plan._ops_column import (
    AddColumn,
    AlterColumnExpression,
    AlterColumnType,
    DropColumn,
    DropColumnDefault,
    DropNotNull,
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
    DropConstraint,
    ValidateConstraint,
)
from pgdorm.migrate._plan._ops_index import CreateIndex, DropIndex
from pgdorm.migrate._plan._ops_misc import (
    AnalyzeTable,
    CreateExtension,
    CreatePolicy,
    DisableRls,
    DropPolicy,
    EnableRls,
    ForceRls,
    RunPython,
    SyncTypeTable,
)
from pgdorm.migrate._plan._ops_rbac import (
    AlterDefaultPrivileges,
    CreateRole,
    GrantRole,
    GrantSchema,
    GrantSchemaSequences,
    GrantTable,
    RevokeRole,
    RevokeSchema,
    RevokeSchemaSequences,
    RevokeTable,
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

type MigrationOp = (
    CreateExtension
    | CreateSchema
    | DropSchema
    | CreateTable
    | DropTable
    | RenameTable
    | AddColumn
    | DropColumn
    | RenameColumn
    | AlterColumnType
    | AlterColumnExpression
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
    | DropConstraint
    | RenameConstraint
    | ValidateConstraint
    | CreateIndex
    | DropIndex
    | RenameIndex
    | SyncTypeTable
    | AnalyzeTable
    | EnableRls
    | ForceRls
    | DisableRls
    | CreatePolicy
    | DropPolicy
    | CreateRole
    | GrantRole
    | RevokeRole
    | GrantSchema
    | RevokeSchema
    | GrantTable
    | RevokeTable
    | GrantSchemaSequences
    | RevokeSchemaSequences
    | AlterDefaultPrivileges
    | RunPython
)


def _callable_ref(fn: object) -> str:
    return f"{getattr(fn, '__module__', '')}.{getattr(fn, '__qualname__', repr(fn))}"


def op_target_table(op: MigrationOp) -> str | None:
    """Return the primary table affected by a `MigrationOp`."""
    return op.target_table


def op_to_dict(op: MigrationOp) -> JsonDict:
    if isinstance(op, RunPython):
        return {
            "op": op.op_kind,
            "name": op.name,
            "fn": _callable_ref(op.fn),
            "target_table": op.target_table,
        }
    return {"op": op.op_kind, **dataclass_to_json_dict(op)}


def compute_checksum(version: str, ops: Sequence[MigrationOp]) -> UUID:
    payload = {"version": version, "ops": [op_to_dict(o) for o in ops]}
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return UUID(bytes=hashlib.md5(raw, usedforsecurity=False).digest())
