# Programmable Postgres: views, materialized views, typed SQL functions, and PL/pgSQL triggers.

import asyncio
from datetime import UTC, date, datetime
from decimal import Decimal

import pgdorm as pg
from schema import (
    ACT1_TABLES,
    DATABASE_URL,
    Booking,
    BookingChannel,
    BookingChannelType,
    BookingStatus,
    BookingStatusType,
    CardPayment,
    Dormitory,
    DormitoryHeadcount,
    DormitoryRevenue,
    Guest,
    GuestReviewArchive,
    Payment,
    PaymentMethodType,
    Rate,
    RoomCategory,
    SecurityAlert,
    SecurityShift,
    Species,
    immutable_unaccent,
    nightly_price,
)

SCHEMA = "ex_programmable_postgres"

PROG_TABLES: tuple[pg.AnyTable, ...] = (
    *ACT1_TABLES,
    BookingStatusType,
    BookingChannelType,
    PaymentMethodType,
    Booking,
    Rate,
    Payment,
    GuestReviewArchive,
    SecurityShift,
    SecurityAlert,
    DormitoryHeadcount,
    DormitoryRevenue,
)


async def seed_estate(pool: pg.Pool) -> tuple[Dormitory, Guest, Booking]:
    # Create tables, SQL functions, default alert partition, and seed a Lisbon booking.
    await pool.create_all(*PROG_TABLES)
    async with pool.transaction() as tx:
        for ddl in nightly_price.to_ddl():
            await tx._rust.execute_ddl(ddl)
    await pool.create_partition(SecurityAlert, name="security_alert_default", default=True)

    dorm = await pool.one(
        pg.insert(Dormitory)
        .values(
            Dormitory(
                code="LIS",
                name="The Elephant Dormitory — Lisbon",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2024, 5, 1),
            )
        )
        .returning(Dormitory)
    )
    guest = await pool.one(
        pg.insert(Guest)
        .values(
            Guest(
                email="muller@savanna.org",
                first_name="Hanna",
                last_name="Müller",
                species_type_id=Species.SAVANNA,
                country="DE",
            )
        )
        .returning(Guest)
    )
    await pool.execute(
        pg.insert(Rate).values(
            Rate(
                dormitory_id=dorm.dormitory_id,
                room_category_type_id=RoomCategory.BUNK,
                valid_during=pg.Range(lower=date(2025, 6, 1), upper=date(2025, 9, 1)),
                nightly_price=Decimal("42.00"),
            )
        )
    )
    booking = await pool.one(
        pg.insert(Booking)
        .values(
            Booking(
                reference_code="LIS-PROG-001",
                dormitory_id=dorm.dormitory_id,
                primary_guest_id=guest.guest_id,
                booking_status_type_id=BookingStatus.CONFIRMED,
                booking_channel_type_id=BookingChannel.DIRECT,
                stay=pg.Range(lower=date(2025, 6, 10), upper=date(2025, 6, 13)),
            )
        )
        .returning(Booking)
    )
    await pool.execute(
        pg.insert(CardPayment).values(
            CardPayment(
                booking_id=booking.booking_id,
                amount=Decimal("126.00"),
                paid_at=datetime(2025, 6, 10, 15, 0, tzinfo=UTC),
                card_last4="4242",
            )
        )
    )
    return dorm, guest, booking


async def query_views(pool: pg.Pool, dorm: Dormitory) -> None:
    # 1. Standard pg.View — always live, typed just like a table.
    headcount = await pool.one(
        pg.select(DormitoryHeadcount).where(DormitoryHeadcount.dormitory_id == dorm.dormitory_id)
    )
    print(f"view headcount: bookings={headcount.booking_count}")
    # => view headcount: bookings=1

    # 2. pg.MaterializedView — refreshed online with CONCURRENTLY using its unique index.
    await pool.refresh(DormitoryRevenue, concurrently=True)
    rev = await pool.one(
        pg.select(DormitoryRevenue).where(DormitoryRevenue.dormitory_id == dorm.dormitory_id)
    )
    print(f"matview revenue: payments={rev.payment_count} total={rev.total_revenue}")
    # => matview revenue: payments=1 total=126.00


async def call_sql_functions(pool: pg.Pool, dorm: Dormitory) -> None:
    # 3. @pg.function immutable_unaccent (backed by GIN gin_trgm_ops expression index).
    matched = await pool.one(
        pg.select(Guest).where(immutable_unaccent(Guest.last_name) == immutable_unaccent("Muller"))
    )
    print(f"accent-insensitive match: {matched.full_name}")
    # => accent-insensitive match: Hanna Müller

    # 4. @pg.function nightly_price (BEGIN ATOMIC SQL-standard function).
    price = (await pool.one(pg.select_expr(nightly_price(dorm.dormitory_id, date(2025, 6, 15)))))[0]
    print(f"nightly_price(2025-06-15): {price}")
    # => nightly_price(2025-06-15): 42.00


async def exercise_triggers(pool: pg.Pool, dorm: Dormitory, guest: Guest, booking: Booking) -> None:
    # 5. pg.triggers.immutable_columns blocks mutating Booking.reference_code.
    try:
        await pool.execute(
            pg.update(Booking)
            .set(reference_code="TAMPERED")
            .where(Booking.booking_id == booking.booking_id)
        )
    except pg.PostgresError as exc:
        print(f"immutable_columns blocked: {exc.sqlstate}")
        # => immutable_columns blocked: 23001

    # 6. pg.triggers.forbid makes GuestReviewArchive strictly append-only.
    archived = await pool.one(
        pg.insert(GuestReviewArchive)
        .values(
            GuestReviewArchive(
                guest_id=guest.guest_id,
                title="Great bunks",
                score=Decimal("5.0"),
            )
        )
        .returning(GuestReviewArchive)
    )
    try:
        await pool.execute(
            pg.delete(GuestReviewArchive).where(
                GuestReviewArchive.guest_review_archive_id == archived.guest_review_archive_id
            )
        )
    except pg.PostgresError as exc:
        print(f"forbid archive delete: {exc.sqlstate}")
        # => forbid archive delete: 23001

    # 7. @pg.trigger_function closed_shift_guard (pg.plpgsql) guards SecurityAlert.
    shift = await pool.one(
        pg.insert(SecurityShift)
        .values(SecurityShift(shift_code="NIGHT-01"))
        .returning(SecurityShift)
    )
    await pool.execute(
        pg.insert(SecurityAlert).values(
            SecurityAlert(
                wing="NORTH",
                dormitory_id=dorm.dormitory_id,
                logged_by="Ferris",
                shift_code=shift.shift_code,
                message="Gate latch checked",
            )
        )
    )
    await pool.execute(
        pg.update(SecurityShift)
        .set(closed_at=datetime(2025, 6, 11, 6, 0, tzinfo=UTC))
        .where(SecurityShift.security_shift_id == shift.security_shift_id)
    )
    try:
        await pool.execute(
            pg.insert(SecurityAlert).values(
                SecurityAlert(
                    wing="NORTH",
                    dormitory_id=dorm.dormitory_id,
                    logged_by="Panda",
                    shift_code=shift.shift_code,
                    message="Late entry after shift closed",
                )
            )
        )
    except pg.PostgresError as exc:
        print(f"closed_shift_guard blocked: {exc.sqlstate}")
        # => closed_shift_guard blocked: 23001


async def run(pool: pg.Pool) -> None:
    dorm, guest, booking = await seed_estate(pool)
    await query_views(pool, dorm)
    await call_sql_functions(pool, dorm)
    await exercise_triggers(pool, dorm, guest, booking)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
