"""Live-PG and compiler tests verifying table-scope validation across SELECT, DML, and RETURNING."""

import pytest

import pgdorm as pgd
from pgdorm.testing import TestDB
from tests.test_support.dorm import Booking, Guest, Region, Room
from tests.test_support.model_fixtures import SameNameA, SameNameB


@pytest.mark.unit
def test_table_scope_rejects_foreign_table_columns_across_select_dml_and_returning() -> None:
    foreign_msg = r"belongs to a table that is not part of this statement"

    with pytest.raises(pgd.errors.QueryBuildError, match=foreign_msg):
        pgd.compile(pgd.delete(Room).where(Guest.first_name == "Ada"))

    with pytest.raises(pgd.errors.QueryBuildError, match=foreign_msg):
        pgd.compile(pgd.update(Room).set(floor=2).where(Guest.first_name == "Ada"))

    with pytest.raises(pgd.errors.QueryBuildError, match=foreign_msg):
        pgd.compile(pgd.update(Room).set(floor=Booking.booking_id).where(Room.room_id == 1))

    with pytest.raises(pgd.errors.QueryBuildError, match=foreign_msg):
        pgd.compile(pgd.select(Room).where(Guest.first_name == "Ada"))

    with pytest.raises(pgd.errors.QueryBuildError, match=foreign_msg):
        pgd.compile(pgd.select(Room).columns(Guest.first_name))

    with pytest.raises(pgd.errors.QueryBuildError, match=foreign_msg):
        pgd.compile(pgd.select(Room).order_by(Guest.first_name))

    with pytest.raises(pgd.errors.QueryBuildError, match=foreign_msg):
        pgd.compile(pgd.select(Room).group_by(Guest.first_name))

    with pytest.raises(pgd.errors.QueryBuildError, match=foreign_msg):
        pgd.compile(pgd.select(Room).group_by(Room.floor).having(Guest.peanut_points > 0))

    with pytest.raises(pgd.errors.QueryBuildError, match=foreign_msg):
        pgd.compile(pgd.delete(Room).where(Room.room_id == 1).returning(Guest.first_name))

    with pytest.raises(pgd.errors.QueryBuildError, match=foreign_msg):
        pgd.compile(pgd.select_expr(Region.name))

    # Joining or using EXISTS / USING makes the other table valid.
    assert (
        "DELETE FROM desk.guest"
        in pgd.compile(
            pgd.delete(Guest)
            .using(Booking)
            .where(
                (Booking.primary_guest_id == Guest.guest_id) & (Booking.reference_code == "BK-1")
            )
        ).sql
    )
    assert (
        "EXISTS ("
        in pgd.compile(
            pgd.delete(Guest).where(
                pgd.exists(
                    pgd.select(Booking).where(
                        (Booking.primary_guest_id == Guest.guest_id)
                        & (Booking.reference_code == "BK-1")
                    )
                )
            )
        ).sql
    )


@pytest.mark.integration
@pytest.mark.pg(">=18")
async def test_same_name_cross_schema_tables_require_alias_live(pg_db: TestDB) -> None:
    await pg_db.create_all(SameNameA.SharedRow, SameNameB.SharedRow)
    a_row = await pg_db.insert(SameNameA.SharedRow(code="from_a"))
    b_row = await pg_db.insert(SameNameB.SharedRow(code="from_b"))

    with pytest.raises(pgd.errors.QueryBuildError, match=r"is hidden by 'sch_a\.shared_row'"):
        pgd.compile(
            pgd.delete(SameNameA.SharedRow).where(
                SameNameB.SharedRow.shared_row_id == b_row.shared_row_id
            )
        )

    with pytest.raises(pgd.errors.QueryBuildError, match=r"Table\.alias\(\.\.\.\)"):
        pgd.compile(
            pgd.select(SameNameA.SharedRow).join(
                SameNameB.SharedRow,
                on=SameNameA.SharedRow.code == SameNameB.SharedRow.code,
            )
        )

    # Aliasing one table allows safe cross-schema DELETE ... USING and SELECT ... JOIN.
    b_alias = SameNameB.SharedRow.alias("b")
    rows = await pg_db.all(
        pgd.select(SameNameA.SharedRow)
        .join(b_alias, on=SameNameA.SharedRow.shared_row_id == b_alias.shared_row_id)
        .columns(SameNameA.SharedRow.code, b_alias.code)
    )
    assert rows == [("from_a", "from_b")]
    assert a_row.code == "from_a"
