import pytest

import pgdorm.migrate as pgm

pytestmark = pytest.mark.unit


def test_drop_exclude_constraint_labels_kind_and_hazard() -> None:
    exclude = pgm.ExcludeSnapshot(
        name="ex_room_window",
        using="gist",
        elements=(("room_id", "="), ("stay", "&&")),
    )
    tbl_cur = pgm.TableSnapshot(
        name="booking",
        schema="desk",
        columns=(
            pgm.ColumnSnapshot(
                name="booking_id", pg_type="bigint", nullable=False, primary_key=True, identity=True
            ),
            pgm.ColumnSnapshot(name="room_id", pg_type="bigint", nullable=False),
            pgm.ColumnSnapshot(name="stay", pg_type="daterange", nullable=False),
        ),
        excludes=(exclude,),
    )
    tbl_des = pgm.TableSnapshot(
        name="booking",
        schema="desk",
        columns=tbl_cur.columns,
    )
    cur = pgm.SchemaSnapshot(schema="desk", tables={"booking": tbl_cur})
    des = pgm.SchemaSnapshot(schema="desk", tables={"booking": tbl_des})

    ops = pgm.diff_snapshots(cur, des)
    drops = [op for op in ops if isinstance(op, pgm.DropConstraint)]
    assert len(drops) == 1
    assert drops[0].constraint_kind is pgm.enums.ConstraintKind.EXCLUDE
    hazards = drops[0].hazards(is_new_table=False)
    assert len(hazards) == 1
    assert "Dropping EXCLUDE constraint 'ex_room_window'" in hazards[0].message
