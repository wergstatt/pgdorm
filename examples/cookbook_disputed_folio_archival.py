# Cookbook: Soft-archiving & auditing disputed guest folios without breaking FK integrity.

import asyncio
from datetime import UTC, date, datetime
from decimal import Decimal

import pgdorm as pgd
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
    Guest,
    GuestReview,
    GuestReviewArchive,
    Payment,
    PaymentMethodType,
    Species,
)

SCHEMA = "ex_cookbook_disputed_folio_archival"

ARCHIVAL_TABLES: tuple[pgd.AnyTable, ...] = (
    *ACT1_TABLES,
    BookingStatusType,
    BookingChannelType,
    PaymentMethodType,
    Booking,
    Payment,
    GuestReview,
    GuestReviewArchive,
)


async def seed_disputed_folio(pool: pgd.Pool) -> tuple[Dormitory, Guest, Booking]:
    # Provision archival tables and seed a guest with one disputed review.
    await pool.create_all(*ARCHIVAL_TABLES)

    dorm = await pool.one(
        pgd.insert(Dormitory)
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
        pgd.insert(Guest)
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
        pgd.insert(Booking)
        .values(
            Booking(
                reference_code="LIS-DISP-001",
                dormitory_id=dorm.dormitory_id,
                primary_guest_id=guest.guest_id,
                booking_status_type_id=BookingStatus.CONFIRMED,
                booking_channel_type_id=BookingChannel.DIRECT,
                stay=pgd.types.Range(lower=date(2026, 8, 1), upper=date(2026, 8, 4)),
            )
        )
        .returning(Booking)
    )
    await pool.execute(
        pgd.insert(CardPayment).values(
            CardPayment(
                booking_id=booking.booking_id,
                amount=Decimal("240.00"),
                paid_at=datetime(2026, 8, 1, 14, 0, tzinfo=UTC),
                card_last4="4242",
            )
        )
    )
    await pool.execute(
        pgd.insert_many(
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


async def archive_disputed_reviews(pool: pgd.Pool, dorm: Dormitory, booking: Booking) -> None:
    # 1. Inspect reviews with select_except() to drop heavy body/timestamp columns from triage.
    triage_rows = await pool.all(
        pgd.select(GuestReview)
        .select_except(GuestReview.body, GuestReview.featured, GuestReview.created_at)
        .where(GuestReview.score < Decimal("3.0"))
        .order_by(GuestReview.guest_review_id.asc())
    )
    print(f"triage disputed count={len(triage_rows)} title={triage_rows[0][2]!r}")
    # => triage disputed count=1 title='Disputed minibar peanut charge'

    # 2. Move disputed reviews into GuestReviewArchive atomically via INSERT ... SELECT + DELETE.
    async with pool.transaction() as tx:
        disputed_src = (
            pgd.select(GuestReview)
            .columns(GuestReview.guest_id, GuestReview.title, GuestReview.score)
            .where(GuestReview.score < Decimal("3.0"))
        )
        archived = await tx.all(
            pgd.insert(GuestReviewArchive)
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
        await tx.execute(pgd.delete(GuestReview).where(GuestReview.score < Decimal("3.0")))
    print(f"archived={len(archived)} title={archived[0][1]!r} score={archived[0][2]}")
    # => archived=1 title='Disputed minibar peanut charge' score=1.5

    # 3. Pipelined aggregate check confirms booking count, revenue, and remaining live reviews.
    async with pool.trace() as tr, pool.pipeline() as pipe:
        h_bookings = pipe.add(
            pgd.select(Booking)
            .columns(pgd.fn.count())
            .where(Booking.dormitory_id == dorm.dormitory_id)
        )
        h_rev = pipe.add(
            pgd.select(Payment)
            .join(Booking, require_using=True)
            .columns(pgd.fn.sum(Payment.amount))
            .where(Booking.dormitory_id == dorm.dormitory_id)
        )
        h_live = pipe.add(pgd.select(GuestReview).columns(pgd.fn.count()))
    (booking_count,) = h_bookings.one()
    (total_revenue,) = h_rev.one()
    (live_reviews,) = h_live.one()
    assert tr.rtts == 1
    print(
        f"folio intact ({tr.rtts} RTT) ref={booking.reference_code} "
        f"bookings={booking_count} revenue={total_revenue} live_reviews={live_reviews}"
    )
    # => folio intact (1 RTT) ref=LIS-DISP-001 bookings=1 revenue=240.00 live_reviews=1


async def setup(pool: pgd.Pool) -> tuple[Dormitory, Booking]:
    dorm, _, booking = await seed_disputed_folio(pool)
    return dorm, booking


async def run(pool: pgd.Pool, ctx: tuple[Dormitory, Booking]) -> None:
    dorm, booking = ctx
    await archive_disputed_reviews(pool, dorm, booking)


async def main() -> None:
    pool = await pgd.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        ctx = await setup(pool)
        await run(pool, ctx)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
