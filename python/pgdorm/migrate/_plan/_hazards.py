from pgdorm.migrate._catalog import (
    HazardLevel,
    MigrationHazard,
    SchemaSnapshot,
    ViewDependencySnapshot,
)
from pgdorm.migrate._plan._op_base import is_safe_type_widening, is_volatile_default
from pgdorm.migrate._plan._ops import (
    AlterColumnType,
    DropColumn,
    DropTable,
    MigrationOp,
)

__all__ = [
    "analyze_op_hazards",
    "is_safe_type_widening",
    "is_volatile_default",
    "view_dependency_hazards",
]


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
