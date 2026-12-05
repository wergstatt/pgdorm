from pathlib import Path

import pytest
from examples.schema.front_desk import (
    Booking,
    DormitoryHeadcount,
    DormitoryRevenue,
    Guest,
    Rate,
    immutable_unaccent,
    nightly_price,
)
from examples.schema.security import SecurityDeskLog, SecurityShift

import pgdorm.migrate as pgm


@pytest.mark.unit
def test_migration_app_plans_programmable_objects_in_order(tmp_path: Path) -> None:
    sql_file = tmp_path / "legacy.sql"
    sql_file.write_text(
        "CREATE OR REPLACE FUNCTION public.ping() RETURNS INT LANGUAGE SQL AS $$ SELECT 1 $$;"
    )
    legacy = pgm.legacy_routines(sql_file)

    assert Guest.__triggers__() == ()
    app = pgm.MigrationApp(
        tables=(SecurityDeskLog, Guest, Rate, Booking, SecurityShift),
        views=(DormitoryHeadcount, DormitoryRevenue),
        routines=(immutable_unaccent, nightly_price, legacy),
        schema="public",
    )
    assert app.schemas == ("front_desk", "security")

    steps, hazards = app.plan_objects()
    assert hazards == ()
    descs = [s.description for s in steps]
    # Order: routines -> views/matviews -> triggers
    fn_idx = next(i for i, d in enumerate(descs) if "function" in d.lower())
    legacy_idx = next(i for i, d in enumerate(descs) if "legacy routines" in d.lower())
    view_idx = next(i for i, d in enumerate(descs) if "view" in d.lower())
    tr_idx = next(i for i, d in enumerate(descs) if "trigger" in d.lower())
    assert fn_idx < legacy_idx < view_idx < tr_idx


@pytest.mark.unit
def test_migration_app_skips_canonical_matches_and_flags_rebuild_hazards() -> None:
    app = pgm.MigrationApp(
        tables=(Booking,),
        views=(DormitoryHeadcount, DormitoryRevenue),
        routines=(immutable_unaccent,),
        schema="public",
    )
    fn_sig = "front_desk.immutable_unaccent(text)"
    view_key = "front_desk.dormitory_headcount"
    mat_key = "front_desk.dormitory_revenue"
    tr_key = f"front_desk.booking.{Booking.__pg_triggers__[0].name}"

    # Identical canonical definitions -> no-op for matched objects
    steps_noop, hazards_noop = app.plan_objects(
        existing_functions={fn_sig: "SELECT unaccent('public.unaccent', value);"},
        canonical_functions={fn_sig: "select unaccent('public.unaccent', value)"},
        existing_views={
            view_key: "SELECT 1;",
            mat_key: "SELECT 2;",
        },
        canonical_views={
            view_key: "select 1",
            mat_key: "select 2",
        },
        existing_triggers={tr_key: "CREATE TRIGGER ..."},
        canonical_triggers={tr_key: "create trigger ..."},
    )
    assert hazards_noop == ()
    assert not any(fn_sig in s.description for s in steps_noop)
    assert not any(view_key in s.description for s in steps_noop)
    assert not any(mat_key in s.description for s in steps_noop)
    assert not any(tr_key in s.description for s in steps_noop)

    # Changed function and matview -> REBUILD hazards + DROP+CREATE for matview
    steps_chg, hazards_chg = app.plan_objects(
        existing_functions={fn_sig: "SELECT old_def;"},
        canonical_functions={fn_sig: "SELECT new_def;"},
        existing_views={mat_key: "SELECT old_mat;"},
        canonical_views={mat_key: "SELECT new_mat;"},
    )
    codes = [h.code for h in hazards_chg]
    assert codes == ["REBUILD", "REBUILD"]
    assert all(h.level is pgm.HazardLevel.BREAKING for h in hazards_chg)
    assert any("Drop materialized view" in s.description for s in steps_chg)
