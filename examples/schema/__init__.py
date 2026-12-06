# ruff: noqa: E402
import sys
from pathlib import Path

_EXAMPLES_DIR = str(Path(__file__).resolve().parent.parent)
if _EXAMPLES_DIR not in sys.path:
    sys.path.insert(0, _EXAMPLES_DIR)

import pgdorm as pg
from schema._types import (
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
    StayPreferences,
    TaskKind,
    TaskKindType,
)
from schema.core import Dormitory, Region
from schema.desk import (
    BankTransfer,
    Booking,
    BookingGuest,
    CardPayment,
    Charge,
    DormitoryHeadcount,
    DormitoryRevenue,
    Guest,
    GuestReview,
    GuestReviewArchive,
    Payment,
    Rate,
    RatePlan,
    RoomAssignment,
    StageGuestFeed,
    StayQuote,
    VoucherPayment,
    immutable_unaccent,
    nightly_price,
)
from schema.ops import (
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
from schema.security import (
    DoorEvent,
    DoorEventDefault,
    KeycardIssue,
    SecurityAlert,
    SecurityDeskLog,
    SecurityShift,
    closed_shift_guard,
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
    GuestReviewArchive,
)

OPS_TABLES: tuple[pg.AnyTable, ...] = (
    Room,
    Task,
    CleaningTask,
    MaintenanceTask,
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
    SecurityShift,
    SecurityAlert,
    KeycardIssue,
    GuestReview,
    GuestReviewArchive,
)

ALL_TABLES: tuple[pg.AnyTable, ...] = (
    *ACT2_TABLES,
    DoorEvent,
    SecurityShift,
    SecurityAlert,
    KeycardIssue,
    GuestReview,
    GuestReviewArchive,
)

TEMP_TABLES: tuple[type[pg.Table], ...] = (StageGuestFeed,)

# Ephemeral unlogged cache tables (created on demand, never in `ALL_TABLES`).
UNLOGGED_TABLES: tuple[type[pg.Table], ...] = (RoomAvailability,)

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
            SecurityShift,
            KeycardIssue,
            GuestReview,
            GuestReviewArchive,
        ),
    ),
)

__all__ = [
    "ACT1_TABLES",
    "ACT2_TABLES",
    "ACT4_TABLES",
    "ALL_TABLES",
    "CORE_TABLES",
    "DATABASE_URL",
    "DESK_TABLES",
    "INTERNSHIP_STEPS",
    "OPS_TABLES",
    "READ_ONLY_TABLES",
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
    "DormitoryHeadcount",
    "DormitoryRevenue",
    "Email",
    "FrontDeskNote",
    "Guest",
    "GuestReview",
    "GuestReviewArchive",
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
    "StayPreferences",
    "StayQuote",
    "Task",
    "TaskKind",
    "TaskKindType",
    "TrunkShower",
    "VoucherPayment",
    "closed_shift_guard",
    "immutable_unaccent",
    "nightly_price",
]
