"""Everyday (official-docs) Django ORM variants for side-by-side detail-page comparison."""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from django.db import transaction

from bench.adapters.load_django import build_django_load_models
from bench.adapters.stay_django import build_django_stay_models
from bench.dataset import (
    BookingInput,
    ChargeInput,
    FeedItemInput,
    FeedUpdateInput,
    compute_stock_booking,
)
from bench.stay_graph import BookingStatus, PaymentMethod, compute_checkin_billing


@dataclass(frozen=True, kw_only=True, slots=True)
class _EvDjTopBooking:
    booking_id: int
    reference_code: str
    nights: int
    charges: list[Any]


@dataclass(frozen=True, kw_only=True, slots=True)
class _EvDjTopGuest:
    guest_id: int
    first_name: str
    last_name: str
    bookings: list[_EvDjTopBooking]


class DjangoEverydayMixin:
    """Standard docs-first Django ORM idioms alongside hand-tuned SQL/aggregate variants."""

    _Booking: Any
    _Charge: Any
    _FeedItem: Any

    async def tx_checkout_everyday(
        self, booking: BookingInput, charges: list[ChargeInput]
    ) -> tuple[int, int]:
        with transaction.atomic():
            bk = self._Booking.objects.create(
                reference_code=booking.reference_code,
                guest_name=booking.guest_name,
                nights=booking.nights,
                total_eur=booking.total_eur,
            )
            self._Charge.objects.bulk_create(
                [
                    self._Charge(
                        checkout_booking_id=bk.checkout_booking_id,
                        description=c.description,
                        quantity=c.quantity,
                        unit_price=c.unit_price,
                    )
                    for c in charges
                ]
            )
        return int(bk.checkout_booking_id), len(charges)

    async def bulk_update_feed_items_everyday(self, updates: list[FeedUpdateInput]) -> int:
        objs = [
            self._FeedItem(rate_feed_id=u.rate_feed_id, label=u.label, rate=u.rate, active=u.active)
            for u in updates
        ]
        self._FeedItem.objects.bulk_update(objs, ["label", "rate", "active"], batch_size=500)
        return len(updates)

    async def nested_json_bookings_everyday(self) -> bytes:
        rows = list(
            self._Booking.objects.prefetch_related("charges").order_by("checkout_booking_id")
        )
        data = [
            {
                "checkout_booking_id": b.checkout_booking_id,
                "reference_code": b.reference_code,
                "guest_name": b.guest_name,
                "nights": b.nights,
                "total_eur": str(b.total_eur),
                "charges": [
                    {
                        "checkout_charge_id": c.checkout_charge_id,
                        "description": c.description,
                        "quantity": c.quantity,
                        "unit_price": str(c.unit_price),
                    }
                    for c in sorted(b.charges.all(), key=lambda ch: ch.checkout_charge_id)
                ],
            }
            for b in rows
        ]
        return json.dumps(data, separators=(",", ":")).encode("utf-8")

    async def get_or_create_feed_items_everyday(
        self, batch: list[FeedItemInput]
    ) -> list[tuple[int, str]]:
        skus = [r.sku for r in batch]
        with transaction.atomic():
            self._FeedItem.objects.bulk_create(
                [
                    self._FeedItem(sku=r.sku, label=r.label, rate=r.rate, active=r.active)
                    for r in batch
                ],
                ignore_conflicts=True,
            )
            rows = list(
                self._FeedItem.objects.filter(sku__in=skus).values_list("rate_feed_id", "sku")
            )
        return [(int(rid), str(sku)) for rid, sku in rows]

    async def workflow_checkin_everyday(
        self, guest_id: int, assignment_id: int, ref_code: str, nights: int
    ) -> tuple[int, Decimal]:
        _, _, _, dj_guest, dj_booking, dj_assign, dj_charge, dj_payment = build_django_stay_models()
        with transaction.atomic():
            guest = dj_guest.objects.get(pk=guest_id)
            asn = dj_assign.objects.select_related("room").get(pk=assignment_id)
            prior_count = dj_booking.objects.filter(guest_id=guest_id)[:10].count()
            charges, total_eur, new_tier = compute_checkin_billing(
                floor=asn.room.floor,
                room_number=asn.room.number,
                loyalty_tier_id=guest.loyalty_tier_id,
                prior_count=prior_count,
                nights=nights,
            )
            bk = dj_booking.objects.create(
                guest_id=guest_id,
                reference_code=ref_code,
                status_id=int(BookingStatus.CHECKED_IN),
                nights=nights,
            )
            dj_charge.objects.bulk_create(
                [
                    dj_charge(booking_id=bk.booking_id, description=desc, amount=amt)
                    for desc, amt in charges
                ]
            )
            dj_payment.objects.create(
                booking_id=bk.booking_id,
                payment_method_id=int(PaymentMethod.CARD),
                amount=total_eur,
            )
            guest.loyalty_tier_id = new_tier
            guest.save(update_fields=["loyalty_tier_id"])
        return int(bk.booking_id), total_eur

    def contended_book_one_everyday_sync(self, stock_id: int, seq: int) -> int:
        (dj_stock,) = build_django_load_models()
        with transaction.atomic():
            stock = dj_stock.objects.select_for_update().get(pk=stock_id)
            booking, charges = compute_stock_booking(Decimal(stock.price), seq)
            stock.free -= 1
            stock.save(update_fields=["free"])
            bk = self._Booking.objects.create(
                reference_code=booking.reference_code,
                guest_name=booking.guest_name,
                nights=booking.nights,
                total_eur=booking.total_eur,
            )
            for c in charges:
                self._Charge.objects.create(
                    checkout_booking_id=bk.checkout_booking_id,
                    description=c.description,
                    quantity=c.quantity,
                    unit_price=c.unit_price,
                )
        return int(bk.checkout_booking_id)

    async def query_nested_top_n_everyday(self, limit: int) -> Sequence[Any]:
        _, _, _, dj_guest, _, _, _, _ = build_django_stay_models()
        guests = list(
            dj_guest.objects.order_by("guest_id").prefetch_related("bookings__charge_rows")
        )
        return [
            _EvDjTopGuest(
                guest_id=g.guest_id,
                first_name=g.first_name,
                last_name=g.last_name,
                bookings=[
                    _EvDjTopBooking(
                        booking_id=b.booking_id,
                        reference_code=b.reference_code,
                        nights=b.nights,
                        charges=sorted(b.charge_rows.all(), key=lambda c: c.charge_id),
                    )
                    for b in sorted(g.bookings.all(), key=lambda bk: bk.booking_id, reverse=True)[
                        :limit
                    ]
                ],
            )
            for g in guests
        ]
