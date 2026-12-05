from datetime import UTC, date, datetime, timedelta

import pytest

import pgdorm as pg
from pgdorm.testing import TestDB
from tests.test_support.dorm import Guest, Region, SecurityShift

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


async def test_correlated_exists_filters_unaliased_outer_rows_with_now(dorm_db: TestDB) -> None:
    await dorm_db.execute(pg.insert_many(Region, [Region(code="ACT1", name="Active")]))
    past = datetime.now(UTC) - timedelta(hours=1)
    future = datetime.now(UTC) + timedelta(hours=1)
    await dorm_db.execute(
        pg.insert_many(
            SecurityShift,
            [
                SecurityShift(shift_code="ACT1", closed_at=past),
                SecurityShift(shift_code="ORPH1", closed_at=past),
                SecurityShift(shift_code="ACT2", closed_at=future),
            ],
        )
    )

    rows = await dorm_db.all(
        pg.select(SecurityShift).where(
            pg.exists(pg.select(Region).where(Region.code == SecurityShift.shift_code))
            & (SecurityShift.closed_at <= pg.now())
        )
    )
    assert len(rows) == 1
    assert rows[0].shift_code == "ACT1"


async def test_group_by_expression_and_window_order_by_aggregate_nulls_first(
    dorm_db: TestDB,
) -> None:
    await dorm_db.execute(
        pg.insert_many(
            Guest,
            [
                Guest(
                    email="ada@dorm.test",
                    first_name="Ada",
                    last_name="Lovelace",
                    peanut_points=4,
                ),
                Guest(
                    email="grace@dorm.test",
                    first_name="Grace",
                    last_name="Hopper",
                    peanut_points=10,
                ),
            ],
        )
    )
    member_name = Guest.first_name.concat(" ").concat(Guest.last_name).alias("member")
    total_points = pg.sum(Guest.peanut_points).alias("total")
    rk = pg.rank().over(order_by=[total_points.desc(nulls_first=True)]).alias("rk")
    grouped = await dorm_db.all(
        pg.select(Guest)
        .columns(member_name, total_points, rk)
        .group_by(member_name)
        .order_by(total_points.desc(nulls_first=True))
    )
    assert grouped == [
        ("Grace Hopper", 10, 1),
        ("Ada Lovelace", 4, 2),
    ]


async def test_select_distinct_and_distinct_on(dorm_db: TestDB) -> None:
    await dorm_db.insert_many(
        [
            Guest(
                email="a1@dorm.test",
                first_name="a",
                last_name="One",
                peanut_points=10,
                birth_date=date(2025, 3, 15),
            ),
            Guest(
                email="a2@dorm.test",
                first_name="a",
                last_name="Two",
                peanut_points=30,
                birth_date=date(2026, 7, 20),
            ),
            Guest(
                email="b1@dorm.test",
                first_name="b",
                last_name="One",
                peanut_points=20,
                birth_date=date(2026, 1, 5),
            ),
        ]
    )

    kinds = await dorm_db.all(
        pg.select(Guest).columns(Guest.first_name).distinct().order_by(Guest.first_name.asc())
    )
    assert kinds == [("a",), ("b",)]

    top_per_kind = await dorm_db.all(
        pg.select(Guest)
        .columns(Guest.first_name, Guest.peanut_points)
        .distinct(Guest.first_name)
        .order_by(Guest.first_name.asc(), Guest.peanut_points.desc())
    )
    assert top_per_kind == [("a", 30), ("b", 20)]
