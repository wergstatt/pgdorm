# Cookbook: Zero-mock testing with graph-aware factories, matchers, and plan/coverage gates.

import asyncio
from datetime import date
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel

import pgdorm as pgd
from pgdorm.testing import (
    VetReport,
    assert_matches,
    assert_sql_cov,
    build,
    contains,
    create,
    each,
    ge,
    gt,
    has_length,
    instance_of,
    is_,
    make_factory,
    ne,
    sql_coverage,
    unordered,
    vet_plans,
)
from pgdorm.typing import Select
from schema import (
    ACT1_TABLES,
    DATABASE_URL,
    BankTransfer,
    Booking,
    BookingChannelType,
    BookingGuest,
    BookingStatus,
    BookingStatusType,
    CardPayment,
    Dormitory,
    Guest,
    LoyaltyTier,
    Payment,
    PaymentMethod,
    PaymentMethodType,
    RatePlan,
    Region,
    Room,
    RoomAssignment,
    RoomCategory,
    StayQuote,
)

SCHEMA = "ex_cookbook_testing_factories_and_matchers"
GUEST_IBAN = "PT50000201231234567890154"

TESTING_TABLES: tuple[pgd.AnyTable, ...] = (
    *ACT1_TABLES,
    BookingStatusType,
    BookingChannelType,
    PaymentMethodType,
    Booking,
    BookingGuest,
    RoomAssignment,
    RatePlan,
    StayQuote,
    Payment,
)

LeadGuest = Guest.alias("lead")


class BookingFolio(BaseModel):
    booking: Booking
    dormitory: Dormitory
    lead: Guest
    room: Room | None
    companions: list[Guest]
    payments: list[Payment]


class QuoteSummary(BaseModel):
    stay_quote: StayQuote
    rate_plan: RatePlan
    guest: Guest


def active_folios_query(dormitory_id: int) -> Select[BookingFolio]:
    # Load active bookings, room assignments, M:N companions, and STI payments in 1 RTT.
    return (
        pgd.select(Booking)
        .join(Dormitory)
        .join(LeadGuest, via=Booking.primary_guest_id)
        .left_join(RoomAssignment)
        .left_join(Room, via=RoomAssignment.room_id)
        .include(
            pgd.include(
                Guest, through=BookingGuest, alias="companions", order_by=Guest.first_name.asc()
            )
        )
        .include(pgd.include(Payment, alias="payments", order_by=Payment.payment_id.asc()))
        .where(
            (Booking.dormitory_id == dormitory_id)
            & (Booking.booking_status_type_id != BookingStatus.CANCELLED)
        )
        .order_by(Booking.reference_code.asc())
        .tag("desk.active_folios")
        .into(BookingFolio)
    )


def dorm_quotes_query(dormitory_id: int) -> Select[QuoteSummary]:
    # Join StayQuote to RatePlan via the tenant-safe composite FK (dormitory_id, rate_plan_id).
    return (
        pgd.select(StayQuote)
        .join(RatePlan, require_using=True)
        .join(Guest)
        .where(StayQuote.dormitory_id == dormitory_id)
        .order_by(StayQuote.stay_quote_id.asc())
        .tag("desk.dorm_quotes")
        .into(QuoteSummary)
    )


def property_catalog_query() -> Select[Dormitory]:
    # Full catalog scan explicitly opted out of forbid_seq_scan for plan vetting.
    return (
        pgd.select(Dormitory)
        .order_by(Dormitory.code.asc())
        .allow_seq_scan(reason="small property catalog")
        .tag("core.property_catalog")
    )


async def seed_folio_scenario(pool: pgd.Pool) -> Dormitory:
    # 1. Pure-Python build() validates unsaved models instantaneously with zero DB round trips.
    preview = build(Guest, first_name="Maya", last_name="Savanna")
    assert_matches(preview, first_name="Maya", email=contains("@example.test") & ~contains(" "))

    # 2. Parentless create() skips BEGIN/COMMIT and finishes in 1 RTT.
    async with pool.trace() as tr_fast:
        lead = await create(
            pool,
            Guest,
            first_name="Jumbo",
            last_name="Tagus",
            loyalty_tier_type_id=LoyaltyTier.GOLD,
            peanut_points=420,
        )
    assert tr_fast.rtts == 1

    # 3. Nested self-FK chain (Region EU -> PT -> Dormitory) + batch build_many() companions.
    lisbon = await create(
        pool,
        Dormitory,
        code="LIS",
        name="Lisbon Trunk House",
        city="Lisbon",
        country="PT",
        region={
            "code": "PT",
            "name": "Portugal",
            "parent_region": {"code": "EU", "name": "Europe"},
        },
    )
    guest_f = make_factory(Guest, defaults=lambda n: {"country": "PT", "peanut_points": 100 * n})
    companions = await pool.insert_many(
        guest_f.build_many(
            [
                {"first_name": "Pip", "last_name": "Sintra"},
                {"first_name": "Babar", "last_name": "Douro"},
            ]
        )
    )

    # 4. Multi-table Lisbon folio: shared use=lisbon, role-named primary_guest, STI, composite FK.
    vip_booking, _wait_booking, _void_booking = await make_factory(Booking).create_many(
        pool,
        [
            {
                "reference_code": "LIS-VIP-01",
                "stay": pgd.types.Range(lower=date(2026, 7, 1), upper=date(2026, 7, 5)),
            },
            {"reference_code": "LIS-WAIT-02"},
            {
                "reference_code": "LIS-VOID-03",
                "booking_status_type_id": BookingStatus.CANCELLED,
            },
        ],
        use=lisbon,
        primary_guest=lead,
    )
    await create(
        pool,
        RoomAssignment,
        use=(lisbon, vip_booking),
        room={
            "number": "304",
            "room_category_type_id": RoomCategory.PENTHOUSE,
            "amenities": ["mud_bath", "reinforced_floor"],
        },
    )
    await make_factory(BookingGuest).create_many(
        pool, [{"guest": c} for c in companions], booking=vip_booking
    )
    await create(pool, BankTransfer, use=vip_booking, amount=Decimal("420.00"), iban=GUEST_IBAN)
    await create(pool, CardPayment, use=vip_booking, amount=Decimal("80.00"), card_last4="4242")
    await create(
        pool,
        StayQuote,
        use=(lisbon, lead),
        rate_plan={"name": "Summer Savanna"},
        nightly_price=Decimal("195.00"),
    )

    # 5. Diamond FK sharing: one call creates Room + Booking sharing ONE new Dormitory row.
    other_ra = await create(pool, RoomAssignment, booking={"reference_code": "OPO-01"})
    dorms = await pool.all(pgd.select(Dormitory).order_by(Dormitory.dormitory_id.asc()))
    regions = await pool.all(pgd.select(Region).order_by(Region.region_id.asc()))
    assert len(dorms) == 2
    assert other_ra.room_assignment_id > 0
    await create(pool, StayQuote, use=dorms[1], rate_plan={"name": "Porto Winter"})
    print(
        f"seeded graph: regions={[r.code for r in regions]} dorms={len(dorms)} "
        f"parentless_rtts={tr_fast.rtts}"
    )
    # => seeded graph: regions=['EU', 'PT'] dorms=2 parentless_rtts=1
    return lisbon


async def assert_folio_graph_and_coverage(pool: pgd.Pool, lisbon: Dormitory) -> None:
    # Execute real service queries inside sql_coverage() + 1-RTT pool.trace().
    with sql_coverage() as cov:
        async with pool.trace() as tr:
            folios = await pool.all(active_folios_query(lisbon.dormitory_id))
        quotes = await pool.all(dorm_quotes_query(lisbon.dormitory_id))
    assert tr.rtts == 1

    # Assert fleet-wide invariants across every returned folio in one composable matcher.
    assert_matches(
        folios,
        has_length(2)
        & each(
            booking={"booking_status_type_id": ne(BookingStatus.CANCELLED)},
            dormitory={"code": "LIS", "country": "PT"},
            lead={"guest_id": gt(0), "loyalty_tier_type_id": is_(LoyaltyTier.GOLD)},
        ),
    )

    # Assert the entire nested graph, STI payments, TypeTable singletons, and empty joins at once.
    assert_matches(
        folios,
        [
            instance_of(
                BookingFolio,
                booking={
                    "reference_code": "LIS-VIP-01",
                    "booking_status_type_id": is_(BookingStatus.CONFIRMED),
                },
                lead={
                    "public_id": instance_of(UUID),
                    "peanut_points": ge(400),
                    "email": contains("@example.test") & ~contains(" "),
                },
                room={
                    "number": "304",
                    "room_category_type_id": is_(RoomCategory.PENTHOUSE),
                    "out_of_service": ne(True),
                    "amenities": has_length(2) & contains("mud_bath"),
                },
                companions=unordered([{"first_name": "Babar"}, {"first_name": "Pip"}]),
                payments=unordered(
                    [
                        instance_of(
                            BankTransfer,
                            payment_method_type_id=is_(PaymentMethod.TRANSFER),
                            amount=Decimal("420.00"),
                        ),
                        instance_of(
                            CardPayment,
                            payment_method_type_id=is_(PaymentMethod.CARD),
                            amount=Decimal("80.00"),
                            card_last4="4242",
                        ),
                    ]
                ),
            ),
            instance_of(
                BookingFolio,
                booking={"reference_code": "LIS-WAIT-02"},
                room=None,
                companions=[],
                payments=[],
            ),
        ],
    )

    # Verify secret=True redaction on serialized JSON and composite-FK quote projection.
    assert_matches(folios[0].model_dump_json(), contains("<redacted>") & ~contains(GUEST_IBAN))
    assert_matches(
        quotes,
        [
            instance_of(
                QuoteSummary,
                stay_quote={
                    "dormitory_id": lisbon.dormitory_id,
                    "nightly_price": Decimal("195.00"),
                },
                rate_plan={"dormitory_id": lisbon.dormitory_id, "name": "Summer Savanna"},
                guest={"first_name": "Jumbo"},
            )
        ],
    )

    # Assert 100% SQL AST branch coverage across both service queries (zero fixture pollution).
    report = cov.report()
    assert report.probe_error_queries == ()
    assert_sql_cov(report, fail_under=100.0)
    print(
        f"folios={len(folios)} rtts={tr.rtts} payments={len(folios[0].payments)} "
        f"quotes={len(quotes)} sql_cov={report.covered_branches}/{report.total_branches}"
    )
    # => folios=2 rtts=1 payments=2 quotes=1 sql_cov=18/18


async def vet_service_plans(pool: pgd.Pool, lisbon: Dormitory) -> None:
    # Vet every service query with EXPLAIN (GENERIC_PLAN) against an index-only policy.
    vet: VetReport = await vet_plans(
        pool,
        [
            active_folios_query(lisbon.dormitory_id),
            dorm_quotes_query(lisbon.dormitory_id),
            property_catalog_query(),
        ],
        policy=pgd.ExplainPolicy(forbid_seq_scan=True, forbid_temp_spill=True),
        options=pgd.ExplainOptions(generic_plan=True, disable_seqscan=True),
    )
    vet.assert_ok()
    assert_matches(vet, ok=True, checked=3, skipped_allow_seq_scan=1, violations=())
    print(
        f"plan vetting ok={vet.ok} checked={vet.checked} "
        f"opted_out={vet.skipped_allow_seq_scan} violations={len(vet.violations)}"
    )
    # => plan vetting ok=True checked=3 opted_out=1 violations=0


async def setup(pool: pgd.Pool) -> None:
    await pool.create_all(*TESTING_TABLES)


async def run(pool: pgd.Pool) -> None:
    lisbon = await seed_folio_scenario(pool)
    await assert_folio_graph_and_coverage(pool, lisbon)
    await vet_service_plans(pool, lisbon)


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
