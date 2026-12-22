"""Unit tests for multi-line migration rendering, CreatePolicy rendering, and CreatePartitions."""

import ast
from datetime import UTC, datetime
from typing import Any

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from tests.test_support.dorm import DoorEvent, Dormitory, Guest, Region, Room
from tests.test_support.rbac_fixtures import APP_ROLE, Document, Member, Workspace

pytestmark = pytest.mark.unit


def _exec_migration(
    src: str, var_name: str, extra_ns: dict[str, Any] | None = None
) -> pgm.Migration:
    ast.parse(src)
    ns: dict[str, Any] = dict(extra_ns or {})  # typing-boundary: exec namespace dict
    exec(src, ns)  # noqa: S102
    mig = ns[var_name]
    assert isinstance(mig, pgm.Migration)
    return mig


def test_render_python_migration_multiline_readable_and_roundtrip() -> None:
    empty = pgm.SchemaSnapshot(schema="core", tables={})
    desired = pgm.snapshot_from_tables(Region, Dormitory, Room, Guest, schema="core")
    ops = pgm.diff_snapshots(empty, desired)
    plan = pgm.compile_plan(ops, schema="core", version="20261220_aaaaaa", title="init_dorm")
    rendered = pgm.render_python_migration(plan, var_name="M_INIT")

    lines = rendered.splitlines()
    # Multi-line output breaks TableSnapshot dicts across clean indented lines (not multi-KB blobs)
    assert len(lines) > 60
    assert max(len(ln) for ln in lines) <= 105
    assert "pgm.TableSnapshot.from_dict(\n" in rendered
    assert '        pgm.CreateSchema(schema="core", if_not_exists=True),' in rendered

    rehydrated = _exec_migration(rendered, "M_INIT")
    assert rehydrated.ops == plan.ops
    assert rehydrated.checksum == plan.checksum

    # Empty plan renders compact `ops=(),`
    empty_plan = pgm.compile_plan((), schema="core", version="20261220_aaaaab", title="noop")
    empty_src = pgm.render_python_migration(empty_plan, var_name="M_NOOP")
    assert "    ops=()," in empty_src
    assert _exec_migration(empty_src, "M_NOOP").ops == ()


def test_render_python_migration_handles_quotes_run_python_and_policies() -> None:
    async def _backfill_long_migration_name(tx: pg.Transaction) -> None:
        del tx

    pol_op = pgm.CreatePolicy(
        table=Document,
        name="workspace_doc_select",
        cmd=pgm.enums.PolicyCmd.SELECT,
        permissive=False,
        roles=(APP_ROLE, "PUBLIC"),
        using=Document.is_public.is_true(),
    )
    quoted_col = pgm.AddColumn(
        table=Room,
        column=pgm.ColumnSnapshot(
            name="meta",
            pg_type="jsonb",
            nullable=False,
            default_sql='\'{"kind":"srv","note":"it\'\'s"}\'::jsonb',
            comment='Room "meta" note',
        ),
    )
    run_py = pgm.RunPython(
        name="backfill_room_metadata_across_all_dormitories_in_region",
        fn=_backfill_long_migration_name,
        atomic=False,
        target_table="ops.room",
    )
    plan = pgm.compile_plan(
        (pol_op, quoted_col, run_py),
        schema="workspace",
        version="20261220_aaaaac",
        title="rls_meta",
    )
    rendered = pgm.render_python_migration(plan, var_name="M_RLS")

    assert "pgm.CreatePolicy(" in rendered
    assert "pgm.PolicySnapshot.from_dict(" in rendered
    assert "pgm.RunPython(\n" in rendered
    assert 'target_table="ops.room"' in rendered

    rehydrated = _exec_migration(
        rendered,
        "M_RLS",
        extra_ns={"_backfill_long_migration_name": _backfill_long_migration_name},
    )
    assert rehydrated.ops == plan.ops
    assert rehydrated.checksum == plan.checksum

    # Full declarative RBAC + RLS schema diff renders cleanly without importing models.py
    rbac_des = pgm.snapshot_from_tables(
        Workspace, Member, Document, schema="workspace", roles=(APP_ROLE,)
    )
    rbac_ops = pgm.diff_snapshots(pgm.SchemaSnapshot(schema="workspace", tables={}), rbac_des)
    rbac_plan = pgm.compile_plan(
        rbac_ops, schema="workspace", version="20261220_aaaaad", title="init_rbac"
    )
    rbac_src = pgm.render_python_migration(rbac_plan, var_name="M_RBAC")
    rbac_mig = _exec_migration(rbac_src, "M_RBAC")
    assert rbac_mig.ops == rbac_plan.ops
    assert any(isinstance(op, pgm.CreatePolicy) for op in rbac_mig.ops)


def test_create_partitions_spec_compile_order_render_and_validation() -> None:
    q1 = pg.PartitionBounds.range(
        datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 4, 1, tzinfo=UTC)
    )
    q2 = pg.PartitionBounds.range(
        datetime(2026, 4, 1, tzinfo=UTC), datetime(2026, 7, 1, tzinfo=UTC)
    )
    default_b = pg.PartitionBounds.default()

    part_op = pgm.CreatePartitions(
        table=DoorEvent,
        partitions=(
            ("door_event_2026_q1", q1),
            pgm.PartitionSpec.from_bounds("door_event_2026_q2", q2),
            ("door_event_default", default_b),
        ),
    )
    assert part_op.table == "security.door_event"
    assert len(part_op.partitions) == 3
    assert (
        part_op.partitions[0].for_values
        == "FROM ('2026-01-01T00:00:00+00:00') TO ('2026-04-01T00:00:00+00:00')"
    )
    assert part_op.partitions[2].is_default is True
    assert part_op.partitions[2].for_values is None

    # PartitionSpec round-trips via to_dict / from_dict
    for spec in part_op.partitions:
        assert pgm.PartitionSpec.from_dict(spec.to_dict()) == spec

    # Topological ordering places CreateTable before CreatePartitions regardless of input order
    door_snap = pgm.snapshot_from_tables(DoorEvent, schema="security").tables["door_event"]
    create_tbl = pgm.CreateTable(table=door_snap)
    ordered = pgm.order_ops_by_dependencies((part_op, create_tbl), schema="security")
    assert [op.op_kind for op in ordered] == ["create_table", "create_partitions"]

    # Compilation emits typed CREATE TABLE ... PARTITION OF ... DDL statements
    plan = pgm.compile_plan(
        (create_tbl, part_op), schema="security", version="20261220_aaaaae", title="door_partitions"
    )
    part_sqls = [s.sql or "" for s in plan.steps if s.op_kind == "create_partitions"]
    assert len(part_sqls) == 3
    assert (
        "CREATE TABLE IF NOT EXISTS security.door_event_2026_q1 PARTITION OF security.door_event"
        in part_sqls[0]
    )
    assert (
        "FOR VALUES FROM ('2026-01-01T00:00:00+00:00') TO ('2026-04-01T00:00:00+00:00')"
        in part_sqls[0]
    )
    assert (
        "CREATE TABLE IF NOT EXISTS security.door_event_default "
        "PARTITION OF security.door_event DEFAULT"
    ) in part_sqls[2]

    # Multi-line rendering round-trips CreatePartitions & PartitionSpec cleanly
    rendered = pgm.render_python_migration(plan, var_name="M_PARTS")
    assert "pgm.CreatePartitions(" in rendered
    assert "pgm.PartitionSpec(" in rendered
    rehydrated = _exec_migration(rendered, "M_PARTS")
    assert rehydrated.ops == plan.ops
    assert rehydrated.checksum == plan.checksum

    # Explicit schema override, LIST/HASH bounds, and overlong partition name rejection
    overlong_op = pgm.CreatePartitions(
        table="events_by_region",
        schema="analytics",
        partitions=(("events_long_" + "x" * 60, pg.PartitionBounds.list("us")),),
        if_not_exists=False,
    )
    assert any(h.code == "identifier_too_long" for h in overlong_op.hazards(is_new_table=False))
    with pytest.raises(ValueError, match="63"):
        pgm.compile_plan((overlong_op,), schema="public")

    list_op = pgm.CreatePartitions(
        table="events_by_region",
        schema="analytics",
        partitions=(("events_eu", pg.PartitionBounds.list("eu", "uk")),),
        if_not_exists=False,
    )
    list_plan = pgm.compile_plan((list_op,), schema="public")
    assert "CREATE TABLE analytics.events_eu PARTITION OF analytics.events_by_region" in (
        list_plan.steps[0].sql or ""
    )
    assert "FOR VALUES IN ('eu', 'uk')" in (list_plan.steps[0].sql or "")

    hash_op = pgm.CreatePartitions(
        table="sharded_items",
        partitions=(("sharded_items_0", pg.PartitionBounds.hash(modulus=2, remainder=0)),),
    )
    hash_plan = pgm.compile_plan((hash_op,), schema="public")
    assert "WITH (MODULUS 2, REMAINDER 0)" in (hash_plan.steps[0].sql or "")

    # Compact snapshots (<= 3 scalar fields) round-trip cleanly with single-line dict payload
    chk_plan = pgm.compile_plan(
        (pgm.AddCheck(table="t", check=pgm.CheckSnapshot(name="c", expr_sql="x>0")),),
        schema="public",
        version="20261220_aaaaaf",
        title="compact_check",
    )
    chk_src = pgm.render_python_migration(chk_plan, var_name="M_CHK")
    assert '{"name": "c", "expr_sql": "x>0", "validated": True}' in chk_src
    assert _exec_migration(chk_src, "M_CHK").ops == chk_plan.ops

    # Validation error branches
    with pytest.raises(ValueError, match="non-empty partition `name`"):
        pgm.PartitionSpec(name="  ", is_default=True)
    with pytest.raises(ValueError, match="cannot also specify `for_values`"):
        pgm.PartitionSpec(name="p_def", for_values="IN (1)", is_default=True)
    with pytest.raises(ValueError, match="requires non-empty `for_values`"):
        pgm.PartitionSpec(name="p_bad", for_values=None, is_default=False)
    with pytest.raises(TypeError, match="expected PartitionBounds"):
        pgm.PartitionSpec.from_bounds("p_bad", "IN (1)")  # ty: ignore[invalid-argument-type]
    with pytest.raises(pg.SchemaLintError, match="not declared with `partition_by=`"):
        pgm.CreatePartitions(table=Region, partitions=(("region_p0", default_b),))
    with pytest.raises(ValueError, match="does not match parent table"):
        pgm.CreatePartitions(
            table=DoorEvent,
            partitions=(("door_event_list", pg.PartitionBounds.list("a")),),
        )
    with pytest.raises(ValueError, match="non-empty schema name"):
        pgm.CreatePartitions(table="t", schema="  ", partitions=(("p0", default_b),))
    with pytest.raises(TypeError, match="expects a sequence"):
        pgm.CreatePartitions(table="t", partitions="bad")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="entries must be PartitionSpec"):
        pgm.CreatePartitions(table="t", partitions=(123,))  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="Duplicate partition name"):
        pgm.CreatePartitions(
            table="t",
            partitions=(("p0", default_b), ("p0", default_b)),
        )
    with pytest.raises(ValueError, match="at least one partition specification"):
        pgm.CreatePartitions(table="t", partitions=())


def test_append_only_trigger_ops_compile_order_render_replay_and_validation() -> None:
    create_trg = pgm.CreateAppendOnlyTrigger(table=DoorEvent)
    assert create_trg.table == "security.door_event"
    assert create_trg.name == "trg_door_event_append_only"
    assert create_trg.function_name == "fn_door_event_append_only"
    assert create_trg.message is None
    assert create_trg.schema is None

    drop_trg = pgm.DropAppendOnlyTrigger(table=DoorEvent)
    assert drop_trg.table == "security.door_event"
    assert drop_trg.name == "trg_door_event_append_only"
    assert drop_trg.function_name == "fn_door_event_append_only"
    assert drop_trg.if_exists is True

    # Topological ordering: CreateTable -> DropAppendOnlyTrigger -> CreateAppendOnlyTrigger
    log_snap = pgm.snapshot_from_tables(DoorEvent, schema="security").tables["door_event"]
    create_tbl = pgm.CreateTable(table=log_snap)
    ordered = pgm.order_ops_by_dependencies((create_trg, create_tbl), schema="security")
    assert [op.op_kind for op in ordered] == ["create_table", "create_append_only_trigger"]

    reinstall_ordered = pgm.order_ops_by_dependencies(
        (create_trg, drop_trg, create_tbl), schema="security"
    )
    assert [op.op_kind for op in reinstall_ordered] == [
        "create_table",
        "drop_append_only_trigger",
        "create_append_only_trigger",
    ]

    # Compile defaults (new table -> SAFE) and hostile custom message (existing -> LOCK_SENSITIVE)
    new_plan = pgm.compile_plan(
        (create_tbl, create_trg),
        schema="security",
        version="20261220_aaaab1",
        title="install_append_only",
    )
    trg_steps = [s for s in new_plan.steps if s.op_kind == "create_append_only_trigger"]
    assert len(trg_steps) == 2
    assert trg_steps[0].lock_mode is pgm.LockMode.NONE
    assert trg_steps[1].lock_mode is pgm.LockMode.SHARE_ROW_EXCLUSIVE
    assert trg_steps[1].hazard_level is pgm.HazardLevel.SAFE
    assert "CREATE OR REPLACE FUNCTION security.fn_door_event_append_only()" in (
        trg_steps[0].sql or ""
    )
    assert "SET search_path = ''" in (trg_steps[0].sql or "")
    assert "BEFORE UPDATE OR DELETE ON security.door_event" in (trg_steps[1].sql or "")

    custom_create = pgm.CreateAppendOnlyTrigger(
        table="audit_events",
        schema="compliance",
        name="trg_audit_immutable",
        function_name="fn_audit_immutable",
        message="$pgdorm$ Don't mutate audit_events!",
    )
    custom_drop = pgm.DropAppendOnlyTrigger(
        table="audit_events",
        schema="compliance",
        name="trg_audit_immutable",
        function_name="fn_audit_immutable",
        if_exists=False,
    )
    existing_plan = pgm.compile_plan(
        (custom_create,),
        schema="public",
        version="20261220_aaaab2",
        title="custom_append_only",
    )
    assert existing_plan.steps[1].hazard_level is pgm.HazardLevel.LOCK_SENSITIVE
    assert existing_plan.steps[1].retry_on_lock_timeout is True
    assert "$pgdorm_1$" in (existing_plan.steps[0].sql or "")

    drop_plan = pgm.compile_plan(
        (custom_drop,),
        schema="public",
        version="20261220_aaaab3",
        title="drop_append_only",
    )
    assert any(
        h.code == "drop_append_only_trigger" and h.level is pgm.HazardLevel.BREAKING
        for h in drop_plan.hazards
    )
    assert drop_plan.steps[0].sql == "DROP TRIGGER trg_audit_immutable ON compliance.audit_events"
    assert drop_plan.steps[1].sql == "DROP FUNCTION compliance.fn_audit_immutable()"
    assert drop_plan.steps[0].lock_mode is pgm.LockMode.ACCESS_EXCLUSIVE

    # Overlong custom trigger & function names trigger identifier_too_long hazards
    long_op = pgm.CreateAppendOnlyTrigger(
        table="audit_events",
        name="trg_" + "a" * 64,
        function_name="fn_" + "b" * 64,
    )
    long_plan = pgm.compile_plan((long_op,), schema="public")
    assert sum(1 for h in long_plan.hazards if h.code == "identifier_too_long") == 2

    # Multi-line rendering & replay round-trip cleanly (including mixed-quote Ruff parity)
    quote_plan = pgm.compile_plan(
        (
            pgm.CreateAppendOnlyTrigger(
                table="audit_events",
                message='Don\'t mutate "audit"!',
            ),
            pgm.CreateAppendOnlyTrigger(
                table="audit_notes",
                message="Don't touch 'audit' \"now\"!",
            ),
        ),
        schema="public",
        version="20261220_aaaab5",
        title="mixed_quotes",
    )
    quote_src = pgm.render_python_migration(quote_plan, var_name="M_QUOTES")
    assert """message='Don\\'t mutate "audit"!'""" in quote_src
    assert '''message="Don't touch 'audit' \\"now\\"!"''' in quote_src
    assert _exec_migration(quote_src, "M_QUOTES").ops == quote_plan.ops

    for plan, var in (
        (new_plan, "M_TRG_NEW"),
        (existing_plan, "M_TRG_CUST"),
        (drop_plan, "M_TRG_DR"),
    ):
        src = pgm.render_python_migration(plan, var_name=var)
        rehydrated = _exec_migration(src, var)
        assert rehydrated.ops == plan.ops
        assert rehydrated.checksum == plan.checksum

    mig_replay = pgm.Migration(
        version="20261220_aaaab4",
        title="replay_append_only",
        ops=(create_tbl, create_trg, drop_trg),
    )
    replayed = pgm.replay_migrations_to_snapshot((mig_replay,), schema="security")
    assert "door_event" in replayed.tables

    # Validation errors
    with pytest.raises(ValueError, match="non-empty PostgreSQL identifier"):
        pgm.CreateAppendOnlyTrigger(table="audit_events", name="  ")
    with pytest.raises(ValueError, match="non-empty PostgreSQL identifier"):
        pgm.CreateAppendOnlyTrigger(table="audit_events", function_name="fn\x00bad")
    with pytest.raises(ValueError, match="non-empty string without NUL bytes"):
        pgm.CreateAppendOnlyTrigger(table="audit_events", message="   ")
    with pytest.raises(ValueError, match="non-empty string without NUL bytes"):
        pgm.CreateAppendOnlyTrigger(table="audit_events", message="bad\x00msg")
    with pytest.raises(ValueError, match="non-empty schema name"):
        pgm.CreateAppendOnlyTrigger(table="audit_events", schema=" ")
    with pytest.raises(ValueError, match="non-empty PostgreSQL identifier"):
        pgm.DropAppendOnlyTrigger(table="audit_events", name="")
    with pytest.raises(ValueError, match="non-empty schema name"):
        pgm.DropAppendOnlyTrigger(table="audit_events", schema="bad\x00sch")
