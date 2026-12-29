from decimal import Decimal

import pgdorm as pgd
from tests.test_support.dorm import Charge
from tests.test_support.factories import DormSeededEnv


async def test_window_frames_and_cte_top_n_per_booking(dorm_seeded: DormSeededEnv) -> None:
    rn = (
        pgd.fn.row_number()
        .over(
            partition_by=[Charge.booking_id],
            order_by=[Charge.amount.desc(), Charge.charge_id.asc()],
        )
        .alias("rn")
    )
    running = (
        pgd.fn.sum(Charge.amount)
        .over(
            partition_by=[Charge.booking_id],
            order_by=[Charge.amount.desc(), Charge.charge_id.asc()],
            frame=pgd.fn.rows_between(
                pgd.enums.FrameBoundKind.UNBOUNDED_PRECEDING, pgd.enums.FrameBoundKind.CURRENT_ROW
            ),
        )
        .alias("running_total")
    )
    ranked = pgd.cte(
        "ranked_charges",
        pgd.select(Charge).columns(Charge.booking_id, Charge.amount, rn, running),
    )
    q = pgd.with_(
        ranked,
        query=pgd.select(ranked)
        .columns(
            ranked[Charge.booking_id],
            ranked[Charge.amount],
            ranked[rn],
            ranked[running],
        )
        .where(ranked[rn] == 1)
        .order_by(ranked[Charge.booking_id].asc())
        .tag("analytics.top_charge_per_booking"),
    )
    b1, b2, b3 = (b.booking_id for b in dorm_seeded.seed.bookings)
    assert await dorm_seeded.pool.all(q) == [
        (b1, Decimal("420.00"), 1, Decimal("420.00")),
        (b2, Decimal("960.00"), 1, Decimal("960.00")),
        (b3, Decimal("330.00"), 1, Decimal("330.00")),
    ]


async def test_rank_lag_lead_first_last_value(
    dorm_seeded: DormSeededEnv,
) -> None:
    b1 = dorm_seeded.seed.bookings[0].booking_id
    part = [Charge.booking_id]
    ord_price = [Charge.unit_price.asc()]
    rk = pgd.fn.rank().over(partition_by=part, order_by=ord_price).alias("rk")
    win_rows = await dorm_seeded.pool.all(
        pgd.select(Charge)
        .columns(
            Charge.unit_price,
            rk,
            pgd.fn.dense_rank().over(partition_by=part, order_by=ord_price).alias("drk"),
            pgd.fn.lag(Charge.unit_price, offset=1, default=Decimal("0.00"))
            .over(partition_by=part, order_by=ord_price)
            .alias("prev"),
            pgd.fn.lead(Charge.unit_price, offset=1, default=Decimal("0.00"))
            .over(partition_by=part, order_by=ord_price)
            .alias("nxt"),
            pgd.fn.first_value(Charge.unit_price)
            .over(partition_by=part, order_by=ord_price)
            .alias("fv"),
            pgd.fn.last_value(Charge.unit_price)
            .over(partition_by=part, order_by=ord_price)
            .alias("lv"),
        )
        .where(Charge.booking_id == b1)
        .order_by(rk.desc())
    )
    assert [(r[0], r[1], r[2], r[3], r[4], r[5]) for r in win_rows] == [
        (Decimal("140.00"), 2, 2, Decimal("12.50"), Decimal("0.00"), Decimal("12.50")),
        (Decimal("12.50"), 1, 1, Decimal("0.00"), Decimal("140.00"), Decimal("12.50")),
    ]
