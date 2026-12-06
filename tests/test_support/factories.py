"""Composable Elephant Dormitory seed builders & 1-RTT worker-schema reset helpers."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm import typing as pgt
from tests.test_support.dorm import (
    DORM_CORE_TABLES,
    MUTABLE_DORM_TABLES,
    BankTransfer,
    Booking,
    BookingChannel,
    BookingGuest,
    BookingStatus,
    CardPayment,
    Charge,
    ChargeKind,
    CleaningTask,
    DoorEvent,
    Dormitory,
    Guest,
    KeycardIssue,
    LoyaltyTier,
    MaintenanceTask,
    Payment,
    Rate,
    Region,
    Room,
    RoomAssignment,
    RoomCategory,
    SecurityAlert,
    Species,
    StayPreferences,
    VoucherPayment,
    immutable_unaccent,
    nightly_price,
)

FLOOR_LAYOUT: tuple[tuple[str, RoomCategory, int, int, tuple[str, ...]], ...] = (
    ("01", RoomCategory.BUNK, 2_000, 2, ("peanut_bin",)),
    ("02", RoomCategory.POD, 3_500, 2, ("acoustic_curtain",)),
    ("03", RoomCategory.PRIVATE, 6_000, 3, ("reinforced_floor", "mud_shower")),
    ("04", RoomCategory.PENTHOUSE, 9_000, 4, ("reinforced_floor", "river_view", "mud_spa")),
)


@dataclass(frozen=True, kw_only=True, slots=True)
class DormSeed:
    """Hydrated baseline Elephant Dormitory graph for read-only & behavioral integration tests."""

    regions: tuple[Region, ...]
    dormitories: tuple[Dormitory, ...]
    rooms: tuple[Room, ...]
    guests: tuple[Guest, ...]
    bookings: tuple[Booking, ...]
    charges: tuple[Charge, ...]
    payments: tuple[Payment, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class DormSeededEnv:
    """Read-only worker-scoped Dormitory pool paired with its hydrated baseline `DormSeed`."""

    pool: pgt.ReadPool
    schema: str
    seed: DormSeed


async def ensure_desk_unaccent(pool: pg.Pool) -> None:
    """Install `unaccent`, `pg_trgm`, `desk` schema, and `immutable_unaccent`."""
    prep = pgm.compile_plan(
        (
            pgm.CreateExtension(name="unaccent", schema="public"),
            pgm.CreateExtension(name="pg_trgm", schema="public"),
            pgm.CreateSchema(schema="desk", if_not_exists=True),
        ),
        schema="public",
        title="dorm_prep",
    )
    async with pool.transaction() as tx:
        for step in prep.steps:
            await pgm.execute_step(tx, step)
        for ddl in immutable_unaccent.to_ddl():
            await tx._rust.execute_ddl(ddl)


async def create_dorm_schema(pool: pg.Pool) -> None:
    """Create every Dormitory table in 1 RTT, then the partitions inserts route into."""
    await ensure_desk_unaccent(pool)
    await pool.create_all(*DORM_CORE_TABLES)
    async with pool.transaction() as tx:
        for ddl in nightly_price.to_ddl():
            await tx._rust.execute_ddl(ddl)
    await pool.create_partition(DoorEvent, name="door_event_default", default=True)
    await pool.create_partition(SecurityAlert, name="security_alert_default", default=True)
    for remainder in (0, 1):
        await pool.create_partition(
            KeycardIssue,
            name=f"keycard_issue_{remainder}",
            for_values=f"WITH (MODULUS 2, REMAINDER {remainder})",
        )


async def reset_dorm_tables(pool: pg.Pool) -> None:
    """Clear all mutable Dormitory rows in 1 pipelined RTT while keeping TypeTables & DDL intact."""
    async with pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        # Null self-referencing parent_region_id first so Region deletes cleanly in 1 RTT.
        pipe.add(
            pg.update(Region)
            .set(parent_region_id=None)
            .allow_full_table(reason="reset worker dorm_db")
        )
        for tbl in MUTABLE_DORM_TABLES:
            if tbl.__pg_table__ == "guest_review_archive":
                continue
            pipe.add(pg.delete(tbl).allow_full_table(reason="reset worker dorm_db"))


async def seed_lisbon(pool: pg.Pool) -> tuple[Dormitory, list[Room], list[Guest]]:
    """Populate a baseline Lisbon Elephant Dormitory (1 dorm, 8 rooms, 4 guests)."""
    async with pool.transaction() as tx:
        dorm = await tx.insert(
            Dormitory(
                code="LIS",
                name="The Elephant Dormitory — Lisbon",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                city_tax=Decimal("4.00"),
                opened_on=date(2024, 5, 1),
            )
        )
        rooms = await tx.insert_many(
            [
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number=f"{floor}{suffix}",
                    floor=floor,
                    room_category_type_id=category,
                    max_weight_kg=max_weight,
                    max_guests=max_guests,
                    amenities=list(amenities),
                )
                for floor in (1, 2)
                for suffix, category, max_weight, max_guests, amenities in FLOOR_LAYOUT
            ]
        )
        guests = await tx.insert_many(
            [
                Guest(
                    email="jumbo@savanna.org",
                    first_name="Jumbo",
                    last_name="Kalahari",
                    species_type_id=Species.SAVANNA,
                    country="BW",
                    loyalty_tier_type_id=LoyaltyTier.GOLD,
                    peanut_points=120,
                    preferences=StayPreferences(reinforced_floor=True, extra_peanuts=True),
                ),
                Guest(
                    email="pip@borneo.org",
                    first_name="Pip",
                    last_name="Kinabatangan",
                    species_type_id=Species.PYGMY,
                    country="MY",
                    loyalty_tier_type_id=LoyaltyTier.SILVER,
                    peanut_points=45,
                    preferences=StayPreferences(pillow="bamboo"),
                ),
                Guest(
                    email="bram@tundra.org",
                    first_name="Bram",
                    last_name="Pleistocene",
                    species_type_id=Species.MAMMOTH,
                    country="IS",
                    loyalty_tier_type_id=LoyaltyTier.MATRIARCH,
                    peanut_points=300,
                    preferences=StayPreferences(reinforced_floor=True, mud_bath_access=True),
                ),
                Guest(
                    email="koko@congo.org",
                    first_name="Koko",
                    last_name="Odzala",
                    species_type_id=Species.FOREST,
                    country="CG",
                    loyalty_tier_type_id=LoyaltyTier.CALF,
                    peanut_points=10,
                ),
            ]
        )
    return dorm, rooms, guests


async def seed_full_dorm(pool: pg.Pool) -> DormSeed:
    """Populate a multi-region Elephant Dormitory dataset once per worker for `dorm_seeded`."""
    async with pool.transaction() as tx:
        europe = await tx.insert(Region(code="EU", name="Europe"))
        iberia = await tx.insert(
            Region(code="EU-IB", name="Iberia", parent_region_id=europe.region_id)
        )
        portugal = await tx.insert(
            Region(code="PT", name="Portugal", parent_region_id=iberia.region_id)
        )
        spain = await tx.insert(Region(code="ES", name="Spain", parent_region_id=iberia.region_id))

        dorms = await tx.insert_many(
            [
                Dormitory(
                    region_id=portugal.region_id,
                    code="LIS",
                    name="The Elephant Dormitory — Lisbon",
                    city="Lisbon",
                    country="PT",
                    timezone="Europe/Lisbon",
                    city_tax=Decimal("4.00"),
                    opened_on=date(2024, 5, 1),
                ),
                Dormitory(
                    region_id=portugal.region_id,
                    code="OPO",
                    name="The Elephant Dormitory — Porto",
                    city="Porto",
                    country="PT",
                    timezone="Europe/Lisbon",
                    city_tax=Decimal("3.00"),
                    opened_on=date(2025, 3, 15),
                ),
                Dormitory(
                    region_id=spain.region_id,
                    code="MAD",
                    name="The Elephant Dormitory — Madrid",
                    city="Madrid",
                    country="ES",
                    timezone="Europe/Madrid",
                    city_tax=Decimal("3.50"),
                    opened_on=date(2025, 9, 1),
                ),
            ]
        )
        lis, opo, _mad = dorms

        rooms = await tx.insert_many(
            [
                Room(
                    dormitory_id=lis.dormitory_id,
                    number=f"{floor}{suffix}",
                    floor=floor,
                    room_category_type_id=category,
                    max_weight_kg=max_weight,
                    max_guests=max_guests,
                    amenities=list(amenities),
                    out_of_service=(floor == 2 and suffix == "01"),
                )
                for floor in (1, 2)
                for suffix, category, max_weight, max_guests, amenities in FLOOR_LAYOUT
            ]
            + [
                Room(
                    dormitory_id=opo.dormitory_id,
                    number="101",
                    floor=1,
                    room_category_type_id=RoomCategory.PRIVATE,
                    max_weight_kg=6_000,
                    max_guests=3,
                    amenities=["reinforced_floor"],
                )
            ]
        )

        guests = await tx.insert_many(
            [
                Guest(
                    email="ada@amboseli.org",
                    first_name="Ada",
                    last_name="Amboseli",
                    species_type_id=Species.SAVANNA,
                    country="KE",
                    loyalty_tier_type_id=LoyaltyTier.GOLD,
                    peanut_points=210,
                ),
                Guest(
                    email="babar@celesteville.org",
                    first_name="Babar",
                    last_name="Celesteville",
                    species_type_id=Species.FOREST,
                    country="FR",
                    loyalty_tier_type_id=LoyaltyTier.MATRIARCH,
                    peanut_points=500,
                ),
                Guest(
                    email="jumbo@savanna.org",
                    first_name="Jumbo",
                    last_name="Kalahari",
                    species_type_id=Species.SAVANNA,
                    country="BW",
                    loyalty_tier_type_id=LoyaltyTier.GOLD,
                    peanut_points=120,
                    preferences=StayPreferences(reinforced_floor=True, extra_peanuts=True),
                ),
                Guest(
                    email="dumbo@borneo.org",
                    first_name="Dumbo",
                    last_name="Kinabatangan",
                    species_type_id=Species.PYGMY,
                    country="MY",
                    loyalty_tier_type_id=LoyaltyTier.SILVER,
                    peanut_points=80,
                ),
                Guest(
                    email="pip@borneo.org",
                    first_name="Pip",
                    last_name="Kinabatangan",
                    species_type_id=Species.PYGMY,
                    country="MY",
                    loyalty_tier_type_id=LoyaltyTier.SILVER,
                    peanut_points=45,
                    preferences=StayPreferences(pillow="bamboo"),
                ),
                Guest(
                    email="bram@tundra.org",
                    first_name="Bram",
                    last_name="Pleistocene",
                    species_type_id=Species.MAMMOTH,
                    country="IS",
                    loyalty_tier_type_id=LoyaltyTier.MATRIARCH,
                    peanut_points=300,
                    preferences=StayPreferences(reinforced_floor=True, mud_bath_access=True),
                ),
            ]
        )
        ada, babar, jumbo, dumbo, pip, bram = guests

        bookings = await tx.insert_many(
            [
                Booking(
                    dormitory_id=lis.dormitory_id,
                    primary_guest_id=jumbo.guest_id,
                    booking_status_type_id=BookingStatus.CHECKED_IN,
                    booking_channel_type_id=BookingChannel.DIRECT,
                    stay=pg.Range(lower=date(2026, 5, 1), upper=date(2026, 5, 4)),
                    reference_code="DORM-LIS-001",
                ),
                Booking(
                    dormitory_id=lis.dormitory_id,
                    primary_guest_id=bram.guest_id,
                    booking_status_type_id=BookingStatus.CONFIRMED,
                    booking_channel_type_id=BookingChannel.HERD_OTA,
                    stay=pg.Range(lower=date(2026, 5, 2), upper=date(2026, 5, 6)),
                    reference_code="DORM-LIS-002",
                ),
                Booking(
                    dormitory_id=opo.dormitory_id,
                    primary_guest_id=ada.guest_id,
                    booking_status_type_id=BookingStatus.CHECKED_OUT,
                    booking_channel_type_id=BookingChannel.TRAVEL_DESK,
                    stay=pg.Range(lower=date(2026, 4, 20), upper=date(2026, 4, 23)),
                    reference_code="DORM-OPO-001",
                ),
            ]
        )
        b_lis1, b_lis2, b_opo1 = bookings

        await tx.insert_many(
            [
                BookingGuest(booking_id=b_lis1.booking_id, guest_id=jumbo.guest_id),
                BookingGuest(booking_id=b_lis1.booking_id, guest_id=pip.guest_id),
                BookingGuest(booking_id=b_lis2.booking_id, guest_id=bram.guest_id),
                BookingGuest(booking_id=b_lis2.booking_id, guest_id=dumbo.guest_id),
                BookingGuest(booking_id=b_opo1.booking_id, guest_id=ada.guest_id),
                BookingGuest(booking_id=b_opo1.booking_id, guest_id=babar.guest_id),
            ]
        )

        await tx.insert_many(
            [
                RoomAssignment(
                    room_id=rooms[2].room_id, stay=b_lis1.stay, booking_id=b_lis1.booking_id
                ),
                RoomAssignment(
                    room_id=rooms[3].room_id, stay=b_lis2.stay, booking_id=b_lis2.booking_id
                ),
                RoomAssignment(
                    room_id=rooms[8].room_id, stay=b_opo1.stay, booking_id=b_opo1.booking_id
                ),
            ]
        )

        await tx.insert_many(
            [
                Rate(
                    dormitory_id=lis.dormitory_id,
                    room_category_type_id=RoomCategory.PENTHOUSE,
                    valid_during=pg.Range(lower=date(2026, 5, 1), upper=date(2026, 6, 1)),
                    nightly_price=Decimal("240.00"),
                ),
                Rate(
                    dormitory_id=lis.dormitory_id,
                    room_category_type_id=RoomCategory.PRIVATE,
                    valid_during=pg.Range(lower=date(2026, 5, 1), upper=date(2026, 6, 1)),
                    nightly_price=Decimal("140.00"),
                ),
            ]
        )

        charges = await tx.insert_many(
            [
                Charge(
                    booking_id=b_lis1.booking_id,
                    charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
                    description="3 nights Private 103",
                    quantity=3,
                    unit_price=Decimal("140.00"),
                ),
                Charge(
                    booking_id=b_lis1.booking_id,
                    charge_kind_type_id=ChargeKind.PEANUT_BAR,
                    description="Roasted peanuts",
                    quantity=4,
                    unit_price=Decimal("12.50"),
                ),
                Charge(
                    booking_id=b_lis2.booking_id,
                    charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
                    description="4 nights Penthouse 104",
                    quantity=4,
                    unit_price=Decimal("240.00"),
                ),
                Charge(
                    booking_id=b_lis2.booking_id,
                    charge_kind_type_id=ChargeKind.MUD_SPA,
                    description="Thermal mud bath",
                    quantity=2,
                    unit_price=Decimal("65.00"),
                ),
                Charge(
                    booking_id=b_opo1.booking_id,
                    charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
                    description="3 nights Private OPO 101",
                    quantity=3,
                    unit_price=Decimal("110.00"),
                ),
                Charge(
                    booking_id=b_opo1.booking_id,
                    charge_kind_type_id=ChargeKind.CITY_TAX,
                    description="Porto city tax",
                    quantity=3,
                    unit_price=Decimal("3.00"),
                ),
            ]
        )

        p1 = await tx.insert(
            CardPayment(booking_id=b_lis1.booking_id, amount=Decimal("470.00"), card_last4="4242")
        )
        p2 = await tx.insert(
            BankTransfer(
                booking_id=b_lis2.booking_id,
                amount=Decimal("1090.00"),
                iban="PT50000201231234567890154",
            )
        )
        p3 = await tx.insert(
            VoucherPayment(
                booking_id=b_opo1.booking_id,
                amount=Decimal("339.00"),
                voucher_code="HERD-2026-OPO",
            )
        )

        await tx.one(
            pg.insert(CleaningTask)
            .values(
                CleaningTask(
                    room_id=rooms[2].room_id,
                    summary="Restock bamboo pillows",
                    extra_towels=4,
                    peanut_refill_kg=8,
                )
            )
            .returning(CleaningTask)
        )
        await tx.one(
            pg.insert(MaintenanceTask)
            .values(
                MaintenanceTask(
                    room_id=rooms[3].room_id,
                    summary="Inspect penthouse floor beams",
                    requires_welder=True,
                    parts_cost=Decimal("180.00"),
                )
            )
            .returning(MaintenanceTask)
        )

    return DormSeed(
        regions=(europe, iberia, portugal, spain),
        dormitories=tuple(dorms),
        rooms=tuple(rooms),
        guests=tuple(guests),
        bookings=tuple(bookings),
        charges=tuple(charges),
        payments=(p1, p2, p3),
    )
