from datetime import UTC, datetime, timedelta

import pytest

import pgdorm as pgd
from pgdorm.testing import TestDB, assert_matches, create, make_factory
from tests.test_support.dorm import Guest, Region, SecurityShift

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


async def test_correlated_exists_filters_unaliased_outer_rows_with_now(dorm_db: TestDB) -> None:
    await create(dorm_db, Region, code="ACT1")
    past = datetime.now(UTC) - timedelta(hours=1)
    future = datetime.now(UTC) + timedelta(hours=1)
    await dorm_db.insert_many(
        [
            SecurityShift(shift_code="ACT1", closed_at=past),
            SecurityShift(shift_code="ORPH1", closed_at=past),
            SecurityShift(shift_code="ACT2", closed_at=future),
        ]
    )

    rows = await dorm_db.all(
        pgd.select(SecurityShift).where(
            pgd.exists(pgd.select(Region).where(Region.code == SecurityShift.shift_code))
            & (SecurityShift.closed_at <= pgd.fn.now())
        )
    )
    assert_matches(rows, [{"shift_code": "ACT1"}])


async def test_group_by_expression_and_window_order_by_aggregate_nulls_first(
    dorm_db: TestDB,
) -> None:
    await make_factory(Guest).create_many(
        dorm_db,
        [
            {"first_name": "Ada", "last_name": "Lovelace", "peanut_points": 4},
            {"first_name": "Grace", "last_name": "Hopper", "peanut_points": 10},
        ],
    )
    member_name = Guest.first_name.concat(" ").concat(Guest.last_name).alias("member")
    total_points = pgd.fn.sum(Guest.peanut_points).alias("total")
    rk = pgd.fn.rank().over(order_by=[total_points.desc(nulls_first=True)]).alias("rk")
    grouped = await dorm_db.all(
        pgd.select(Guest)
        .columns(member_name, total_points, rk)
        .group_by(member_name)
        .order_by(total_points.desc(nulls_first=True))
    )
    assert grouped == [
        ("Grace Hopper", 10, 1),
        ("Ada Lovelace", 4, 2),
    ]


async def test_select_distinct_and_distinct_on(dorm_db: TestDB) -> None:
    await make_factory(Guest).create_many(
        dorm_db,
        [
            {"first_name": "a", "peanut_points": 10},
            {"first_name": "a", "peanut_points": 30},
            {"first_name": "b", "peanut_points": 20},
        ],
    )

    kinds = await dorm_db.all(
        pgd.select(Guest).columns(Guest.first_name).distinct().order_by(Guest.first_name.asc())
    )
    assert kinds == [("a",), ("b",)]

    top_per_kind = await dorm_db.all(
        pgd.select(Guest)
        .columns(Guest.first_name, Guest.peanut_points)
        .distinct(Guest.first_name)
        .order_by(Guest.first_name.asc(), Guest.peanut_points.desc())
    )
    assert top_per_kind == [("a", 30), ("b", 20)]


async def test_distinct_on_date_trunc_at_time_zone_reuses_order_by_bind_params(
    dorm_db: TestDB,
) -> None:
    await dorm_db.insert_many(
        [
            SecurityShift(shift_code="D1-EARLY", closed_at=datetime(2026, 6, 1, 8, 0, tzinfo=UTC)),
            SecurityShift(shift_code="D1-LATE", closed_at=datetime(2026, 6, 1, 20, 0, tzinfo=UTC)),
            SecurityShift(shift_code="D2-ONLY", closed_at=datetime(2026, 6, 2, 11, 30, tzinfo=UTC)),
        ]
    )

    day_bucket = pgd.func(
        "date_trunc",
        "day",
        SecurityShift.closed_at.at_time_zone("UTC"),
        returns=datetime,
    )
    stmt = (
        pgd.select(SecurityShift)
        .columns(SecurityShift.shift_code, day_bucket)
        .distinct(day_bucket)
        .order_by(day_bucket.desc(), SecurityShift.closed_at.desc())
    )
    compiled = pgd.compile(stmt)
    assert "ORDER BY date_trunc($1, closed_at AT TIME ZONE $2) DESC" in compiled.sql
    assert compiled.sql.count("$1") == 3
    assert compiled.sql.count("$2") == 3
    assert len(compiled.params) == 2

    rows = await dorm_db.all(stmt)
    assert [code for code, _ in rows] == ["D2-ONLY", "D1-LATE"]
