from typing import Any

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm import typing as pgt
from pgdorm.migrate._catalog import normalize_sql_expr
from tests.test_support.dorm import (
    Booking,
    CardPayment,
    DoorEventDefault,
    Dormitory,
    FrontDeskNote,
    Guest,
    Payment,
    PaymentMethodType,
    RatePlan,
    Region,
    Room,
    RoomAssignment,
    SecurityDeskLog,
    StageGuestFeed,
    StayQuote,
)


async def _noop_python_op(_tx: pgd.Transaction) -> None:
    return None


def test_compile_plan_render_and_op_helpers_exhaustive() -> None:
    col_id = pgdm.ColumnSnapshot(name="item_id", pg_type="bigint", primary_key=True, identity=True)
    col_name = pgdm.ColumnSnapshot(name="name", pg_type="character varying(50)", nullable=True)
    col_vol = pgdm.ColumnSnapshot(name="uid", pg_type="uuid", default_sql="gen_random_uuid()")
    col_gen = pgdm.ColumnSnapshot(
        name="upper_name", pg_type="text", generated_expr="upper(name)", generated_stored=True
    )
    fk_snap = pgdm.FkSnapshot(
        name="fk_item_parent",
        columns=("parent_id",),
        ref_table="parent",
        ref_columns=("parent_id",),
        on_delete=pgd.enums.OnDelete.CASCADE,
    )
    uq_snap = pgdm.UniqueSnapshot(name="uq_item_name", columns=("name",))
    chk_snap = pgdm.CheckSnapshot(name="chk_item_name", expr_sql="name <> ''")
    tc_snap = pgdm.TemporalSnapshot(
        name="pk_item_span", columns=("item_id",), range_column="span", is_primary_key=True
    )
    idx_snap = pgdm.IndexSnapshot(name="idx_item_name", columns=("name",), unique=False)
    part_snap = pgdm.PartitionSnapshot(
        strategy=pgdm.enums.PartitionStrategy.RANGE, columns=("day_key",)
    )
    tbl_snap = pgdm.TableSnapshot(
        name="item",
        columns=(col_id, col_name),
        foreign_keys=(fk_snap,),
        unique_constraints=(uq_snap,),
        checks=(chk_snap,),
        temporal_constraints=(tc_snap,),
        indexes=(idx_snap,),
        partition_by=part_snap,
        type_seeds=(("1", "one"),),
    )

    # Round-trip all snapshot to_dict / from_dict & helper properties
    schema_snap = pgdm.SchemaSnapshot(
        schema="app",
        tables={
            "item": tbl_snap,
            "bad": pgdm.TableSnapshot(
                name="bad",
                columns=(
                    pgdm.ColumnSnapshot(
                        name="x",
                        pg_type="text",
                        nullable=False,
                        not_null_constraint="bad_x_not_null",
                        not_null_validated=False,
                    ),
                ),
                indexes=(pgdm.IndexSnapshot(name="idx_bad", columns=("x",), valid=False),),
            ),
        },
    )
    roundtrip = pgdm.SchemaSnapshot.from_dict(schema_snap.to_dict())
    assert roundtrip.tables["item"].name == "item"
    assert schema_snap.invalid_indexes == (("bad", "idx_bad"),)
    assert schema_snap.unvalidated_constraints == (("bad", "bad_x_not_null"),)
    assert pgdm.HazardLevel.DESTRUCTIVE.label == "destructive"
    assert pgdm.LockMode.SHARE_UPDATE_EXCLUSIVE.label == "SHARE UPDATE EXCLUSIVE"

    # Exercise normalize_sql_expr directly
    assert normalize_sql_expr("((CURRENT_TIMESTAMP))") == "now()"
    assert normalize_sql_expr("(a = 1) AND (b = 2)") == "(a = 1) AND (b = 2)"
    assert normalize_sql_expr("ARRAY[]::text[]") == "ARRAY[]::text[]"

    sn = pgdm.snapshot_from_tables(Dormitory, Guest, RatePlan, StayQuote, schema="desk")
    assert "desk.stay_quote" in sn.tables
    sq_fks = {fk.columns: fk.on_delete for fk in sn.tables["desk.stay_quote"].foreign_keys}
    assert sq_fks[("dormitory_id", "rate_plan_id")] == "SET NULL (rate_plan_id)"

    # Custom error attributes
    hz = pgt.MigrationHazard(level=pgdm.HazardLevel.BREAKING, code="c", message="m")
    assert pgdm.UnsafeMigrationError("u", hazards=(hz,)).hazards == (hz,)
    dr = pgt.DriftReport(schema="app", items=())
    assert pgdm.DriftError("d", report=dr).report is dr

    # Op constructors (canonical PascalCase dataclasses)
    assert pgdm.DropColumn(table="sample_entity", column="note").column == "note"
    assert (
        pgdm.RenameColumn(table="sample_entity", old_name="note", new_name="memo").new_name
        == "memo"
    )
    assert (
        pgdm.RenameTable(old_name="sample_entity", new_name="sample_entity_v2").new_name
        == "sample_entity_v2"
    )
    assert pgdm.SetNotNull(table="sample_entity", column="note").column == "note"
    assert pgdm.DropNotNull(table="sample_entity", column="label").column == "label"
    assert pgdm.AddUnique(
        table="sample_entity",
        unique=pgdm.UniqueSnapshot(name="uq_lbl", columns=("label",)),
    ).unique.columns == ("label",)
    assert (
        pgdm.AddCheck(
            table="sample_entity",
            check=pgdm.CheckSnapshot(name="chk_lbl", expr_sql="label <> ''"),
        ).table
        == "sample_entity"
    )
    assert pgdm.CreateSchema(schema="s1").schema == "s1"
    assert pgdm.DropSchema(schema="s1", cascade=True).cascade is True
    assert pgdm.EnableRls(table="sample_entity", force=True).force is True
    assert (
        pgdm.CreatePolicy(
            table="sample_entity",
            name="p1",
            using=pgd.lit(True),
            with_check=Guest.guest_id > 0,
        ).name
        == "p1"
    )
    assert pgdm.AnalyzeTable(table="sample_entity").table == "sample_entity"
    assert pgdm.SyncTypeTable(
        table="tag_enum_type",
        pk_column="tag_enum_type_id",
        pk_pg_type="integer",
        seeds=(("1", "one"), ("2", "two")),
    ).seeds == (("1", "one"), ("2", "two"))

    # Immutable TypeTable (id, code) contract: updating an existing id's code is rejected
    tt_old = pgdm.TableSnapshot(
        name="tag_enum_type",
        columns=(
            pgdm.ColumnSnapshot(name="tag_enum_type_id", pg_type="integer", primary_key=True),
            pgdm.ColumnSnapshot(name="code", pg_type="text"),
        ),
        type_seeds=(("1", "one"), ("2", "two")),
    )
    tt_bad = pgdm.TableSnapshot(
        name="tag_enum_type",
        columns=tt_old.columns,
        type_seeds=(("1", "renamed"), ("2", "two")),
    )
    with pytest.raises(pgd.SchemaLintError, match="immutable"):
        pgdm.diff_snapshots(
            pgdm.SchemaSnapshot(schema="public", tables={"tag_enum_type": tt_old}),
            pgdm.SchemaSnapshot(schema="public", tables={"tag_enum_type": tt_bad}),
        )

    all_ops: tuple[pgdm.MigrationOp, ...] = (
        pgdm.CreateSchema(schema="app"),
        pgdm.CreateTable(table=tbl_snap, defer_fks=()),
        pgdm.AddColumn(
            table="item",
            column=pgdm.ColumnSnapshot(name="extra_new", pg_type="text", nullable=True),
        ),
        pgdm.RenameTable(old_name="item", new_name="item_v2"),
        pgdm.AddColumn(table="existing", column=col_vol),
        pgdm.AddColumn(table="existing", column=col_gen),
        pgdm.AddColumn(
            table="existing",
            column=pgdm.ColumnSnapshot(
                name="virt_gen",
                pg_type="text",
                generated_expr="lower(name)",
                generated_stored=False,
            ),
        ),
        pgdm.DropColumn(table="existing", column="old_c"),
        pgdm.RenameColumn(table="existing", old_name="a", new_name="b"),
        pgdm.AlterColumnType(
            table="existing", column="c1", old_type="varchar(20)", new_type="text"
        ),
        pgdm.AlterColumnType(
            table="existing", column="c2", old_type="varchar(20)", new_type="varchar(50)"
        ),
        pgdm.AlterColumnType(
            table="existing", column="c3", old_type="numeric(10,2)", new_type="numeric"
        ),
        pgdm.AlterColumnType(
            table="existing", column="c4", old_type="numeric(10,2)", new_type="numeric(12,2)"
        ),
        pgdm.AlterColumnType(table="existing", column="c5", old_type=None, new_type="bigint"),
        pgdm.AlterColumnType(table="existing", column="c6", old_type="text", new_type="text"),
        pgdm.AlterColumnExpression(
            table="existing", column="g", old_expr="a", new_expr="b", stored=True
        ),
        pgdm.AddTemporalConstraint(table="existing", temporal=tc_snap),
        pgdm.SetColumnDefault(table="existing", column="c1", default_sql="'x'"),
        pgdm.DropColumnDefault(table="existing", column="c1"),
        pgdm.SetNotNull(table="existing", column="c1"),
        pgdm.DropNotNull(table="existing", column="c1"),
        pgdm.AddForeignKey(table="existing", fk=fk_snap),
        pgdm.AddCheck(table="existing", check=chk_snap),
        pgdm.AddUnique(table="existing", unique=uq_snap),
        pgdm.DropConstraint(table="existing", name="old_con"),
        pgdm.ValidateConstraint(table="existing", name="fk_item_parent"),
        pgdm.CreateIndex(table="existing", index=idx_snap),
        pgdm.DropIndex(table="existing", name="idx_item_name"),
        pgdm.SyncTypeTable(
            table="tag_enum_type",
            pk_column="tag_enum_type_id",
            pk_pg_type="integer",
            seeds=(("1", "one"),),
        ),
        pgdm.SyncTypeTable(
            table="uuid_enum_type",
            pk_column="uuid_enum_type_id",
            pk_pg_type="uuid",
            seeds=(("11111111-1111-1111-1111-111111111111", "u1"),),
        ),
        pgdm.SyncTypeTable(
            table="empty_type",
            pk_column="empty_type_id",
            pk_pg_type="text",
            seeds=(),
        ),
        pgdm.AnalyzeTable(table="existing"),
        pgdm.RenameTable(old_name="existing", new_name="existing_v2"),
        pgdm.EnableRls(table="existing_v2", force=True),
        pgdm.ForceRls(table="existing_v2", force=True),
        pgdm.ForceRls(table="existing_v2", force=False),
        pgdm.DisableRls(table="existing_v2", no_force=True),
        pgdm.DisableRls(table="existing_v2", no_force=False),
        pgdm.DropPolicy(table="existing_v2", name="pol_old"),
        pgdm.AddForeignKey(
            table="existing_v2",
            fk=pgdm.FkSnapshot(
                name="fk_partial_null",
                columns=("a", "b"),
                ref_table="parent",
                ref_columns=("a", "b"),
                on_delete='SET NULL ("b")',
            ),
        ),
        pgdm.RunPython(name="backfill", fn=_noop_python_op, target_table="existing_v2"),
        pgdm.DropTable(table="existing_v2", cascade=True),
        pgdm.DropSchema(schema="app", cascade=True),
    )

    plan_online = pgdm.compile_plan(
        all_ops, schema="app", version="20261203_aaaaaa", title="all", online=True
    )
    assert not plan_online.is_empty
    assert plan_online.has_destructive
    assert plan_online.has_breaking
    assert any(s.sql is None for s in plan_online.steps)  # PythonAction
    assert any(
        s.sql is not None and "ON CONFLICT" in s.sql for s in plan_online.steps
    )  # QueryAction
    pol_plan = pgdm.compile_plan(
        (pgdm.CreatePolicy(table="existing_v2", name="pol_" + "x" * 70, using=pgd.lit(True)),),
        schema="app",
    )
    assert any(h.code == "identifier_too_long" for h in pol_plan.hazards)
    rendered_pol = pgdm.render_python_migration(pol_plan)
    assert "pgdm.CreatePolicy(" in rendered_pol
    assert "pgdm.PolicySnapshot.from_dict(" in rendered_pol
    compile(rendered_pol, "<policy_migration>", "exec")

    # Offline compilation covers non-concurrent / single-phase branches of _ddl_ops.py
    plan_offline = pgdm.compile_plan(
        (
            pgdm.SetNotNull(table="existing", column="c1"),
            pgdm.AddForeignKey(table="existing", fk=fk_snap),
            pgdm.AddCheck(table="existing", check=chk_snap),
            pgdm.AddUnique(table="existing", unique=uq_snap),
            pgdm.CreateIndex(table="existing", index=idx_snap),
            pgdm.DropIndex(table="existing", name="idx_item_name"),
            pgdm.EnableRls(table="existing", force=False),
            pgdm.SyncTypeTable(
                table="str_type",
                pk_column="str_type_id",
                pk_pg_type="text",
                seeds=(("k", "v"),),
                prune=True,
            ),
        ),
        schema="app",
        online=False,
    )
    assert len(plan_offline.steps) == 9

    # Render Python migration covers every branch in _render.py
    rendered = pgdm.render_python_migration(plan_online)
    assert "pgdm.CreateSchema(" in rendered
    assert "pgdm.DropSchema(" in rendered
    assert "pgdm.RunPython(" in rendered

    # StrEnum values (e.g. IndexMethod.GIN) must serialize as plain strings, never enum reprs
    gin_idx = pgdm.IndexSnapshot(
        name="ix_guest_trgm",
        columns=("last_name",),
        using=pgd.enums.IndexMethod.GIN,
        opclasses=("gin_trgm_ops",),
    )
    gin_plan = pgdm.compile_plan((pgdm.CreateIndex(table="guest", index=gin_idx),), schema="desk")
    gin_src = pgdm.render_python_migration(gin_plan)
    assert "<IndexMethod." not in gin_src
    compile(gin_src, "<gin_migration>", "exec")


def test_diff_snapshots_edge_cases() -> None:
    # TypeTable new + seed diff + dropped table + col mutations + invalid index + not-null
    cur_t = pgdm.TableSnapshot(
        name="t1",
        columns=(
            pgdm.ColumnSnapshot(name="t1_id", pg_type="bigint", primary_key=True),
            pgdm.ColumnSnapshot(name="a", pg_type="integer", default_sql="1", nullable=True),
            pgdm.ColumnSnapshot(name="b", pg_type="text", nullable=False),
            pgdm.ColumnSnapshot(
                name="c",
                pg_type="text",
                nullable=False,
                not_null_constraint="t1_c_not_null",
                not_null_validated=False,
            ),
            pgdm.ColumnSnapshot(name="g_keep", pg_type="text"),
        ),
        foreign_keys=(
            pgdm.FkSnapshot(
                name="fk_drop", columns=("a",), ref_table="other", ref_columns=("other_id",)
            ),
        ),
        unique_constraints=(pgdm.UniqueSnapshot(name="uq_drop", columns=("b",)),),
        checks=(pgdm.CheckSnapshot(name="chk_same", expr_sql="a > 0", validated=True),),
        temporal_constraints=(
            pgdm.TemporalSnapshot(
                name="tc_keep", columns=("t1_id",), range_column="r", is_primary_key=False
            ),
        ),
        indexes=(pgdm.IndexSnapshot(name="idx_invalid", columns=("b",), valid=False),),
        type_seeds=(("1", "one"),),
    )
    des_t = pgdm.TableSnapshot(
        name="t1",
        columns=(
            pgdm.ColumnSnapshot(name="t1_id", pg_type="bigint", primary_key=True),
            pgdm.ColumnSnapshot(name="a", pg_type="bigint", default_sql=None, nullable=False),
            pgdm.ColumnSnapshot(name="b", pg_type="text", nullable=True),
            pgdm.ColumnSnapshot(name="c", pg_type="text", nullable=False),
            pgdm.ColumnSnapshot(name="g_keep", pg_type="text"),
            pgdm.ColumnSnapshot(
                name="g_new", pg_type="text", generated_expr="upper(b)", generated_stored=False
            ),
        ),
        checks=(pgdm.CheckSnapshot(name="chk_same", expr_sql="a > 0", validated=True),),
        temporal_constraints=(
            pgdm.TemporalSnapshot(
                name="tc_keep", columns=("t1_id",), range_column="r", is_primary_key=False
            ),
        ),
        type_seeds=(("1", "one"), ("2", "two")),
    )
    new_type = pgdm.TableSnapshot(
        name="role_type",
        columns=(
            pgdm.ColumnSnapshot(name="role_type_id", pg_type="integer", primary_key=True),
            pgdm.ColumnSnapshot(name="code", pg_type="text"),
        ),
        unique_constraints=(pgdm.UniqueSnapshot(name="role_type_code_key", columns=("code",)),),
        type_seeds=(("1", "admin"),),
    )
    no_pk_tbl = pgdm.TableSnapshot(
        name="log_row",
        columns=(pgdm.ColumnSnapshot(name="msg", pg_type="text"),),
    )
    drop_tbl = pgdm.TableSnapshot(
        name="obsolete",
        columns=(pgdm.ColumnSnapshot(name="obsolete_id", pg_type="bigint", primary_key=True),),
    )

    cur = pgdm.SchemaSnapshot(schema="s", tables={"t1": cur_t, "obsolete": drop_tbl})
    des = pgdm.SchemaSnapshot(
        schema="s", tables={"t1": des_t, "role_type": new_type, "log_row": no_pk_tbl}
    )
    ops = pgdm.diff_snapshots(cur, des)
    kinds = {op.op_kind for op in ops}
    assert {
        "create_table",
        "sync_type_table",
        "drop_index",
        "add_column",
        "alter_column_type",
        "drop_column_default",
        "set_not_null",
        "drop_not_null",
        "validate_constraint",
        "drop_constraint",
        "drop_table",
    } <= kinds


def test_snapshot_from_dict_and_to_dict_reject_malformed_types() -> None:
    bad_obj: Any = object()
    with pytest.raises(TypeError, match="Unsupported value in migration JSON data"):
        pgdm.ColumnSnapshot(name="c", pg_type="text", default_sql=bad_obj).to_dict()

    with pytest.raises(TypeError, match="Expected sequence of strings"):
        pgdm.UniqueSnapshot.from_dict({"name": "uq_t", "columns": "not_a_seq"})

    with pytest.raises(TypeError, match="Expected mapping for 'partition_by'"):
        pgdm.TableSnapshot.from_dict({"name": "t", "partition_by": "bad"})

    with pytest.raises(TypeError, match="Expected sequence for 'columns'"):
        pgdm.TableSnapshot.from_dict({"name": "t", "columns": "bad"})

    with pytest.raises(TypeError, match="Expected mapping for 'columns'"):
        pgdm.TableSnapshot.from_dict({"name": "t", "columns": ["not_a_mapping"]})

    with pytest.raises(TypeError, match="Expected sequence for 'type_seeds'"):
        pgdm.TableSnapshot.from_dict({"name": "t", "type_seeds": "bad"})

    with pytest.raises(TypeError, match="Expected 2-item pair in 'type_seeds'"):
        pgdm.TableSnapshot.from_dict({"name": "t", "type_seeds": [["only_one"]]})

    with pytest.raises(TypeError, match="Expected mapping for 'tables'"):
        pgdm.SchemaSnapshot.from_dict({"schema": "public", "tables": ["bad"]})

    with pytest.raises(TypeError, match=r"Expected mapping for \"tables\['t'\]\""):
        pgdm.SchemaSnapshot.from_dict({"schema": "public", "tables": {"t": "bad"}})


def test_snapshot_from_tables_covers_all_table_shapes() -> None:
    snap = pgdm.snapshot_from_tables(
        SecurityDeskLog,
        DoorEventDefault,
        StageGuestFeed,
        PaymentMethodType,
        Region,
        Dormitory,
        Guest,
        Booking,
        Payment,
        CardPayment,
        Room,
        RoomAssignment,
        FrontDeskNote,
        schema="core",
    )
    assert set(snap.tables) == {
        "core.payment_method_type",
        "core.region",
        "core.dormitory",
        "desk.guest",
        "desk.booking",
        "desk.payment",
        "desk.room_assignment",
        "ops.room",
        "ops.front_desk_note",
    }
    booking = snap.tables["desk.booking"]
    booking_on_dels = {fk.columns[0]: fk.on_delete for fk in booking.foreign_keys}
    assert booking_on_dels["dormitory_id"] == "CASCADE"
    assert booking_on_dels["primary_guest_id"] == "RESTRICT"

    note = snap.tables["ops.front_desk_note"]
    note_on_dels = {fk.columns[0]: fk.on_delete for fk in note.foreign_keys}
    assert note_on_dels["room_id"] == "SET NULL"
    assert len([i for i in note.indexes if i.columns[:1] == ("dormitory_id",)]) == 1
    assert any(i.columns == ("room_id",) and i.where_sql is not None for i in note.indexes)

    assert len(snap.tables["desk.room_assignment"].temporal_constraints) == 1
    assert any(
        i.columns == ("dormitory_id", "room_category_type_id") and i.where_sql is not None
        for i in snap.tables["ops.room"].indexes
    )


def test_diff_add_pk_preserved_check_and_qualified_table_key() -> None:
    cur_t = pgdm.TableSnapshot(
        name="item",
        columns=(pgdm.ColumnSnapshot(name="item_id", pg_type="bigint"),),
        checks=(pgdm.CheckSnapshot(name="chk_keep", expr_sql="item_id > 0"),),
    )
    des_t = pgdm.TableSnapshot(
        name="item",
        columns=(pgdm.ColumnSnapshot(name="item_id", pg_type="bigint", primary_key=True),),
        preserved_constraints=("chk_keep",),
    )
    ops = pgdm.diff_snapshots(
        pgdm.SchemaSnapshot(schema="app", tables={"item": cur_t}),
        pgdm.SchemaSnapshot(schema="app", tables={"item": des_t}),
    )
    assert any(isinstance(op, pgdm.AddPrimaryKey) for op in ops)
    assert not any(isinstance(op, pgdm.DropConstraint) and op.name == "chk_keep" for op in ops)

    # Qualified table name resolves against bare-keyed single-schema current snapshot
    ordered = pgdm.order_ops_by_dependencies(
        (
            pgdm.DropConstraint(table="app.item", name="chk_keep"),
            pgdm.DropColumn(table="app.item", column="item_id"),
            pgdm.DropConstraint(table="other.item", name="chk_other"),
        ),
        schema="app",
        current=pgdm.SchemaSnapshot(schema="app", tables={"item": cur_t}),
    )
    assert len(ordered) == 3
