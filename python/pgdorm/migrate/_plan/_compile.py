"""Plan compiler converting typed `MigrationOp` sequences into a hazard-checked `MigrationPlan`."""

from collections.abc import Sequence
from dataclasses import replace

from pgdorm.migrate._catalog import (
    DdlAction,
    HasSchemaAttr,
    HasTableAttr,
    MigrationError,
    MigrationHazard,
    MigrationPlan,
    MigrationStep,
    SchemaSnapshot,
)
from pgdorm.migrate._plan._diff_rbac import full_role_revocation_hazards
from pgdorm.migrate._plan._op_base import PlanOp, resolve_op_target
from pgdorm.migrate._plan._ops_col_alter import AlterColumnType
from pgdorm.migrate._plan._ops_constraints import AddUnique
from pgdorm.migrate._plan._ops_constraints_misc import DropConstraint
from pgdorm.migrate._plan._ops_index import CreateIndex, DropIndex
from pgdorm.migrate._plan._ops_table import CreateTable, RenameTable
from pgdorm.migrate._plan._versioning import (
    Migration,
    compute_checksum,
    format_migration_slug,
    new_migration_version,
)
from pgdorm.migrate.enums import ConstraintKind, HazardLevel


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
        op.schema if isinstance(op, HasSchemaAttr) and isinstance(op.schema, str) else None
    )
    if isinstance(op, HasTableAttr) and isinstance(op.table, str):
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


def _is_drop_idx_or_unique(op: PlanOp) -> bool:
    return isinstance(op, DropIndex) or (
        isinstance(op, DropConstraint) and op.constraint_kind is ConstraintKind.UNIQUE
    )


def _make_unindexed_window_hazard(table: str, op: CreateIndex | AddUnique) -> MigrationHazard:
    obj_name = op.index.name if isinstance(op, CreateIndex) else op.unique.name
    is_uq = op.index.unique if isinstance(op, CreateIndex) else True
    kind_msg = "uniqueness protection" if is_uq else "index coverage"
    return MigrationHazard(
        level=HazardLevel.LOCK_SENSITIVE,
        code="unindexed_type_change_window",
        message=(
            f"Table '{table}' temporarily has no {kind_msg} between dropping the "
            f"old index/constraint for type change and concurrently building '{obj_name}'"
        ),
        table=table,
    )


def _unindexed_type_change_hazards(
    ops: tuple[PlanOp, ...],
    schema: str,
    *,
    online: bool,
    current_snapshot: SchemaSnapshot | None,
    target_snapshot: SchemaSnapshot | None,
) -> list[MigrationHazard]:
    if not online:
        return []
    dropped_before: set[tuple[str, str]] = set()
    altered_after_drop: set[tuple[str, str]] = set()
    hazards: list[MigrationHazard] = []
    for op in ops:
        if _is_drop_idx_or_unique(op):
            assert isinstance(op, (DropIndex, DropConstraint))
            tkey = resolve_op_target(
                op.table, schema, current=current_snapshot, target=target_snapshot
            )
            dropped_before.add(tkey)
        elif isinstance(op, AlterColumnType):
            tkey = resolve_op_target(
                op.table, schema, current=current_snapshot, target=target_snapshot
            )
            if tkey in dropped_before:
                altered_after_drop.add(tkey)
        elif isinstance(op, (CreateIndex, AddUnique)):
            tkey = resolve_op_target(
                op.table, schema, current=current_snapshot, target=target_snapshot
            )
            if tkey in altered_after_drop:
                hazards.append(_make_unindexed_window_hazard(tkey[1], op))
    return hazards


_PROTECTION_DROP_KINDS: frozenset[str] = frozenset(
    {"drop_policy", "drop_constraint", "drop_not_null", "disable_rls"}
)
_PROTECTION_ADD_KINDS: frozenset[str] = frozenset(
    {
        "create_policy",
        "add_check",
        "add_foreign_key",
        "add_unique",
        "add_exclude",
        "set_not_null",
        "enable_rls",
    }
)
_TX_BARRIER_KINDS: frozenset[str] = frozenset(
    {"rename_table", "rename_column", "alter_column_type", "drop_table", "drop_schema"}
)


def _step_protection_event(step: MigrationStep) -> str | None:
    if step.op_kind in _PROTECTION_DROP_KINDS:
        return "drop"
    if step.op_kind in _PROTECTION_ADD_KINDS:
        return "add"
    if step.op_kind == "set_append_only" and isinstance(step.action, DdlAction):
        up_sql = step.action.ddl.sql.upper()
        if "DROP TRIGGER" in up_sql:
            return "drop"
        if "CREATE TRIGGER" in up_sql or "CREATE OR REPLACE TRIGGER" in up_sql:
            return "add"
    return None


def _make_unprotected_hazard(tbl: str) -> MigrationHazard:
    return MigrationHazard(
        level=HazardLevel.LOCK_SENSITIVE,
        code="unprotected_window_across_tx",
        table=tbl,
        message=(
            f"Drops and recreates protection on {tbl} across separate "
            "transactions; if an intermediate step fails, the table stays "
            "unprotected. Pass Migration(..., atomic=True) to execute all "
            "steps in one transaction."
        ),
    )


def _unprotected_window_hazards(steps: Sequence[MigrationStep]) -> list[MigrationHazard]:
    dropped_tx: dict[str, int] = {}
    warned: set[str] = set()
    hazards: list[MigrationHazard] = []
    tx_idx = 0
    for step in steps:
        if not step.transactional or step.separate_tx or step.op_kind in _TX_BARRIER_KINDS:
            tx_idx += 1
        tbl = step.target_table
        event = _step_protection_event(step) if tbl else None
        if tbl and event == "drop":
            dropped_tx.setdefault(tbl, tx_idx)
        elif (
            tbl
            and event == "add"
            and tbl in dropped_tx
            and tx_idx > dropped_tx[tbl]
            and tbl not in warned
        ):
            warned.add(tbl)
            dropped_tx.pop(tbl, None)
            hazards.append(_make_unprotected_hazard(tbl))
        if not step.transactional or step.separate_tx:
            tx_idx += 1
    return hazards


def compile_migration(
    mig: Migration,
    *,
    schema: str = "public",
    online: bool = True,
) -> MigrationPlan:
    """Compile a versioned `Migration` (validating and marking `atomic=True` if requested)."""
    plan = compile_plan(mig.ops, schema=schema, version=mig.version, title=mig.title, online=online)
    if not mig.atomic:
        return plan
    for step in plan.steps:
        if not step.transactional:
            raise MigrationError(
                f"Migration(atomic=True) cannot run non-transactional step "
                f"'{step.description}' ({step.op_kind}) inside a single transaction"
            )
    filtered = tuple(h for h in plan.hazards if h.code != "unprotected_window_across_tx")
    return replace(plan, atomic=True, hazards=filtered)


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

    all_hazards.extend(
        _unindexed_type_change_hazards(
            op_tuple,
            schema,
            online=online,
            current_snapshot=current_snapshot,
            target_snapshot=target_snapshot,
        )
    )
    all_hazards.extend(_unprotected_window_hazards(all_steps))
    if current_snapshot is not None and target_snapshot is not None:
        all_hazards.extend(full_role_revocation_hazards(current_snapshot, target_snapshot))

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
