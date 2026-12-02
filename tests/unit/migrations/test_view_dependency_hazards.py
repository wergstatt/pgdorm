import pytest

import pgdorm.migrate as pgm


def _sample_snapshot() -> pgm.SchemaSnapshot:
    return pgm.SchemaSnapshot.from_dict(
        {
            "schema": "public",
            "tables": {
                "booking": {
                    "name": "booking",
                    "columns": [
                        {
                            "name": "booking_id",
                            "pg_type": "bigint",
                            "nullable": False,
                            "primary_key": True,
                        },
                        {"name": "status", "pg_type": "text", "nullable": False},
                        {"name": "notes", "pg_type": "text", "nullable": True},
                    ],
                    "primary_key_columns": ["booking_id"],
                }
            },
            "view_dependencies": [
                {
                    "view_schema": "public",
                    "view_name": "active_bookings_v",
                    "is_materialized": False,
                    "table_name": "booking",
                    "column_name": "status",
                },
                {
                    "view_schema": "analytics",
                    "view_name": "daily_totals_mv",
                    "is_materialized": True,
                    "table_name": "booking",
                    "column_name": "status",
                },
                {
                    "view_schema": "public",
                    "view_name": "booking_count_v",
                    "is_materialized": False,
                    "table_name": "booking",
                    "column_name": None,
                },
            ],
        }
    )


@pytest.mark.unit
def test_view_dependency_snapshot_roundtrip() -> None:
    snap = _sample_snapshot()
    raw = snap.to_dict()
    reloaded = pgm.SchemaSnapshot.from_dict(raw)
    assert reloaded.view_dependencies == snap.view_dependencies

    empty_snap = pgm.SchemaSnapshot(schema="public", tables={})
    assert "view_dependencies" not in empty_snap.to_dict()


@pytest.mark.unit
def test_view_dependency_hazards_on_drop_and_retype() -> None:
    snap = _sample_snapshot()

    # No snapshot or empty deps -> no view_dependency hazards.
    plan_none = pgm.compile_plan(
        (pgm.DropColumn(table="booking", column="status"),),
        schema="public",
        current_snapshot=None,
    )
    assert not any(h.code == "view_dependency" for h in plan_none.hazards)

    plan_empty = pgm.compile_plan(
        (pgm.DropColumn(table="booking", column="status"),),
        schema="public",
        current_snapshot=pgm.SchemaSnapshot(schema="public", tables={}),
    )
    assert not any(h.code == "view_dependency" for h in plan_empty.hazards)

    # Unrelated op -> no view_dependency hazards.
    plan_add = pgm.compile_plan(
        (pgm.AddColumn(table="booking", column=pgm.ColumnSnapshot(name="x", pg_type="text")),),
        schema="public",
        current_snapshot=snap,
    )
    assert not any(h.code == "view_dependency" for h in plan_add.hazards)

    # Unrelated column -> no view_dependency hazards.
    plan_notes = pgm.compile_plan(
        (pgm.DropColumn(table="booking", column="notes"),),
        schema="public",
        current_snapshot=snap,
    )
    assert not any(h.code == "view_dependency" for h in plan_notes.hazards)

    # DropColumn on dependent column -> blocking BREAKING hazard naming both views.
    plan_drop_col = pgm.compile_plan(
        (pgm.DropColumn(table="booking", column="status"),),
        schema="public",
        current_snapshot=snap,
    )
    drop_col_hazards = [h for h in plan_drop_col.hazards if h.code == "view_dependency"]
    assert len(drop_col_hazards) == 1
    h = drop_col_hazards[0]
    assert h.level is pgm.HazardLevel.BREAKING
    assert "view 'active_bookings_v'" in h.message
    assert "materialized view 'analytics.daily_totals_mv'" in h.message

    # AlterColumnType on dependent column -> blocking BREAKING hazard.
    retype_plan = pgm.compile_plan(
        (
            pgm.AlterColumnType(
                table="booking", column="status", old_type="text", new_type="varchar(32)"
            ),
        ),
        schema="public",
        current_snapshot=snap,
    )
    assert any(
        hz.code == "view_dependency" and "Retyping" in hz.message for hz in retype_plan.hazards
    )

    # DropTable -> includes table-level and column-level dependent views.
    drop_tbl_plan = pgm.compile_plan(
        (pgm.DropTable(table="booking"),),
        schema="public",
        current_snapshot=snap,
    )
    drop_tbl_hazards = [h for h in drop_tbl_plan.hazards if h.code == "view_dependency"]
    assert len(drop_tbl_hazards) == 1
    assert "view 'booking_count_v'" in drop_tbl_hazards[0].message
    assert "view 'active_bookings_v'" in drop_tbl_hazards[0].message
