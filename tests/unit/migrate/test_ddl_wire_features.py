import inspect
from dataclasses import replace

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.migrate._catalog import (
    normalize_storage_param_value,
    parse_exclude_condef,
    parse_reloptions,
)
from pgdorm.migrate._plan import normalize_migration_ops
from tests.test_support.dorm import DoorEvent, Guest, RoomAvailability
from tests.test_support.model_fixtures import (
    GeoRegion,
    RangeOnlyBooking,
    RangeOnlySlot,
    ScheduleBooking,
    ScheduleSlot,
    VectorDoc,
)

pytestmark = pytest.mark.unit


def test_nd_array_type_resolution_and_auto_check() -> None:
    resolved_2d = pg.model.resolve_pg_type(list[list[pg.Int4]], col_origin=pg.Col)
    assert resolved_2d.pg_type == "int4[][]"
    assert resolved_2d.array_dims == 2

    resolved_3d = pg.model.resolve_pg_type(list[list[list[str]]], col_origin=pg.Col)
    assert resolved_3d.pg_type == "text[][][]"
    assert resolved_3d.array_dims == 3


def test_unlogged_table_lint_and_ddl() -> None:
    assert RoomAvailability.__pg_unlogged__ is True
    assert RoomAvailability._to_ir_spec().unlogged is True

    with pytest.raises(pg.SchemaLintError, match=r"unlogged=True.*temp=OnCommit"):

        class BadTempUnlogged(pg.Table, unlogged=True, temp=pg.enums.OnCommit.DELETE_ROWS):
            bad_temp_unlogged_id: pg.Col[int] = pg.pk()

    with pytest.raises(pg.SchemaLintError, match=r"unlogged=True.*PartitionBy"):

        class BadPartUnlogged(pg.Table, schema="dorm", unlogged=True):
            bad_part_unlogged_id: pg.Col[int] = pg.pk()
            bucket: pg.Col[int]

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.PartitionBy(strategy=pg.enums.PartitionStrategy.HASH, columns=("bucket",)),
                )


def test_ddl_fragment_validation_multischema_keying_and_drift_guards() -> None:
    bad_idx = pgm.CreateIndex(
        table="region",
        index=pgm.IndexSnapshot(
            name="ix_bad", columns=("code",), opclasses=("text_ops); DROP TABLE x",)
        ),
    )
    with pytest.raises(ValueError, match="Invalid index opclass"):
        pgm.compile_plan([bad_idx], schema="core")

    for bad_expr in ("true; SELECT 1", "true)", "(true", "'unclosed"):
        bad_chk = pgm.AddCheck(
            table="region", check=pgm.CheckSnapshot(name="ck_bad", expr_sql=bad_expr)
        )
        with pytest.raises(ValueError, match="Invalid CHECK"):
            pgm.compile_plan([bad_chk], schema="core")

    # Multi-schema identical table names target only the mutated schema.
    cols = (
        pgm.ColumnSnapshot(name="region_id", pg_type="bigint", primary_key=True, identity=True),
        pgm.ColumnSnapshot(name="note", pg_type="text", nullable=True),
    )
    t1 = pgm.TableSnapshot(name="region", schema="tenant_a", columns=cols)
    t2 = pgm.TableSnapshot(name="region", schema="tenant_b", columns=cols)
    cur = pgm.SchemaSnapshot(
        schema="tenant_a",
        schemas=("tenant_a", "tenant_b"),
        tables={"tenant_a.region": t1, "tenant_b.region": t2},
    )
    des = replace(
        cur, tables={"tenant_a.region": replace(t1, columns=cols[:1]), "tenant_b.region": t2}
    )
    ops = pgm.diff_snapshots(cur, des)
    plan = pgm.compile_plan(ops, schema="tenant_a", current_snapshot=cur, target_snapshot=des)
    assert "tenant_a.region" in (plan.steps[0].sql or "")
    assert "tenant_b" not in (plan.steps[0].sql or "")

    # Drift detection covers wiped TypeTable seeds, RLS state, policies, and DropConstraint.
    rec_t = replace(
        t1,
        type_seeds=(("1", "a"),),
        rls_enabled=True,
        rls_forced=True,
        policies=(pgm.PolicySnapshot(name="p1"),),
    )
    drift = pgm.detect_drift(
        pgm.SchemaSnapshot(schema="tenant_a", tables={"region": rec_t}),
        pgm.SchemaSnapshot(schema="tenant_a", tables={"region": t1}),
    )
    assert {item.kind for item in drift.items} >= {"sync_type_table", "disable_rls", "drop_policy"}
    assert pgm.DropConstraint(table="missing", name="ck").provides("core", current=cur)


def test_existing_table_index_diff_propagates_partitioned_flag() -> None:
    des = pgm.snapshot_from_tables(Guest, schema="dorm")
    part_des = pgm.snapshot_from_tables(DoorEvent, schema="ops")
    part_cur = replace(
        part_des,
        tables={"door_event": replace(part_des.tables["door_event"], indexes=())},
    )
    part_idx_ops = [
        op for op in pgm.diff_snapshots(part_cur, part_des) if isinstance(op, pgm.CreateIndex)
    ]
    assert part_idx_ops
    assert all(op.partitioned is True for op in part_idx_ops)

    plain_cur = replace(des, tables={"guest": replace(des.tables["guest"], indexes=())})
    plain_idx_ops = [
        op for op in pgm.diff_snapshots(plain_cur, des) if isinstance(op, pgm.CreateIndex)
    ]
    assert plain_idx_ops
    assert all(op.partitioned is False for op in plain_idx_ops)


def test_non_btree_and_expression_index_snapshots() -> None:
    gin_snap = pgm.IndexSnapshot(
        name="ix_guest_email_gin",
        columns=("email",),
        using="gin",
        opclasses=("gin_trgm_ops",),
        exprs=("lower(email)",),
    )
    assert pgm.IndexSnapshot.from_dict(gin_snap.to_dict()) == gin_snap
    plan = pgm.compile_plan([pgm.CreateIndex(table="guest", index=gin_snap)], schema="dorm")
    step_sql = plan.steps[0].sql or ""
    assert "USING gin" in step_sql
    assert "gin_trgm_ops" in step_sql
    assert "(lower(email))" in step_sql

    with pytest.raises(pg.SchemaLintError, match="Duplicate index name"):

        class DupExprIdx(pg.Table, schema="dorm"):
            dup_expr_idx_id: pg.Col[int] = pg.pk()
            email: pg.Col[str]

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.Index(pg.func("lower", cls.email)),
                    pg.Index(pg.func("lower", cls.email)),
                )


def test_period_fk_snapshot_diff_compile_order_and_render() -> None:
    fk_plain = pgm.FkSnapshot(
        name="fk_booking_slot",
        columns=("resource_id", "during"),
        ref_schema="ext",
        ref_table="schedule_slot",
        ref_columns=("resource_id", "during"),
        on_delete="RESTRICT",
    )
    fk_period = replace(fk_plain, period=True)
    plain_dict = fk_plain.to_dict()
    assert "period" not in plain_dict
    assert pgm.FkSnapshot.from_dict(plain_dict) == fk_plain
    period_dict = fk_period.to_dict()
    assert period_dict["period"] is True
    assert pgm.FkSnapshot.from_dict(period_dict) == fk_period

    snap = pgm.snapshot_from_tables(ScheduleSlot, ScheduleBooking, schema="ext")
    assert snap.extensions == ("btree_gist",)
    booking_snap = snap.tables["schedule_booking"]
    assert len(booking_snap.foreign_keys) == 1
    assert booking_snap.foreign_keys[0].period is True
    assert any(
        idx.columns == ("resource_id", "during") and idx.using == "gist"
        for idx in booking_snap.indexes
    )

    range_only = pgm.snapshot_from_tables(RangeOnlySlot, RangeOnlyBooking, schema="ext")
    assert range_only.extensions == ()
    assert range_only.tables["range_only_booking"].foreign_keys[0].period is True

    # Toggling `period` changes canonical hash and emits DropConstraint + AddForeignKey.
    cur_t = replace(booking_snap, foreign_keys=(fk_plain,))
    des_t = replace(booking_snap, foreign_keys=(fk_period,))
    cur_s = pgm.SchemaSnapshot(schema="ext", tables={"schedule_booking": cur_t})
    des_s = pgm.SchemaSnapshot(schema="ext", tables={"schedule_booking": des_t})
    assert cur_s.canonical_hash() != des_s.canonical_hash()
    diff_ops = pgm.diff_snapshots(cur_s, des_s)
    assert [op.op_kind for op in diff_ops] == ["drop_constraint", "add_foreign_key"]
    assert isinstance(diff_ops[1], pgm.AddForeignKey)
    assert diff_ops[1].fk.period is True

    # Both CreateTable and AddForeignKey emit PG 18 PERIOD foreign key SQL.
    create_plan = pgm.compile_plan(
        pgm.diff_snapshots(pgm.SchemaSnapshot(schema="ext", schemas=("ext",), tables={}), snap),
        schema="ext",
        online=False,
    )
    create_sql = "\n".join(s.sql or "" for s in create_plan.steps)
    assert "FOREIGN KEY (resource_id, PERIOD during)" in create_sql
    assert "REFERENCES ext.schedule_slot (resource_id, PERIOD during)" in create_sql

    add_fk_plan = pgm.compile_plan(
        (pgm.AddForeignKey(table="schedule_booking", fk=fk_period),), schema="ext", online=False
    )
    assert "FOREIGN KEY (resource_id, PERIOD during)" in (add_fk_plan.steps[0].sql or "")
    rendered = pgm.render_python_migration(add_fk_plan)
    assert "'period': True" in rendered
    compile(rendered, "<period_fk_migration>", "exec")

    # AddTemporalConstraint orders before AddForeignKey targeting the temporal key,
    # and cross-op FK deferral defers inline PERIOD FKs referencing new temporal constraints.
    slot_tc = snap.tables["schedule_slot"].temporal_constraints[0]
    ordered = pgm.order_ops_by_dependencies(
        (
            pgm.AddForeignKey(table="schedule_booking", fk=booking_snap.foreign_keys[0]),
            pgm.AddTemporalConstraint(table="schedule_slot", temporal=slot_tc),
        ),
        schema="ext",
    )
    assert [op.op_kind for op in ordered] == ["add_temporal_constraint", "add_foreign_key"]

    deferred = pgm.order_ops_by_dependencies(
        (
            pgm.CreateTable(table=booking_snap),
            pgm.AddTemporalConstraint(table="schedule_slot", temporal=slot_tc),
        ),
        schema="ext",
    )
    assert [op.op_kind for op in deferred] == [
        "create_table",
        "add_temporal_constraint",
        "add_foreign_key",
    ]


def test_exclude_constraints_snapshot_diff_compile_order_and_render() -> None:
    ex_plain = pgm.ExcludeSnapshot(
        name="ex_booking_during",
        using="gist",
        elements=(("resource_id", "="), ("during", "&&")),
        where_sql="confirmed",
    )
    ex_btree = pgm.ExcludeSnapshot(
        name="ex_btree_only",
        using="btree",
        elements=(("resource_id", "="),),
    )
    assert pgm.ExcludeSnapshot.from_dict(ex_plain.to_dict()) == ex_plain
    assert ex_btree.to_dict()["using"] == "btree"
    assert pgm.ExcludeSnapshot.from_dict(ex_btree.to_dict()) == ex_btree

    snap = pgm.snapshot_from_tables(ScheduleSlot, ScheduleBooking, schema="ext")
    booking = snap.tables["schedule_booking"]
    assert len(booking.excludes) == 1
    assert booking.excludes[0].using == "gist"
    assert booking.excludes[0].elements == (("resource_id", "="), ("during", "&&"))
    assert booking.excludes[0].where_sql == "confirmed"
    assert pgm.TableSnapshot.from_dict(booking.to_dict()) == booking

    geo_snap = pgm.snapshot_from_tables(GeoRegion, schema="ext")
    assert geo_snap.tables["geo_region"].excludes[0].using == "custom_gist"
    assert geo_snap.tables["geo_region"].excludes[0].elements == (("bounds", "&&"),)

    # Diffing excludes: rename, preserve, drop, and add.
    cur_t = replace(
        booking,
        excludes=(
            replace(ex_plain, name="ex_old_name"),
            ex_btree,
            pgm.ExcludeSnapshot(
                name="ex_keep_preserved",
                using="gist",
                elements=(("during", "&&"),),
            ),
        ),
    )
    des_t = replace(
        booking,
        excludes=(
            ex_plain,
            pgm.ExcludeSnapshot(
                name="ex_added_new",
                using="gist",
                elements=(("during", "&&"),),
                where_sql="resource_id > 0",
            ),
        ),
        preserved_constraints=("ex_keep_preserved",),
    )
    cur_s = pgm.SchemaSnapshot(schema="ext", tables={"schedule_booking": cur_t})
    des_s = pgm.SchemaSnapshot(schema="ext", tables={"schedule_booking": des_t})
    assert cur_s.canonical_hash() != des_s.canonical_hash()
    ops = pgm.diff_snapshots(cur_s, des_s)
    assert any(
        isinstance(op, pgm.RenameConstraint)
        and op.old_name == "ex_old_name"
        and op.new_name == "ex_booking_during"
        for op in ops
    )
    assert any(isinstance(op, pgm.DropConstraint) and op.name == "ex_btree_only" for op in ops)
    assert not any(
        isinstance(op, pgm.DropConstraint) and op.name == "ex_keep_preserved" for op in ops
    )
    add_ops = [op for op in ops if isinstance(op, pgm.AddExclude)]
    assert len(add_ops) == 1
    assert add_ops[0].exclude.name == "ex_added_new"

    # Compile AddExclude (with & without where_sql, long ident hazard, bad SQL fragment) & render.
    plan = pgm.compile_plan(
        (
            pgm.AddExclude(table="schedule_booking", exclude=ex_plain),
            pgm.AddExclude(
                table="schedule_booking",
                exclude=replace(ex_plain, name="ex_" + "x" * 70, where_sql=None),
            ),
        ),
        schema="ext",
    )
    assert "EXCLUDE USING gist" in (plan.steps[0].sql or "")
    assert "WHERE (confirmed)" in (plan.steps[0].sql or "")
    assert any(h.code == "identifier_too_long" for h in plan.hazards)
    rendered = pgm.render_python_migration(plan)
    assert "pgm.AddExclude(" in rendered
    assert "pgm.ExcludeSnapshot.from_dict(" in rendered
    compile(rendered, "<exclude_migration>", "exec")

    with pytest.raises(ValueError, match="Invalid EXCLUDE"):
        pgm.compile_plan(
            (
                pgm.AddExclude(
                    table="schedule_booking",
                    exclude=replace(ex_plain, where_sql="confirmed; DROP TABLE x"),
                ),
            ),
            schema="ext",
        )

    # Dependency ordering: DropConstraint on an Exclude releases col_dep before DropColumn,
    # and AddExclude orders after AddColumn for both element and WHERE columns.
    drop_order = pgm.order_ops_by_dependencies(
        (
            pgm.DropColumn(table="schedule_booking", column="during"),
            pgm.DropConstraint(table="schedule_booking", name="ex_old_name"),
            pgm.DropConstraint(table="schedule_booking", name="other_unrelated_con"),
        ),
        schema="ext",
        current=cur_s,
    )
    assert drop_order.index(
        pgm.DropConstraint(table="schedule_booking", name="ex_old_name")
    ) < drop_order.index(pgm.DropColumn(table="schedule_booking", column="during"))

    add_order = pgm.order_ops_by_dependencies(
        (
            pgm.AddExclude(table="schedule_booking", exclude=ex_plain),
            pgm.AddColumn(
                table="schedule_booking",
                column=pgm.ColumnSnapshot(name="confirmed", pg_type="boolean"),
            ),
            pgm.AddExclude(table="schedule_booking", exclude=ex_btree),
        ),
        schema="ext",
    )
    assert [op.op_kind for op in add_order].index("add_column") < [
        op.op_kind for op in add_order
    ].index("add_exclude")

    # Parser unit checks for PG pg_get_constraintdef EXCLUDE formatting.
    assert parse_exclude_condef(
        'EXCLUDE USING gist ("order" WITH =, during WITH OPERATOR(public.&&)) WHERE ((confirmed))'
    ) == ("gist", (("order", "="), ("during", "&&")), "confirmed")
    assert parse_exclude_condef("EXCLUDE USING custom_gist (bounds WITH &&)") == (
        "custom_gist",
        (("bounds", "&&"),),
        None,
    )


def test_custom_index_am_and_storage_params_snapshot_diff_and_compile() -> None:
    snap = pgm.snapshot_from_tables(VectorDoc, schema="ext")
    assert snap.extensions == ("postgis", "vector")
    vec_tbl = snap.tables["vector_doc"]
    hnsw_idx = next(i for i in vec_tbl.indexes if i.using == "hnsw")
    assert ("m", "16") in hnsw_idx.storage_params
    assert ("ef_construction", "64") in hnsw_idx.storage_params
    assert ("label", "'v1'") in hnsw_idx.storage_params
    assert pgm.IndexSnapshot.from_dict(hnsw_idx.to_dict()) == hnsw_idx

    # Normalization aligns PG reloptions with Python IR storage params.
    assert normalize_storage_param_value("'exact'") == "exact"
    assert normalize_storage_param_value("off") == "false"
    assert normalize_storage_param_value("on") == "true"
    assert parse_reloptions(["fillfactor=80", "fastupdate=off"]) == (
        ("fastupdate", "false".replace("false", "off")),
        ("fillfactor", "80"),
    )
    assert parse_reloptions(None) == ()

    # Equivalent storage_params ('exact' vs exact, false vs off) produce zero diff.
    live_equiv = replace(
        hnsw_idx,
        storage_params=tuple(
            (k, "off" if v == "false" else ("on" if v == "true" else v.strip("'")))
            for k, v in hnsw_idx.storage_params
        ),
    )
    cur_t = replace(vec_tbl, indexes=(live_equiv,))
    des_t = replace(vec_tbl, indexes=(hnsw_idx,))
    cur_s = pgm.SchemaSnapshot(schema="ext", tables={"vector_doc": cur_t})
    des_s = pgm.SchemaSnapshot(schema="ext", tables={"vector_doc": des_t})
    assert cur_s.canonical_hash() == des_s.canonical_hash()
    assert pgm.diff_snapshots(cur_s, des_s) == ()

    # Mutating a storage param emits DropIndex + CreateIndex with USING hnsw + WITH (...).
    tuned = replace(
        hnsw_idx,
        storage_params=(("m", "32"), ("ef_construction", "128")),
    )
    diff_ops = pgm.diff_snapshots(
        des_s,
        pgm.SchemaSnapshot(schema="ext", tables={"vector_doc": replace(vec_tbl, indexes=(tuned,))}),
    )
    assert [op.op_kind for op in diff_ops] == ["drop_index", "create_index"]
    plan = pgm.compile_plan(diff_ops, schema="ext", online=False)
    create_sql = plan.steps[1].sql or ""
    assert "USING hnsw" in create_sql
    assert "WITH (m = 32, ef_construction = 128)" in create_sql


def test_apply_ddl_sequence_normalization_and_bundled_policy_signatures() -> None:
    op1 = pgm.AnalyzeTable(table="guest")
    op2 = pgm.AnalyzeTable(table="room")
    assert normalize_migration_ops((op1, op2)) == (op1, op2)
    assert normalize_migration_ops(([op1, op2],)) == (op1, op2)
    assert normalize_migration_ops(((op1, op2),)) == (op1, op2)
    assert normalize_migration_ops(()) == ()
    assert normalize_migration_ops(([],)) == ()

    for bad_args in (("bad",), (123,), ([op1, "bad"],), ([op1], op2)):
        with pytest.raises(TypeError, match="apply_ddl"):
            normalize_migration_ops(bad_args)  # ty: ignore[invalid-argument-type]

    sync_params = inspect.signature(pgm.sync_schema).parameters
    upgrade_params = inspect.signature(pgm.upgrade_schema).parameters
    assert len(sync_params) <= 8
    assert len(upgrade_params) <= 8
    for removed in ("allow_destructive", "allow_breaking", "allow_drift"):
        assert removed not in sync_params
        assert removed not in upgrade_params
    policy = pgm.MigrationPolicy(allow_destructive=True, allow_breaking=True, allow_drift=True)
    assert (policy.allow_destructive, policy.allow_breaking, policy.allow_drift) == (
        True,
        True,
        True,
    )
