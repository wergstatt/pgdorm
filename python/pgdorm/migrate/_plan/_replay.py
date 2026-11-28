from collections.abc import Sequence

from pgdorm.migrate._catalog import SchemaSnapshot
from pgdorm.migrate._plan._ops import MigrationOp


def apply_op(snapshot: SchemaSnapshot, op: MigrationOp) -> SchemaSnapshot:
    """Pure in-memory schema replay applying one `MigrationOp` with strict preconditions (`JQ2`)."""
    return op.apply(snapshot)


def apply_ops(snapshot: SchemaSnapshot, ops: Sequence[MigrationOp]) -> SchemaSnapshot:
    """Apply an ordered sequence of `MigrationOp`s to `snapshot` in memory."""
    cur = snapshot
    for op in ops:
        cur = op.apply(cur)
    return cur
