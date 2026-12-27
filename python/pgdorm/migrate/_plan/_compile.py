"""Plan compiler converting typed `MigrationOp` sequences into a hazard-checked `MigrationPlan`."""

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from pgdorm.migrate._catalog import (
    MigrationHazard,
    MigrationPlan,
    MigrationStep,
    SchemaSnapshot,
)
from pgdorm.migrate._plan._op_base import PlanOp, resolve_op_target
from pgdorm.migrate._plan._ops_index import DropIndex
from pgdorm.migrate._plan._ops_table import CreateTable, RenameTable
from pgdorm.migrate._plan._versioning import (
    compute_checksum,
    format_migration_slug,
    new_migration_version,
)


@runtime_checkable
class _HasSchemaAttr(Protocol):
    schema: str | None


@runtime_checkable
class _HasTableAttr(Protocol):
    table: object


def _collect_invalid_index_names(
    current_snapshot: SchemaSnapshot | None,
) -> set[tuple[str, str]]:
    if current_snapshot is None:
        return set()
    return {
        (tbl_snap.schema or current_snapshot.schema, ix.name)
        for tbl_snap in current_snapshot.tables.values()
        for ix in tbl_snap.indexes
        if not ix.valid
    }


def _track_op_target(
    op: PlanOp,
    schema: str,
    created_tables: set[tuple[str, str]],
    *,
    current_snapshot: SchemaSnapshot | None,
    target_snapshot: SchemaSnapshot | None,
) -> tuple[str, bool]:
    if isinstance(op, CreateTable):
        sch = op.table.schema or schema
        created_tables.add((sch, op.table.name))
        return sch, True
    explicit_str = (
        op.schema if isinstance(op, _HasSchemaAttr) and isinstance(op.schema, str) else None
    )
    if isinstance(op, _HasTableAttr) and isinstance(op.table, str):
        sch, bare = resolve_op_target(
            op.table,
            schema,
            explicit_schema=explicit_str,
            current=current_snapshot,
            target=target_snapshot,
        )
        return sch, (sch, bare) in created_tables
    if isinstance(op, RenameTable):
        old_sch, old_bare = resolve_op_target(
            op.old_name,
            schema,
            explicit_schema=explicit_str,
            current=current_snapshot,
            target=target_snapshot,
        )
        new_sch, new_bare = resolve_op_target(
            op.new_name,
            old_sch,
            explicit_schema=explicit_str,
            current=current_snapshot,
            target=target_snapshot,
        )
        if (old_sch, old_bare) in created_tables:
            created_tables.add((new_sch, new_bare))
            return new_sch, True
        return old_sch, False
    return explicit_str or schema, False


def _op_hazards(
    op: PlanOp,
    sch: str,
    *,
    is_new: bool,
    invalid_idx_names: set[tuple[str, str]],
) -> tuple[MigrationHazard, ...]:
    if isinstance(op, DropIndex) and (sch, op.name) in invalid_idx_names:
        return ()
    return op.hazards(is_new_table=is_new)


def compile_plan(
    ops: Sequence[PlanOp],
    *,
    schema: str = "public",
    version: str | None = None,
    title: str = "migration",
    online: bool = True,
    current_snapshot: SchemaSnapshot | None = None,
    target_snapshot: SchemaSnapshot | None = None,
    schemas: tuple[str, ...] = (),
) -> MigrationPlan:
    """Compile typed `MigrationOp`s into ordered executable steps, hazards, and checksum."""
    op_tuple = tuple(ops)
    ver = version if version is not None else new_migration_version()
    slug = format_migration_slug(ver, title)
    checksum = compute_checksum(ver, op_tuple)

    created_tables: set[tuple[str, str]] = set()
    all_steps: list[MigrationStep] = []
    all_hazards: list[MigrationHazard] = []
    invalid_idx_names = _collect_invalid_index_names(current_snapshot)

    for op in op_tuple:
        sch, is_new = _track_op_target(
            op,
            schema,
            created_tables,
            current_snapshot=current_snapshot,
            target_snapshot=target_snapshot,
        )
        all_hazards.extend(_op_hazards(op, sch, is_new=is_new, invalid_idx_names=invalid_idx_names))
        all_steps.extend(
            op.compile_steps(
                schema,
                online=online,
                is_new_table=is_new,
                current=current_snapshot,
                target=target_snapshot,
            )
        )

    before_hash = current_snapshot.canonical_hash() if current_snapshot is not None else None
    after_hash = target_snapshot.canonical_hash() if target_snapshot is not None else None
    eff_schemas = schemas or (target_snapshot.schemas if target_snapshot else (schema,))

    return MigrationPlan(
        version=ver,
        title=title,
        schema=schema,
        slug=slug,
        checksum=checksum,
        ops=op_tuple,
        steps=tuple(all_steps),
        hazards=tuple(all_hazards),
        before_snapshot_hash=before_hash,
        after_snapshot_hash=after_hash,
        schemas=eff_schemas,
    )
