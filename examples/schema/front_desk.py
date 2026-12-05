from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from examples.schema._types import (
    BookingChannel,
    BookingStatus,
    ChargeKind,
    Country,
    Email,
    FrontDeskTable,
    LoyaltyTier,
    Money,
    PaymentMethodType,
    RoomCategory,
    Species,
    StayPreferences,
)
from examples.schema.core import Dormitory
from examples.schema.housekeeping import Room

import pgdorm as pg
from pgdorm import Col, Range


@pg.function(
    schema="front_desk",
    volatility=pg.enums.Volatility.IMMUTABLE,
    parallel=pg.enums.Parallel.SAFE,
    strict=True,
    volatility_override="unaccent dictionary is pinned to public.unaccent",
)
def immutable_unaccent(value: pg.Arg[str]) -> str:
    return pg.func("public.unaccent", pg.lit("public.unaccent"), value, returns=str)  # ty: ignore[invalid-explicit-return]


class Guest(FrontDeskTable, comment="Registered elephant guests across all dormitories."):
    guest_id: Col[int] = pg.pk(default=pg.identity())
    public_id: Col[UUID] = pg.col(default=pg.uuidv7(), unique=True)
    email: Col[Email] = pg.col(
        unique=True, comment="Primary contact email for booking confirmations."
    )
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
        return (
            pg.Index(cls.last_name, cls.guest_id),
            pg.Index(
                immutable_unaccent(cls.last_name),
                using=pg.enums.IndexMethod.GIN,
                opclass="gin_trgm_ops",
            ),
        )


class Booking(FrontDeskTable):
    booking_id: Col[int] = pg.pk(default=pg.identity())
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    primary_guest_id: Col[int] = pg.fk(Guest, on_delete=pg.enums.OnDelete.RESTRICT)
    booking_status_type_id: Col[BookingStatus] = pg.col(default=BookingStatus.CONFIRMED)
    booking_channel_type_id: Col[BookingChannel] = pg.col(default=BookingChannel.DIRECT)
    stay: Col[Range[date]]
    reference_code: Col[str] = pg.col(unique=True)
    created_at: Col[datetime] = pg.created_at()
    updated_at: Col[datetime] = pg.updated_at()

    @classmethod
    def __triggers__(cls) -> tuple[pg.Trigger, ...]:
        return (
            pg.triggers.immutable_columns(cls.reference_code, cls.created_at),
            pg.triggers.stamp(
                cls.updated_at,
                on=(pg.enums.TriggerEvent.INSERT, pg.enums.TriggerEvent.UPDATE),
            ),
        )


class BookingGuest(FrontDeskTable):
    booking_guest_id: Col[int] = pg.pk(default=pg.identity())
    booking_id: Col[int] = pg.fk(Booking, on_delete=pg.enums.OnDelete.CASCADE)
    guest_id: Col[int] = pg.fk(Guest, on_delete=pg.enums.OnDelete.RESTRICT)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Unique(cls.booking_id, cls.guest_id),)


class Charge(FrontDeskTable):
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


class RoomAssignment(FrontDeskTable):
    room_id: Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.CASCADE)
    stay: Col[Range[date]]
    booking_id: Col[int] = pg.fk(Booking, on_delete=pg.enums.OnDelete.CASCADE)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.TemporalPrimaryKey(cls.room_id, cls.stay),)


class Rate(FrontDeskTable):
    rate_id: Col[int] = pg.pk(default=pg.identity())
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    room_category_type_id: Col[RoomCategory]
    valid_during: Col[Range[date]]
    nightly_price: Col[Money]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.TemporalUnique(cls.dormitory_id, cls.room_category_type_id, cls.valid_during),)


@pg.function(
    schema="front_desk",
    volatility=pg.enums.Volatility.STABLE,
    parallel=pg.enums.Parallel.SAFE,
)
def nightly_price(dorm_id: pg.Arg[int], stay_date: pg.Arg[date]) -> Decimal | None:
    return pg.scalar(  # ty: ignore[invalid-explicit-return]
        pg.select(Rate)
        .columns(Rate.nightly_price)
        .where(pg.and_(Rate.dormitory_id == dorm_id, Rate.valid_during.contains(stay_date)))
        .limit(1)
    )


class RatePlan(FrontDeskTable):
    """A dormitory's own named price plan; `(dormitory_id, rate_plan_id)` keys tenant-safe refs."""

    rate_plan_id: Col[int] = pg.pk(default=pg.identity())
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    name: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Unique(cls.dormitory_id, cls.rate_plan_id),)


class StayQuote(FrontDeskTable):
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


class Payment(FrontDeskTable):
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


class GuestReview(FrontDeskTable):
    guest_review_id: Col[int] = pg.pk(default=pg.identity())
    guest_id: Col[int] = pg.fk(Guest, on_delete=pg.enums.OnDelete.CASCADE)
    title: Col[str]
    body: Col[str]
    score: Col[Decimal]
    featured: Col[bool] = pg.col(default=False)
    meta: Col[pg.Jsonb[dict[str, object]]] = pg.col(default_factory=dict)
    created_at: Col[datetime] = pg.created_at()


class GuestReviewArchive(FrontDeskTable):
    guest_review_archive_id: Col[int] = pg.pk(default=pg.identity())
    guest_id: Col[int] = pg.fk(Guest, on_delete=pg.enums.OnDelete.CASCADE)
    title: Col[str]
    score: Col[Decimal]
    archived_at: Col[datetime] = pg.col(default=pg.now(), server_managed=True)

    @classmethod
    def __triggers__(cls) -> tuple[pg.Trigger, ...]:
        return (
            pg.triggers.forbid(
                pg.enums.TriggerEvent.UPDATE,
                pg.enums.TriggerEvent.DELETE,
                message="GuestReviewArchive is append-only",
            ),
        )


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


class DormitoryHeadcount(
    pg.View,
    schema="front_desk",
    comment="Active booking headcount per dormitory.",
):
    dormitory_id: Col[int]
    booking_count: Col[int]

    @classmethod
    def __query__(cls) -> pg.Select[object]:
        return (
            pg.select(Booking)
            .columns(
                Booking.dormitory_id,
                pg.count(Booking.booking_id).alias("booking_count"),
            )
            .group_by(Booking.dormitory_id)
        )


class DormitoryRevenue(
    pg.MaterializedView,
    schema="front_desk",
    comment="Materialized payment revenue rollup per dormitory.",
):
    dormitory_id: Col[int]
    payment_count: Col[int]
    total_revenue: Col[Money]

    @classmethod
    def __query__(cls) -> pg.Select[object]:
        return (
            pg.select(Booking)
            .join(Payment, via=Payment.booking_id)
            .columns(
                Booking.dormitory_id,
                pg.count(Payment.payment_id).alias("payment_count"),
                pg.sum(Payment.amount).alias("total_revenue"),
            )
            .group_by(Booking.dormitory_id)
        )

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Index(cls.dormitory_id, unique=True),)
