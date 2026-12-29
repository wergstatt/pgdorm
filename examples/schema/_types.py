import os
from decimal import Decimal
from typing import Annotated

import pgdorm as pgd

DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql://postgres:dorm@localhost:5432/postgres",
)

# Domain aliases — Annotated metadata picks the exact PostgreSQL type while keeping
# Python signatures idiomatic and type-checker clean.
Money = Annotated[Decimal, pgd.types.Numeric(10, 2)]
Country = Annotated[str, pgd.types.MaxLen(2)]
Code = Annotated[str, pgd.types.MaxLen(8)]


class LowerEmail(pgd.types.TypeDecorator[str, str]):
    """Normalize guest email addresses to lowercase before binding and on hydration."""

    impl = "text"

    def process_bind_param(self, value: str) -> str:
        return value.strip().lower()

    def process_result_value(self, value: str) -> str:
        return value.lower()


Email = Annotated[str, LowerEmail()]


# ── Abstract Schema Bases ──────────────────────────────────────────────────────────────────


class CoreTable(pgd.Table, abstract=True, schema="core"):
    pass


class DeskTable(pgd.Table, abstract=True, schema="desk"):
    pass


class OpsTable(pgd.Table, abstract=True, schema="ops"):
    pass


class SecurityTable(pgd.Table, abstract=True, schema="security"):
    pass


# ── Lookup TypeTables ───────────────────────────────────────────────────────────────────────


class SpeciesType(pgd.TypeTable, schema="core"):
    SAVANNA = 1
    FOREST = 2
    PYGMY = 3
    MAMMOTH = 4


class RoomCategoryType(pgd.TypeTable, schema="core"):
    BUNK = 1
    POD = 2
    PRIVATE = 3
    PENTHOUSE = 4


class LoyaltyTierType(pgd.TypeTable, schema="core"):
    CALF = 1
    SILVER = 2
    GOLD = 3
    MATRIARCH = 4


class BookingStatusType(pgd.TypeTable, schema="core"):
    PENDING = 1
    CONFIRMED = 2
    CHECKED_IN = 3
    CHECKED_OUT = 4
    CANCELLED = 5


class BookingChannelType(pgd.TypeTable, schema="core"):
    DIRECT = 1
    HERD_OTA = 2
    TRAVEL_DESK = 3


class ChargeKindType(pgd.TypeTable, schema="core"):
    NIGHTLY_RATE = 1
    PEANUT_BAR = 2
    MUD_SPA = 3
    CITY_TAX = 4


class PaymentMethodType(pgd.TypeTable, schema="core"):
    CARD = 1
    TRANSFER = 2
    VOUCHER = 3


class TaskKindType(pgd.TypeTable, schema="core"):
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
