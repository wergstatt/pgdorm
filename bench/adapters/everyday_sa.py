"""Everyday (official-docs) SQLAlchemy 2 ORM variants for side-by-side detail-page comparison."""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import selectinload

from bench.adapters.stay_sa import (
    SaBooking,
    SaCharge,
    SaGuest,
    SaPayment,
    SaRoom,
    SaRoomAssignment,
)
from bench.dataset import (
    BookingInput,
    ChargeInput,
    FeedItemInput,
    FeedUpdateInput,
    compute_stock_booking,
)
from bench.stay_graph import BookingStatus, PaymentMethod, compute_checkin_billing


@dataclass(frozen=True, kw_only=True, slots=True)
class _EvTopGuest:
    guest_id: int
    first_name: str
    last_name: str
    bookings: list[Any]


class SaEverydayMixin:
    """Standard docs-first SQLAlchemy 2 AsyncSession idioms alongside hand-tuned Core CTEs."""

    _session_factory: Any
    _booking_cls: Any
    _charge_cls: Any
    _feed_item_cls: Any
    _stock_cls: Any

    async def tx_checkout_everyday(
        self, booking: BookingInput, charges: list[ChargeInput]
    ) -> tuple[int, int]:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            bk = self._booking_cls(
                reference_code=booking.reference_code,
                guest_name=booking.guest_name,
                nights=booking.nights,
                total_eur=booking.total_eur,
            )
            s.add(bk)
            await s.flush()
            s.add_all(
                [
                    self._charge_cls(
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
        assert self._session_factory is not None
        payload = [
            {
                "rate_feed_id": u.rate_feed_id,
                "label": u.label,
                "rate": u.rate,
                "active": u.active,
            }
            for u in updates
        ]
        async with self._session_factory() as s, s.begin():
            await s.execute(update(self._feed_item_cls), payload)
        return len(updates)

    async def nested_json_bookings_everyday(self) -> bytes:
        assert self._session_factory is not None
        stmt = (
            select(self._booking_cls)
            .options(selectinload(self._booking_cls.charges))
            .order_by(self._booking_cls.checkout_booking_id.asc())
        )
        async with self._session_factory() as s:
            rows = (await s.execute(stmt)).scalars().all()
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
                    for c in sorted(b.charges, key=lambda ch: ch.checkout_charge_id)
                ],
            }
            for b in rows
        ]
        return json.dumps(data, separators=(",", ":")).encode("utf-8")

    async def get_or_create_feed_items_everyday(
        self, batch: list[FeedItemInput]
    ) -> list[tuple[int, str]]:
        assert self._session_factory is not None
        dicts = [
            {"sku": r.sku, "label": r.label, "rate": r.rate, "active": r.active} for r in batch
        ]
        skus = [r.sku for r in batch]
        async with self._session_factory() as s, s.begin():
            await s.execute(
                pg_insert(self._feed_item_cls)
                .values(dicts)
                .on_conflict_do_nothing(index_elements=["sku"])
            )
            rows = (
                await s.execute(
                    select(self._feed_item_cls.rate_feed_id, self._feed_item_cls.sku).where(
                        self._feed_item_cls.sku.in_(skus)
                    )
                )
            ).all()
        return [(int(rid), str(sku)) for rid, sku in rows]

    async def workflow_checkin_everyday(
        self, guest_id: int, assignment_id: int, ref_code: str, nights: int
    ) -> tuple[int, Decimal]:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            guest = await s.get(SaGuest, guest_id)
            assert guest is not None
            floor, room_number = (
                await s.execute(
                    select(SaRoom.floor, SaRoom.number)
                    .join(SaRoomAssignment, SaRoomAssignment.room_id == SaRoom.room_id)
                    .where(SaRoomAssignment.room_assignment_id == assignment_id)
                )
            ).one()
            prior = (
                await s.execute(
                    select(SaBooking.booking_id).where(SaBooking.guest_id == guest_id).limit(10)
                )
            ).all()
            charges, total_eur, new_tier = compute_checkin_billing(
                floor=floor,
                room_number=room_number,
                loyalty_tier_id=guest.loyalty_tier_id,
                prior_count=len(prior),
                nights=nights,
            )
            bk = SaBooking(
                guest_id=guest_id,
                reference_code=ref_code,
                status_id=int(BookingStatus.CHECKED_IN),
                nights=nights,
            )
            s.add(bk)
            await s.flush()
            s.add_all(
                [
                    SaCharge(booking_id=bk.booking_id, description=desc, amount=amt)
                    for desc, amt in charges
                ]
            )
            s.add(
                SaPayment(
                    booking_id=bk.booking_id,
                    payment_method_id=int(PaymentMethod.CARD),
                    amount=total_eur,
                )
            )
            guest.loyalty_tier_id = new_tier
        return int(bk.booking_id), total_eur

    async def contended_book_one_everyday(self, stock_id: int, seq: int) -> int:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            stock = (
                await s.execute(
                    select(self._stock_cls)
                    .where(self._stock_cls.room_stock_id == stock_id)
                    .with_for_update()
                )
            ).scalar_one()
            booking, charges = compute_stock_booking(Decimal(stock.price), seq)
            stock.free -= 1
            bk = self._booking_cls(
                reference_code=booking.reference_code,
                guest_name=booking.guest_name,
                nights=booking.nights,
                total_eur=booking.total_eur,
            )
            s.add(bk)
            await s.flush()
            s.add_all(
                [
                    self._charge_cls(
                        checkout_booking_id=bk.checkout_booking_id,
                        description=c.description,
                        quantity=c.quantity,
                        unit_price=c.unit_price,
                    )
                    for c in charges
                ]
            )
        return int(bk.checkout_booking_id)

    async def query_nested_top_n_everyday(self, limit: int) -> Sequence[Any]:
        assert self._session_factory is not None
        stmt = (
            select(SaGuest)
            .options(selectinload(SaGuest.bookings).selectinload(SaBooking.charges))
            .order_by(SaGuest.guest_id.asc())
        )
        async with self._session_factory() as s:
            guests = (await s.execute(stmt)).scalars().all()
        return [
            _EvTopGuest(
                guest_id=g.guest_id,
                first_name=g.first_name,
                last_name=g.last_name,
                bookings=sorted(g.bookings, key=lambda b: b.booking_id, reverse=True)[:limit],
            )
            for g in guests
        ]
