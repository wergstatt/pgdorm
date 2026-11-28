from decimal import Decimal

import pytest

import pgdorm as pg
from tests.test_support.dorm import Charge, Guest
from tests.test_support.factories import DormSeededEnv


async def test_window_frames_and_qualify_top_n_per_booking(dorm_seeded: DormSeededEnv) -> None:
    rn = (
        pg.row_number()
        .over(
            partition_by=[Charge.booking_id],
            order_by=[Charge.amount.desc(), Charge.charge_id.asc()],
        )
        .alias("rn")
    )
    running = (
        pg.sum(Charge.amount)
        .over(
            partition_by=[Charge.booking_id],
            order_by=[Charge.amount.desc(), Charge.charge_id.asc()],
            frame=pg.rows_between("unbounded_preceding", "current_row"),
        )
        .alias("running_total")
    )
    q = (
        pg.select(Charge)
        .columns(Charge.booking_id, Charge.amount, rn, running)
        .qualify(rn == 1)
        .order_by(Charge.booking_id.asc())
        .tag("analytics.top_charge_per_booking")
    )
    b1, b2, b3 = (b.booking_id for b in dorm_seeded.seed.bookings)
    assert await dorm_seeded.pool.all(q) == [
        (b1, Decimal("420.00"), 1, Decimal("420.00")),
        (b2, Decimal("960.00"), 1, Decimal("960.00")),
        (b3, Decimal("330.00"), 1, Decimal("330.00")),
    ]


async def test_rank_lag_lead_first_last_value_and_pg19_ignore_nulls_guard(
    dorm_seeded: DormSeededEnv,
) -> None:
    b1 = dorm_seeded.seed.bookings[0].booking_id
    part = [Charge.booking_id]
    ord_price = [Charge.unit_price.asc()]
    win_rows = await dorm_seeded.pool.all(
        pg.select(Charge)
        .columns(
            Charge.unit_price,
            pg.rank().over(partition_by=part, order_by=ord_price).alias("rk"),
            pg.dense_rank().over(partition_by=part, order_by=ord_price).alias("drk"),
            pg.lag(Charge.unit_price, offset=1, default=Decimal("0.00"))
            .over(partition_by=part, order_by=ord_price)
            .alias("prev"),
            pg.lead(Charge.unit_price, offset=1, default=Decimal("0.00"))
            .over(partition_by=part, order_by=ord_price)
            .alias("nxt"),
            pg.first_value(Charge.unit_price)
            .over(partition_by=part, order_by=ord_price)
            .alias("fv"),
            pg.last_value(Charge.unit_price)
            .over(partition_by=part, order_by=ord_price)
            .alias("lv"),
        )
        .where(Charge.booking_id == b1)
        .order_by(pg.col_ref("rk").desc())
    )
    assert [(r[0], r[1], r[2], r[3], r[4], r[5]) for r in win_rows] == [
        (Decimal("140.00"), 2, 2, Decimal("12.50"), Decimal("0.00"), Decimal("12.50")),
        (Decimal("12.50"), 1, 1, Decimal("0.00"), Decimal("140.00"), Decimal("12.50")),
    ]

    # PG 19 `IGNORE NULLS` capability-gating
    prev_phone = (
        pg.lag(Guest.phone, ignore_nulls=True)
        .over(order_by=[Guest.guest_id.asc()])
        .alias("prev_phone")
    )
    q_pg19 = (
        pg.select(Guest)
        .columns(Guest.guest_id, prev_phone)
        .order_by(Guest.guest_id.asc())
        .tag("analytics.pg19_ignore_nulls")
    )
    compiled_19 = dorm_seeded.pool.compile(q_pg19)
    assert compiled_19.requires_pg19 is True
    assert "IGNORE NULLS" in compiled_19.sql
    if not dorm_seeded.pool.is_pg19:
        with pytest.raises(RuntimeError, match="PostgreSQL 19"):
            await dorm_seeded.pool.all(q_pg19)
    else:
        rows_19 = await dorm_seeded.pool.all(q_pg19)
        assert len(rows_19) == 6
