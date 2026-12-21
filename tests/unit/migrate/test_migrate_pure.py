"""Pure-Python snapshot serialization, canonicalization, diffing, and plan-compilation tests."""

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

pytestmark = pytest.mark.unit


def _col(
    name: str,
    pg_type: str = "bigint",
    *,
    nullable: bool = False,
    primary_key: bool = False,
    identity: bool = False,
    default_sql: str | None = None,
) -> pgm.ColumnSnapshot:
    return pgm.ColumnSnapshot(
        name=name,
        pg_type=pg_type,
        nullable=nullable,
        primary_key=primary_key,
        identity=identity,
        default_sql=default_sql,
    )


def _fk(
    name: str,
    columns: tuple[str, ...],
    ref_table: str,
    ref_columns: tuple[str, ...],
    *,
    ref_schema: str | None = "public",
    validated: bool = True,
) -> pgm.FkSnapshot:
    return pgm.FkSnapshot(
        name=name,
        columns=columns,
        ref_schema=ref_schema,
        ref_table=ref_table,
        ref_columns=ref_columns,
        validated=validated,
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
    base_cols = (
        _col("t_id", primary_key=True, identity=True),
        _col("tags", "text[]", default_sql="(('a)b'))"),
        _col("amt", "numeric(12)", default_sql="CURRENT_TIMESTAMP"),
        _col("custom", "citext"),
    )
    unval_tbl = pgm.TableSnapshot(
        name="t",
        columns=base_cols,
        foreign_keys=(_fk("fk_unval", ("t_id",), "t", ("t_id",), validated=False),),
        checks=(pgm.CheckSnapshot(name="chk_unval", expr_sql="amt > 0", validated=False),),
    )
    unval_snap = pgm.SchemaSnapshot(schema="public", tables={"t": unval_tbl})
    assert ("t", "fk_unval") in unval_snap.unvalidated_constraints
    assert ("t", "chk_unval") in unval_snap.unvalidated_constraints

    target_tbl = replace(
        unval_tbl,
        columns=(base_cols[0], replace(base_cols[1], default_sql="'{}'"), *base_cols[2:]),
        foreign_keys=(
            _fk("fk_unval", ("t_id",), "t", ("t_id",), validated=True),
            _fk("fk_new", ("amt",), "t", ("t_id",), validated=True),
        ),
        checks=(pgm.CheckSnapshot(name="chk_unval", expr_sql="amt > 0", validated=True),),
    )
    target_snap = pgm.SchemaSnapshot(schema="public", tables={"t": target_tbl})

    d_kinds = {op.op_kind for op in pgm.diff_snapshots(unval_snap, target_snap)}
    assert {"set_column_default", "validate_constraint", "add_foreign_key"} <= d_kinds
    drift = pgm.detect_drift(recorded=unval_snap, live=target_snap)
    assert not drift.in_sync
    assert drift.items
    assert all(item.table == "t" for item in drift.items)
    assert pgm.detect_drift(recorded=unval_snap, live=unval_snap).items == ()


def test_detect_drift_suppresses_invalid_index_drop_and_handles_cycles() -> None:
    pk_col = (_col("t_id", primary_key=True),)
    snap_with_inv = pgm.SchemaSnapshot(
        schema="public",
        tables=MappingProxyType(
            {
                "t": pgm.TableSnapshot(
                    name="t",
                    columns=pk_col,
                    indexes=(pgm.IndexSnapshot(name="idx_broken", columns=("amt",), valid=False),),
                )
            }
        ),
    )
    snap_clean = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "t": pgm.TableSnapshot(
                name="t",
                columns=pk_col,
                indexes=(pgm.IndexSnapshot(name="idx_broken", columns=("other",), valid=True),),
            )
        },
    )
    inv_drift = pgm.detect_drift(recorded=snap_clean, live=snap_with_inv)
    assert inv_drift.invalid_indexes == (("t", "idx_broken"),)
    assert any(i.kind == "create_index" for i in inv_drift.items)
    assert not any(i.kind == "drop_index" for i in inv_drift.items)

    cyc_a = pgm.TableSnapshot(
        name="cyc_a",
        columns=(_col("cyc_a_id", primary_key=True), _col("cyc_b_id"), _col("plain_id")),
        foreign_keys=(
            _fk("fk_a_b", ("cyc_b_id",), "cyc_b", ("cyc_b_id",)),
            _fk("fk_a_plain", ("plain_id",), "plain_base", ("plain_base_id",)),
        ),
    )
    cyc_b = pgm.TableSnapshot(
        name="cyc_b",
        columns=(_col("cyc_b_id", primary_key=True), _col("cyc_a_id")),
        foreign_keys=(_fk("fk_b_a", ("cyc_a_id",), "cyc_a", ("cyc_a_id",)),),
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
            pgm.AddColumn(table="t", column=_col("req", "text")),
            (pgm.HazardLevel.BREAKING, "add_not_null_without_default", "t"),
            id="not-null-without-default",
        ),
        pytest.param(
            pgm.AlterColumnType(
                table="t",
                column="c1",
                old_type="character varying(64)",
                new_type="character varying(16)",
            ),
            (pgm.HazardLevel.DESTRUCTIVE, "alter_column_type_rewrite", "t"),
            id="narrow-varchar",
        ),
        pytest.param(
            pgm.AlterColumnType(
                table="t", column="c2", old_type="numeric(10,2)", new_type="numeric(8,2)"
            ),
            (pgm.HazardLevel.DESTRUCTIVE, "alter_column_type_rewrite", "t"),
            id="narrow-numeric",
        ),
        pytest.param(
            pgm.AlterColumnType(table="t", column="c3", old_type="numeric(10,2)", new_type="text"),
            (pgm.HazardLevel.DESTRUCTIVE, "alter_column_type_rewrite", "t"),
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
def test_compile_plan_hazards_and_ops(
    op: pgm.MigrationOp,
    expected_hazard: tuple[pgm.HazardLevel, str, str] | None,
) -> None:
    plan = pgm.compile_plan((op,), version="20261203_aaaaaa", title="haz", schema="public")
    actual = [(h.level, h.code, h.table) for h in plan.hazards]
    if expected_hazard is None:
        assert not actual
    else:
        assert expected_hazard in actual


@pytest.mark.parametrize(
    ("cur_type", "des_type", "expects_alter"),
    [
        pytest.param("timestamp(6) with time zone", "timestamp with time zone", False, id="tstz6"),
        pytest.param(
            "timestamp(6) without time zone", "timestamp without time zone", False, id="tsntz6"
        ),
        pytest.param("time(6) without time zone", "time without time zone", False, id="tntz6"),
        pytest.param("time(6) with time zone", "time with time zone", False, id="ttz6"),
        pytest.param(
            "timestamp(6) with time zone[]", "timestamp with time zone[]", False, id="tstz6-arr"
        ),
        pytest.param("timestamp(3) with time zone", "timestamp with time zone", True, id="tstz3"),
    ],
)
def test_temporal_precision_canonicalization_in_diff(
    cur_type: str,
    des_type: str,
    expects_alter: bool,
) -> None:
    cur = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "event": pgm.TableSnapshot(
                name="event",
                columns=(_col("event_id", primary_key=True), _col("ts", cur_type)),
            )
        },
    )
    des = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "event": pgm.TableSnapshot(
                name="event",
                columns=(_col("event_id", primary_key=True), _col("ts", des_type)),
            )
        },
    )
    ops = pgm.diff_snapshots(cur, des)
    if expects_alter:
        assert len(ops) == 1
        assert isinstance(ops[0], pgm.AlterColumnType)
        assert ops[0].column == "ts"
    else:
        assert ops == ()


def test_diff_canonicalized_indexes_and_drop_exclude_kind() -> None:
    cols = (
        _col("account_id", primary_key=True),
        _col("tenant_id"),
        _col("status", "text"),
        _col("email", "character varying(255)"),
    )
    live_indexes = (
        pgm.IndexSnapshot(
            name="ix_account_active",
            columns=("tenant_id",),
            where_sql="((status)::text = 'active'::text)",
        ),
        pgm.IndexSnapshot(
            name="ix_account_email_lower",
            columns=("tenant_id", "expr_deadbeef"),
            exprs=(None, "lower((email)::text)"),
        ),
    )
    des_indexes = (
        pgm.IndexSnapshot(
            name="ix_account_active", columns=("tenant_id",), where_sql="status = 'active'"
        ),
        pgm.IndexSnapshot(
            name="ix_account_email_lower",
            columns=("tenant_id", "expr_cafebabe"),
            exprs=(None, "lower(email)"),
        ),
    )
    cur = pgm.SchemaSnapshot(
        schema="public",
        tables={"account": pgm.TableSnapshot(name="account", columns=cols, indexes=live_indexes)},
    )
    des = pgm.SchemaSnapshot(
        schema="public",
        tables={"account": pgm.TableSnapshot(name="account", columns=cols, indexes=des_indexes)},
    )
    canon_des = replace(
        des,
        tables={
            "account": replace(
                des.tables["account"],
                indexes=(
                    replace(des_indexes[0], where_sql="((status)::text = 'active'::text)"),
                    replace(des_indexes[1], exprs=(None, "lower((email)::text)")),
                ),
            )
        },
    )
    assert pgm.diff_snapshots(cur, des, canonical_desired=canon_des) == ()

    # Dropping an EXCLUDE constraint preserves ConstraintKind.EXCLUDE and BREAKING hazard
    ex_cols = (
        _col("booking_id", primary_key=True, identity=True),
        _col("room_id"),
        _col("stay", "daterange"),
    )
    ex_cur = pgm.SchemaSnapshot(
        schema="desk",
        tables={
            "booking": pgm.TableSnapshot(
                name="booking",
                schema="desk",
                columns=ex_cols,
                excludes=(
                    pgm.ExcludeSnapshot(
                        name="ex_room_window",
                        using="gist",
                        elements=(("room_id", "="), ("stay", "&&")),
                    ),
                ),
            )
        },
    )
    ex_des = pgm.SchemaSnapshot(
        schema="desk",
        tables={"booking": pgm.TableSnapshot(name="booking", schema="desk", columns=ex_cols)},
    )
    drops = [op for op in pgm.diff_snapshots(ex_cur, ex_des) if isinstance(op, pgm.DropConstraint)]
    assert len(drops) == 1
    assert drops[0].constraint_kind is pgm.enums.ConstraintKind.EXCLUDE
    hazards = drops[0].hazards(is_new_table=False)
    assert [(h.level, h.code, h.table) for h in hazards] == [
        (pgm.HazardLevel.BREAKING, "drop_constraint", "booking")
    ]
    assert "Dropping EXCLUDE constraint 'ex_room_window'" in hazards[0].message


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
    partial_where = {ix.columns: ix.where_sql for ix in room_tbl.indexes}[
        ("dormitory_id", "room_category_type_id")
    ]
    assert partial_where is not None
    assert "out_of_service" in partial_where

    no_action_fk = replace(Region.__pg_resolved_fks__[0], on_delete="no_action")
    monkeypatch.setattr(Region, "__pg_resolved_fks__", (no_action_fk,))
    assert (
        pgm.snapshot_from_tables(Region, schema="core").tables["region"].foreign_keys[0].on_delete
        is None
    )
    assert normalize_sql_expr("TRUE") == "true"
    assert normalize_sql_expr("(('a)b'))::text") == "'a)b'"


def test_dormitory_check_sti_generated_and_fk_ordering_evolutions() -> None:
    # 1. Stable-name and renamed CHECK expression edits emit DropConstraint before AddCheck
    room_tbl = pgm.snapshot_from_tables(Room, schema="ops").tables["room"]
    orig_chk = next(c for c in room_tbl.checks if "max_weight_kg" in c.expr_sql)
    for c_old, c_new in (
        (orig_chk, pgm.CheckSnapshot(name="ck_room_weight_v2", expr_sql="max_weight_kg >= 1000")),
        (
            pgm.CheckSnapshot(name="legacy_weight_chk", expr_sql="max_weight_kg >= 500"),
            pgm.CheckSnapshot(name="legacy_weight_chk", expr_sql="max_weight_kg >= 1000"),
        ),
    ):
        ops = pgm.diff_snapshots(
            pgm.SchemaSnapshot(schema="ops", tables={"room": replace(room_tbl, checks=(c_old,))}),
            pgm.SchemaSnapshot(schema="ops", tables={"room": replace(room_tbl, checks=(c_new,))}),
        )
        drop_i = next(
            i
            for i, o in enumerate(ops)
            if isinstance(o, pgm.DropConstraint) and o.name == c_old.name
        )
        add_i = next(
            i
            for i, o in enumerate(ops)
            if isinstance(o, pgm.AddCheck) and o.check.expr_sql == c_new.expr_sql
        )
        assert drop_i < add_i

    # 2. Adding an STI variant widens generated variant checks
    snap_v2 = pgm.snapshot_from_tables(TaskKindType, Task, schema="ops")
    task_v2 = snap_v2.tables["ops.task"]
    task_v1 = replace(
        task_v2,
        columns=tuple(
            c for c in task_v2.columns if c.name not in {"requires_welder", "parts_cost"}
        ),
        checks=(
            pgm.CheckSnapshot(name="ck_task_kind_v1", expr_sql="task_kind_type_id IN (1)"),
            pgm.CheckSnapshot(
                name="ck_task_cleaning_v1",
                expr_sql=(
                    "task_kind_type_id = 1 OR (extra_towels IS NULL AND peanut_refill_kg IS NULL)"
                ),
            ),
        ),
    )
    sti_ops = pgm.diff_snapshots(
        pgm.SchemaSnapshot(schema="ops", tables={**snap_v2.tables, "ops.task": task_v1}), snap_v2
    )
    assert any(isinstance(op, pgm.AddColumn) and op.column.name == "parts_cost" for op in sti_ops)
    added_checks = {op.check.expr_sql for op in sti_ops if isinstance(op, pgm.AddCheck)}
    assert any("task_kind_type_id" in e and "1, 2" in e for e in added_checks)
    assert any("parts_cost" in e for e in added_checks)
    assert any("extra_towels" in e for e in added_checks)

    # 3. Generated column expression edit -> AlterColumnExpression; stored->virtual -> Drop + Add
    charge_v1 = pgm.snapshot_from_tables(Charge, schema="desk").tables["charge"]
    charge_v2 = replace(
        charge_v1,
        columns=tuple(
            replace(c, generated_expr="quantity * unit_price * 2") if c.name == "amount" else c
            for c in charge_v1.columns
        ),
    )
    charge_v3 = replace(
        charge_v2,
        columns=tuple(
            replace(c, generated_stored=False) if c.name == "amount" else c
            for c in charge_v2.columns
        ),
    )
    gen_ops = pgm.diff_snapshots(
        pgm.SchemaSnapshot(schema="desk", tables={"charge": charge_v1}),
        pgm.SchemaSnapshot(schema="desk", tables={"charge": charge_v2}),
    )
    assert any(
        isinstance(o, pgm.AlterColumnExpression) and o.column == "amount" and o.stored
        for o in gen_ops
    )
    flip_ops = pgm.diff_snapshots(
        pgm.SchemaSnapshot(schema="desk", tables={"charge": charge_v2}),
        pgm.SchemaSnapshot(schema="desk", tables={"charge": charge_v3}),
    )
    assert next(i for i, o in enumerate(flip_ops) if isinstance(o, pgm.DropColumn)) < next(
        i for i, o in enumerate(flip_ops) if isinstance(o, pgm.AddColumn)
    )

    # 4. New table FK referencing newly added column + UNIQUE waits for AddUnique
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
            _fk("fk_dormitory_code__region", ("code",), "region", ("code",), ref_schema="core"),
        ),
    )
    fk_ops = pgm.diff_snapshots(
        pgm.SchemaSnapshot(schema="core", tables={"region": reg_v1}),
        pgm.SchemaSnapshot(schema="core", tables={"region": reg_v2, "dormitory": dorm_v2}),
    )
    add_uq_at = next(
        i for i, o in enumerate(fk_ops) if isinstance(o, pgm.AddUnique) and o.table == "region"
    )
    create_at, create_op = next(
        (i, o)
        for i, o in enumerate(fk_ops)
        if isinstance(o, pgm.CreateTable) and o.table.name == "dormitory"
    )
    fk_at = (
        next(
            i
            for i, o in enumerate(fk_ops)
            if isinstance(o, pgm.AddForeignKey) and o.table == "dormitory"
        )
        if create_op.defer_fks
        else create_at
    )
    assert fk_at > add_uq_at


def test_temporal_check_sig_repartition_and_explicit_schema_compilation() -> None:
    common = (
        _col("t_id", primary_key=True, identity=True),
        _col("seq"),
        _col("during", "tstzrange"),
    )
    s1 = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "t": pgm.TableSnapshot(
                name="t",
                columns=(*common, _col("old_title", "text")),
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
                columns=(*common, _col("new_title", "text")),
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
    assert {"add_temporal_constraint", "drop_constraint", "validate_constraint", "add_check"} <= {
        op.op_kind for op in pgm.diff_snapshots(s1, s2)
    }
    assert pgm.detect_potential_renames(s1, s2) == (("t", "old_title", "new_title"),)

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

    # Repartitioning recreates table; self/cyclic FKs defer cleanly; ambiguous rename -> ()
    base_pk = _col("base_id", primary_key=True)
    ev_tbl = pgm.TableSnapshot(name="ev", columns=(_col("ev_id", primary_key=True),))
    s_cur = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "base": pgm.TableSnapshot(
                name="base",
                columns=(base_pk, _col("x", "text"), _col("y", "text")),
                checks=(
                    pgm.CheckSnapshot(name="chk_old_val", expr_sql="base_id > 0", validated=True),
                ),
            ),
            "ev": ev_tbl,
        },
    )
    s_des = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "base": pgm.TableSnapshot(
                name="base",
                columns=(base_pk, _col("code", "text"), _col("a", "text"), _col("b", "text")),
                checks=(
                    pgm.CheckSnapshot(name="chk_new_val", expr_sql="base_id > 0", validated=True),
                ),
            ),
            "ev": replace(
                ev_tbl,
                partition_by=pgm.PartitionSnapshot(
                    strategy=pgm.enums.PartitionStrategy.RANGE, columns=("ev_id",)
                ),
            ),
            "node": pgm.TableSnapshot(
                name="node",
                columns=(
                    _col("node_id", primary_key=True),
                    _col("parent_id", nullable=True),
                    _col("other_id", nullable=True),
                ),
                foreign_keys=(
                    _fk("fk_node_self", ("parent_id",), "node", ("node_id",), ref_schema=None),
                    _fk("fk_node_other", ("other_id",), "other", ("other_id",), ref_schema=None),
                ),
            ),
            "other": pgm.TableSnapshot(
                name="other",
                columns=(_col("other_id", primary_key=True), _col("node_id", nullable=True)),
                foreign_keys=(
                    _fk("fk_other_node", ("node_id",), "node", ("node_id",), ref_schema=None),
                ),
            ),
        },
    )
    ops_mix = pgm.diff_snapshots(s_cur, s_des)
    assert next(
        i for i, o in enumerate(ops_mix) if isinstance(o, pgm.DropTable) and o.table == "ev"
    ) < next(
        i for i, o in enumerate(ops_mix) if isinstance(o, pgm.CreateTable) and o.table.name == "ev"
    )
    assert pgm.detect_potential_renames(s_cur, s_des) == ()

    # Explicit vs default table schema resolution in compile_plan
    explicit_tbl = pgm.TableSnapshot(
        name="guest", schema="desk", columns=(_col("guest_id", primary_key=True),)
    )
    default_tbl = pgm.TableSnapshot(
        name="note", schema="", columns=(_col("note_id", primary_key=True),)
    )
    ms_plan = pgm.compile_plan(
        (
            pgm.AddColumn(table="guest", column=_col("badge", "text", nullable=True)),
            pgm.AddColumn(table="note", column=_col("body", "text", nullable=True)),
        ),
        version="20261205_aaaaaa",
        title="multi_schema",
        schema="public",
        current_snapshot=pgm.SchemaSnapshot(schema="public", tables={"guest": explicit_tbl}),
        target_snapshot=pgm.SchemaSnapshot(
            schema="public", tables={"guest": explicit_tbl, "note": default_tbl}
        ),
    )
    sql = "\n".join(s.sql for s in ms_plan.steps if s.sql)
    assert "ALTER TABLE desk.guest" in sql
    assert "ALTER TABLE public.note" in sql
