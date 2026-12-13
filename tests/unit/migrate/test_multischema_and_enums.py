import pytest

import pgdorm.migrate as pgm
from tests.test_support.dorm import Booking, Dormitory, Guest, Region, Room

pytestmark = pytest.mark.unit


def test_migration_app_schemas_single_and_multi() -> None:
    empty_app = pgm.MigrationApp(schemas=("app",), tables=())
    assert empty_app.schemas == ("app",)
    assert empty_app.schema == "app"
    assert empty_app.lock_policy == pgm.LockPolicy()

    multi_app = pgm.MigrationApp(
        schemas=("core", "desk", "ops"), tables=(Region, Dormitory, Room, Guest, Booking)
    )
    assert multi_app.schemas == ("core", "desk", "ops")


def test_multischema_diff_emits_create_schema_and_breaks_cross_schema_fk_cycle() -> None:
    col_a = pgm.ColumnSnapshot(name="a_id", pg_type="bigint", primary_key=True, identity=True)
    col_b_fk = pgm.ColumnSnapshot(name="b_id", pg_type="bigint", nullable=True)
    col_b = pgm.ColumnSnapshot(name="b_id", pg_type="bigint", primary_key=True, identity=True)
    col_a_fk = pgm.ColumnSnapshot(name="a_id", pg_type="bigint", nullable=True)

    tbl_a = pgm.TableSnapshot(
        name="alpha",
        schema="core",
        columns=(col_a, col_b_fk),
        primary_key_columns=("a_id",),
        foreign_keys=(
            pgm.FkSnapshot(
                name="fk_alpha_beta",
                columns=("b_id",),
                ref_schema="desk",
                ref_table="beta",
                ref_columns=("b_id",),
            ),
        ),
    )
    tbl_b = pgm.TableSnapshot(
        name="beta",
        schema="desk",
        columns=(col_b, col_a_fk),
        primary_key_columns=("b_id",),
        foreign_keys=(
            pgm.FkSnapshot(
                name="fk_beta_alpha",
                columns=("a_id",),
                ref_schema="core",
                ref_table="alpha",
                ref_columns=("a_id",),
            ),
        ),
    )
    empty = pgm.SchemaSnapshot(schema="public", schemas=(), tables={})
    desired = pgm.SchemaSnapshot(
        schema="public",
        schemas=("core", "desk"),
        tables={"core.alpha": tbl_a, "desk.beta": tbl_b},
    )
    ops = pgm.diff_snapshots(empty, desired)
    assert isinstance(ops[0], pgm.CreateSchema)
    assert isinstance(ops[1], pgm.CreateSchema)
    assert ops[0].if_not_exists is True
    assert ops[1].if_not_exists is True
    assert {ops[0].schema, ops[1].schema} == {"core", "desk"}
    assert pgm.diff_snapshots(desired, desired) == ()
    fk_ops = [op for op in ops if isinstance(op, pgm.AddForeignKey)]
    assert len(fk_ops) == 1
    assert fk_ops[0].schema in ("core", "desk")


def test_qualified_enum_diff_no_op_and_array_mismatch() -> None:
    cur_tbl = pgm.TableSnapshot(
        name="booking",
        schema="desk",
        columns=(
            pgm.ColumnSnapshot(name="booking_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="status", pg_type="desk.booking_status"),
            pgm.ColumnSnapshot(name="tags", pg_type="desk.booking_status[]"),
        ),
    )
    des_same = pgm.TableSnapshot(
        name="booking",
        schema="desk",
        columns=(
            pgm.ColumnSnapshot(name="booking_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="status", pg_type="booking_status"),
            pgm.ColumnSnapshot(name="tags", pg_type="booking_status[]"),
        ),
    )
    cur = pgm.SchemaSnapshot(schema="desk", tables={"booking": cur_tbl})
    des = pgm.SchemaSnapshot(schema="desk", tables={"booking": des_same})
    assert pgm.diff_snapshots(cur, des) == ()
    # Multi-schema snapshot whose default schema differs from table.schema must use table.schema:
    multi_cur = pgm.SchemaSnapshot(
        schema="public", schemas=("desk",), tables={"desk.booking": cur_tbl}
    )
    multi_des = pgm.SchemaSnapshot(
        schema="public", schemas=("desk",), tables={"desk.booking": des_same}
    )
    assert pgm.diff_snapshots(multi_cur, multi_des) == ()

    des_arr_mismatch = pgm.TableSnapshot(
        name="booking",
        schema="desk",
        columns=(
            pgm.ColumnSnapshot(name="booking_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="status", pg_type="booking_status"),
            pgm.ColumnSnapshot(name="tags", pg_type="desk.booking_status"),
        ),
    )
    ops = pgm.diff_snapshots(
        cur, pgm.SchemaSnapshot(schema="desk", tables={"booking": des_arr_mismatch})
    )
    assert any(isinstance(op, pgm.AlterColumnType) and op.column == "tags" for op in ops)


def test_scaffold_models_assimilates_qualified_enums() -> None:
    snap = pgm.SchemaSnapshot(
        schema="desk",
        tables={
            "booking": pgm.TableSnapshot(
                name="booking",
                schema="desk",
                columns=(
                    pgm.ColumnSnapshot(
                        name="booking_id", pg_type="bigint", primary_key=True, identity=True
                    ),
                    pgm.ColumnSnapshot(name="status", pg_type="desk.booking_status"),
                    pgm.ColumnSnapshot(name="priority", pg_type="priority_level"),
                ),
                primary_key_columns=("booking_id",),
            )
        },
    )
    adoption = pgm.suggest_adoption_map(
        snap,
        options=pgm.SuggestOptions(
            enum_types={
                "booking_status": ("pending", "confirmed"),
                "desk.priority_level": ("low", "high"),
                "desk.unused_enum": ("x",),
            },
        ),
    )
    scaf = pgm.scaffold_models(snap, adoption=adoption)
    assert "class PriorityLevelType(pg.TypeTable" in scaf.code
    assert "class BookingStatusType(pg.TypeTable" in scaf.code
    assert "UnusedEnumType" not in scaf.code


def test_extension_owned_table_audit_and_no_hardcoded_spatial_ref_sys() -> None:
    snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "spatial_ref_sys": pgm.TableSnapshot(
                name="spatial_ref_sys",
                columns=(pgm.ColumnSnapshot(name="srid", pg_type="integer", primary_key=True),),
                primary_key_columns=("srid",),
            )
        },
    )
    # spatial_ref_sys is no longer hardcoded as a legacy migration table.
    rep_no_ext = pgm.analyze_onboarding(snap)
    assert not any(f.code == "LEGACY_MIGRATION_TABLE" for f in rep_no_ext.findings)

    # Extension-owned tables are reported in audit INFO with "owned by extension <extname>".
    extras = pgm.CatalogExtras(extension_owned_tables=(("spatial_ref_sys", "postgis"),))
    report = pgm.analyze_onboarding(pgm.SchemaSnapshot(schema="public", tables={}), extras)
    ext_findings = [f for f in report.findings if f.code == "EXTENSION_OWNED_TABLE"]
    assert len(ext_findings) == 1
    assert "owned by extension postgis" in ext_findings[0].message
