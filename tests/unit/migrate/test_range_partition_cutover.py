"""Unit tests for safe partitioning refusal, new partition DDL ops, and zero-copy RANGE cutover."""

import importlib
from dataclasses import replace
from datetime import UTC, datetime

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.migrate.enums import GrantTargetKind, PartitionStrategy, Privilege

pytestmark = pytest.mark.unit


def _base_event_table(*, partitioned: bool = False) -> pgdm.TableSnapshot:
    return pgdm.TableSnapshot(
        name="event",
        schema="ops",
        columns=(
            pgdm.ColumnSnapshot(
                name="event_id",
                pg_type="bigint",
                nullable=False,
                primary_key=True,
                identity=True,
            ),
            pgdm.ColumnSnapshot(
                name="at",
                pg_type="timestamptz",
                nullable=False,
                primary_key=partitioned,
            ),
            pgdm.ColumnSnapshot(name="payload", pg_type="text", nullable=False),
        ),
        primary_key_name="event_pkey",
        primary_key_columns=("event_id", "at") if partitioned else ("event_id",),
        indexes=(pgdm.IndexSnapshot(name="ix__event__payload", columns=("payload",)),),
        partition_by=(
            pgdm.PartitionSnapshot(strategy=PartitionStrategy.RANGE, columns=("at",))
            if partitioned
            else None
        ),
    )


def test_diff_refuses_partition_change_and_detect_drift_reports_mismatch() -> None:
    cur = pgdm.SchemaSnapshot(schema="ops", tables={"event": _base_event_table(partitioned=False)})
    des = pgdm.SchemaSnapshot(schema="ops", tables={"event": _base_event_table(partitioned=True)})

    with pytest.raises(pgdm.MigrationError, match="Cannot change partitioning") as exc_info:
        pgdm.diff_snapshots(cur, des)
    msg = str(exc_info.value)
    assert "allow_destructive=True" in msg
    assert "plan_range_partition_cutover" in msg

    # detect_drift reports a partition_by_mismatch item cleanly instead of crashing
    drift = pgdm.detect_drift(des, cur)
    assert not drift.in_sync
    assert any(it.kind == "partition_by_mismatch" and it.table == "event" for it in drift.items)


def test_new_typed_ops_compile_render_and_replay() -> None:
    plan_mod = importlib.import_module("pgdorm.migrate._plan")
    drop_id = pgdm.DropIdentity(table="ops.event_legacy", column="event_id", if_exists=True)
    add_pk = pgdm.AddPrimaryKey(
        table="ops.event_legacy",
        name="event_legacy_pkey",
        columns=("event_id", "at"),
        using_index="uq__event__part_cutover",
    )
    attach = pgdm.AttachPartition(
        table="ops.event",
        partition="event_legacy",
        bounds=pgd.PartitionBounds.range(
            pgd.PartitionBounds.MINVALUE, datetime(2030, 1, 1, tzinfo=UTC)
        ),
    )
    sync_seq = pgdm.SyncIdentitySequence(
        table="ops.event", column="event_id", source_table="ops.event_legacy"
    )
    plan = pgdm.compile_plan((drop_id, add_pk, attach, sync_seq), schema="ops")
    sqls = [s.sql or "" for s in plan.steps]
    assert any("ALTER COLUMN event_id DROP IDENTITY IF EXISTS" in s for s in sqls)
    assert any(
        "ADD CONSTRAINT event_legacy_pkey PRIMARY KEY USING INDEX uq__event__part_cutover" in s
        for s in sqls
    )
    assert any(
        "ALTER TABLE ops.event ATTACH PARTITION ops.event_legacy FOR VALUES FROM (MINVALUE) TO ("
        in s
        for s in sqls
    )
    assert any("SELECT setval(pg_get_serial_sequence('ops.event', 'event_id')" in s for s in sqls)

    rendered = plan_mod.render_python_migration(replace(plan, atomic=True))
    assert "pgdm.DropIdentity(" in rendered
    assert "using_index=" in rendered
    assert "pgdm.AttachPartition(" in rendered
    assert "pgdm.SyncIdentitySequence(" in rendered
    assert "atomic=True," in rendered


def test_plan_range_partition_cutover_steps_hashes_and_refusals() -> None:
    grant = pgdm.GrantSnapshot(
        role="app_writer",
        target_kind=GrantTargetKind.TABLE,
        schema="ops",
        table="event",
        privileges=(Privilege.INSERT, Privilege.SELECT),
    )
    cur = pgdm.SchemaSnapshot(
        schema="ops",
        schemas=("ops",),
        tables={"event": _base_event_table(partitioned=False)},
        grants=(grant,),
    )
    des = pgdm.SchemaSnapshot(
        schema="ops",
        schemas=("ops",),
        tables={"event": _base_event_table(partitioned=True)},
        grants=(grant,),
    )
    prep, cutover = pgdm.plan_range_partition_cutover(
        cur,
        des,
        table="event",
        cut_bound=datetime(2030, 1, 1, tzinfo=UTC),
        version_prefix="20260101_aaaaaa",
    )
    assert prep.atomic is False
    assert cutover.atomic is True
    assert [op.op_kind for op in prep.ops] == ["create_index", "add_check"]
    cut_kinds = [op.op_kind for op in cutover.ops]
    assert cut_kinds[:4] == ["rename_table", "drop_identity", "drop_constraint", "add_primary_key"]
    assert "rename_index" in cut_kinds
    assert "create_table" in cut_kinds
    assert "grant_table" in cut_kinds
    assert "sync_identity_sequence" in cut_kinds
    assert "attach_partition" in cut_kinds
    assert "create_partitions" in cut_kinds
    assert cut_kinds[-1] == "drop_constraint"

    # Replaying prep + cutover reaches the exact target snapshot hash!
    replayed = pgdm.replay_migrations_to_snapshot((prep, cutover), schema="ops", base_snapshot=cur)
    assert replayed.canonical_hash() == des.canonical_hash()
    assert cutover.after_snapshot_hash == des.canonical_hash()

    # Compiling cutover with atomic=True succeeds (every step is transactional)
    plan_mod = importlib.import_module("pgdorm.migrate._plan")
    compiled_cutover = plan_mod.compile_migration(cutover, schema="ops", online=True)
    assert compiled_cutover.atomic is True

    # Refusal 1: HASH partitioning
    des_hash = pgdm.SchemaSnapshot(
        schema="ops",
        tables={
            "event": replace(
                _base_event_table(partitioned=True),
                partition_by=pgdm.PartitionSnapshot(
                    strategy=PartitionStrategy.HASH, columns=("event_id",)
                ),
            )
        },
    )
    with pytest.raises(pgdm.MigrationError, match="only supports RANGE partitioning"):
        pgdm.plan_range_partition_cutover(cur, des_hash, table="event", cut_bound=100)

    # Refusal 2: Incoming foreign key
    child = pgdm.TableSnapshot(
        name="event_note",
        schema="ops",
        columns=(
            pgdm.ColumnSnapshot(name="note_id", pg_type="bigint", nullable=False, primary_key=True),
            pgdm.ColumnSnapshot(name="event_id", pg_type="bigint", nullable=False),
        ),
        primary_key_name="event_note_pkey",
        primary_key_columns=("note_id",),
        foreign_keys=(
            pgdm.FkSnapshot(
                name="fk__event_note__event_id",
                columns=("event_id",),
                ref_schema="ops",
                ref_table="event",
                ref_columns=("event_id",),
            ),
        ),
    )
    cur_with_fk = pgdm.SchemaSnapshot(
        schema="ops",
        tables={"event": _base_event_table(partitioned=False), "event_note": child},
    )
    with pytest.raises(pgdm.MigrationError, match="incoming foreign key"):
        pgdm.plan_range_partition_cutover(
            cur_with_fk, des, table="event", cut_bound=datetime(2030, 1, 1, tzinfo=UTC)
        )
