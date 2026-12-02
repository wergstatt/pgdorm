from collections.abc import Sequence

from pgdorm.migrate._catalog import MigrationHazard, MigrationStep, SchemaSnapshot
from pgdorm.migrate._plan._hazards import analyze_op_hazards, view_dependency_hazards
from pgdorm.migrate._plan._op_base import CompileContext
from pgdorm.migrate._plan._ops import (
    CreateTable,
    MigrationOp,
    MigrationPlan,
    RenameTable,
    compute_checksum,
)


def compile_op_steps(
    op: MigrationOp,
    *,
    schema: str,
    online: bool,
    is_new_table: bool,
    op_hazards: tuple[MigrationHazard, ...],
) -> tuple[MigrationStep, ...]:
    """Compile one `MigrationOp` into sealed Rust DDL/query steps."""
    ctx = CompileContext(
        schema=schema, online=online, is_new_table=is_new_table, op_hazards=op_hazards
    )
    return op.compile_steps(ctx)


def compile_plan(
    ops: Sequence[MigrationOp],
    *,
    schema: str,
    version: str = "plan",
    name: str = "adhoc",
    online: bool = True,
    target_snapshot: SchemaSnapshot | None = None,
    current_snapshot: SchemaSnapshot | None = None,
) -> MigrationPlan:
    """Compile typed `MigrationOp`s into PG 18 online lock-safe `MigrationStep`s + hazards."""
    steps: list[MigrationStep] = []
    hazards: list[MigrationHazard] = []
    new_tables: set[str] = set()

    for op in ops:
        if isinstance(op, CreateTable):
            new_tables.add(op.table.name)
        target = op.target_table
        is_new = target is not None and target in new_tables
        op_hazards = (
            *analyze_op_hazards(op, is_new_table=is_new),
            *view_dependency_hazards(op, current_snapshot),
        )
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
