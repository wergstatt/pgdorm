import sys
from pathlib import Path

import pgdorm as pg

_EXAMPLES_DIR = str(Path(__file__).resolve().parent.parent)
if _EXAMPLES_DIR not in sys.path:
    sys.path.insert(0, _EXAMPLES_DIR)

from schema._types import (  # noqa: E402 — examples/ added to sys.path above
    DATABASE_URL,
    BookingChannel,
    BookingChannelType,
    BookingStatus,
    BookingStatusType,
    ChargeKind,
    ChargeKindType,
    Code,
    CoreTable,
    Country,
    DeskTable,
    Email,
    LowerEmail,
    LoyaltyTier,
    LoyaltyTierType,
    Money,
    OpsTable,
    PaymentMethod,
    PaymentMethodType,
    RoomCategory,
    RoomCategoryType,
    SecurityTable,
    Species,
    SpeciesType,
    TaskKind,
    TaskKindType,
)
from schema.core import Dormitory, Region  # noqa: E402 — examples/ added to sys.path above
from schema.desk import (  # noqa: E402 — examples/ added to sys.path above
    BankTransfer,
    Booking,
    BookingGuest,
    CardPayment,
    Charge,
    Guest,
    GuestReview,
    GuestReviewArchive,
    GuestReviewTag,
    Payment,
    Rate,
    RatePlan,
    RoomAssignment,
    StageGuestFeed,
    StayQuote,
    VoucherPayment,
)
from schema.ops import (  # noqa: E402 — examples/ added to sys.path above
    Bath,
    CleaningTask,
    FrontDeskNote,
    MaintenanceTask,
    MudBath,
    Room,
    RoomAvailability,
    RoomFixture,
    Task,
    TrunkShower,
)
from schema.security import (  # noqa: E402 — examples/ added to sys.path above
    DoorEvent,
    DoorEventDefault,
    KeycardIssue,
    SecurityAlert,
    SecurityDeskLog,
    SecurityShift,
)

# ── Per-Schema Table Slices ────────────────────────────────────────────────────────────────

CORE_TABLES: tuple[pg.AnyTable, ...] = (
    SpeciesType,
    RoomCategoryType,
    LoyaltyTierType,
    BookingStatusType,
    BookingChannelType,
    ChargeKindType,
    PaymentMethodType,
    TaskKindType,
    Region,
    Dormitory,
)

DESK_TABLES: tuple[pg.AnyTable, ...] = (
    Guest,
    Booking,
    BookingGuest,
    Charge,
    RoomAssignment,
    Rate,
    RatePlan,
    StayQuote,
    Payment,
    GuestReview,
    GuestReviewTag,
    GuestReviewArchive,
)

OPS_TABLES: tuple[pg.AnyTable, ...] = (
    Room,
    Task,
    FrontDeskNote,
    RoomFixture,
    Bath,
    MudBath,
    TrunkShower,
)

SECURITY_TABLES: tuple[pg.AnyTable, ...] = (
    DoorEvent,
    SecurityShift,
    SecurityAlert,
    KeycardIssue,
)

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
    SecurityShift,
    SecurityAlert,
    KeycardIssue,
    GuestReview,
    GuestReviewTag,
    GuestReviewArchive,
)

ALL_TABLES: tuple[pg.AnyTable, ...] = (
    *ACT2_TABLES,
    DoorEvent,
    SecurityShift,
    SecurityAlert,
    KeycardIssue,
    GuestReview,
    GuestReviewTag,
    GuestReviewArchive,
)

CORE_REGISTRY = pg.Registry(*CORE_TABLES)
DESK_REGISTRY = pg.Registry(*DESK_TABLES)
OPS_REGISTRY = pg.Registry(*OPS_TABLES)
SECURITY_REGISTRY = pg.Registry(*SECURITY_TABLES)
SCHEMA = pg.Registry(CORE_REGISTRY, DESK_REGISTRY, OPS_REGISTRY, SECURITY_REGISTRY)

TEMP_TABLES: tuple[type[pg.Table], ...] = (StageGuestFeed,)

# Ephemeral unlogged cache tables (created on demand, never in `ALL_TABLES`).
UNLOGGED_TABLES: tuple[type[pg.Table], ...] = (RoomAvailability,)

# Read-only models over relations PostgreSQL creates for us (never in `create_all`).
READ_ONLY_TABLES: tuple[type[pg.Table], ...] = (DoorEventDefault,)

# ── The Internship: the Dormitory schema grown one migration at a time ─────────────────────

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
            FrontDeskNote,
            RoomFixture,
            Bath,
            MudBath,
            TrunkShower,
            DoorEvent,
            SecurityAlert,
            SecurityShift,
            KeycardIssue,
            GuestReview,
            GuestReviewTag,
            GuestReviewArchive,
        ),
    ),
)

__all__ = [
    "ACT1_TABLES",
    "ACT2_TABLES",
    "ACT4_TABLES",
    "ALL_TABLES",
    "CORE_REGISTRY",
    "CORE_TABLES",
    "DATABASE_URL",
    "DESK_REGISTRY",
    "DESK_TABLES",
    "INTERNSHIP_STEPS",
    "OPS_REGISTRY",
    "OPS_TABLES",
    "READ_ONLY_TABLES",
    "SCHEMA",
    "SECURITY_REGISTRY",
    "SECURITY_TABLES",
    "TEMP_TABLES",
    "UNLOGGED_TABLES",
    "BankTransfer",
    "Bath",
    "Booking",
    "BookingChannel",
    "BookingChannelType",
    "BookingGuest",
    "BookingStatus",
    "BookingStatusType",
    "CardPayment",
    "Charge",
    "ChargeKind",
    "ChargeKindType",
    "CleaningTask",
    "Code",
    "CoreTable",
    "Country",
    "DeskTable",
    "DoorEvent",
    "DoorEventDefault",
    "Dormitory",
    "Email",
    "FrontDeskNote",
    "Guest",
    "GuestReview",
    "GuestReviewArchive",
    "GuestReviewTag",
    "KeycardIssue",
    "LowerEmail",
    "LoyaltyTier",
    "LoyaltyTierType",
    "MaintenanceTask",
    "Money",
    "MudBath",
    "OpsTable",
    "Payment",
    "PaymentMethod",
    "PaymentMethodType",
    "Rate",
    "RatePlan",
    "Region",
    "Room",
    "RoomAssignment",
    "RoomAvailability",
    "RoomCategory",
    "RoomCategoryType",
    "RoomFixture",
    "SecurityAlert",
    "SecurityDeskLog",
    "SecurityShift",
    "SecurityTable",
    "Species",
    "SpeciesType",
    "StageGuestFeed",
    "StayQuote",
    "Task",
    "TaskKind",
    "TaskKindType",
    "TrunkShower",
    "VoucherPayment",
]
