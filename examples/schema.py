import os
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from typing import Annotated
from uuid import UUID

import pgdorm as pg
from pgdorm import Col, Range

DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql://postgres:dorm@localhost:5432/postgres",
)

# Domain aliases — Annotated metadata picks the exact PostgreSQL type while keeping
# Python signatures idiomatic and type-checker clean.
Money = Annotated[Decimal, pg.Numeric(10, 2)]
Country = Annotated[str, pg.MaxLen(2)]
Code = Annotated[str, pg.MaxLen(8)]


class LowerEmail(pg.TypeDecorator[str, str]):
    """Normalize guest email addresses to lowercase before binding and on hydration."""

    impl = "text"

    def process_bind_param(self, value: str) -> str:
        return value.strip().lower()

    def process_result_value(self, value: str) -> str:
        return value.lower()


Email = Annotated[str, LowerEmail()]


# ── Lookup TypeTables ───────────────────────────────────────────────────────────────────────


class SpeciesType(pg.TypeTable):
    SAVANNA = 1
    FOREST = 2
    PYGMY = 3
    MAMMOTH = 4


class RoomCategoryType(pg.TypeTable):
    BUNK = 1
    POD = 2
    PRIVATE = 3
    PENTHOUSE = 4


class LoyaltyTierType(pg.TypeTable):
    CALF = 1
    SILVER = 2
    GOLD = 3
    MATRIARCH = 4


class BookingStatusType(pg.TypeTable):
    PENDING = 1
    CONFIRMED = 2
    CHECKED_IN = 3
    CHECKED_OUT = 4
    CANCELLED = 5


class BookingChannelType(pg.TypeTable):
    DIRECT = 1
    HERD_OTA = 2
    TRAVEL_DESK = 3


class ChargeKindType(pg.TypeTable):
    NIGHTLY_RATE = 1
    PEANUT_BAR = 2
    MUD_SPA = 3
    CITY_TAX = 4


class PaymentMethodType(pg.TypeTable):
    CARD = 1
    TRANSFER = 2
    VOUCHER = 3


class TaskKindType(pg.TypeTable):
    CLEANING = 1
    MAINTENANCE = 2


Species = SpeciesType
RoomCategory = RoomCategoryType
LoyaltyTier = LoyaltyTierType
BookingStatus = BookingStatusType
BookingChannel = BookingChannelType
ChargeKind = ChargeKindType
PaymentMethod = PaymentMethodType
TaskKind = TaskKindType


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
    name: Col[str]
    parent_region_id: Col[int | None] = pg.col(default=None)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.ForeignKey(
                local_refs=(cls.parent_region_id,),
                ref_cols=(cls.region_id,),
                on_delete=pg.enums.OnDelete.SET_NULL,
                deferrable=True,
                initially_deferred=True,
            ),
        )


class Dormitory(pg.Table):
    dormitory_id: Col[int] = pg.pk(default=pg.identity())
    region_id: Col[int | None] = pg.fk(Region, on_delete=pg.enums.OnDelete.SET_NULL, default=None)
    code: Col[Code] = pg.col(unique=True)
    name: Col[str]
    city: Col[str]
    country: Col[Country]
    timezone: Col[str]
    check_in: Col[time] = pg.col(default=time(15, 0))
    check_out: Col[time] = pg.col(default=time(11, 0))
    city_tax: Col[Money] = pg.col(default=Decimal("2.50"))
    opened_on: Col[date]


class Room(pg.Table):
    room_id: Col[int] = pg.pk(default=pg.identity())
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    number: Col[Code]
    floor: Col[pg.Int2]
    room_category_type_id: Col[RoomCategory]
    max_weight_kg: Col[pg.Int4] = pg.col(default=6_000)
    max_guests: Col[pg.Int2]
    amenities: Col[list[str]] = pg.col(default_factory=list)
    out_of_service: Col[bool] = pg.col(default=False)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Check(cls.max_weight_kg >= 500),
            pg.Check(cls.max_guests.between(1, 8)),
            pg.Unique(cls.dormitory_id, cls.number),
            pg.Index(
                cls.dormitory_id, cls.room_category_type_id, where=cls.out_of_service.is_false()
            ),
        )


class Guest(pg.Table):
    guest_id: Col[int] = pg.pk(default=pg.identity())
    public_id: Col[UUID] = pg.col(default=pg.uuidv7(), unique=True)
    email: Col[Email] = pg.col(unique=True)
    first_name: Col[str]
    last_name: Col[str]
    full_name: Col[str] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
    species_type_id: Col[Species] = pg.col(default=Species.SAVANNA)
    phone: Col[str | None] = pg.col(default=None)
    country: Col[Country | None] = pg.col(default=None)
    birth_date: Col[date | None] = pg.col(default=None)
    loyalty_tier_type_id: Col[LoyaltyTier] = pg.col(default=LoyaltyTier.CALF)
    peanut_points: Col[int] = pg.col(default=0)
    preferences: Col[pg.Jsonb[StayPreferences]] = pg.col(default_factory=StayPreferences)
    marketing_opt_in: Col[bool] = pg.col(default=False)
    created_at: Col[datetime] = pg.created_at()

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.full_name, cls.first_name.concat(" ").concat(cls.last_name)),)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Index(cls.last_name, cls.guest_id),)


# ── Act II — Bookings, Temporal Guards, Payments (STI) & Tasks (CTI) ───────────────────────


class Booking(pg.Table):
    booking_id: Col[int] = pg.pk(default=pg.identity())
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    primary_guest_id: Col[int] = pg.fk(Guest, on_delete=pg.enums.OnDelete.RESTRICT)
    booking_status_type_id: Col[BookingStatus] = pg.col(default=BookingStatus.CONFIRMED)
    booking_channel_type_id: Col[BookingChannel] = pg.col(default=BookingChannel.DIRECT)
    stay: Col[Range[date]]
    reference_code: Col[str] = pg.col(unique=True)
    created_at: Col[datetime] = pg.created_at()
    updated_at: Col[datetime] = pg.updated_at()


class BookingGuest(pg.Table):
    booking_guest_id: Col[int] = pg.pk(default=pg.identity())
    booking_id: Col[int] = pg.fk(Booking, on_delete=pg.enums.OnDelete.CASCADE)
    guest_id: Col[int] = pg.fk(Guest, on_delete=pg.enums.OnDelete.RESTRICT)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Unique(cls.booking_id, cls.guest_id),)


class Charge(pg.Table):
    charge_id: Col[int] = pg.pk(default=pg.identity())
    booking_id: Col[int] = pg.fk(Booking, on_delete=pg.enums.OnDelete.CASCADE)
    charge_kind_type_id: Col[ChargeKind]
    description: Col[str]
    quantity: Col[pg.Int2] = pg.col(default=1)
    unit_price: Col[Money]
    amount: Col[Money] = pg.generated(mode=pg.enums.GeneratedMode.STORED)

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.amount, cls.quantity * cls.unit_price),)


class RoomAssignment(pg.Table):
    room_id: Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.CASCADE)
    stay: Col[Range[date]]
    booking_id: Col[int] = pg.fk(Booking, on_delete=pg.enums.OnDelete.CASCADE)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.TemporalPrimaryKey(cls.room_id, cls.stay),)


class Rate(pg.Table):
    rate_id: Col[int] = pg.pk(default=pg.identity())
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    room_category_type_id: Col[RoomCategory]
    valid_during: Col[Range[date]]
    nightly_price: Col[Money]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.TemporalUnique(cls.dormitory_id, cls.room_category_type_id, cls.valid_during),)


class RatePlan(pg.Table):
    """A dormitory's own named price plan; `(dormitory_id, rate_plan_id)` keys tenant-safe refs."""

    rate_plan_id: Col[int] = pg.pk(default=pg.identity())
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    name: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Unique(cls.dormitory_id, cls.rate_plan_id),)


class StayQuote(pg.Table):
    """A price quoted to a guest; it can only cite its own dormitory's plans.

    Retiring a plan clears just `rate_plan_id` (`ON DELETE SET NULL (rate_plan_id)`), so the quote
    keeps its NOT NULL `dormitory_id` and never leaks across tenants.
    """

    stay_quote_id: Col[int] = pg.pk(default=pg.identity())
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    guest_id: Col[int] = pg.fk(Guest, on_delete=pg.enums.OnDelete.CASCADE)
    rate_plan_id: Col[int | None] = pg.col(default=None)
    nightly_price: Col[Money]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.ForeignKey(
                local_refs=(cls.dormitory_id, cls.rate_plan_id),
                ref_cols=(RatePlan.dormitory_id, RatePlan.rate_plan_id),
                on_delete=pg.SetNull(cls.rate_plan_id),
            ),
        )


class Payment(pg.Table):
    payment_id: Col[int] = pg.pk(default=pg.identity())
    payment_method_type_id: Col[PaymentMethodType] = pg.discriminator(PaymentMethodType)
    booking_id: Col[int] = pg.fk(Booking, on_delete=pg.enums.OnDelete.CASCADE)
    amount: Col[Money]
    paid_at: Col[datetime] = pg.col(default=pg.now(), server_managed=True)


class CardPayment(Payment, variant=PaymentMethodType.CARD):
    card_last4: Col[str]


class BankTransfer(Payment, variant=PaymentMethodType.TRANSFER):
    iban: Col[str]


class VoucherPayment(Payment, variant=PaymentMethodType.VOUCHER):
    voucher_code: Col[str]


class Task(pg.Table):
    task_id: Col[int] = pg.pk(default=pg.identity())
    task_kind_type_id: Col[TaskKindType] = pg.discriminator(TaskKindType)
    room_id: Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.CASCADE)
    summary: Col[str]
    claimed_by: Col[str | None] = pg.col(default=None)
    done: Col[bool] = pg.col(default=False)


class CleaningTask(Task, joined=True, variant=TaskKindType.CLEANING):
    extra_towels: Col[pg.Int2] = pg.col(default=2)
    peanut_refill_kg: Col[pg.Int2] = pg.col(default=5)


class MaintenanceTask(Task, joined=True, variant=TaskKindType.MAINTENANCE):
    requires_welder: Col[bool] = pg.col(default=False)
    parts_cost: Col[Money] = pg.col(default=Decimal("0.00"))


class FrontDeskNote(pg.Table, optimistic_lock=True):
    front_desk_note_id: Col[int] = pg.pk(default=pg.identity())
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    room_id: Col[int | None] = pg.fk(Room, on_delete=pg.enums.OnDelete.SET_NULL, default=None)
    message: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Index(cls.dormitory_id, cls.room_id),)


class RoomFixture(pg.Table):
    """Open class-table inheritance: one fixture may play several roles (bath and shower)."""

    room_fixture_id: Col[int] = pg.pk(default=pg.identity())
    room_id: Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.CASCADE)
    installed_on: Col[date]


class Bath(RoomFixture, joined=True):
    capacity_liters: Col[pg.Int4]


class MudBath(Bath, joined=True):
    mud_temp_c: Col[pg.Int2]


class TrunkShower(RoomFixture, joined=True):
    nozzle_count: Col[pg.Int2]


# ── Act IV — Partitioned IoT Telemetry, Reviews & Ephemeral Staging ────────────────────────


class DoorEvent(pg.Table):
    door_event_id: Col[int] = pg.pk(default=pg.identity())
    scanned_at: Col[datetime] = pg.pk()
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.RESTRICT)
    room_id: Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.RESTRICT)
    badge_code: Col[str]
    species_type_id: Col[Species]
    granted: Col[bool]
    weight_kg: Col[float]
    tariff_eur: Col[Money]
    tags: Col[list[str]] = pg.col(default_factory=list)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.PartitionBy.range(cls.scanned_at),)


class SecurityDeskLog(pg.Table, abstract=True):
    """Columns every security-desk table shares (an abstract mixin, never a table itself)."""

    logged_by: Col[str]
    shift_code: Col[Code]


class SecurityAlert(SecurityDeskLog):
    security_alert_id: Col[int] = pg.pk(default=pg.identity())
    wing: Col[Code] = pg.pk()
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    message: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.PartitionBy.list(cls.wing),)


class KeycardIssue(SecurityDeskLog):
    keycard_issue_id: Col[int] = pg.pk(default=pg.identity())
    guest_id: Col[int] = pg.pk()
    badge_code: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.PartitionBy.hash(cls.guest_id),
            pg.ForeignKey(
                local_refs=(cls.guest_id,),
                ref_cols=(Guest.guest_id,),
                on_delete=pg.enums.OnDelete.CASCADE,
            ),
        )


class DoorEventDefault(pg.Table, read_only=True):
    """The night auditor's read-only view of DoorEvent's catch-all partition (late scans)."""

    door_event_id: Col[int]
    scanned_at: Col[datetime]
    room_id: Col[int]
    badge_code: Col[str]


class GuestReview(pg.Table):
    guest_review_id: Col[int] = pg.pk(default=pg.identity())
    guest_id: Col[int] = pg.fk(Guest, on_delete=pg.enums.OnDelete.CASCADE)
    title: Col[str]
    body: Col[str]
    score: Col[Decimal]
    featured: Col[bool] = pg.col(default=False)
    meta: Col[pg.Jsonb[dict[str, object]]] = pg.col(default_factory=dict)
    created_at: Col[datetime] = pg.created_at()


class GuestReviewArchive(pg.Table):
    guest_review_archive_id: Col[int] = pg.pk(default=pg.identity())
    guest_id: Col[int] = pg.fk(Guest, on_delete=pg.enums.OnDelete.CASCADE)
    title: Col[str]
    score: Col[Decimal]
    archived_at: Col[datetime] = pg.col(default=pg.now(), server_managed=True)


class StageGuestFeed(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DROP):
    email: Col[str]
    first_name: Col[str]
    last_name: Col[str]
    species_type_id: Col[Species]
    country: Col[str | None] = pg.col(default=None)
    loyalty_tier_type_id: Col[LoyaltyTier] = pg.col(default=LoyaltyTier.CALF)
    peanut_points: Col[int] = pg.col(default=0)
    preferences: Col[pg.Jsonb[StayPreferences]] = pg.col(default_factory=StayPreferences)
    marketing_opt_in: Col[bool] = pg.col(default=False)


# ── Progressive Table Groups ───────────────────────────────────────────────────────────────

ACT1_TABLES: tuple[pg.AnyTable, ...] = (
    SpeciesType,
    RoomCategoryType,
    LoyaltyTierType,
    Region,
    Dormitory,
    Room,
    Guest,
)

ACT2_TABLES: tuple[pg.AnyTable, ...] = (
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
    FrontDeskNote,
    RatePlan,
    StayQuote,
    RoomFixture,
    Bath,
    MudBath,
    TrunkShower,
)

ACT4_TABLES: tuple[pg.AnyTable, ...] = (
    *ACT1_TABLES,
    FrontDeskNote,
    DoorEvent,
    SecurityAlert,
    KeycardIssue,
    GuestReview,
    GuestReviewArchive,
)

ALL_TABLES: tuple[pg.AnyTable, ...] = (
    *ACT2_TABLES,
    DoorEvent,
    SecurityAlert,
    KeycardIssue,
    GuestReview,
    GuestReviewArchive,
)

TEMP_TABLES: tuple[type[pg.Table], ...] = (StageGuestFeed,)

# Read-only models over relations PostgreSQL creates for us (never in `create_all`).
READ_ONLY_TABLES: tuple[type[pg.Table], ...] = (DoorEventDefault,)

# ── The Internship: the Dormitory schema grown one migration at a time ─────────────────────
# Each step adds tables on top of everything before it (dependencies first), so the
# Renovations tutorial can sync, inspect and draw the schema exactly as it grows.

INTERNSHIP_STEPS: tuple[tuple[str, tuple[pg.AnyTable, ...]], ...] = (
    ("first_table", (Region,)),
    ("lookups", (SpeciesType, RoomCategoryType, LoyaltyTierType)),
    ("buildings", (Dormitory, Room)),
    ("guests", (Guest,)),
    (
        "bookings",
        (
            BookingStatusType,
            BookingChannelType,
            Booking,
            BookingGuest,
            RoomAssignment,
            Rate,
            RatePlan,
            StayQuote,
        ),
    ),
    ("money", (ChargeKindType, PaymentMethodType, Charge, Payment)),
    (
        "operations",
        (
            TaskKindType,
            Task,
            CleaningTask,
            MaintenanceTask,
            FrontDeskNote,
            RoomFixture,
            Bath,
            MudBath,
            TrunkShower,
            DoorEvent,
            SecurityAlert,
            KeycardIssue,
            GuestReview,
            GuestReviewArchive,
        ),
    ),
)
