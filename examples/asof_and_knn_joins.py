# Field Note 9: Point-in-time asof_join() & 2-way B-tree knn_join(k=...) with index lint.

import asyncio
from datetime import date, datetime, timedelta
from decimal import Decimal

import pgdorm as pg
from pgdorm import Col
from schema import (
    DATABASE_URL,
    Booking,
    BookingChannelType,
    BookingStatus,
    BookingStatusType,
    Dormitory,
    Guest,
    LoyaltyTierType,
    Money,
    Region,
    SpeciesType,
)

SCHEMA = "ex_asof_and_knn_joins"


class TariffQuote(pg.Table, schema="desk"):
    tariff_quote_id: Col[int] = pg.pk(default=pg.identity())
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    effective_at: Col[datetime]
    nightly_rate: Col[Money]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        # Composite B-tree (dormitory_id, effective_at) powers 1-seek ASOF & 2-seek k-NN!
        return (pg.Index(cls.dormitory_id, cls.effective_at),)


class UnindexedQuote(pg.Table, schema="desk"):
    unindexed_quote_id: Col[int] = pg.pk(default=pg.identity())
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    effective_at: Col[datetime]
    nightly_rate: Col[Money]


async def seed_quotes_and_bookings(pool: pg.Pool) -> None:
    await pool.create_all(
        Region,
        Dormitory,
        Guest,
        Booking,
        TariffQuote,
        SpeciesType,
        LoyaltyTierType,
        BookingStatusType,
        BookingChannelType,
    )

    lisbon = await pool.one(
        pg.insert(Dormitory)
        .values(
            Dormitory(
                code="LIS-01",
                name="Lisbon Harbour",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2025, 1, 1),
            )
        )
        .returning(Dormitory)
    )
    dumbo = await pool.one(
        pg.insert(Guest)
        .values(Guest(email="dumbo@herd.example", first_name="Dumbo", last_name="Circus"))
        .returning(Guest)
    )

    # Booking.created_at is the server clock (pg.created_at()): quotes are placed around it.
    booking = await pool.one(
        pg.insert(Booking)
        .values(
            Booking(
                dormitory_id=lisbon.dormitory_id,
                primary_guest_id=dumbo.guest_id,
                booking_status_type_id=BookingStatus.CONFIRMED,
                stay=pg.Range(lower=date(2026, 7, 2), upper=date(2026, 7, 5)),
                reference_code="LIS-701",
            )
        )
        .returning(Booking)
    )
    t0 = booking.created_at
    await pool.execute(
        pg.insert_many(
            TariffQuote,
            [
                TariffQuote(
                    dormitory_id=lisbon.dormitory_id,
                    effective_at=t0 - timedelta(hours=10),
                    nightly_rate=Decimal("90.00"),
                ),
                TariffQuote(
                    dormitory_id=lisbon.dormitory_id,
                    effective_at=t0 - timedelta(hours=2),
                    nightly_rate=Decimal("110.00"),
                ),
                TariffQuote(
                    dormitory_id=lisbon.dormitory_id,
                    effective_at=t0 + timedelta(hours=1),
                    nightly_rate=Decimal("130.00"),
                ),
                TariffQuote(
                    dormitory_id=lisbon.dormitory_id,
                    effective_at=t0 + timedelta(hours=8),
                    nightly_rate=Decimal("150.00"),
                ),
            ],
        )
    )


async def query_asof_and_knn(pool: pg.Pool) -> None:
    # 1. asof_join: latest tariff effective at or before Booking.created_at (1 B-tree seek).
    asof_q = (
        pg.select(Booking)
        .asof_join(
            TariffQuote,
            by=(Booking.dormitory_id, TariffQuote.dormitory_id),
            on_at=(Booking.created_at, TariffQuote.effective_at),
            tolerance=timedelta(days=1),
        )
        .columns(Booking.reference_code, TariffQuote.nightly_rate)
    )
    # 2. knn_join(k=2): 2 closest quotes in either direction (+1h=130.00 and -2h=110.00).
    knn_q = (
        pg.select(Booking)
        .knn_join(
            TariffQuote,
            by=(Booking.dormitory_id, TariffQuote.dormitory_id),
            on_at=(Booking.created_at, TariffQuote.effective_at),
            k=2,
            max_distance=timedelta(hours=6),
        )
        .columns(Booking.reference_code, TariffQuote.nightly_rate)
    )
    async with pool.pipeline() as pipe:
        h_asof = pipe.add(asof_q)
        h_knn = pipe.add(knn_q)
    asof_row = h_asof.one()
    print(f"asof_rate={asof_row[0]}:{asof_row[1]}")
    # => asof_rate=LIS-701:110.00
    knn_rows = h_knn.all()
    print(f"knn_rates={[str(r[1]) for r in knn_rows]}")
    # => knn_rates=['130.00', '110.00']

    # 3. Missing composite index (dormitory_id, effective_at) fails loudly at query build.
    try:
        pg.compile(
            pg.select(Booking).asof_join(
                UnindexedQuote,
                by=(Booking.dormitory_id, UnindexedQuote.dormitory_id),
                on_at=(Booking.created_at, UnindexedQuote.effective_at),
            )
        )
    except pg.JoinLintError as exc:
        print(f"missing_index_blocked={type(exc).__name__}")
        # => missing_index_blocked=JoinLintError

    # 4. Live EXPLAIN proofs: zero Sort on ASOF, 2-way Append + Limit on k-NN.
    asof_plan = await pool.explain(asof_q)
    knn_plan = await pool.explain(knn_q)
    asof_ok = (
        '"Node Type": "Limit"' in asof_plan.raw_json
        and '"Node Type": "Sort"' not in asof_plan.raw_json
    )
    knn_ok = '"Node Type": "Append"' in knn_plan.raw_json
    print(f"plans_indexed=asof:{asof_ok},knn:{knn_ok}")
    # => plans_indexed=asof:True,knn:True


async def setup(pool: pg.Pool) -> None:
    await seed_quotes_and_bookings(pool)


async def run(pool: pg.Pool) -> None:
    await query_asof_and_knn(pool)


async def main() -> None:
    async with await pg.Pool.connect(DATABASE_URL) as pool:
        await pool.drop_schema(SCHEMA, if_exists=True, cascade=True)
        await pool.create_schema(SCHEMA)
        async with await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA) as scoped:
            await setup(scoped)
            await run(scoped)


if __name__ == "__main__":
    asyncio.run(main())
