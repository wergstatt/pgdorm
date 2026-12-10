"""Pure in-memory two-phase migration reversal over `SchemaSnapshot`."""

from dataclasses import replace

from pgdorm.migrate._catalog import SchemaSnapshot
from pgdorm.migrate._plan._ddl import compile_plan
from pgdorm.migrate._plan._manifest import Migration, MigrationPlan
from pgdorm.migrate._plan._ops import CreateExtension, MigrationOp


def reverse_migration(
    migration: Migration,
    before: SchemaSnapshot,
    *,
    schema: str | None = None,
    online: bool = True,
) -> MigrationPlan:
    """Compile the exact reverse `MigrationPlan` for `migration` given its `before` snapshot."""
    # Phase 1: replay forward ops to capture each op's exact intermediate `before` snapshot.
    pairs: list[tuple[MigrationOp, SchemaSnapshot]] = []
    cur = before
    for op in migration.ops:
        pairs.append((op, cur))
        cur = op.apply(cur)
    after_snap = cur

    # Phase 2: invert LIFO; fails fast on IrreversibleMigrationError before compilation or DB I/O.
    rev_ops: list[MigrationOp] = []
    for op, op_before in reversed(pairs):
        rev_ops.extend(op.reverse(op_before))

    added_exts = {op.name for op in migration.ops if isinstance(op, CreateExtension)}
    expected_target = (
        replace(before, extensions=tuple(sorted(set(before.extensions) | added_exts)))
        if added_exts
        else before
    )
    return compile_plan(
        rev_ops,
        schema=schema or before.schema,
        version=migration.version,
        title=f"rollback_{migration.title}",
        online=online,
        current_snapshot=after_snap,
        target_snapshot=expected_target,
    )
