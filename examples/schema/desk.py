from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

import pgdorm as pg
from pgdorm import Col
from pgdorm.model import FkOptions, Range
from schema._types import (
    BookingChannel,
    BookingStatus,
    ChargeKind,
    Country,
    DeskTable,
    Email,
    LoyaltyTier,
    Money,
    PaymentMethodType,
    RoomCategory,
    Species,
)
from schema.core import Dormitory
from schema.ops import Room


class Guest(DeskTable, comment="Registered elephant guests across all dormitories."):
    guest_id: Col[int] = pg.pk()
    public_id: Col[UUID] = pg.public_id()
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
    reinforced_floor: Col[bool] = pg.col(default=False)
    extra_peanuts: Col[bool] = pg.col(default=False)
    mud_bath_access: Col[bool] = pg.col(default=False)
    pillow: Col[str | None] = pg.col(default=None)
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
                pg.Index.col(pg.func("lower", cls.last_name), opclass="gin_trgm_ops"),
                using=pg.enums.IndexMethod.GIN,
            ),
        )


class Booking(DeskTable):
    booking_id: Col[int] = pg.pk()
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    primary_guest_id: Col[int] = pg.fk(Guest, on_delete=pg.enums.OnDelete.RESTRICT)
    booking_status_type_id: Col[BookingStatus] = pg.col(default=BookingStatus.CONFIRMED)
    booking_channel_type_id: Col[BookingChannel] = pg.col(default=BookingChannel.DIRECT)
    stay: Col[Range[date]]
    reference_code: Col[str] = pg.col(unique=True)
    created_at: Col[datetime] = pg.created_at()
    updated_at: Col[datetime] = pg.updated_at()


class BookingGuest(DeskTable):
    booking_guest_id: Col[int] = pg.pk()
    booking_id: Col[int] = pg.fk(Booking, on_delete=pg.enums.OnDelete.CASCADE)
    guest_id: Col[int] = pg.fk(Guest, on_delete=pg.enums.OnDelete.RESTRICT)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Unique(cls.booking_id, cls.guest_id),)


class Charge(DeskTable):
    charge_id: Col[int] = pg.pk()
    booking_id: Col[int] = pg.fk(Booking, on_delete=pg.enums.OnDelete.CASCADE)
    charge_kind_type_id: Col[ChargeKind]
    description: Col[str]
    quantity: Col[pg.Int2] = pg.col(default=1)
    unit_price: Col[Money]
    amount: Col[Money] = pg.generated(mode=pg.enums.GeneratedMode.STORED)

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.amount, cls.quantity * cls.unit_price),)


class RoomAssignment(DeskTable):
    room_assignment_id: Col[int] = pg.pk()
    room_id: Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.CASCADE)
    stay: Col[Range[date]]
    booking_id: Col[int] = pg.fk(Booking, on_delete=pg.enums.OnDelete.CASCADE)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.TemporalUnique(cls.room_id, cls.stay),)


class Rate(DeskTable):
    rate_id: Col[int] = pg.pk()
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    room_category_type_id: Col[RoomCategory]
    valid_during: Col[Range[date]]
    nightly_price: Col[Money]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.TemporalUnique(cls.dormitory_id, cls.room_category_type_id, cls.valid_during),)


class RatePlan(DeskTable):
    """A dormitory's own named price plan; `(dormitory_id, rate_plan_id)` keys tenant-safe refs."""

    rate_plan_id: Col[int] = pg.pk()
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    name: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Unique(cls.dormitory_id, cls.rate_plan_id),)


class StayQuote(DeskTable):
    """A price quoted to a guest; it can only cite its own dormitory's plans.

    Retiring a plan clears just `rate_plan_id` (`ON DELETE SET NULL (rate_plan_id)`), so the quote
    keeps its NOT NULL `dormitory_id` and never leaks across tenants.
    """

    stay_quote_id: Col[int] = pg.pk()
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


class Payment(DeskTable):
    payment_id: Col[int] = pg.pk()
    payment_method_type_id: Col[PaymentMethodType] = pg.discriminator(PaymentMethodType)
    booking_id: Col[int] = pg.fk(Booking, on_delete=pg.enums.OnDelete.CASCADE)
    amount: Col[Money]
    paid_at: Col[datetime] = pg.col(default=pg.now(), server_managed=True)


class CardPayment(Payment, variant=PaymentMethodType.CARD):
    card_last4: Col[str]


class BankTransfer(Payment, variant=PaymentMethodType.TRANSFER):
    iban: Col[str] = pg.col(secret=True)


class VoucherPayment(Payment, variant=PaymentMethodType.VOUCHER):
    voucher_code: Col[str]


class GuestReview(DeskTable):
    guest_review_id: Col[int] = pg.pk()
    guest_id: Col[int] = pg.fk(Guest, on_delete=pg.enums.OnDelete.CASCADE)
    title: Col[str]
    body: Col[str]
    score: Col[Decimal]
    featured: Col[bool] = pg.col(default=False)
    created_at: Col[datetime] = pg.created_at()


class GuestReviewTag(DeskTable):
    guest_review_tag_id: Col[int] = pg.pk()
    guest_review_id: Col[int] = pg.fk(GuestReview, on_delete=pg.enums.OnDelete.CASCADE)
    tag: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Unique(cls.guest_review_id, cls.tag),)


class GuestReviewArchive(DeskTable):
    guest_review_archive_id: Col[int] = pg.pk()
    guest_id: Col[int] = pg.fk(
        Guest, on_delete=pg.enums.OnDelete.CASCADE, options=FkOptions(auto_index=False)
    )
    title: Col[str]
    score: Col[Decimal]
    archived_at: Col[datetime] = pg.col(default=pg.now(), server_managed=True)


class StageGuestFeed(pg.Table, temp=pg.enums.OnCommit.DROP):
    email: Col[str]
    first_name: Col[str]
    last_name: Col[str]
    species_type_id: Col[Species]
    country: Col[str | None] = pg.col(default=None)
    loyalty_tier_type_id: Col[LoyaltyTier] = pg.col(default=LoyaltyTier.CALF)
    peanut_points: Col[int] = pg.col(default=0)
    reinforced_floor: Col[bool] = pg.col(default=False)
    extra_peanuts: Col[bool] = pg.col(default=False)
    mud_bath_access: Col[bool] = pg.col(default=False)
    pillow: Col[str | None] = pg.col(default=None)
    marketing_opt_in: Col[bool] = pg.col(default=False)
