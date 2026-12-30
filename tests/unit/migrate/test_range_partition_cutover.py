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


def test_range_partition_cutover_and_ops_maint_edge_branches() -> None:
    cut_mod = importlib.import_module("pgdorm.migrate._plan._partition_cutover")
    replay_mod = importlib.import_module("pgdorm.migrate._plan._replay")

    # _parse_range_literals rejects malformed RANGE SQL
    with pytest.raises(pgdm.MigrationError, match="Unexpected RANGE"):
        cut_mod._parse_range_literals(pgd.PartitionBounds.default())

    # _resolve_cutover_key falls back when bare name is absent or ambiguous
    res_missing = cut_mod._resolve_cutover_key(
        pgdm.SchemaSnapshot(schema="ops", tables={}), {}, "missing"
    )
    assert res_missing == (
        "ops",
        "missing",
    )

    cur_tbl = _base_event_table(partitioned=False)
    des_tbl = _base_event_table(partitioned=True)
    cur = pgdm.SchemaSnapshot(schema="ops", tables={"event": cur_tbl})
    des = pgdm.SchemaSnapshot(schema="ops", tables={"event": des_tbl})
    empty = pgdm.SchemaSnapshot(schema="ops", tables={})
    cut_dt = datetime(2030, 1, 1, tzinfo=UTC)

    with pytest.raises(pgdm.MigrationError, match="does not exist in current"):
        pgdm.plan_range_partition_cutover(empty, des, table="event", cut_bound=cut_dt)
    with pytest.raises(pgdm.MigrationError, match="does not exist in target"):
        pgdm.plan_range_partition_cutover(cur, empty, table="event", cut_bound=cut_dt)
    with pytest.raises(pgdm.MigrationError, match="already partitioned"):
        pgdm.plan_range_partition_cutover(des, des, table="event", cut_bound=cut_dt)
    with pytest.raises(pgdm.MigrationError, match="not declared with PartitionBy"):
        pgdm.plan_range_partition_cutover(cur, cur, table="event", cut_bound=cut_dt)
    des_multi = pgdm.SchemaSnapshot(
        schema="ops",
        tables={
            "event": replace(
                des_tbl,
                partition_by=pgdm.PartitionSnapshot(
                    strategy=PartitionStrategy.RANGE, columns=("at", "event_id")
                ),
            )
        },
    )
    with pytest.raises(pgdm.MigrationError, match="single RANGE partition key"):
        pgdm.plan_range_partition_cutover(cur, des_multi, table="event", cut_bound=cut_dt)
    with pytest.raises(pgdm.MigrationError, match="cut_bound is required"):
        pgdm.plan_range_partition_cutover(
            cur,
            des,
            table="event",
            cut_bound=None,  # ty: ignore[invalid-argument-type]
        )
    des_bad_key = pgdm.SchemaSnapshot(
        schema="ops",
        tables={
            "event": replace(
                des_tbl,
                partition_by=pgdm.PartitionSnapshot(
                    strategy=PartitionStrategy.RANGE, columns=("missing_col",)
                ),
            )
        },
    )
    with pytest.raises(pgdm.MigrationError, match="does not exist on current table"):
        pgdm.plan_range_partition_cutover(cur, des_bad_key, table="event", cut_bound=cut_dt)
    des_bad_pk = pgdm.SchemaSnapshot(
        schema="ops",
        tables={"event": replace(des_tbl, primary_key_columns=("missing_pk",))},
    )
    with pytest.raises(pgdm.MigrationError, match="Target primary key columns"):
        pgdm.plan_range_partition_cutover(cur, des_bad_pk, table="event", cut_bound=cut_dt)

    # _build_check_expr: nullable MINVALUE, finite lo, and unbounded error
    assert "IS NOT NULL" in cut_mod._build_check_expr(
        "at", "MINVALUE", "'2030-01-01'", key_nullable=True
    )
    assert ">=" in cut_mod._build_check_expr("at", "'2020-01-01'", "MAXVALUE", key_nullable=False)
    with pytest.raises(pgdm.MigrationError, match="finite cut_bound"):
        cut_mod._build_check_expr("at", "MINVALUE", "MAXVALUE", key_nullable=False)

    # Non-colliding index, non-matching grant, and table without primary_key_name
    cur_extra = replace(
        cur_tbl,
        primary_key_name=None,
        indexes=(
            *cur_tbl.indexes,
            pgdm.IndexSnapshot(name="ix__event__archive_only", columns=("at",)),
        ),
    )
    other_grant = pgdm.GrantSnapshot(
        role="app_role",
        target_kind=GrantTargetKind.TABLE,
        schema="ops",
        table="other_tbl",
        privileges=(Privilege.SELECT,),
    )
    _, cut_no_pk = pgdm.plan_range_partition_cutover(
        pgdm.SchemaSnapshot(schema="ops", tables={"event": cur_extra}),
        pgdm.SchemaSnapshot(schema="ops", tables={"event": des_tbl}, grants=(other_grant,)),
        table="event",
        cut_bound=cut_dt,
    )
    assert not any(
        isinstance(op, pgdm.DropConstraint) and op.name == "event_pkey" for op in cut_no_pk.ops
    )

    # detect_drift with 2 tables (1 matching, 1 non-matching) hits diff.py:614->613
    other_tbl = pgdm.TableSnapshot(
        name="other_tbl",
        schema="ops",
        columns=(pgdm.ColumnSnapshot(name="id", pg_type="bigint", primary_key=True),),
        primary_key_columns=("id",),
    )
    drift2 = pgdm.detect_drift(
        pgdm.SchemaSnapshot(schema="ops", tables={"event": des_tbl, "other_tbl": other_tbl}),
        pgdm.SchemaSnapshot(schema="ops", tables={"event": cur_tbl, "other_tbl": other_tbl}),
    )
    assert any(it.kind == "partition_by_mismatch" for it in drift2.items)

    # _ReplayState._is_attached_partition matches bare table ref across schema
    st = replay_mod._ReplayState("public", None)
    st.attached_partitions.add(("ops", "event_legacy"))
    assert st._is_attached_partition(("public", "event_legacy"), "event_legacy", None) is True

    # AttachPartition & SyncIdentitySequence & AddPrimaryKey & AlterConstraintDeferrable guards
    with pytest.raises(ValueError, match="non-empty part_schema"):
        pgdm.AttachPartition(table="ops.event", partition="p1", part_schema="  ", is_default=True)
    with pytest.raises(ValueError, match="not both"):
        pgdm.AttachPartition(
            table="ops.event", partition="p1", bounds=pgd.PartitionBounds.default(), is_default=True
        )
    ap_def = pgdm.AttachPartition(
        table="ops.event", partition="ops.p1", bounds=pgd.PartitionBounds.default()
    )
    assert ap_def.is_default is True
    assert ap_def.part_schema == "ops"
    assert ap_def.partition == "p1"
    with pytest.raises(ValueError, match="both is_default"):
        pgdm.AttachPartition(
            table="ops.event", partition="p1", for_values="DEFAULT", is_default=True
        )
    with pytest.raises(ValueError, match="requires either"):
        pgdm.AttachPartition(table="ops.event", partition="p1")
    sync_self = pgdm.SyncIdentitySequence(table="ops.event", column="event_id")
    plan_sync = pgdm.compile_plan((sync_self,), schema="ops")
    assert plan_sync.steps[0].sql is not None
    assert "pg_get_serial_sequence" in plan_sync.steps[0].sql
    op_base = importlib.import_module("pgdorm.migrate._plan._op_base")
    assert sync_self._requires(
        op_base.OpContext(
            op_kind="sync_identity_sequence", default_schema="ops", schema="ops", table="event"
        )
    )
    with pytest.raises(ValueError, match="non-empty index name"):
        pgdm.AddPrimaryKey(
            table="ops.event", name="event_pkey", columns=("event_id",), using_index="  "
        )
    with pytest.raises(ValueError, match="requires deferrable=True"):
        pgdm.AlterConstraintDeferrable(
            table="ops.event", name="fk_x", deferrable=False, initially_deferred=True
        )
