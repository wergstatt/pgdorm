"""Unit tests for multi-line migration rendering, CreatePolicy rendering, and CreatePartitions."""

import ast
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from tests.test_support.dorm import DoorEvent, Dormitory, Guest, Region, Room
from tests.test_support.rbac_fixtures import APP_ROLE, Document, Member, Workspace

pytestmark = pytest.mark.unit


def _exec_migration(
    src: str, var_name: str, extra_ns: dict[str, Any] | None = None
) -> pgdm.Migration:
    ast.parse(src)
    ns: dict[str, Any] = dict(extra_ns or {})  # typing-boundary: exec namespace dict
    exec(src, ns)  # noqa: S102
    mig = ns[var_name]
    assert isinstance(mig, pgdm.Migration)
    return mig


def test_render_python_migration_multiline_readable_and_roundtrip() -> None:
    empty = pgdm.SchemaSnapshot(schema="core", tables={})
    desired = pgdm.snapshot_from_tables(Region, Dormitory, Room, Guest, schema="core")
    ops = pgdm.diff_snapshots(empty, desired)
    plan = pgdm.compile_plan(ops, schema="core", version="20261220_aaaaaa", title="init_dorm")
    rendered = pgdm.render_python_migration(plan, var_name="M_INIT")

    lines = rendered.splitlines()
    # Multi-line output breaks TableSnapshot dicts across clean indented lines (not multi-KB blobs)
    assert len(lines) > 60
    assert max(len(ln) for ln in lines) <= 105
    assert "pgdm.TableSnapshot.from_dict(\n" in rendered
    assert '        pgdm.CreateSchema(schema="core", if_not_exists=True),' in rendered

    rehydrated = _exec_migration(rendered, "M_INIT")
    assert rehydrated.ops == plan.ops
    assert rehydrated.checksum == plan.checksum

    # Empty plan renders compact `ops=(),`
    empty_plan = pgdm.compile_plan((), schema="core", version="20261220_aaaaab", title="noop")
    empty_src = pgdm.render_python_migration(empty_plan, var_name="M_NOOP")
    assert "    ops=()," in empty_src
    assert _exec_migration(empty_src, "M_NOOP").ops == ()


def test_render_python_migration_handles_quotes_run_python_and_policies() -> None:
    async def _backfill_long_migration_name(tx: pgd.Transaction) -> None:
        del tx

    pol_op = pgdm.CreatePolicy(
        table=Document,
        name="workspace_doc_select",
        cmd=pgdm.enums.PolicyCmd.SELECT,
        permissive=False,
        roles=(APP_ROLE, "PUBLIC"),
        using=Document.is_public.is_true(),
    )
    quoted_col = pgdm.AddColumn(
        table=Room,
        column=pgdm.ColumnSnapshot(
            name="meta",
            pg_type="jsonb",
            nullable=False,
            default_sql='\'{"kind":"srv","note":"it\'\'s"}\'::jsonb',
            comment='Room "meta" note',
        ),
    )
    run_py = pgdm.RunPython(
        name="backfill_room_metadata_across_all_dormitories_in_region",
        fn=_backfill_long_migration_name,
        atomic=False,
        target_table="ops.room",
    )
    plan = pgdm.compile_plan(
        (pol_op, quoted_col, run_py),
        schema="workspace",
        version="20261220_aaaaac",
        title="rls_meta",
    )
    rendered = pgdm.render_python_migration(plan, var_name="M_RLS")

    assert "pgdm.CreatePolicy(" in rendered
    assert "pgdm.PolicySnapshot.from_dict(" in rendered
    assert "pgdm.RunPython(\n" in rendered
    assert 'target_table="ops.room"' in rendered

    rehydrated = _exec_migration(
        rendered,
        "M_RLS",
        extra_ns={"_backfill_long_migration_name": _backfill_long_migration_name},
    )
    assert rehydrated.ops == plan.ops
    assert rehydrated.checksum == plan.checksum

    # Full declarative RBAC + RLS schema diff renders cleanly without importing models.py
    rbac_des = pgdm.snapshot_from_tables(
        Workspace, Member, Document, schema="workspace", roles=(APP_ROLE,)
    )
    rbac_ops = pgdm.diff_snapshots(pgdm.SchemaSnapshot(schema="workspace", tables={}), rbac_des)
    rbac_plan = pgdm.compile_plan(
        rbac_ops, schema="workspace", version="20261220_aaaaad", title="init_rbac"
    )
    rbac_src = pgdm.render_python_migration(rbac_plan, var_name="M_RBAC")
    rbac_mig = _exec_migration(rbac_src, "M_RBAC")
    assert rbac_mig.ops == rbac_plan.ops
    assert any(isinstance(op, pgdm.CreatePolicy) for op in rbac_mig.ops)


def test_create_partitions_spec_compile_order_render_and_validation() -> None:
    q1 = pgd.PartitionBounds.range(
        datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 4, 1, tzinfo=UTC)
    )
    q2 = pgd.PartitionBounds.range(
        datetime(2026, 4, 1, tzinfo=UTC), datetime(2026, 7, 1, tzinfo=UTC)
    )
    default_b = pgd.PartitionBounds.default()

    part_op = pgdm.CreatePartitions(
        table=DoorEvent,
        partitions=(
            ("door_event_2026_q1", q1),
            pgdm.PartitionSpec.from_bounds("door_event_2026_q2", q2),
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
        assert pgdm.PartitionSpec.from_dict(spec.to_dict()) == spec

    # Topological ordering places CreateTable before CreatePartitions regardless of input order
    door_snap = pgdm.snapshot_from_tables(DoorEvent, schema="security").tables["door_event"]
    create_tbl = pgdm.CreateTable(table=door_snap)
    ordered = pgdm.order_ops_by_dependencies((part_op, create_tbl), schema="security")
    assert [op.op_kind for op in ordered] == ["create_table", "create_partitions"]

    # Compilation emits typed CREATE TABLE ... PARTITION OF ... DDL statements
    plan = pgdm.compile_plan(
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
    rendered = pgdm.render_python_migration(plan, var_name="M_PARTS")
    assert "pgdm.CreatePartitions(" in rendered
    assert "pgdm.PartitionSpec(" in rendered
    rehydrated = _exec_migration(rendered, "M_PARTS")
    assert rehydrated.ops == plan.ops
    assert rehydrated.checksum == plan.checksum

    # Explicit schema override, LIST/HASH bounds, and overlong partition name rejection
    overlong_op = pgdm.CreatePartitions(
        table="events_by_region",
        schema="analytics",
        partitions=(("events_long_" + "x" * 60, pgd.PartitionBounds.list("us")),),
        if_not_exists=False,
    )
    assert any(h.code == "identifier_too_long" for h in overlong_op.hazards(is_new_table=False))
    with pytest.raises(ValueError, match="63"):
        pgdm.compile_plan((overlong_op,), schema="public")

    list_op = pgdm.CreatePartitions(
        table="events_by_region",
        schema="analytics",
        partitions=(("events_eu", pgd.PartitionBounds.list("eu", "uk")),),
        if_not_exists=False,
    )
    list_plan = pgdm.compile_plan((list_op,), schema="public")
    assert "CREATE TABLE analytics.events_eu PARTITION OF analytics.events_by_region" in (
        list_plan.steps[0].sql or ""
    )
    assert "FOR VALUES IN ('eu', 'uk')" in (list_plan.steps[0].sql or "")

    hash_op = pgdm.CreatePartitions(
        table="sharded_items",
        partitions=(("sharded_items_0", pgd.PartitionBounds.hash(modulus=2, remainder=0)),),
    )
    hash_plan = pgdm.compile_plan((hash_op,), schema="public")
    assert "WITH (MODULUS 2, REMAINDER 0)" in (hash_plan.steps[0].sql or "")

    # Compact snapshots (<= 3 scalar fields) round-trip cleanly with single-line dict payload
    chk_plan = pgdm.compile_plan(
        (pgdm.AddCheck(table="t", check=pgdm.CheckSnapshot(name="c", expr_sql="x>0")),),
        schema="public",
        version="20261220_aaaaaf",
        title="compact_check",
    )
    chk_src = pgdm.render_python_migration(chk_plan, var_name="M_CHK")
    assert '{"name": "c", "expr_sql": "x>0", "validated": True}' in chk_src
    assert _exec_migration(chk_src, "M_CHK").ops == chk_plan.ops

    # Validation error branches
    with pytest.raises(ValueError, match="non-empty partition `name`"):
        pgdm.PartitionSpec(name="  ", is_default=True)
    with pytest.raises(ValueError, match="cannot also specify `for_values`"):
        pgdm.PartitionSpec(name="p_def", for_values="IN (1)", is_default=True)
    with pytest.raises(ValueError, match="requires non-empty `for_values`"):
        pgdm.PartitionSpec(name="p_bad", for_values=None, is_default=False)
    with pytest.raises(TypeError, match="expected PartitionBounds"):
        pgdm.PartitionSpec.from_bounds("p_bad", "IN (1)")  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.errors.SchemaLintError, match="not declared with `partition_by=`"):
        pgdm.CreatePartitions(table=Region, partitions=(("region_p0", default_b),))
    with pytest.raises(ValueError, match="does not match parent table"):
        pgdm.CreatePartitions(
            table=DoorEvent,
            partitions=(("door_event_list", pgd.PartitionBounds.list("a")),),
        )
    with pytest.raises(ValueError, match="non-empty schema name"):
        pgdm.CreatePartitions(table="t", schema="  ", partitions=(("p0", default_b),))
    with pytest.raises(TypeError, match="expects a sequence"):
        pgdm.CreatePartitions(table="t", partitions="bad")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="entries must be PartitionSpec"):
        pgdm.CreatePartitions(table="t", partitions=(123,))  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="Duplicate partition name"):
        pgdm.CreatePartitions(
            table="t",
            partitions=(("p0", default_b), ("p0", default_b)),
        )
    with pytest.raises(ValueError, match="at least one partition specification"):
        pgdm.CreatePartitions(table="t", partitions=())


def test_append_only_trigger_ops_compile_order_render_replay_and_validation() -> None:
    enable_op = pgdm.SetAppendOnly(table=DoorEvent, enabled=True)
    assert enable_op.table == "security.door_event"
    assert enable_op.enabled is True
    assert enable_op.schema is None

    disable_op = pgdm.SetAppendOnly(table=DoorEvent, enabled=False)
    assert disable_op.table == "security.door_event"
    assert disable_op.enabled is False

    # Topological ordering: CreateTable -> SetAppendOnly
    log_snap = pgdm.snapshot_from_tables(DoorEvent, schema="security").tables["door_event"]
    create_tbl = pgdm.CreateTable(table=log_snap)
    ordered = pgdm.order_ops_by_dependencies((enable_op, create_tbl), schema="security")
    assert [op.op_kind for op in ordered] == ["create_table", "set_append_only"]

    # Compile on new table -> SAFE; on existing table -> LOCK_SENSITIVE
    new_plan = pgdm.compile_plan(
        (create_tbl, enable_op),
        schema="security",
        version="20261220_aaaab1",
        title="install_append_only",
    )
    ao_steps = [s for s in new_plan.steps if s.op_kind == "set_append_only"]
    assert len(ao_steps) == 3
    assert ao_steps[0].lock_mode is pgdm.LockMode.NONE
    assert ao_steps[1].lock_mode is pgdm.LockMode.SHARE_ROW_EXCLUSIVE
    assert ao_steps[1].hazard_level is pgdm.HazardLevel.SAFE
    assert ao_steps[2].lock_mode is pgdm.LockMode.SHARE_ROW_EXCLUSIVE
    assert ao_steps[2].hazard_level is pgdm.HazardLevel.SAFE
    assert "CREATE OR REPLACE FUNCTION security._pgdorm_forbid_mutation()" in (
        ao_steps[0].sql or ""
    )
    assert "ERRCODE = '55000'" in (ao_steps[0].sql or "")
    assert "SET search_path = ''" in (ao_steps[0].sql or "")
    assert "BEFORE UPDATE OR DELETE ON security.door_event" in (ao_steps[1].sql or "")
    assert "trg__append_only__door_event" in (ao_steps[1].sql or "")
    assert "BEFORE TRUNCATE ON security.door_event" in (ao_steps[2].sql or "")
    assert "trg__append_only_truncate__door_event" in (ao_steps[2].sql or "")

    # CreateTable with TableSnapshot(append_only=True) installs function + row & truncate triggers.
    ao_tbl_snap = replace(log_snap, append_only=True)
    create_ao_plan = pgdm.compile_plan(
        (pgdm.CreateTable(table=ao_tbl_snap),),
        schema="security",
        version="20261220_aaaab6",
        title="create_append_only_table",
    )
    assert sum(1 for s in create_ao_plan.steps if s.op_kind == "set_append_only") == 3

    existing_enable = pgdm.SetAppendOnly(table="audit_events", schema="compliance", enabled=True)
    existing_disable = pgdm.SetAppendOnly(table="audit_events", schema="compliance", enabled=False)
    existing_plan = pgdm.compile_plan(
        (existing_enable,),
        schema="public",
        version="20261220_aaaab2",
        title="enable_append_only",
    )
    assert existing_plan.steps[1].hazard_level is pgdm.HazardLevel.LOCK_SENSITIVE
    assert existing_plan.steps[1].retry_on_lock_timeout is True
    assert existing_plan.steps[2].hazard_level is pgdm.HazardLevel.LOCK_SENSITIVE

    drop_plan = pgdm.compile_plan(
        (existing_disable,),
        schema="public",
        version="20261220_aaaab3",
        title="disable_append_only",
    )
    assert any(
        h.code == "disable_append_only" and h.level is pgdm.HazardLevel.BREAKING
        for h in drop_plan.hazards
    )
    assert (
        drop_plan.steps[0].sql
        == "DROP TRIGGER IF EXISTS trg__append_only__audit_events ON compliance.audit_events"
    )
    assert (
        drop_plan.steps[1].sql == "DROP TRIGGER IF EXISTS trg__append_only_truncate__audit_events "
        "ON compliance.audit_events"
    )
    assert drop_plan.steps[0].lock_mode is pgdm.LockMode.ACCESS_EXCLUSIVE

    # Overlong table name triggers identifier_too_long hazards on generated trigger names.
    long_op = pgdm.SetAppendOnly(table="a" * 50, enabled=True)
    long_plan = pgdm.compile_plan((long_op,), schema="public")
    assert sum(1 for h in long_plan.hazards if h.code == "identifier_too_long") == 2

    # Multi-line rendering & replay round-trip cleanly (including mixed-quote Ruff parity)
    quote_plan = pgdm.compile_plan(
        (
            pgdm.SetComment(table="audit_events", comment='Don\'t mutate "audit"!'),
            pgdm.SetComment(table="audit_notes", comment="Don't touch 'audit' \"now\"!"),
        ),
        schema="public",
        version="20261220_aaaab5",
        title="mixed_quotes",
    )
    quote_src = pgdm.render_python_migration(quote_plan, var_name="M_QUOTES")
    assert """comment='Don\\'t mutate "audit"!'""" in quote_src
    assert '''comment="Don't touch 'audit' \\"now\\"!"''' in quote_src
    assert _exec_migration(quote_src, "M_QUOTES").ops == quote_plan.ops

    for plan, var in (
        (new_plan, "M_TRG_NEW"),
        (existing_plan, "M_TRG_CUST"),
        (drop_plan, "M_TRG_DR"),
    ):
        src = pgdm.render_python_migration(plan, var_name=var)
        rehydrated = _exec_migration(src, var)
        assert rehydrated.ops == plan.ops
        assert rehydrated.checksum == plan.checksum

    # Offline replay updates TableSnapshot.append_only cleanly
    mig_enable = pgdm.Migration(
        version="20261220_aaaab4",
        title="replay_append_only_on",
        ops=(create_tbl, enable_op),
    )
    replayed_on = pgdm.replay_migrations_to_snapshot((mig_enable,), schema="security")
    assert replayed_on.tables["door_event"].append_only is True

    mig_disable = pgdm.Migration(
        version="20261220_aaaab5",
        title="replay_append_only_off",
        ops=(disable_op,),
    )
    replayed_off = pgdm.replay_migrations_to_snapshot((mig_enable, mig_disable), schema="security")
    assert replayed_off.tables["door_event"].append_only is False

    # Diff detects append_only toggling & canonical hash sensitivity
    snap_off = pgdm.SchemaSnapshot(schema="security", tables={"door_event": log_snap})
    snap_on = pgdm.SchemaSnapshot(schema="security", tables={"door_event": ao_tbl_snap})
    assert snap_off.canonical_hash() != snap_on.canonical_hash()
    assert pgdm.diff_snapshots(snap_off, snap_on) == (
        pgdm.SetAppendOnly(table="door_event", enabled=True),
    )
    assert pgdm.diff_snapshots(snap_on, snap_off) == (
        pgdm.SetAppendOnly(table="door_event", enabled=False),
    )

    # Validation errors
    with pytest.raises(TypeError, match="must be a bool"):
        pgdm.SetAppendOnly(table="audit_events", enabled="yes")  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="non-empty schema name"):
        pgdm.SetAppendOnly(table="audit_events", schema=" ")
    with pytest.raises(ValueError, match="non-empty schema name"):
        pgdm.SetAppendOnly(table="audit_events", enabled=False, schema="bad\x00sch")


def test_append_only_trigger_introspection_detects_missing_disabled_and_tampered() -> None:
    import importlib

    parse_mod = importlib.import_module("pgdorm.migrate._catalog._from_pg_parse")
    q_int = importlib.import_module("pgdorm.query._internal")
    body = f"\n{q_int.APPEND_ONLY_FUNCTION_BODY}\n"
    row_ok = (
        10,
        "trg__append_only__audit_log",
        "O",
        27,
        99,
        "_pgdorm_forbid_mutation",
        "app",
        body,
    )
    trunc_ok = (
        10,
        "trg__append_only_truncate__audit_log",
        "O",
        34,
        99,
        "_pgdorm_forbid_mutation",
        "app",
        body,
    )
    assert (
        parse_mod._has_intact_append_only_triggers("app", "audit_log", (row_ok, trunc_ok)) is True
    )
    # Missing either trigger
    assert parse_mod._has_intact_append_only_triggers("app", "audit_log", ()) is False
    assert parse_mod._has_intact_append_only_triggers("app", "audit_log", (row_ok,)) is False
    assert parse_mod._has_intact_append_only_triggers("app", "audit_log", (trunc_ok,)) is False
    # Disabled trigger (ALTER TABLE ... DISABLE TRIGGER ALL -> tgenabled='D')
    row_disabled = (
        10,
        "trg__append_only__audit_log",
        "D",
        27,
        99,
        "_pgdorm_forbid_mutation",
        "app",
        body,
    )
    assert (
        parse_mod._has_intact_append_only_triggers("app", "audit_log", (row_disabled, trunc_ok))
        is False
    )
    # Tampered function body
    row_tampered = (
        10,
        "trg__append_only__audit_log",
        "O",
        27,
        99,
        "_pgdorm_forbid_mutation",
        "app",
        "BEGIN RETURN NEW; END;",
    )
    assert (
        parse_mod._has_intact_append_only_triggers("app", "audit_log", (row_tampered, trunc_ok))
        is False
    )
    # Wrong schema or wrong tgtype
    trunc_wrong_type = (
        10,
        "trg__append_only_truncate__audit_log",
        "O",
        27,
        99,
        "_pgdorm_forbid_mutation",
        "app",
        body,
    )
    assert (
        parse_mod._has_intact_append_only_triggers("app", "audit_log", (row_ok, trunc_wrong_type))
        is False
    )
