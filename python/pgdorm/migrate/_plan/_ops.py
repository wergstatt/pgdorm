import hashlib
import json
from collections.abc import Sequence
from typing import get_args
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
    AddUnique,
)
from pgdorm.migrate._plan._ops_constraint_ext import (
    AddExclude,
    AddTemporalConstraint,
    AlterConstraintEnforced,
    DropConstraint,
    ValidateConstraint,
)
from pgdorm.migrate._plan._ops_index import CreateIndex, DropIndex, ReindexIndex
from pgdorm.migrate._plan._ops_lifecycle import (
    CreateAppendOnlyTrigger,
    CreatePartitions,
    DropAppendOnlyTrigger,
)
from pgdorm.migrate._plan._ops_misc import CreatePolicy
from pgdorm.migrate._plan._ops_objects import (
    AnalyzeTable,
    CreateCollation,
    CreateExtension,
    DropCollation,
    RunPython,
    SetComment,
    SyncTypeTable,
)
from pgdorm.migrate._plan._ops_rbac import (
    AlterDefaultPrivileges,
    GrantSchema,
    GrantSchemaSequences,
    GrantTable,
    RevokeSchema,
    RevokeSchemaSequences,
    RevokeTable,
)
from pgdorm.migrate._plan._ops_rbac_roles import CreateRole, GrantRole, RevokeRole
from pgdorm.migrate._plan._ops_rls import DisableRls, DropPolicy, EnableRls, ForceRls
from pgdorm.migrate._plan._ops_table import (
    CreateSchema,
    CreateTable,
    DropSchema,
    DropTable,
    RenameColumn,
    RenameConstraint,
    RenameIndex,
    RenameTable,
    RepackTable,
)

type MigrationOp = (
    CreateExtension
    | CreateSchema
    | DropSchema
    | CreateTable
    | CreatePartitions
    | CreateAppendOnlyTrigger
    | DropAppendOnlyTrigger
    | DropTable
    | RenameTable
    | AddColumn
    | DropColumn
    | RenameColumn
    | AlterColumnType
    | AlterColumnExpression
    | AddTemporalConstraint
    | AddExclude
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
    | ReindexIndex
    | RepackTable
    | CreateCollation
    | DropCollation
    | SyncTypeTable
    | AnalyzeTable
    | SetComment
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


def op_to_dict(op: MigrationOp) -> JsonDict:
    if isinstance(op, RunPython):
        return {
            "op": op.op_kind,
            "name": op.name,
            "fn": _callable_ref(op.fn),
            "target_table": op.target_table,
        }
    return {"op": op.op_kind, **dataclass_to_json_dict(op)}


_MIGRATION_OP_TYPES = get_args(MigrationOp.__value__)


def normalize_migration_ops(
    ops: tuple[MigrationOp | Sequence[MigrationOp], ...],
    *,
    caller: str = "apply_ddl",
) -> tuple[MigrationOp, ...]:
    """Accept variadic `MigrationOp`s or a single `Sequence[MigrationOp]`."""
    items: Sequence[MigrationOp | Sequence[MigrationOp]] = (
        ops[0]
        if len(ops) == 1 and isinstance(ops[0], Sequence) and not isinstance(ops[0], (str, bytes))
        else ops
    )
    out: list[MigrationOp] = []
    for item in items:
        if isinstance(item, Sequence) or not isinstance(item, _MIGRATION_OP_TYPES):
            raise TypeError(
                f"{caller}() expected MigrationOp instances or a single Sequence[MigrationOp], "
                f"got {type(item).__name__}"
            )
        out.append(item)
    return tuple(out)


def compute_checksum(version: str, ops: Sequence[MigrationOp]) -> UUID:
    payload = {"version": version, "ops": [op_to_dict(o) for o in ops]}
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return UUID(bytes=hashlib.md5(raw, usedforsecurity=False).digest())
