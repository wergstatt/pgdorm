"""Nested top-N, contended lock, and 8-query dashboard mixin for Oxyde."""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from oxyde import AsyncDatabase, F, Field, Model, atomic, execute_raw

from bench.adapters.stay_oxyde import (
    OxBooking,
    OxCharge,
    OxDormitory,
    OxGuest,
    OxPayment,
    OxRoomAssignment,
)
from bench.dataset import DashboardSeeds, DashboardSummary, compute_stock_booking
from bench.stay_graph import BookingStatus

_PG_MAX_PARAMS = 60_000


class OxRoomStock(Model):
    room_stock_id: int | None = Field(default=None, db_pk=True)
    sku: str = Field(db_unique=True, db_type="TEXT")
    free: int
    price: Decimal = Field(max_digits=10, decimal_places=2)

    class Meta:
        is_table = True
        table_name = "room_stock"


@dataclass(frozen=True, kw_only=True, slots=True)
class _OxTopBooking:
    booking_id: int
    reference_code: str
    nights: int
    charges: list[OxCharge]


@dataclass(frozen=True, kw_only=True, slots=True)
class _OxTopGuest:
    guest_id: int
    first_name: str
    last_name: str
    bookings: list[_OxTopBooking]


class OxLoadMixin:
    _db: AsyncDatabase | None

    async def seed_top_n_dataset(
        self, n_guests: int, bookings_per_guest: int, charges_per_booking: int
    ) -> None:
        assert self._db is not None
        async with atomic():
            for sql in (
                "DELETE FROM payment",
                "DELETE FROM charge",
                "DELETE FROM room_assignment",
                "DELETE FROM booking",
                "DELETE FROM guest",
                "DELETE FROM room",
                "DELETE FROM dormitory",
                "DELETE FROM region",
            ):
                await execute_raw(sql, client=self._db)
            g_rows = await OxGuest.objects.bulk_create(
                [
                    {
                        "first_name": f"Guest{g}",
                        "last_name": f"Dorm{g}",
                        "loyalty_tier_id": (g % 4) + 1,
                    }
                    for g in range(n_guests)
                ],
                batch_size=_PG_MAX_PARAMS // 3,
            )
            g_ids = [int(g.guest_id) for g in g_rows if g.guest_id is not None]
            status_val = int(BookingStatus.CONFIRMED)
            bk_dicts = [
                {
                    "guest_id": gid,
                    "reference_code": f"TN-{g_idx:03d}-{b:04d}",
                    "status_id": status_val,
                    "nights": (b % 7) + 1,
                }
                for g_idx, gid in enumerate(g_ids)
                for b in range(bookings_per_guest)
            ]
            b_rows = await OxBooking.objects.bulk_create(bk_dicts, batch_size=_PG_MAX_PARAMS // 4)
            b_ids = [int(b.booking_id) for b in b_rows if b.booking_id is not None]
            ch_dicts = [
                {
                    "booking_id": bid,
                    "description": f"Charge #{c}",
                    "amount": Decimal(f"{20 + (c * 5)}.00"),
                }
                for bid in b_ids
                for c in range(charges_per_booking)
            ]
            await OxCharge.objects.bulk_create(ch_dicts, batch_size=_PG_MAX_PARAMS // 3)

    async def query_nested_top_n(self, limit: int) -> Sequence[Any]:
        guests = await OxGuest.objects.query().order_by("guest_id").all()
        bookings = await OxBooking.objects.query().order_by("-booking_id").all()
        by_guest: dict[int, list[OxBooking]] = {}
        top_bk_ids: list[int] = []
        for b in bookings:
            gid = int(getattr(b, "guest_id", 0))
            bucket = by_guest.setdefault(gid, [])
            if len(bucket) < limit:
                bucket.append(b)
                assert b.booking_id is not None
                top_bk_ids.append(int(b.booking_id))
        charges = (
            await OxCharge.objects.query()
            .filter(booking_id__in=top_bk_ids)
            .order_by("charge_id")
            .all()
            if top_bk_ids
            else []
        )
        ch_by_bk: dict[int, list[OxCharge]] = {}
        for ch in charges:
            ch_by_bk.setdefault(int(getattr(ch, "booking_id", 0)), []).append(ch)
        return [
            _OxTopGuest(
                guest_id=int(g.guest_id or 0),
                first_name=g.first_name,
                last_name=g.last_name,
                bookings=[
                    _OxTopBooking(
                        booking_id=int(b.booking_id or 0),
                        reference_code=b.reference_code,
                        nights=b.nights,
                        charges=ch_by_bk.get(int(b.booking_id or 0), []),
                    )
                    for b in by_guest.get(int(g.guest_id or 0), [])
                ],
            )
            for g in guests
        ]

    async def seed_room_stock(self, initial_free: int, price: Decimal) -> int:
        from bench.adapters.oxyde_adapter import OxCheckoutBooking, OxCheckoutCharge

        async with atomic():
            await OxCheckoutCharge.objects.query().delete()
            await OxCheckoutBooking.objects.query().delete()
            await OxRoomStock.objects.query().delete()
            row = await OxRoomStock.objects.create(
                sku="SUITE-HOT-001", free=initial_free, price=price
            )
        return int(row.room_stock_id or 0)

    async def read_room_stock_audit(self, stock_id: int) -> tuple[int, int, int]:
        from bench.adapters.oxyde_adapter import OxCheckoutBooking, OxCheckoutCharge

        row = await OxRoomStock.objects.query().filter(room_stock_id=stock_id).get()
        bk_c = await OxCheckoutBooking.objects.query().count()
        ch_c = await OxCheckoutCharge.objects.query().count()
        return int(row.free), int(bk_c), int(ch_c)

    async def contended_book_one(self, stock_id: int, seq: int) -> int:
        from bench.adapters.oxyde_adapter import OxCheckoutBooking, OxCheckoutCharge

        async with atomic():
            stock = (
                await OxRoomStock.objects.query().filter(room_stock_id=stock_id).for_update().get()
            )
            booking, charges = compute_stock_booking(Decimal(stock.price), seq)
            await (
                OxRoomStock.objects.query()
                .filter(room_stock_id=stock_id)
                .update(free=F("free") - 1)
            )
            bk = await OxCheckoutBooking.objects.create(
                reference_code=booking.reference_code,
                guest_name=booking.guest_name,
                nights=booking.nights,
                total_eur=booking.total_eur,
            )
            bid = int(bk.checkout_booking_id or 0)
            await OxCheckoutCharge.objects.bulk_create(
                [
                    {
                        "checkout_booking_id": bid,
                        "description": c.description,
                        "quantity": c.quantity,
                        "unit_price": c.unit_price,
                    }
                    for c in charges
                ]
            )
        return bid

    async def get_dashboard_seeds(self) -> DashboardSeeds:
        from bench.adapters.oxyde_adapter import OxFeedItem

        g = await OxGuest.objects.query().order_by("guest_id").first()
        b = await OxBooking.objects.query().order_by("booking_id").first()
        d = await OxDormitory.objects.query().order_by("dormitory_id").first()
        f = await OxFeedItem.objects.query().order_by("sku").first()
        assert g is not None and b is not None and d is not None and f is not None
        return DashboardSeeds(
            guest_id=int(g.guest_id or 0),
            booking_id=int(b.booking_id or 0),
            dormitory_id=int(d.dormitory_id or 0),
            feed_sku=str(f.sku),
        )

    async def dashboard_queries_seq(self, seeds: DashboardSeeds) -> DashboardSummary:
        from bench.adapters.oxyde_adapter import OxEvent, OxFeedItem

        guest = await OxGuest.objects.query().filter(guest_id=seeds.guest_id).get()
        bks = (
            await OxBooking.objects.query()
            .filter(guest_id=seeds.guest_id)
            .order_by("-booking_id")
            .limit(5)
            .all()
        )
        chs = await OxCharge.objects.query().filter(booking_id=seeds.booking_id).all()
        pms = (
            await OxPayment.objects.query()
            .filter(booking_id=seeds.booking_id)
            .order_by("payment_id")
            .all()
        )
        asn = (
            await OxRoomAssignment.objects.query()
            .join("room")
            .filter(booking_id=seeds.booking_id)
            .first()
        )
        dorm = (
            await OxDormitory.objects.query()
            .join("region")
            .filter(dormitory_id=seeds.dormitory_id)
            .get()
        )
        evs = (
            await OxEvent.objects.query().order_by("-recorded_at", "-door_event_id").limit(5).all()
        )
        fd = await OxFeedItem.objects.query().filter(sku=seeds.feed_sku).get()
        assert asn is not None and asn.room is not None and dorm.region is not None
        return DashboardSummary(
            guest_name=f"{guest.first_name} {guest.last_name}",
            recent_bookings=len(bks),
            charge_count=len(chs),
            charge_total=sum((c.amount for c in chs), Decimal("0.00")),
            payment_count=len(pms),
            room_number=str(asn.room.number),
            dorm_region=str(dorm.region.code),
            recent_events=len(evs),
            feed_rate=Decimal(fd.rate),
        )

    async def dashboard_queries_gather(self, seeds: DashboardSeeds) -> DashboardSummary:
        from bench.adapters.oxyde_adapter import OxEvent, OxFeedItem

        guest, bks, chs, pms, asn, dorm, evs, fd = await asyncio.gather(
            OxGuest.objects.query().filter(guest_id=seeds.guest_id).get(),
            OxBooking.objects.query()
            .filter(guest_id=seeds.guest_id)
            .order_by("-booking_id")
            .limit(5)
            .all(),
            OxCharge.objects.query().filter(booking_id=seeds.booking_id).all(),
            OxPayment.objects.query()
            .filter(booking_id=seeds.booking_id)
            .order_by("payment_id")
            .all(),
            OxRoomAssignment.objects.query()
            .join("room")
            .filter(booking_id=seeds.booking_id)
            .first(),
            OxDormitory.objects.query()
            .join("region")
            .filter(dormitory_id=seeds.dormitory_id)
            .get(),
            OxEvent.objects.query().order_by("-recorded_at", "-door_event_id").limit(5).all(),
            OxFeedItem.objects.query().filter(sku=seeds.feed_sku).get(),
        )
        assert asn is not None and asn.room is not None and dorm.region is not None
        return DashboardSummary(
            guest_name=f"{guest.first_name} {guest.last_name}",
            recent_bookings=len(bks),
            charge_count=len(chs),
            charge_total=sum((c.amount for c in chs), Decimal("0.00")),
            payment_count=len(pms),
            room_number=str(asn.room.number),
            dorm_region=str(dorm.region.code),
            recent_events=len(evs),
            feed_rate=Decimal(fd.rate),
        )
