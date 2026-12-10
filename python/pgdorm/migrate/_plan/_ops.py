import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import get_args
from uuid import UUID

from pgdorm.migrate._catalog import MigrationError, SchemaSnapshot, dataclass_to_json_dict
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
    DropConstraint,
    ValidateConstraint,
)
from pgdorm.migrate._plan._ops_index import CreateIndex, DropIndex
from pgdorm.migrate._plan._ops_misc import (
    AnalyzeTable,
    BackfillEnumFk,
    CreateExtension,
    CreatePolicy,
    DisableRls,
    DropPolicy,
    DropSequence,
    EnableRls,
    GrantSchema,
    RepackTable,
    RevokeSchema,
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
from pgdorm.model import JsonObject, JsonValue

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
    | DisableRls
    | CreatePolicy
    | DropPolicy
    | GrantSchema
    | RevokeSchema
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


_OP_BY_KIND: frozendict[str, type[MigrationOp]] = frozendict(
    {cls.op_kind: cls for cls in get_args(MigrationOp.__value__)}
)


def _callable_ref(fn: object) -> str:
    return f"{getattr(fn, '__module__', '')}.{getattr(fn, '__qualname__', repr(fn))}"


def op_target_table(op: MigrationOp) -> str | None:
    """Return the primary table affected by a `MigrationOp`."""
    return op.target_table


def op_to_dict(op: MigrationOp) -> JsonObject:
    if isinstance(op, RunPython):
        if op.reverse_fn is not None:
            return {
                "op": op.op_kind,
                "name": op.name,
                "fn": _callable_ref(op.fn),
                "target_table": op.target_table,
                "reverse_fn": _callable_ref(op.reverse_fn),
            }
        return {
            "op": op.op_kind,
            "name": op.name,
            "fn": _callable_ref(op.fn),
            "target_table": op.target_table,
        }
    return {"op": op.op_kind, **dataclass_to_json_dict(op)}


def op_from_dict(data: Mapping[str, JsonValue]) -> MigrationOp:
    """Deserialize a structural `MigrationOp` from its canonical JSON dict."""
    if not isinstance(data, Mapping):
        raise MigrationError(f"Expected JSON object for MigrationOp, got {type(data).__name__}")
    kind = data.get("op")
    if not isinstance(kind, str) or kind not in _OP_BY_KIND:
        raise MigrationError(f"Unknown migration op kind: {kind!r}")
    return _OP_BY_KIND[kind].from_dict(data)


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
