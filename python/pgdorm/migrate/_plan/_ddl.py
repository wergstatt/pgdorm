from collections import defaultdict
from collections.abc import Sequence

from pgdorm.migrate._catalog import (
    HazardLevel,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    ViewDependencySnapshot,
)
from pgdorm.migrate._plan._manifest import MigrationPlan
from pgdorm.migrate._plan._op_base import CompileContext, hazard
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
        bare = op.table.rsplit(".", 1)[-1]
        target_desc, action = f"table '{bare}'", "Dropping"
        matched = [d for d in current.view_dependencies if d.table_name == bare]
    elif isinstance(op, (DropColumn, AlterColumnType)):
        bare = op.table.rsplit(".", 1)[-1]
        target_desc = f"column '{bare}.{op.column}'"
        action = "Dropping" if isinstance(op, DropColumn) else "Retyping"
        matched = [
            d
            for d in current.view_dependencies
            if d.table_name == bare and d.column_name == op.column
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
        hazard(
            HazardLevel.BREAKING,
            "view_dependency",
            op.table,
            f"{action} {target_desc} is blocked by dependent unmanaged {labels}; "
            "PostgreSQL rejects DDL while dependent views exist.",
            "Drop the dependent view(s) before this migration and recreate them afterward.",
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
    by_bare: dict[str, set[str]] = defaultdict(set)
    table_schemas: dict[str, str] = {}
    for snap in snaps:
        if snap is None:
            continue
        for tbl in snap.tables.values():
            if tbl.schema:
                by_bare[tbl.name].add(tbl.schema)
                table_schemas[f"{tbl.schema}.{tbl.name}"] = tbl.schema
    for bare, schemas in by_bare.items():
        if len(schemas) == 1:
            table_schemas[bare] = next(iter(schemas))
    return table_schemas


def _resolve_op_target(
    op: MigrationOp,
    *,
    schema: str,
    new_tables: set[tuple[str, str]],
    table_schemas: dict[str, str],
) -> tuple[str, bool]:
    if isinstance(op, CreateTable):
        t_sch = op.table.schema or schema
        new_tables.add((t_sch, op.table.name))
        if op.table.schema:
            table_schemas[f"{t_sch}.{op.table.name}"] = t_sch
            table_schemas.setdefault(op.table.name, t_sch)
    target = op.target_table
    if not target:
        return schema, False
    if "." in target:
        eff_schema, bare_target = target.split(".", 1)
    else:
        eff_schema, bare_target = table_schemas.get(target, schema), target
    return eff_schema, (eff_schema, bare_target) in new_tables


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
    new_tables: set[tuple[str, str]] = set()
    table_schemas = _collect_table_schemas(current_snapshot, target_snapshot)

    for op in ops:
        eff_schema, is_new = _resolve_op_target(
            op, schema=schema, new_tables=new_tables, table_schemas=table_schemas
        )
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
        if isinstance(op, RenameTable):
            ren_schema = op.schema or eff_schema
            if (ren_schema, op.old_name) in new_tables:
                new_tables.remove((ren_schema, op.old_name))
                new_tables.add((ren_schema, op.new_name))
            table_schemas[f"{ren_schema}.{op.new_name}"] = ren_schema
            table_schemas.setdefault(op.new_name, ren_schema)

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
