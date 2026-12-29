# Revenue analytics with FILTER, ROLLUP/GROUPING, CASE, window frames, and CTE ranking.

import asyncio
from datetime import date, timedelta
from decimal import Decimal

import pgdorm as pgd
from _seed import seed_lisbon_dorm
from schema import ACT2_TABLES, DATABASE_URL, Booking, Charge, ChargeKind, Dormitory, Guest

SCHEMA = "ex_analytics_revenue_report"


async def seed_multi_city_folios(pool: pgd.Pool, lisbon: Dormitory, guests: list[Guest]) -> None:
    # Seed a second dormitory in Porto plus paired bookings and itemized charges across both cities.
    porto = await pool.one(
        pgd.insert(Dormitory)
        .values(
            Dormitory(
                code="OPO",
                name="The Elephant Dormitory — Porto",
                city="Porto",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2025, 3, 1),
            )
        )
        .returning(Dormitory)
    )
    b_lis, b_opo = await pool.all(
        pgd.insert_many(
            Booking,
            [
                Booking(
                    dormitory_id=lisbon.dormitory_id,
                    primary_guest_id=guests[0].guest_id,
                    stay=pgd.types.Range(lower=date(2026, 7, 1), upper=date(2026, 7, 4)),
                    reference_code="REV-LIS-1",
                ),
                Booking(
                    dormitory_id=porto.dormitory_id,
                    primary_guest_id=guests[2].guest_id,
                    stay=pgd.types.Range(lower=date(2026, 7, 2), upper=date(2026, 7, 5)),
                    reference_code="REV-OPO-1",
                ),
            ],
        ).returning(Booking)
    )
    await pool.execute(
        pgd.insert_many(
            Charge,
            [
                Charge(
                    booking_id=b_lis.booking_id,
                    charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
                    description="Savanna suite",
                    quantity=3,
                    unit_price=Decimal("120.00"),
                ),
                Charge(
                    booking_id=b_lis.booking_id,
                    charge_kind_type_id=ChargeKind.PEANUT_BAR,
                    description="Roasted peanuts",
                    quantity=4,
                    unit_price=Decimal("10.00"),
                ),
                Charge(
                    booking_id=b_opo.booking_id,
                    charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
                    description="Mammoth loft",
                    quantity=2,
                    unit_price=Decimal("220.00"),
                ),
                Charge(
                    booking_id=b_opo.booking_id,
                    charge_kind_type_id=ChargeKind.MUD_SPA,
                    description="Douro river mud bath",
                    quantity=1,
                    unit_price=Decimal("90.00"),
                ),
            ],
        )
    )


async def run_revenue_reports(pool: pgd.Pool) -> None:
    # 1. ROLLUP + GROUPING + FILTER (WHERE ...) computes city subtotals and grand total in 1 query.
    is_total = pgd.fn.grouping(Dormitory.city).alias("is_total")
    peanut_rev = (
        pgd.fn.sum(Charge.amount)
        .filter(Charge.charge_kind_type_id == ChargeKind.PEANUT_BAR)
        .alias("peanut_rev")
    )
    rollup_q = (
        pgd.select(Charge)
        .join(Booking, require_using=True)
        .join(Dormitory, require_using=True)
        .columns(
            Dormitory.city,
            is_total,
            pgd.fn.sum(Charge.amount).alias("gross"),
            peanut_rev,
        )
        .group_by(pgd.fn.rollup(Dormitory.city))
        .order_by(is_total.asc(), Dormitory.city.asc(nulls_last=True))
    )
    # 2. Window functions + running frame + CASE + typed CTE filter (`rn = 1`) for top charge/city.
    rn = (
        pgd.fn.row_number()
        .over(
            partition_by=Dormitory.city,
            order_by=[Charge.amount.desc(), Charge.charge_id.asc()],
        )
        .alias("rn")
    )
    running_city = (
        pgd.fn.sum(Charge.amount)
        .over(
            partition_by=Dormitory.city,
            order_by=[Charge.amount.desc(), Charge.charge_id.asc()],
            frame=pgd.fn.rows_between(
                pgd.enums.FrameBoundKind.UNBOUNDED_PRECEDING, pgd.enums.FrameBoundKind.CURRENT_ROW
            ),
        )
        .alias("running")
    )
    bucket = pgd.case(
        (Charge.amount >= Decimal("200.00"), "mammoth_ticket"),
        else_="regular_ticket",
    ).alias("bucket")

    ranked_charges = pgd.cte(
        "ranked_charges",
        pgd.select(Charge)
        .join(Booking, require_using=True)
        .join(Dormitory, require_using=True)
        .columns(Dormitory.city, Charge.description, Charge.amount, bucket, rn, running_city),
    )
    top_q = pgd.with_(
        ranked_charges,
        query=pgd.select(ranked_charges)
        .columns(
            ranked_charges[Dormitory.city],
            ranked_charges[Charge.description],
            ranked_charges[Charge.amount],
            ranked_charges[bucket],
            ranked_charges[rn],
            ranked_charges[running_city],
        )
        .where(ranked_charges[rn] == 1)
        .order_by(ranked_charges[Dormitory.city].asc()),
    )
    # 3. Scalar subquery finds charges strictly above portfolio average in the same 1-RTT pipeline.
    avg_charge = pgd.subquery(pgd.select(Charge).columns(pgd.fn.avg(Charge.amount)))
    above_avg_q = (
        pgd.select(Charge)
        .columns(Charge.description, Charge.amount)
        .where(Charge.amount > avg_charge)
        .order_by(Charge.amount.desc())
    )
    # 4. Distribution ranks (percent_rank/cume_dist), RANGE BETWEEN INTERVAL, and // floor division.
    stay_start = pgd.func("lower", Booking.stay, returns=date)
    rolling_2d = (
        pgd.fn.sum(Charge.amount)
        .over(
            order_by=stay_start.asc(),
            frame=pgd.fn.range_between(
                (timedelta(days=1), pgd.enums.FrameOffsetDir.PRECEDING),
                pgd.enums.FrameBoundKind.CURRENT_ROW,
            ),
        )
        .alias("rolling_2d")
    )
    dist_q = (
        pgd.select(Charge)
        .join(Booking, require_using=True)
        .columns(
            Charge.description,
            Charge.amount,
            (Charge.amount // Decimal(100)).alias("vouchers"),
            pgd.fn.percent_rank().over(order_by=Charge.amount.asc()).alias("pct_rank"),
            pgd.fn.cume_dist().over(order_by=Charge.amount.asc()).alias("cume"),
            rolling_2d,
        )
        .order_by(Charge.amount.asc(), Charge.charge_id.asc())
    )
    async with pool.pipeline() as pipe:
        h_rollup = pipe.add(rollup_q)
        h_top = pipe.add(top_q)
        h_above_avg = pipe.add(above_avg_q)
        h_dist = pipe.add(dist_q)

    print("ROLLUP revenue by city:")
    # => ROLLUP revenue by city:
    for city, is_tot, gross, peanuts in h_rollup.all():
        label = "ALL CITIES" if is_tot else city
        print(f"  {label}: gross=EUR {gross}, peanuts=EUR {peanuts or Decimal('0.00')}")
        # =>   Lisbon: gross=EUR 400.00, peanuts=EUR 40.00
        # =>   Porto: gross=EUR 530.00, peanuts=EUR 0.00
        # =>   ALL CITIES: gross=EUR 930.00, peanuts=EUR 40.00

    print("Top charge per city (CTE rn = 1):")
    # => Top charge per city (CTE rn = 1):
    for top_city, desc, amount, tier, _, run_tot in h_top.all():
        print(f"  {top_city}: {desc} = EUR {amount} [{tier}] (running={run_tot})")
        # =>   Lisbon: Savanna suite = EUR 360.00 [mammoth_ticket] (running=360.00)
        # =>   Porto: Mammoth loft = EUR 440.00 [mammoth_ticket] (running=440.00)

    print("Charges above portfolio average:")
    # => Charges above portfolio average:
    for desc, amount in h_above_avg.all():
        print(f"  {desc}: EUR {amount}")
        # =>   Mammoth loft: EUR 440.00
        # =>   Savanna suite: EUR 360.00

    print("Charge distribution, floor-division vouchers, and 2-day rolling revenue:")
    # => Charge distribution, floor-division vouchers, and 2-day rolling revenue:
    for desc, amount, vouchers, pct_rank, cume, roll2d in h_dist.all():
        print(
            f"  {desc}: EUR {amount} v={int(vouchers)} "
            f"pr={pct_rank:.2f} cd={cume:.2f} roll2d={roll2d}"
        )
        # =>   Roasted peanuts: EUR 40.00 v=0 pr=0.00 cd=0.25 roll2d=400.00
        # =>   Douro river mud bath: EUR 90.00 v=0 pr=0.33 cd=0.50 roll2d=930.00
        # =>   Savanna suite: EUR 360.00 v=3 pr=0.67 cd=0.75 roll2d=400.00
        # =>   Mammoth loft: EUR 440.00 v=4 pr=1.00 cd=1.00 roll2d=930.00


async def setup(pool: pgd.Pool) -> None:
    await pool.create_all(*ACT2_TABLES)
    lisbon, _, guests = await seed_lisbon_dorm(pool)
    await seed_multi_city_folios(pool, lisbon, guests)


async def run(pool: pgd.Pool) -> None:
    await run_revenue_reports(pool)


async def main() -> None:
    pool = await pgd.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await setup(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
