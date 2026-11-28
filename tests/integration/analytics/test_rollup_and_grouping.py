from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pgdorm as pg
from tests.test_support.dorm import Charge, ChargeKind, Guest
from tests.test_support.factories import DormSeededEnv


async def test_rollup_grouping_filter_and_having(dorm_seeded: DormSeededEnv) -> None:
    stay_total = (
        pg.sum(Charge.amount).filter(Charge.kind == ChargeKind.NIGHTLY_RATE).alias("stay_total")
    )
    q = (
        pg.select(Charge)
        .columns(
            Charge.booking_id,
            pg.grouping(Charge.booking_id).alias("is_grand_total"),
            pg.count().alias("cnt"),
            stay_total,
        )
        .group_by(pg.rollup(Charge.booking_id))
        .having(pg.count() >= 1)
        .order_by(pg.col_ref("is_grand_total").asc(), Charge.booking_id.asc(nulls_last=True))
        .tag("analytics.charge_rollup")
    )
    rows = await dorm_seeded.pool.all(q)
    b1, b2, b3 = (b.booking_id for b in dorm_seeded.seed.bookings)
    assert rows == [
        (b1, 0, 2, Decimal("420.00")),
        (b2, 0, 2, Decimal("960.00")),
        (b3, 0, 2, Decimal("330.00")),
        (None, 1, 6, Decimal("1710.00")),
    ]


async def test_cube_grouping_sets_aggregates_and_typed_literals(
    dorm_seeded: DormSeededEnv,
) -> None:
    agg_row = await dorm_seeded.pool.one(
        pg.select(Charge).columns(
            pg.count(Charge.kind, distinct=True).alias("distinct_kinds"),
            pg.avg(Charge.unit_price).alias("avg_unit"),
            pg.min(Charge.unit_price).alias("min_unit"),
            pg.max(Charge.unit_price).alias("max_unit"),
            pg.cast(pg.max(Charge.unit_price), "text").alias("max_txt"),
            pg.cast(42, "text").alias("lit_txt"),
        )
    )
    assert agg_row[0] == 4
    assert agg_row[2] == Decimal("3.00")
    assert agg_row[3] == Decimal("240.00")
    assert agg_row[4] == "240.00"
    assert agg_row[5] == "42"

    plain_grp = await dorm_seeded.pool.all(
        pg.select(Charge)
        .columns(Charge.booking_id, pg.count().alias("n"))
        .group_by(Charge.booking_id, pg.cast(Charge.kind, "text"))
    )
    assert len(plain_grp) == 6

    cube_expr = await dorm_seeded.pool.all(
        pg.select(Charge)
        .columns(pg.cast(Charge.kind, "text").alias("k"), pg.count().alias("n"))
        .group_by(pg.cube(pg.cast(Charge.kind, "text")))
    )
    assert len(cube_expr) == 5

    cube_rows = await dorm_seeded.pool.all(
        pg.select(Charge)
        .columns(Charge.booking_id, Charge.kind, pg.count().alias("n"))
        .group_by(pg.cube(Charge.booking_id, Charge.kind))
    )
    assert len(cube_rows) == 14

    gset_rows = await dorm_seeded.pool.all(
        pg.select(Charge)
        .columns(Charge.booking_id, Charge.kind, pg.count().alias("n"))
        .group_by(pg.grouping_sets((Charge.booking_id,), (Charge.kind,), ()))
    )
    assert len(gset_rows) == 8

    # Typed scalar literals across all inferred PG types
    sample_uuid = UUID("12345678-1234-5678-1234-567812345678")
    sample_dt = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    lit_row = await dorm_seeded.pool.one(
        pg.select_expr(
            pg.lit(True),
            pg.lit(7),
            pg.lit(3.5),
            pg.lit(Decimal("9.99")),
            pg.lit(sample_uuid),
            pg.lit(sample_dt),
            pg.lit(b"\xde\xad"),
        )
    )
    assert lit_row == (True, 7, 3.5, Decimal("9.99"), sample_uuid, sample_dt, b"\xde\xad")

    # Column & Expr operator round-trip on live PG 18
    filtered = await dorm_seeded.pool.all(
        pg.select(Guest)
        .where(
            ((Guest.peanut_points <= 210) & (Guest.country != "FR"))
            | (~(Guest.marketing_opt_in == False))  # noqa: E712
        )
        .where(Guest.last_name.ilike("kina%") | Guest.first_name.like("Ada%"))
        .order_by(Guest.guest_id.asc())
    )
    assert [g.first_name for g in filtered] == ["Ada", "Dumbo", "Pip"]
