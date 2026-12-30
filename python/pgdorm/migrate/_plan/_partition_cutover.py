"""Zero-copy RANGE partitioning cutover planner for existing unpartitioned tables."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from pgdorm.migrate._catalog import (
    CheckSnapshot,
    IndexSnapshot,
    MigrationError,
    SchemaSnapshot,
    TableSnapshot,
)
from pgdorm.migrate._plan._diff import _ops_for_new_table, _table_key_map, _tbl_ref
from pgdorm.migrate._plan._op_base import PartitionSpec, PlanOp, TableRef, resolve_table_ref
from pgdorm.migrate._plan._ops_col_alter import DropIdentity
from pgdorm.migrate._plan._ops_con_check import AddCheck
from pgdorm.migrate._plan._ops_constraints import AddPrimaryKey
from pgdorm.migrate._plan._ops_constraints_misc import DropConstraint
from pgdorm.migrate._plan._ops_index import CreateIndex, RenameIndex
from pgdorm.migrate._plan._ops_maint import (
    AttachPartition,
    CreatePartitions,
    SyncIdentitySequence,
)
from pgdorm.migrate._plan._ops_rbac_grants import GrantTable
from pgdorm.migrate._plan._ops_table import RenameTable
from pgdorm.migrate._plan._replay import replay_migrations_to_snapshot
from pgdorm.migrate._plan._versioning import (
    Migration,
    new_migration_version,
    next_migration_version_after,
)
from pgdorm.migrate.enums import ConstraintKind, GrantTargetKind, PartitionStrategy
from pgdorm.model import PartitionBounds
from pgdorm.query._internal import Ident, render_sql_template


def _find_incoming_fks(
    current: SchemaSnapshot,
    target_key: tuple[str, str],
) -> list[str]:
    found: list[str] = []
    for (sch, tname), tbl in sorted(_table_key_map(current).items()):
        for fk in tbl.foreign_keys:
            ref_sch = fk.ref_schema or current.schema
            if (ref_sch, fk.ref_table) == target_key:
                found.append(f"{sch}.{tname}.{fk.name}")
    return found


def _parse_range_literals(bounds: PartitionBounds) -> tuple[str, str]:
    raw = bounds.values_sql or ""
    if not raw.startswith("FROM (") or ") TO (" not in raw or not raw.endswith(")"):
        raise MigrationError(f"Unexpected RANGE partition bounds SQL: {raw!r}")
    inner = raw[len("FROM (") : -1]
    lo, hi = inner.split(") TO (", 1)
    return lo, hi


def _resolve_cutover_key(
    current: SchemaSnapshot,
    cur_map: dict[tuple[str, str], TableSnapshot],
    table: TableRef,
) -> tuple[str, str]:
    raw_ref = resolve_table_ref(table)
    sch, bare = raw_ref.split(".", 1) if "." in raw_ref else (current.schema, raw_ref)
    key = (sch, bare)
    if key not in cur_map and "." not in raw_ref:
        matches = [k for k in cur_map if k[1] == bare]
        if len(matches) == 1:
            return matches[0]
    return key


def _validate_cutover_inputs(
    current: SchemaSnapshot,
    target: SchemaSnapshot,
    *,
    table: TableRef,
    cut_bound: object,
) -> tuple[tuple[str, str], TableSnapshot, TableSnapshot, str]:
    cur_map = _table_key_map(current)
    des_map = _table_key_map(target)
    key = _resolve_cutover_key(current, cur_map, table)
    sch, bare = key
    cur_tbl = cur_map.get(key)
    des_tbl = des_map.get(key)
    if cur_tbl is None:
        raise MigrationError(f"Table '{sch}.{bare}' does not exist in current snapshot")
    if des_tbl is None:
        raise MigrationError(f"Table '{sch}.{bare}' does not exist in target snapshot")
    if cur_tbl.partition_by is not None:
        raise MigrationError(f"Table '{sch}.{bare}' is already partitioned")
    if des_tbl.partition_by is None:
        raise MigrationError(f"Target table '{sch}.{bare}' is not declared with PartitionBy")
    if des_tbl.partition_by.strategy is not PartitionStrategy.RANGE:
        strat = des_tbl.partition_by.strategy.value
        raise MigrationError(
            f"Zero-copy partition cutover on '{sch}.{bare}' only supports RANGE partitioning "
            f"(got {strat}); HASH and LIST partitioning require a data-copy migration"
        )
    if len(des_tbl.partition_by.columns) != 1:
        raise MigrationError(
            f"Zero-copy partition cutover on '{sch}.{bare}' supports a single RANGE partition key"
        )
    incoming = _find_incoming_fks(current, key)
    if incoming:
        fk_list = ", ".join(incoming)
        raise MigrationError(
            f"Cannot run zero-copy partition cutover on '{sch}.{bare}': incoming foreign key(s) "
            f"reference this table ({fk_list}). Drop or migrate referencing foreign keys first."
        )
    if cut_bound is None:
        raise MigrationError("cut_bound is required for zero-copy RANGE partition cutover")
    key_col = des_tbl.partition_by.columns[0]
    cur_cols = cur_tbl.column_map()
    if key_col not in cur_cols:
        raise MigrationError(
            f"Partition key column '{key_col}' does not exist on current table '{sch}.{bare}'"
        )
    if not des_tbl.primary_key_columns or any(
        c not in cur_cols for c in des_tbl.primary_key_columns
    ):
        raise MigrationError(
            f"Target primary key columns {des_tbl.primary_key_columns} must exist on '{sch}.{bare}'"
        )
    return key, cur_tbl, des_tbl, key_col


def _build_check_expr(key_col: str, lo_lit: str, hi_lit: str, *, key_nullable: bool) -> str:
    qcol = render_sql_template(t"{Ident(key_col)}")
    clauses: list[str] = []
    if lo_lit == "MINVALUE":
        if key_nullable:
            clauses.append(f"{qcol} IS NOT NULL")
    else:
        clauses.append(f"{qcol} >= {lo_lit}")
    if hi_lit != "MAXVALUE":
        clauses.append(f"{qcol} < {hi_lit}")
    if not clauses:
        raise MigrationError("Zero-copy RANGE partition cutover requires a finite cut_bound")
    return " AND ".join(clauses)


def _rename_colliding_indexes(
    cur_tbl: TableSnapshot,
    des_tbl: TableSnapshot,
    *,
    archive_ref: str,
    archive_name: str,
) -> list[PlanOp]:
    des_idx_names = {ix.name for ix in des_tbl.indexes}
    ops: list[PlanOp] = []
    for ix in cur_tbl.indexes:
        if ix.name in des_idx_names:
            new_idx_name = f"{ix.name}_{archive_name}"[:63]
            ops.append(RenameIndex(table=archive_ref, old_name=ix.name, new_name=new_idx_name))
    return ops


def _target_table_grants(
    target: SchemaSnapshot,
    *,
    sch: str,
    bare: str,
    tref: str,
) -> list[PlanOp]:
    ops: list[PlanOp] = []
    for g in target.grants:
        if g.target_kind is GrantTargetKind.TABLE and g.schema == sch and g.table == bare:
            ops.append(
                GrantTable(
                    role=g.role,
                    table=tref,
                    privileges=g.privileges,
                    columns=g.columns,
                    schema=sch,
                )
            )
    return ops


def _resolve_versions(version_prefix: str | None) -> tuple[str, str]:
    v1 = version_prefix or new_migration_version()
    v2 = next_migration_version_after(v1)
    return v1, v2


@dataclass(frozen=True, kw_only=True, slots=True)
class _CutoverSpec:
    sch: str
    tref: str
    archive_name: str
    archive_ref: str
    default_name: str
    uq_idx_name: str
    ck_name: str
    bounds: PartitionBounds
    multi_schema: bool


def _build_cutover_ops(
    cur_tbl: TableSnapshot,
    des_tbl: TableSnapshot,
    target: SchemaSnapshot,
    spec: _CutoverSpec,
) -> Sequence[PlanOp]:
    ops: list[PlanOp] = [RenameTable(old_name=spec.tref, new_name=spec.archive_name)]
    for col in cur_tbl.columns:
        if col.identity:
            ops.append(DropIdentity(table=spec.archive_ref, column=col.name, if_exists=True))
    if cur_tbl.primary_key_name:
        ops.append(
            DropConstraint(
                table=spec.archive_ref,
                name=cur_tbl.primary_key_name,
                constraint_kind=ConstraintKind.PK,
            )
        )
    ops.append(
        AddPrimaryKey(
            table=spec.archive_ref,
            name=f"{spec.archive_name}_pkey"[:63],
            columns=des_tbl.primary_key_columns,
            using_index=spec.uq_idx_name,
        )
    )
    ops.extend(
        _rename_colliding_indexes(
            cur_tbl, des_tbl, archive_ref=spec.archive_ref, archive_name=spec.archive_name
        )
    )
    ops.extend(_ops_for_new_table(des_tbl, target.schema, multi_schema=spec.multi_schema))
    ops.extend(_target_table_grants(target, sch=spec.sch, bare=des_tbl.name, tref=spec.tref))
    cur_cols = cur_tbl.column_map()
    for col in des_tbl.columns:
        if col.identity and col.name in cur_cols:
            ops.append(
                SyncIdentitySequence(
                    table=spec.tref, column=col.name, source_table=spec.archive_ref
                )
            )
    ops.append(
        AttachPartition(
            table=spec.tref,
            partition=spec.archive_name,
            for_values=spec.bounds.values_sql,
        )
    )
    ops.append(
        CreatePartitions(
            table=spec.tref,
            partitions=(PartitionSpec(name=spec.default_name, is_default=True),),
        )
    )
    ops.append(
        DropConstraint(
            table=spec.archive_ref,
            name=spec.ck_name,
            constraint_kind=ConstraintKind.CHECK,
        )
    )
    return tuple(ops)


type _CutoverBound = int | str | date | datetime | Decimal | UUID


def plan_range_partition_cutover(
    current: SchemaSnapshot,
    target: SchemaSnapshot,
    *,
    table: TableRef,
    cut_bound: _CutoverBound,
    lower_bound: _CutoverBound | None = None,
    archive_partition: str | None = None,
    default_partition: str | None = None,
    version_prefix: str | None = None,
) -> tuple[Migration, Migration]:
    """Plan a zero-copy RANGE partitioning cutover as two migrations (online prep + atomic swap)."""
    (sch, bare), cur_tbl, des_tbl, key_col = _validate_cutover_inputs(
        current, target, table=table, cut_bound=cut_bound
    )
    multi_schema = len(set(current.schemas) | set(target.schemas) | {sch}) > 1
    tref = (
        f"{sch}.{bare}"
        if (multi_schema or sch != current.schema)
        else _tbl_ref(des_tbl, current.schema, multi_schema=multi_schema)
    )
    archive_name = archive_partition or f"{bare}_legacy"
    default_name = default_partition or f"{bare}_default"
    archive_ref = (
        f"{sch}.{archive_name}" if (multi_schema or sch != current.schema) else archive_name
    )
    uq_idx_name = f"uq__{bare}__part_cutover"[:63]
    ck_name = f"ck__{bare}__part_cutover"[:63]

    lo_val = PartitionBounds.MINVALUE if lower_bound is None else lower_bound
    bounds = PartitionBounds.range(lo_val, cut_bound)
    lo_lit, hi_lit = _parse_range_literals(bounds)
    key_nullable = cur_tbl.column_map()[key_col].nullable
    check_expr = _build_check_expr(key_col, lo_lit, hi_lit, key_nullable=key_nullable)

    prep_ops: tuple[PlanOp, ...] = (
        CreateIndex(
            table=tref,
            index=IndexSnapshot(
                name=uq_idx_name,
                columns=des_tbl.primary_key_columns,
                unique=True,
            ),
        ),
        AddCheck(
            table=tref,
            check=CheckSnapshot(name=ck_name, expr_sql=check_expr),
        ),
    )
    spec = _CutoverSpec(
        sch=sch,
        tref=tref,
        archive_name=archive_name,
        archive_ref=archive_ref,
        default_name=default_name,
        uq_idx_name=uq_idx_name,
        ck_name=ck_name,
        bounds=bounds,
        multi_schema=multi_schema,
    )
    cutover_ops = tuple(_build_cutover_ops(cur_tbl, des_tbl, target, spec))

    v1, v2 = _resolve_versions(version_prefix)
    prep_raw = Migration(version=v1, title=f"prep_partition_{bare}", ops=prep_ops)
    mid_snap = replay_migrations_to_snapshot(
        (prep_raw,), schema=current.schema, schemas=current.schemas, base_snapshot=current
    )
    cutover_raw = Migration(
        version=v2, title=f"cutover_partition_{bare}", ops=cutover_ops, atomic=True
    )
    final_snap = replay_migrations_to_snapshot(
        (cutover_raw,), schema=current.schema, schemas=target.schemas, base_snapshot=mid_snap
    )
    prep_mig = Migration(
        version=v1,
        title=f"prep_partition_{bare}",
        ops=prep_ops,
        before_snapshot_hash=current.canonical_hash(),
        after_snapshot_hash=mid_snap.canonical_hash(),
    )
    cutover_mig = Migration(
        version=v2,
        title=f"cutover_partition_{bare}",
        ops=cutover_ops,
        atomic=True,
        before_snapshot_hash=mid_snap.canonical_hash(),
        after_snapshot_hash=final_snap.canonical_hash(),
    )
    return prep_mig, cutover_mig
