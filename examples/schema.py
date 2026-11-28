import os
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from enum import IntEnum
from typing import Annotated
from uuid import UUID

import pgdorm as pg
from pgdorm import Col, Range

DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql://postgres:dorm@localhost:5432/postgres",
)

# Domain aliases — Annotated metadata picks the exact PostgreSQL type while keeping
# Python signatures idiomatic and ty/mypy-clean.
Money = Annotated[Decimal, pg.Numeric(precision=10, scale=2)]
Country = Annotated[str, pg.MaxLen(length=2)]
Code = Annotated[str, pg.MaxLen(length=8)]


class LowerEmail(pg.TypeDecorator[str, str]):
    """Normalize guest email addresses to lowercase before binding and on hydration."""

    impl = "text"

    def process_bind_param(self, value: str) -> str:
        return value.strip().lower()

    def process_result_value(self, value: str) -> str:
        return value.lower()


Email = Annotated[str, LowerEmail()]


# ── Lookup Enums & TypeTables ───────────────────────────────────────────────────────────────


class Species(IntEnum):
    SAVANNA = 1
    FOREST = 2
    PYGMY = 3
    MAMMOTH = 4


class RoomCategory(IntEnum):
    BUNK = 1
    POD = 2
    PRIVATE = 3
    PENTHOUSE = 4


class LoyaltyTier(IntEnum):
    CALF = 1
    SILVER = 2
    GOLD = 3
    MATRIARCH = 4


class BookingStatus(IntEnum):
    PENDING = 1
    CONFIRMED = 2
    CHECKED_IN = 3
    CHECKED_OUT = 4
    CANCELLED = 5


class BookingChannel(IntEnum):
    DIRECT = 1
    HERD_OTA = 2
    TRAVEL_DESK = 3


class ChargeKind(IntEnum):
    NIGHTLY_RATE = 1
    PEANUT_BAR = 2
    MUD_SPA = 3
    CITY_TAX = 4


class PaymentMethod(IntEnum):
    CARD = 1
    TRANSFER = 2
    VOUCHER = 3


class TaskKind(IntEnum):
    CLEANING = 1
    MAINTENANCE = 2


class SpeciesType(pg.TypeTable, enum=Species):
    species_type_id: Col[Species] = pg.pk()


class RoomCategoryType(pg.TypeTable, enum=RoomCategory):
    room_category_type_id: Col[RoomCategory] = pg.pk()


class LoyaltyTierType(pg.TypeTable, enum=LoyaltyTier):
    loyalty_tier_type_id: Col[LoyaltyTier] = pg.pk()


class BookingStatusType(pg.TypeTable, enum=BookingStatus):
    booking_status_type_id: Col[BookingStatus] = pg.pk()


class BookingChannelType(pg.TypeTable, enum=BookingChannel):
    booking_channel_type_id: Col[BookingChannel] = pg.pk()


class ChargeKindType(pg.TypeTable, enum=ChargeKind):
    charge_kind_type_id: Col[ChargeKind] = pg.pk()


class PaymentMethodType(pg.TypeTable, enum=PaymentMethod):
    payment_method_type_id: Col[PaymentMethod] = pg.pk()


class TaskKindType(pg.TypeTable, enum=TaskKind):
    task_kind_type_id: Col[TaskKind] = pg.pk()


# ── Act I — The Elephant Dormitory Core ─────────────────────────────────────────────────────


@dataclass(frozen=True, kw_only=True, slots=True)
class StayPreferences:
    reinforced_floor: bool = False
    extra_peanuts: bool = False
    mud_bath_access: bool = False
    pillow: str | None = None
    dietary: tuple[str, ...] = ()


class Region(pg.Table):
    region_id: Col[int] = pg.pk(default=pg.identity())
    code: Col[Code] = pg.col(unique=True)
    name: Col[str] = pg.col()
    parent_region_id: Col[int | None] = pg.col(default=None)

    __constraints__ = (
        pg.ForeignKey(
            local_refs=(parent_region_id,),
            ref_cols=(region_id,),
            on_delete="set_null",
        ),
    )


class Dormitory(pg.Table):
    dormitory_id: Col[int] = pg.pk(default=pg.identity())
    region_id: Col[int | None] = pg.fk(Region.region_id, default=None)
    code: Col[Code] = pg.col(unique=True)
    name: Col[str] = pg.col()
    city: Col[str] = pg.col()
    country: Col[Country] = pg.col()
    timezone: Col[str] = pg.col()
    check_in: Col[time] = pg.col(default=time(15, 0))
    check_out: Col[time] = pg.col(default=time(11, 0))
    city_tax: Col[Money] = pg.col(default=Decimal("2.50"))
    opened_on: Col[date] = pg.col()


class Room(pg.Table):
    room_id: Col[int] = pg.pk(default=pg.identity())
    dormitory_id: Col[int] = pg.fk(Dormitory.dormitory_id, on_delete="cascade")
    number: Col[Code] = pg.col()
    floor: Col[pg.Int2] = pg.col()
    category: Col[RoomCategory] = pg.fk(RoomCategoryType.room_category_type_id)
    max_weight_kg: Col[pg.Int4] = pg.col(default=6_000)
    max_guests: Col[pg.Int2] = pg.col()
    amenities: Col[list[str]] = pg.col(default_factory=list)
    out_of_service: Col[bool] = pg.col(default=False)

    __constraints__ = (
        pg.Unique(dormitory_id, number),
        pg.Check(expr_sql="max_guests BETWEEN 1 AND 8", name="room_max_guests"),
        pg.Check(expr_sql="max_weight_kg >= 500", name="room_min_load"),
        pg.Index(
            dormitory_id,
            category,
            name="idx_room_available_by_category",
            where="out_of_service IS FALSE",
        ),
    )


class Guest(pg.Table):
    guest_id: Col[int] = pg.pk(default=pg.identity())
    public_id: Col[UUID] = pg.col(default=pg.uuidv7(), unique=True)
    email: Col[Email] = pg.col(unique=True)
    first_name: Col[str] = pg.col()
    last_name: Col[str] = pg.col()
    full_name: Col[str] = pg.generated("first_name || ' ' || last_name", mode="virtual")
    species: Col[Species] = pg.fk(SpeciesType.species_type_id, default=Species.SAVANNA)
    phone: Col[str | None] = pg.col(default=None)
    country: Col[Country | None] = pg.col(default=None)
    birth_date: Col[date | None] = pg.col(default=None)
    loyalty_tier: Col[LoyaltyTier] = pg.fk(
        LoyaltyTierType.loyalty_tier_type_id,
        default=LoyaltyTier.CALF,
    )
    peanut_points: Col[int] = pg.col(default=0)
    preferences: Col[pg.Jsonb[StayPreferences]] = pg.col(default_factory=StayPreferences)
    marketing_opt_in: Col[bool] = pg.col(default=False)
    created_at: Col[datetime] = pg.col(default=pg.now(), server_managed=True)

    __constraints__ = (pg.Index(last_name, guest_id, name="idx_guest_directory"),)


# ── Act II — Bookings, Temporal Guards, Payments (STI) & Tasks (CTI) ───────────────────────


class Booking(pg.Table):
    booking_id: Col[int] = pg.pk(default=pg.identity())
    dormitory_id: Col[int] = pg.fk(Dormitory.dormitory_id, on_delete="cascade")
    primary_guest_id: Col[int] = pg.fk(Guest.guest_id)
    status: Col[BookingStatus] = pg.fk(
        BookingStatusType.booking_status_type_id,
        default=BookingStatus.CONFIRMED,
    )
    channel: Col[BookingChannel] = pg.fk(
        BookingChannelType.booking_channel_type_id,
        default=BookingChannel.DIRECT,
    )
    stay: Col[Range[date]] = pg.col()
    reference_code: Col[str] = pg.col(unique=True)
    created_at: Col[datetime] = pg.col(default=pg.now(), server_managed=True)


class BookingGuest(pg.Table):
    booking_guest_id: Col[int] = pg.pk(default=pg.identity())
    booking_id: Col[int] = pg.fk(Booking.booking_id, on_delete="cascade")
    guest_id: Col[int] = pg.fk(Guest.guest_id)

    __constraints__ = (pg.Unique(booking_id, guest_id),)


class Charge(pg.Table):
    charge_id: Col[int] = pg.pk(default=pg.identity())
    booking_id: Col[int] = pg.fk(Booking.booking_id, on_delete="cascade")
    kind: Col[ChargeKind] = pg.fk(ChargeKindType.charge_kind_type_id)
    description: Col[str] = pg.col()
    quantity: Col[pg.Int2] = pg.col(default=1)
    unit_price: Col[Money] = pg.col()
    amount: Col[Money] = pg.generated("quantity * unit_price", mode="stored")


class RoomAssignment(pg.Table):
    room_id: Col[int] = pg.fk(Room.room_id, on_delete="cascade")
    stay: Col[Range[date]] = pg.col()
    booking_id: Col[int] = pg.fk(Booking.booking_id, on_delete="cascade")

    __constraints__ = (pg.TemporalPrimaryKey(room_id, stay),)


class Rate(pg.Table):
    rate_id: Col[int] = pg.pk(default=pg.identity())
    dormitory_id: Col[int] = pg.fk(Dormitory.dormitory_id, on_delete="cascade")
    category: Col[RoomCategory] = pg.fk(RoomCategoryType.room_category_type_id)
    valid_during: Col[Range[date]] = pg.col()
    nightly_price: Col[Money] = pg.col()

    __constraints__ = (pg.TemporalUnique(dormitory_id, category, valid_during),)


class Payment(pg.Table):
    payment_id: Col[int] = pg.pk(default=pg.identity())
    payment_method_id: Col[PaymentMethod] = pg.discriminator(
        PaymentMethodType.payment_method_type_id
    )
    booking_id: Col[int] = pg.fk(Booking.booking_id, on_delete="cascade")
    amount: Col[Money] = pg.col()
    paid_at: Col[datetime] = pg.col(default=pg.now(), server_managed=True)


class CardPayment(Payment, variant=PaymentMethod.CARD):
    card_last4: Col[str] = pg.col()


class BankTransfer(Payment, variant=PaymentMethod.TRANSFER):
    iban: Col[str] = pg.col()


class VoucherPayment(Payment, variant=PaymentMethod.VOUCHER):
    voucher_code: Col[str] = pg.col()


class Task(pg.Table):
    task_id: Col[int] = pg.pk(default=pg.identity())
    task_kind_id: Col[TaskKind] = pg.discriminator(TaskKindType.task_kind_type_id)
    room_id: Col[int] = pg.fk(Room.room_id, on_delete="cascade")
    summary: Col[str] = pg.col()
    claimed_by: Col[str | None] = pg.col(default=None)
    done: Col[bool] = pg.col(default=False)


class CleaningTask(Task, joined=True, variant=TaskKind.CLEANING):
    extra_towels: Col[pg.Int2] = pg.col(default=2)
    peanut_refill_kg: Col[pg.Int2] = pg.col(default=5)


class MaintenanceTask(Task, joined=True, variant=TaskKind.MAINTENANCE):
    requires_welder: Col[bool] = pg.col(default=False)
    parts_cost: Col[Money] = pg.col(default=Decimal("0.00"))


# ── Act IV — Partitioned IoT Telemetry & Ephemeral Staging ─────────────────────────────────


class DoorEvent(pg.Table, partition_by=pg.PartitionBy.range("scanned_at")):
    door_event_id: Col[int] = pg.pk(default=pg.identity())
    scanned_at: Col[datetime] = pg.pk()
    dormitory_id: Col[int] = pg.fk(Dormitory.dormitory_id)
    room_number: Col[Code] = pg.col()
    badge_code: Col[str] = pg.col()
    species_code: Col[str] = pg.col()
    granted: Col[bool] = pg.col()
    weight_kg: Col[float] = pg.col()
    tariff_eur: Col[Money] = pg.col()
    tags: Col[list[str]] = pg.col(default_factory=list)


class BookingImport(pg.Table, name="stage_booking_import", temp=True, on_commit="drop"):
    reference_code: Col[str] = pg.col()
    guest_email: Col[str] = pg.col()
    stay_start: Col[date] = pg.col()
    stay_end: Col[date] = pg.col()


# ── Progressive Table Groups ───────────────────────────────────────────────────────────────

ACT1_TABLES: tuple[type[pg.Table], ...] = (
    SpeciesType,
    RoomCategoryType,
    LoyaltyTierType,
    Region,
    Dormitory,
    Room,
    Guest,
)

ACT2_TABLES: tuple[type[pg.Table], ...] = (
    *ACT1_TABLES,
    BookingStatusType,
    BookingChannelType,
    ChargeKindType,
    PaymentMethodType,
    TaskKindType,
    Booking,
    BookingGuest,
    Charge,
    RoomAssignment,
    Rate,
    Payment,
    Task,
    CleaningTask,
    MaintenanceTask,
)

ACT4_TABLES: tuple[type[pg.Table], ...] = (
    *ACT1_TABLES,
    DoorEvent,
)

ALL_TABLES: tuple[type[pg.Table], ...] = (
    *ACT2_TABLES,
    DoorEvent,
)
