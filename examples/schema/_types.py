import os
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated

import pgdorm as pg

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


@dataclass(frozen=True, kw_only=True, slots=True)
class StayPreferences:
    reinforced_floor: bool = False
    extra_peanuts: bool = False
    mud_bath_access: bool = False
    pillow: str | None = None
    dietary: tuple[str, ...] = ()


# ── Abstract Schema Bases ──────────────────────────────────────────────────────────────────


class CoreTable(pg.Table, abstract=True, schema="core"):
    pass


class FrontDeskTable(pg.Table, abstract=True, schema="front_desk"):
    pass


class HousekeepingTable(pg.Table, abstract=True, schema="housekeeping"):
    pass


class SecurityTable(pg.Table, abstract=True, schema="security"):
    pass


# ── Lookup TypeTables ───────────────────────────────────────────────────────────────────────


class SpeciesType(pg.TypeTable, schema="core"):
    SAVANNA = 1
    FOREST = 2
    PYGMY = 3
    MAMMOTH = 4


class RoomCategoryType(pg.TypeTable, schema="core"):
    BUNK = 1
    POD = 2
    PRIVATE = 3
    PENTHOUSE = 4


class LoyaltyTierType(pg.TypeTable, schema="core"):
    CALF = 1
    SILVER = 2
    GOLD = 3
    MATRIARCH = 4


class BookingStatusType(pg.TypeTable, schema="core"):
    PENDING = 1
    CONFIRMED = 2
    CHECKED_IN = 3
    CHECKED_OUT = 4
    CANCELLED = 5


class BookingChannelType(pg.TypeTable, schema="core"):
    DIRECT = 1
    HERD_OTA = 2
    TRAVEL_DESK = 3


class ChargeKindType(pg.TypeTable, schema="core"):
    NIGHTLY_RATE = 1
    PEANUT_BAR = 2
    MUD_SPA = 3
    CITY_TAX = 4


class PaymentMethodType(pg.TypeTable, schema="core"):
    CARD = 1
    TRANSFER = 2
    VOUCHER = 3


class TaskKindType(pg.TypeTable, schema="core"):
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
