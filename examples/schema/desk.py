from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

import pgdorm as pgd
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
    guest_id: Col[int] = pgd.pk()
    public_id: Col[UUID] = pgd.public_id()
    email: Col[Email] = pgd.col(
        unique=True, comment="Primary contact email for booking confirmations."
    )
    first_name: Col[str]
    last_name: Col[str]
    full_name: Col[str] = pgd.generated(mode=pgd.enums.GeneratedMode.VIRTUAL)
    species_type_id: Col[Species] = pgd.col(default=Species.SAVANNA)
    phone: Col[str | None] = pgd.col(default=None)
    country: Col[Country | None] = pgd.col(default=None)
    birth_date: Col[date | None] = pgd.col(default=None)
    loyalty_tier_type_id: Col[LoyaltyTier] = pgd.col(default=LoyaltyTier.CALF)
    peanut_points: Col[int] = pgd.col(default=0)
    reinforced_floor: Col[bool] = pgd.col(default=False)
    extra_peanuts: Col[bool] = pgd.col(default=False)
    mud_bath_access: Col[bool] = pgd.col(default=False)
    pillow: Col[str | None] = pgd.col(default=None)
    marketing_opt_in: Col[bool] = pgd.col(default=False)
    created_at: Col[datetime] = pgd.created_at()

    @classmethod
    def __generated__(cls) -> tuple[pgd.Generated, ...]:
        return (pgd.Generated(cls.full_name, cls.first_name.concat(" ").concat(cls.last_name)),)

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (
            pgd.Index(cls.last_name, cls.guest_id),
            pgd.Index(
                pgd.Index.col(pgd.func("lower", cls.last_name), opclass="gin_trgm_ops"),
                using=pgd.enums.IndexMethod.GIN,
            ),
        )


class Booking(DeskTable):
    booking_id: Col[int] = pgd.pk()
    dormitory_id: Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)
    primary_guest_id: Col[int] = pgd.fk(Guest, on_delete=pgd.enums.OnDelete.RESTRICT)
    booking_status_type_id: Col[BookingStatus] = pgd.col(default=BookingStatus.CONFIRMED)
    booking_channel_type_id: Col[BookingChannel] = pgd.col(default=BookingChannel.DIRECT)
    stay: Col[Range[date]]
    reference_code: Col[str] = pgd.col(unique=True)
    created_at: Col[datetime] = pgd.created_at()
    updated_at: Col[datetime] = pgd.updated_at()


class BookingGuest(DeskTable):
    booking_guest_id: Col[int] = pgd.pk()
    booking_id: Col[int] = pgd.fk(Booking, on_delete=pgd.enums.OnDelete.CASCADE)
    guest_id: Col[int] = pgd.fk(Guest, on_delete=pgd.enums.OnDelete.RESTRICT)

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.Unique(cls.booking_id, cls.guest_id),)


class Charge(DeskTable):
    charge_id: Col[int] = pgd.pk()
    booking_id: Col[int] = pgd.fk(Booking, on_delete=pgd.enums.OnDelete.CASCADE)
    charge_kind_type_id: Col[ChargeKind]
    description: Col[str]
    quantity: Col[pgd.types.Int2] = pgd.col(default=1)
    unit_price: Col[Money]
    amount: Col[Money] = pgd.generated(mode=pgd.enums.GeneratedMode.STORED)

    @classmethod
    def __generated__(cls) -> tuple[pgd.Generated, ...]:
        return (pgd.Generated(cls.amount, cls.quantity * cls.unit_price),)


class RoomAssignment(DeskTable):
    room_assignment_id: Col[int] = pgd.pk()
    room_id: Col[int] = pgd.fk(Room, on_delete=pgd.enums.OnDelete.CASCADE)
    stay: Col[Range[date]]
    booking_id: Col[int] = pgd.fk(Booking, on_delete=pgd.enums.OnDelete.CASCADE)

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.TemporalUnique(cls.room_id, cls.stay),)


class Rate(DeskTable):
    rate_id: Col[int] = pgd.pk()
    dormitory_id: Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)
    room_category_type_id: Col[RoomCategory]
    valid_during: Col[Range[date]]
    nightly_price: Col[Money]

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.TemporalUnique(cls.dormitory_id, cls.room_category_type_id, cls.valid_during),)


class RatePlan(DeskTable):
    """A dormitory's own named price plan; `(dormitory_id, rate_plan_id)` keys tenant-safe refs."""

    rate_plan_id: Col[int] = pgd.pk()
    dormitory_id: Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)
    name: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.Unique(cls.dormitory_id, cls.rate_plan_id),)


class StayQuote(DeskTable):
    """A price quoted to a guest; it can only cite its own dormitory's plans.

    Retiring a plan clears just `rate_plan_id` (`ON DELETE SET NULL (rate_plan_id)`), so the quote
    keeps its NOT NULL `dormitory_id` and never leaks across tenants.
    """

    stay_quote_id: Col[int] = pgd.pk()
    dormitory_id: Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)
    guest_id: Col[int] = pgd.fk(Guest, on_delete=pgd.enums.OnDelete.CASCADE)
    rate_plan_id: Col[int | None] = pgd.col(default=None)
    nightly_price: Col[Money]

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (
            pgd.ForeignKey(
                local_refs=(cls.dormitory_id, cls.rate_plan_id),
                ref_cols=(RatePlan.dormitory_id, RatePlan.rate_plan_id),
                on_delete=pgd.SetNull(cls.rate_plan_id),
            ),
        )


class Payment(DeskTable):
    payment_id: Col[int] = pgd.pk()
    payment_method_type_id: Col[PaymentMethodType] = pgd.discriminator(PaymentMethodType)
    booking_id: Col[int] = pgd.fk(Booking, on_delete=pgd.enums.OnDelete.CASCADE)
    amount: Col[Money]
    paid_at: Col[datetime] = pgd.col(default=pgd.fn.now(), server_managed=True)


class CardPayment(Payment, variant=PaymentMethodType.CARD):
    card_last4: Col[str]


class BankTransfer(Payment, variant=PaymentMethodType.TRANSFER):
    iban: Col[str] = pgd.col(secret=True)


class VoucherPayment(Payment, variant=PaymentMethodType.VOUCHER):
    voucher_code: Col[str]


class GuestReview(DeskTable):
    guest_review_id: Col[int] = pgd.pk()
    guest_id: Col[int] = pgd.fk(Guest, on_delete=pgd.enums.OnDelete.CASCADE)
    title: Col[str]
    body: Col[str]
    score: Col[Decimal]
    featured: Col[bool] = pgd.col(default=False)
    created_at: Col[datetime] = pgd.created_at()


class GuestReviewTag(DeskTable):
    guest_review_tag_id: Col[int] = pgd.pk()
    guest_review_id: Col[int] = pgd.fk(GuestReview, on_delete=pgd.enums.OnDelete.CASCADE)
    tag: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.Unique(cls.guest_review_id, cls.tag),)


class GuestReviewArchive(DeskTable):
    guest_review_archive_id: Col[int] = pgd.pk()
    guest_id: Col[int] = pgd.fk(
        Guest, on_delete=pgd.enums.OnDelete.CASCADE, options=FkOptions(auto_index=False)
    )
    title: Col[str]
    score: Col[Decimal]
    archived_at: Col[datetime] = pgd.col(default=pgd.fn.now(), server_managed=True)


class StageGuestFeed(pgd.Table, temp=pgd.enums.OnCommit.DROP):
    email: Col[str]
    first_name: Col[str]
    last_name: Col[str]
    species_type_id: Col[Species]
    country: Col[str | None] = pgd.col(default=None)
    loyalty_tier_type_id: Col[LoyaltyTier] = pgd.col(default=LoyaltyTier.CALF)
    peanut_points: Col[int] = pgd.col(default=0)
    reinforced_floor: Col[bool] = pgd.col(default=False)
    extra_peanuts: Col[bool] = pgd.col(default=False)
    mud_bath_access: Col[bool] = pgd.col(default=False)
    pillow: Col[str | None] = pgd.col(default=None)
    marketing_opt_in: Col[bool] = pgd.col(default=False)
