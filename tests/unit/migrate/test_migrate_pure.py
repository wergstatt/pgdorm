from dataclasses import replace
from types import MappingProxyType

import pytest

import pgdorm.migrate as pgm
from pgdorm.migrate._catalog import normalize_pg_type, normalize_sql_expr
from tests.test_support.dorm import (
    Charge,
    DoorEventDefault,
    Dormitory,
    Region,
    Room,
    SecurityDeskLog,
    StageGuestFeed,
    Task,
    TaskKindType,
)


def test_snapshot_serialization_and_unvalidated_constraints() -> None:
    s_part = pgm.PartitionSnapshot(strategy=pgm.enums.PartitionStrategy.RANGE, columns=("ts",))
    s_temp = pgm.TemporalSnapshot(
        name="tpk", columns=("room_id",), range_column="during", is_primary_key=True
    )
    assert s_part.to_dict()["strategy"] == "range"
    assert s_temp.to_dict()["is_primary_key"] is True

    custom_tbl = pgm.TableSnapshot.from_dict(
        {"name": "x", "columns": [{"name": "x_id", "pg_type": "citext"}]}
    )
    assert custom_tbl.columns[0].pg_type == "citext"


def test_diff_snapshots_and_detect_drift() -> None:
    unval_snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "t": pgm.TableSnapshot(
                name="t",
                columns=(
                    pgm.ColumnSnapshot(
                        name="t_id", pg_type="bigint", primary_key=True, identity=True
                    ),
                    pgm.ColumnSnapshot(name="tags", pg_type="text[]", default_sql="(('a)b'))"),
                    pgm.ColumnSnapshot(
                        name="amt", pg_type="numeric(12)", default_sql="CURRENT_TIMESTAMP"
                    ),
                    pgm.ColumnSnapshot(name="custom", pg_type="citext"),
                ),
                foreign_keys=(
                    pgm.FkSnapshot(
                        name="fk_unval",
                        columns=("t_id",),
                        ref_schema="public",
                        ref_table="t",
                        ref_columns=("t_id",),
                        validated=False,
                    ),
                ),
                checks=(pgm.CheckSnapshot(name="chk_unval", expr_sql="amt > 0", validated=False),),
            )
        },
    )
    assert ("t", "fk_unval") in unval_snap.unvalidated_constraints
    assert ("t", "chk_unval") in unval_snap.unvalidated_constraints

    target_snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "t": pgm.TableSnapshot(
                name="t",
                columns=(
                    pgm.ColumnSnapshot(
                        name="t_id", pg_type="bigint", primary_key=True, identity=True
                    ),
                    pgm.ColumnSnapshot(name="tags", pg_type="text[]", default_sql="'{}'"),
                    pgm.ColumnSnapshot(
                        name="amt", pg_type="numeric(12)", default_sql="CURRENT_TIMESTAMP"
                    ),
                    pgm.ColumnSnapshot(name="custom", pg_type="citext"),
                ),
                foreign_keys=(
                    pgm.FkSnapshot(
                        name="fk_unval",
                        columns=("t_id",),
                        ref_schema="public",
                        ref_table="t",
                        ref_columns=("t_id",),
                        validated=True,
                    ),
                    pgm.FkSnapshot(
                        name="fk_new",
                        columns=("amt",),
                        ref_schema="public",
                        ref_table="t",
                        ref_columns=("t_id",),
                        validated=True,
                    ),
                ),
                checks=(pgm.CheckSnapshot(name="chk_unval", expr_sql="amt > 0", validated=True),),
            )
        },
    )
    d_kinds = {op.op_kind for op in pgm.diff_snapshots(unval_snap, target_snap)}
    assert {"set_column_default", "validate_constraint", "add_foreign_key"} <= d_kinds
    drift = pgm.detect_drift(recorded=unval_snap, live=target_snap)
    assert not drift.in_sync
    assert drift.items
    assert all(item.table == "t" for item in drift.items)
    assert pgm.detect_drift(recorded=unval_snap, live=unval_snap).items == ()


def test_detect_drift_suppresses_invalid_index_drop_and_handles_cycles() -> None:
    inv_idx = pgm.IndexSnapshot(name="idx_broken", columns=("amt",), valid=False)
    valid_idx = pgm.IndexSnapshot(name="idx_broken", columns=("other",), valid=True)
    snap_with_inv = pgm.SchemaSnapshot(
        schema="public",
        tables=MappingProxyType(
            {
                "t": pgm.TableSnapshot(
                    name="t",
                    columns=(pgm.ColumnSnapshot(name="t_id", pg_type="bigint", primary_key=True),),
                    indexes=(inv_idx,),
                )
            }
        ),
    )
    snap_clean = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "t": pgm.TableSnapshot(
                name="t",
                columns=(pgm.ColumnSnapshot(name="t_id", pg_type="bigint", primary_key=True),),
                indexes=(valid_idx,),
            )
        },
    )
    inv_drift = pgm.detect_drift(recorded=snap_clean, live=snap_with_inv)
    assert inv_drift.invalid_indexes == (("t", "idx_broken"),)
    assert any(i.kind == "create_index" for i in inv_drift.items)
    assert not any(i.kind == "drop_index" for i in inv_drift.items)

    cyc_a = pgm.TableSnapshot(
        name="cyc_a",
        columns=(
            pgm.ColumnSnapshot(name="cyc_a_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="cyc_b_id", pg_type="bigint"),
            pgm.ColumnSnapshot(name="plain_id", pg_type="bigint"),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="fk_a_b",
                columns=("cyc_b_id",),
                ref_schema="public",
                ref_table="cyc_b",
                ref_columns=("cyc_b_id",),
            ),
            pgm.FkSnapshot(
                name="fk_a_plain",
                columns=("plain_id",),
                ref_schema="public",
                ref_table="plain_base",
                ref_columns=("plain_base_id",),
            ),
        ),
    )
    cyc_b = pgm.TableSnapshot(
        name="cyc_b",
        columns=(
            pgm.ColumnSnapshot(name="cyc_b_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="cyc_a_id", pg_type="bigint"),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="fk_b_a",
                columns=("cyc_a_id",),
                ref_schema="public",
                ref_table="cyc_a",
                ref_columns=("cyc_a_id",),
            ),
        ),
    )
    ops = pgm.diff_snapshots(
        pgm.SchemaSnapshot(schema="public", tables={}),
        pgm.SchemaSnapshot(schema="public", tables={"cyc_a": cyc_a, "cyc_b": cyc_b}),
    )
    assert any(isinstance(op, pgm.AddForeignKey) and op.fk.name == "fk_a_b" for op in ops)


@pytest.mark.parametrize(
    ("op", "expected_hazard"),
    [
        pytest.param(
            pgm.AddColumn(
                table="t",
                column=pgm.ColumnSnapshot(name="req", pg_type="text", nullable=False),
            ),
            "add_not_null_without_default",
            id="not-null-without-default",
        ),
        pytest.param(
            pgm.AlterColumnType(
                table="t",
                column="c1",
                old_type="character varying(64)",
                new_type="character varying(16)",
            ),
            "alter_column_type_rewrite",
            id="narrow-varchar",
        ),
        pytest.param(
            pgm.AlterColumnType(
                table="t", column="c2", old_type="numeric(10,2)", new_type="numeric(8,2)"
            ),
            "alter_column_type_rewrite",
            id="narrow-numeric",
        ),
        pytest.param(
            pgm.AlterColumnType(table="t", column="c3", old_type="numeric(10,2)", new_type="text"),
            "alter_column_type_rewrite",
            id="numeric-to-text",
        ),
        pytest.param(pgm.EnableRls(table="t", force=False), None, id="enable-rls-no-force"),
        pytest.param(
            pgm.SyncTypeTable(table="empty_tt", pk_column="id", pk_pg_type="text", seeds=()),
            None,
            id="sync-empty-seeds",
        ),
        pytest.param(
            pgm.SyncTypeTable(
                table="str_tt", pk_column="id", pk_pg_type="text", seeds=(("k", "code"),)
            ),
            None,
            id="sync-text-pk",
        ),
    ],
)
def test_compile_plan_hazards_and_ops(op: pgm.MigrationOp, expected_hazard: str | None) -> None:
    plan = pgm.compile_plan((op,), version="20261203_aaaaaa", title="haz", schema="public")
    codes = {h.code for h in plan.hazards}
    if expected_hazard is None:
        assert not codes
    else:
        assert expected_hazard in codes


def test_snapshot_from_tables_filtering_and_normalization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snap = pgm.snapshot_from_tables(
        SecurityDeskLog, StageGuestFeed, DoorEventDefault, Region, Room, schema="core"
    )
    assert set(snap.tables) == {"core.region", "ops.room"}
    room_tbl = snap.tables["ops.room"]
    assert room_tbl.column_map()["amenities"].pg_type == "text[]"
    assert normalize_pg_type("numeric(12)") == "numeric(12,0)"
    by_cols = {ix.columns: ix.where_sql for ix in room_tbl.indexes}
    partial_where = by_cols[("dormitory_id", "room_category_type_id")]
    assert partial_where is not None
    assert "out_of_service" in partial_where

    no_action_fk = replace(Region.__pg_resolved_fks__[0], on_delete="no_action")
    monkeypatch.setattr(Region, "__pg_resolved_fks__", (no_action_fk,))
    no_action_snap = pgm.snapshot_from_tables(Region, schema="core")
    assert no_action_snap.tables["region"].foreign_keys[0].on_delete is None
    assert normalize_sql_expr("TRUE") == "true"
    assert normalize_sql_expr("(('a)b'))::text") == "'a)b'"
    assert (
        pgm.CreateIndex(
            table="room",
            index=pgm.IndexSnapshot(
                name="ix_room_amenities", columns=("amenities",), where_sql="floor > 0"
            ),
        ).index.where_sql
        == "floor > 0"
    )
    assert (
        pgm.AddColumn(
            table="region",
            column=pgm.ColumnSnapshot(name="label", pg_type="text"),
        ).column.pg_type
        == "text"
    )


def test_changed_check_expression_with_stable_name_is_migrated() -> None:
    base_snap = pgm.snapshot_from_tables(Room, schema="ops")
    room_tbl = base_snap.tables["room"]
    orig_chk = next(c for c in room_tbl.checks if "max_weight_kg" in c.expr_sql)
    v1_snap = pgm.SchemaSnapshot(
        schema="ops",
        tables={"room": replace(room_tbl, checks=(orig_chk,))},
    )
    v2_chk = pgm.CheckSnapshot(name="ck_room_weight_v2", expr_sql="max_weight_kg >= 1000")
    v2_snap = pgm.SchemaSnapshot(
        schema="ops",
        tables={"room": replace(room_tbl, checks=(v2_chk,))},
    )

    ops = pgm.diff_snapshots(v1_snap, v2_snap)
    drop_idx = next(
        i
        for i, op in enumerate(ops)
        if isinstance(op, pgm.DropConstraint) and op.name == orig_chk.name
    )
    add_idx = next(i for i, op in enumerate(ops) if isinstance(op, pgm.AddCheck))
    assert drop_idx < add_idx, ops

    # Same-name legacy check whose expression changed in a snapshot also emits Drop + Add.
    c1 = pgm.CheckSnapshot(name="legacy_weight_chk", expr_sql="max_weight_kg >= 500")
    c2 = pgm.CheckSnapshot(name="legacy_weight_chk", expr_sql="max_weight_kg >= 1000")
    cur = pgm.SchemaSnapshot(schema="ops", tables={"room": replace(room_tbl, checks=(c1,))})
    des = pgm.SchemaSnapshot(schema="ops", tables={"room": replace(room_tbl, checks=(c2,))})
    legacy_ops = pgm.diff_snapshots(cur, des)
    assert any(
        isinstance(op, pgm.DropConstraint) and op.name == "legacy_weight_chk" for op in legacy_ops
    )
    assert any(
        isinstance(op, pgm.AddCheck) and op.check.expr_sql == "max_weight_kg >= 1000"
        for op in legacy_ops
    )


def test_adding_an_sti_variant_widens_the_generated_variant_check() -> None:
    snap_v2 = pgm.snapshot_from_tables(TaskKindType, Task, schema="ops")
    task_v2 = snap_v2.tables["ops.task"]
    maint_only_cols = {"requires_welder", "parts_cost"}
    task_v1 = replace(
        task_v2,
        columns=tuple(c for c in task_v2.columns if c.name not in maint_only_cols),
        checks=(
            pgm.CheckSnapshot(
                name="ck_task_kind_v1",
                expr_sql="task_kind_type_id IN (1)",
            ),
            pgm.CheckSnapshot(
                name="ck_task_cleaning_v1",
                expr_sql=(
                    "task_kind_type_id = 1 OR (extra_towels IS NULL AND peanut_refill_kg IS NULL)"
                ),
            ),
        ),
    )
    snap_v1 = pgm.SchemaSnapshot(
        schema="ops",
        tables={**snap_v2.tables, "ops.task": task_v1},
    )
    ops = pgm.diff_snapshots(snap_v1, snap_v2)
    assert any(isinstance(op, pgm.AddColumn) and op.column.name == "parts_cost" for op in ops)
    added_checks = {op.check.expr_sql for op in ops if isinstance(op, pgm.AddCheck)}
    assert any("task_kind_type_id" in expr and "1, 2" in expr for expr in added_checks), ops
    assert any("parts_cost" in expr for expr in added_checks), ops
    assert any("extra_towels" in expr for expr in added_checks), ops


def test_changed_generated_column_expression_is_detected() -> None:
    base = pgm.snapshot_from_tables(Charge, schema="desk")
    charge_v1 = base.tables["charge"]
    charge_v2 = replace(
        charge_v1,
        columns=tuple(
            replace(c, generated_expr="quantity * unit_price * 2") if c.name == "amount" else c
            for c in charge_v1.columns
        ),
    )
    ops = pgm.diff_snapshots(
        pgm.SchemaSnapshot(schema="desk", tables={"charge": charge_v1}),
        pgm.SchemaSnapshot(schema="desk", tables={"charge": charge_v2}),
    )
    assert any(
        isinstance(op, pgm.AlterColumnExpression) and op.column == "amount" and op.stored
        for op in ops
    ), ops

    # Virtual <-> Stored flip falls back to DropColumn + AddColumn in dependency order
    charge_v3 = replace(
        charge_v2,
        columns=tuple(
            replace(c, generated_stored=False) if c.name == "amount" else c
            for c in charge_v2.columns
        ),
    )
    flip_ops = pgm.diff_snapshots(
        pgm.SchemaSnapshot(schema="desk", tables={"charge": charge_v2}),
        pgm.SchemaSnapshot(schema="desk", tables={"charge": charge_v3}),
    )
    drop_i = next(i for i, o in enumerate(flip_ops) if isinstance(o, pgm.DropColumn))
    add_i = next(i for i, o in enumerate(flip_ops) if isinstance(o, pgm.AddColumn))
    assert drop_i < add_i


def test_new_table_fk_is_created_after_the_referenced_column_and_unique_exist() -> None:
    full = pgm.snapshot_from_tables(Region, Dormitory, schema="core")
    reg_v2 = full.tables["region"]
    reg_v1 = replace(
        reg_v2,
        columns=tuple(c for c in reg_v2.columns if c.name != "code"),
        unique_constraints=tuple(u for u in reg_v2.unique_constraints if u.columns != ("code",)),
    )
    dorm_v2 = replace(
        full.tables["dormitory"],
        foreign_keys=(
            pgm.FkSnapshot(
                name="fk_dormitory_code__region",
                columns=("code",),
                ref_schema="core",
                ref_table="region",
                ref_columns=("code",),
            ),
        ),
    )
    ops = pgm.diff_snapshots(
        pgm.SchemaSnapshot(schema="core", tables={"region": reg_v1}),
        pgm.SchemaSnapshot(schema="core", tables={"region": reg_v2, "dormitory": dorm_v2}),
    )
    add_unique_at = next(
        i for i, op in enumerate(ops) if isinstance(op, pgm.AddUnique) and op.table == "region"
    )
    create_dorm_at, create_dorm = next(
        (i, op)
        for i, op in enumerate(ops)
        if isinstance(op, pgm.CreateTable) and op.table.name == "dormitory"
    )
    if create_dorm.defer_fks:
        fk_at = next(
            i
            for i, op in enumerate(ops)
            if isinstance(op, pgm.AddForeignKey) and op.table == "dormitory"
        )
    else:
        fk_at = create_dorm_at
    assert fk_at > add_unique_at, [type(op).__name__ for op in ops]


def test_identity_temporal_check_sig_and_rename_hints() -> None:
    s1 = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "t": pgm.TableSnapshot(
                name="t",
                columns=(
                    pgm.ColumnSnapshot(
                        name="t_id", pg_type="bigint", primary_key=True, identity=True
                    ),
                    pgm.ColumnSnapshot(name="seq", pg_type="bigint", identity=False),
                    pgm.ColumnSnapshot(name="old_title", pg_type="text", nullable=False),
                    pgm.ColumnSnapshot(name="during", pg_type="tstzrange", nullable=False),
                ),
                checks=(
                    pgm.CheckSnapshot(name="chk_old_sig", expr_sql="seq > 0", validated=False),
                    pgm.CheckSnapshot(name="chk_drop_me", expr_sql="seq < 100", validated=True),
                ),
                temporal_constraints=(
                    pgm.TemporalSnapshot(
                        name="t_old_uq",
                        columns=("seq",),
                        range_column="during",
                        is_primary_key=False,
                    ),
                ),
            )
        },
    )
    s2 = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "t": pgm.TableSnapshot(
                name="t",
                columns=(
                    pgm.ColumnSnapshot(
                        name="t_id", pg_type="bigint", primary_key=True, identity=True
                    ),
                    pgm.ColumnSnapshot(name="seq", pg_type="bigint", identity=False),
                    pgm.ColumnSnapshot(name="new_title", pg_type="text", nullable=False),
                    pgm.ColumnSnapshot(name="during", pg_type="tstzrange", nullable=False),
                ),
                checks=(
                    pgm.CheckSnapshot(name="chk_renamed_sig", expr_sql="seq > 0", validated=True),
                    pgm.CheckSnapshot(name="chk_brand_new", expr_sql="seq < 50", validated=True),
                ),
                temporal_constraints=(
                    pgm.TemporalSnapshot(
                        name="t_new_uq",
                        columns=("t_id",),
                        range_column="during",
                        is_primary_key=False,
                    ),
                ),
            )
        },
    )
    ops = pgm.diff_snapshots(s1, s2)
    kinds = {op.op_kind for op in ops}
    assert {
        "add_temporal_constraint",
        "drop_constraint",
        "validate_constraint",
        "add_check",
    } <= kinds
    assert pgm.detect_potential_renames(s1, s2) == (("t", "old_title", "new_title"),)

    # Compile & render coverage for expression & temporal ops (including virtual vs stored hazards)
    extra_ops: tuple[pgm.MigrationOp, ...] = (
        pgm.AlterColumnExpression(table="t", column="g", new_expr="a * 2", stored=False),
        pgm.AlterColumnExpression(table="t", column="gs", new_expr="a * 3", stored=True),
        pgm.AddTemporalConstraint(
            table="t",
            temporal=pgm.TemporalSnapshot(
                name="t_new_uq", columns=("t_id",), range_column="during", is_primary_key=False
            ),
        ),
    )
    plan = pgm.compile_plan(extra_ops, version="20261203_aaaadj", title="extra", schema="public")
    assert any(h.code == "stored_generated_column_rewrite" for h in plan.hazards)
    rendered = pgm.render_python_migration(plan)
    assert "AlterColumnExpression" in rendered
    assert "AddTemporalConstraint" in rendered

    # Self-referential FK + cyclic deferred FKs combined with existing-table AddColumn,
    # renamed validated check, partition_by change, and ambiguous rename detection.
    s_cur = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "base": pgm.TableSnapshot(
                name="base",
                columns=(
                    pgm.ColumnSnapshot(name="base_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="x", pg_type="text", nullable=False),
                    pgm.ColumnSnapshot(name="y", pg_type="text", nullable=False),
                ),
                checks=(
                    pgm.CheckSnapshot(name="chk_old_val", expr_sql="base_id > 0", validated=True),
                ),
            ),
            "ev": pgm.TableSnapshot(
                name="ev",
                columns=(pgm.ColumnSnapshot(name="ev_id", pg_type="bigint", primary_key=True),),
            ),
        },
    )
    s_des = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "base": pgm.TableSnapshot(
                name="base",
                columns=(
                    pgm.ColumnSnapshot(name="base_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="code", pg_type="text", nullable=False),
                    pgm.ColumnSnapshot(name="a", pg_type="text", nullable=False),
                    pgm.ColumnSnapshot(name="b", pg_type="text", nullable=False),
                ),
                checks=(
                    pgm.CheckSnapshot(name="chk_new_val", expr_sql="base_id > 0", validated=True),
                ),
            ),
            "ev": pgm.TableSnapshot(
                name="ev",
                columns=(pgm.ColumnSnapshot(name="ev_id", pg_type="bigint", primary_key=True),),
                partition_by=pgm.PartitionSnapshot(
                    strategy=pgm.enums.PartitionStrategy.RANGE, columns=("ev_id",)
                ),
            ),
            "node": pgm.TableSnapshot(
                name="node",
                columns=(
                    pgm.ColumnSnapshot(name="node_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="parent_id", pg_type="bigint", nullable=True),
                    pgm.ColumnSnapshot(name="other_id", pg_type="bigint", nullable=True),
                ),
                foreign_keys=(
                    pgm.FkSnapshot(
                        name="fk_node_self",
                        columns=("parent_id",),
                        ref_table="node",
                        ref_columns=("node_id",),
                    ),
                    pgm.FkSnapshot(
                        name="fk_node_other",
                        columns=("other_id",),
                        ref_table="other",
                        ref_columns=("other_id",),
                    ),
                ),
            ),
            "other": pgm.TableSnapshot(
                name="other",
                columns=(
                    pgm.ColumnSnapshot(name="other_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="node_id", pg_type="bigint", nullable=True),
                ),
                foreign_keys=(
                    pgm.FkSnapshot(
                        name="fk_other_node",
                        columns=("node_id",),
                        ref_table="node",
                        ref_columns=("node_id",),
                    ),
                ),
            ),
        },
    )
    ops_mix = pgm.diff_snapshots(s_cur, s_des)
    drop_ev = next(
        i for i, op in enumerate(ops_mix) if isinstance(op, pgm.DropTable) and op.table == "ev"
    )
    create_ev = next(
        i
        for i, op in enumerate(ops_mix)
        if isinstance(op, pgm.CreateTable) and op.table.name == "ev"
    )
    assert drop_ev < create_ev
    assert pgm.detect_potential_renames(s_cur, s_des) == ()


def test_compile_plan_collects_explicit_and_default_table_schemas() -> None:
    explicit_tbl = pgm.TableSnapshot(
        name="guest",
        schema="desk",
        columns=(pgm.ColumnSnapshot(name="guest_id", pg_type="bigint", primary_key=True),),
    )
    default_tbl = pgm.TableSnapshot(
        name="note",
        schema="",
        columns=(pgm.ColumnSnapshot(name="note_id", pg_type="bigint", primary_key=True),),
    )
    current = pgm.SchemaSnapshot(schema="public", tables={"guest": explicit_tbl})
    target = pgm.SchemaSnapshot(
        schema="public", tables={"guest": explicit_tbl, "note": default_tbl}
    )
    ops = (
        pgm.AddColumn(
            table="guest", column=pgm.ColumnSnapshot(name="badge", pg_type="text", nullable=True)
        ),
        pgm.AddColumn(
            table="note", column=pgm.ColumnSnapshot(name="body", pg_type="text", nullable=True)
        ),
    )
    plan = pgm.compile_plan(
        ops,
        version="20261205_aaaaaa",
        title="multi_schema",
        schema="public",
        current_snapshot=current,
        target_snapshot=target,
    )
    sql = "\n".join(s.sql for s in plan.steps if s.sql)
    assert "ALTER TABLE desk.guest" in sql
    assert "ALTER TABLE public.note" in sql
