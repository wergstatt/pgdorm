from collections.abc import Sequence

from pgdorm.migrate._catalog import (
    HazardLevel,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    ViewDependencySnapshot,
)
from pgdorm.migrate._plan._manifest import MigrationPlan
from pgdorm.migrate._plan._op_base import CompileContext
from pgdorm.migrate._plan._ops import (
    AlterColumnType,
    CreateTable,
    DropColumn,
    DropTable,
    MigrationOp,
    RenameTable,
    compute_checksum,
)
from pgdorm.migrate._plan._version import new_migration_version, validate_migration_title


def analyze_op_hazards(op: MigrationOp, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
    """Classify breaking, destructive, and rewrite hazards for one `MigrationOp`."""
    return op.hazards(is_new_table=is_new_table)


def _format_view_label(dep: ViewDependencySnapshot, schema: str) -> str:
    kind = "materialized view" if dep.is_materialized else "view"
    qname = f"{dep.view_schema}.{dep.view_name}" if dep.view_schema != schema else dep.view_name
    return f"{kind} '{qname}'"


def view_dependency_hazards(
    op: MigrationOp,
    current: SchemaSnapshot | None,
) -> tuple[MigrationHazard, ...]:
    """Emit a blocking hazard when an unmanaged view or matview depends on the target."""
    if current is None or not current.view_dependencies:
        return ()

    if isinstance(op, DropTable):
        target_desc = f"table '{op.table}'"
        action = "Dropping"
        matched = [d for d in current.view_dependencies if d.table_name == op.table]
    elif isinstance(op, (DropColumn, AlterColumnType)):
        target_desc = f"column '{op.table}.{op.column}'"
        action = "Dropping" if isinstance(op, DropColumn) else "Retyping"
        matched = [
            d
            for d in current.view_dependencies
            if d.table_name == op.table and d.column_name == op.column
        ]
    else:
        return ()

    if not matched:
        return ()

    unique_views = sorted(
        {(d.view_schema, d.view_name, d.is_materialized): d for d in matched}.values(),
        key=lambda d: (d.view_schema, d.view_name),
    )
    labels = ", ".join(_format_view_label(d, current.schema) for d in unique_views)
    return (
        MigrationHazard(
            level=HazardLevel.BREAKING,
            code="view_dependency",
            table=op.table,
            message=(
                f"{action} {target_desc} is blocked by dependent unmanaged {labels}; "
                "PostgreSQL rejects DDL while dependent views exist."
            ),
            suggestion=(
                "Drop the dependent view(s) before this migration and recreate them afterward."
            ),
        ),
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


def _collect_table_schemas(*snaps: SchemaSnapshot | None) -> dict[str, str]:
    table_schemas: dict[str, str] = {}
    for snap in snaps:
        if snap is not None:
            for tbl in snap.tables.values():
                if tbl.schema:
                    table_schemas[tbl.name] = tbl.schema
    return table_schemas


def compile_plan(
    ops: Sequence[MigrationOp],
    *,
    schema: str,
    version: str | None = None,
    title: str = "plan",
    online: bool = True,
    target_snapshot: SchemaSnapshot | None = None,
    current_snapshot: SchemaSnapshot | None = None,
) -> MigrationPlan:
    """Compile typed `MigrationOp`s into online lock-safe `MigrationStep`s + hazards."""
    ver = version if version is not None else new_migration_version()
    clean_title = validate_migration_title(title)
    steps: list[MigrationStep] = []
    hazards: list[MigrationHazard] = []
    new_tables: set[str] = set()
    table_schemas = _collect_table_schemas(current_snapshot, target_snapshot)

    for op in ops:
        if isinstance(op, CreateTable):
            new_tables.add(op.table.name)
            if op.table.schema:
                table_schemas[op.table.name] = op.table.schema
        target = op.target_table
        is_new = target is not None and target in new_tables
        eff_schema = table_schemas.get(target, schema) if target else schema
        op_hazards = (
            *analyze_op_hazards(op, is_new_table=is_new),
            *view_dependency_hazards(op, current_snapshot),
        )
        hazards.extend(op_hazards)
        steps.extend(
            compile_op_steps(
                op, schema=eff_schema, online=online, is_new_table=is_new, op_hazards=op_hazards
            )
        )
        if isinstance(op, RenameTable) and op.old_name in new_tables:
            new_tables.remove(op.old_name)
            new_tables.add(op.new_name)

    return MigrationPlan(
        version=ver,
        title=clean_title,
        ops=tuple(ops),
        steps=tuple(steps),
        hazards=tuple(hazards),
        checksum=compute_checksum(ver, ops),
        target_snapshot=target_snapshot,
        before_snapshot_hash=(
            current_snapshot.canonical_hash() if current_snapshot is not None else None
        ),
        after_snapshot_hash=(
            target_snapshot.canonical_hash() if target_snapshot is not None else None
        ),
    )
