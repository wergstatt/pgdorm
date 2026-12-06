# Cookbook: Soft-archiving & auditing disputed guest folios without breaking FK integrity.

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
    GuestReview,
    GuestReviewArchive,
    Payment,
    PaymentMethodType,
    Species,
)

SCHEMA = "ex_cookbook_disputed_folio_archival"

ARCHIVAL_TABLES: tuple[pg.AnyTable, ...] = (
    *ACT1_TABLES,
    BookingStatusType,
    BookingChannelType,
    PaymentMethodType,
    Booking,
    Payment,
    GuestReview,
    GuestReviewArchive,
    DormitoryHeadcount,
    DormitoryRevenue,
)


async def seed_disputed_folio(pool: pg.Pool) -> tuple[Dormitory, Guest, Booking]:
    # Provision archival tables, views, triggers, and seed a guest with one disputed review.
    await pool.create_all(*ARCHIVAL_TABLES)
    assert issubclass(DormitoryHeadcount, pg.View)
    assert issubclass(DormitoryRevenue, pg.MaterializedView)
    assert all(isinstance(t, pg.Trigger) for t in GuestReviewArchive.__triggers__())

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
                email="dumbo@savanna.org",
                first_name="Dumbo",
                last_name="Zambezi",
                species_type_id=Species.SAVANNA,
                country="ZW",
            )
        )
        .returning(Guest)
    )
    booking = await pool.one(
        pg.insert(Booking)
        .values(
            Booking(
                reference_code="LIS-DISP-001",
                dormitory_id=dorm.dormitory_id,
                primary_guest_id=guest.guest_id,
                booking_status_type_id=BookingStatus.CONFIRMED,
                booking_channel_type_id=BookingChannel.DIRECT,
                stay=pg.Range(lower=date(2026, 8, 1), upper=date(2026, 8, 4)),
            )
        )
        .returning(Booking)
    )
    await pool.execute(
        pg.insert(CardPayment).values(
            CardPayment(
                booking_id=booking.booking_id,
                amount=Decimal("240.00"),
                paid_at=datetime(2026, 8, 1, 14, 0, tzinfo=UTC),
                card_last4="4242",
            )
        )
    )
    await pool.execute(
        pg.insert_many(
            GuestReview,
            [
                GuestReview(
                    guest_id=guest.guest_id,
                    title="Disputed minibar peanut charge",
                    body="Charged twice for evening roasted peanuts.",
                    score=Decimal("1.5"),
                ),
                GuestReview(
                    guest_id=guest.guest_id,
                    title="Spacious savanna bunk",
                    body="Comfortable mattress and quiet hallway.",
                    score=Decimal("4.8"),
                ),
            ],
        )
    )
    return dorm, guest, booking


async def archive_disputed_reviews(pool: pg.Pool, dorm: Dormitory, booking: Booking) -> None:
    # 1. Inspect reviews with select_except() to drop heavy JSONB/body columns from triage.
    triage_rows = await pool.all(
        pg.select(GuestReview)
        .select_except(
            GuestReview.body, GuestReview.meta, GuestReview.featured, GuestReview.created_at
        )
        .where(GuestReview.score < Decimal("3.0"))
        .order_by(GuestReview.guest_review_id.asc())
    )
    print(f"triage disputed count={len(triage_rows)} title={triage_rows[0][2]!r}")
    # => triage disputed count=1 title='Disputed minibar peanut charge'

    # 2. Copy disputed reviews into the append-only archive with INSERT ... SELECT RETURNING.
    async with pool.transaction() as tx:
        disputed_src = (
            pg.select(GuestReview)
            .columns(GuestReview.guest_id, GuestReview.title, GuestReview.score)
            .where(GuestReview.score < Decimal("3.0"))
        )
        archived = await tx.all(
            pg.insert(GuestReviewArchive)
            .from_select(
                disputed_src,
                columns=(
                    GuestReviewArchive.guest_id,
                    GuestReviewArchive.title,
                    GuestReviewArchive.score,
                ),
            )
            .returning(
                GuestReviewArchive.guest_review_archive_id,
                GuestReviewArchive.title,
                GuestReviewArchive.score,
            )
        )
        await tx.execute(pg.delete(GuestReview).where(GuestReview.score < Decimal("3.0")))
    print(f"archived={len(archived)} title={archived[0][1]!r} score={archived[0][2]}")
    # => archived=1 title='Disputed minibar peanut charge' score=1.5

    # 3. Append-only Trigger blocks tampering with archived audit records (SQLSTATE 23001).
    try:
        await pool.execute(
            pg.delete(GuestReviewArchive).where(
                GuestReviewArchive.guest_review_archive_id == archived[0][0]
            )
        )
    except pg.PostgresError as exc:
        print(f"archive trigger blocked delete: {exc.sqlstate}")
        # => archive trigger blocked delete: 23001

    # 4. Live View + CONCURRENTLY-refreshed MaterializedView confirm folio & FK integrity.
    await pool.refresh(DormitoryRevenue, concurrently=True)
    async with pool.pipeline() as pipe:
        h_headcount = pipe.add(
            pg.select(DormitoryHeadcount).where(
                DormitoryHeadcount.dormitory_id == dorm.dormitory_id
            )
        )
        h_rev = pipe.add(
            pg.select(DormitoryRevenue).where(DormitoryRevenue.dormitory_id == dorm.dormitory_id)
        )
    headcount = h_headcount.one()
    rev = h_rev.one()
    print(
        f"folio intact ref={booking.reference_code} "
        f"bookings={headcount.booking_count} revenue={rev.total_revenue}"
    )
    # => folio intact ref=LIS-DISP-001 bookings=1 revenue=240.00


async def setup(pool: pg.Pool) -> tuple[Dormitory, Booking]:
    dorm, _, booking = await seed_disputed_folio(pool)
    return dorm, booking


async def run(pool: pg.Pool, ctx: tuple[Dormitory, Booking]) -> None:
    dorm, booking = ctx
    await archive_disputed_reviews(pool, dorm, booking)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        ctx = await setup(pool)
        await run(pool, ctx)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
