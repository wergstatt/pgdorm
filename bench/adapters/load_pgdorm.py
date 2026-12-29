"""Streaming export, nested top-N, contended lock, and dashboard mixin for pgdorm."""

import time
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from functools import cache
from typing import Annotated, Any

import pgdorm as pgd
from bench.adapters.stay_pgdorm import (
    STAY_TABLES,
    Booking,
    Charge,
    Dormitory,
    Guest,
    Payment,
    Region,
    Room,
    RoomAssignment,
)
from bench.dataset import DashboardSeeds, DashboardSummary, StreamSummary, compute_stock_booking
from bench.stay_graph import BookingStatus
from pgdorm import Col


class RoomStock(pgd.Table, schema="bench_pgdorm"):
    room_stock_id: Col[int] = pgd.pk()
    sku: Col[str] = pgd.col(unique=True)
    free: Col[pgd.types.Int4]
    price: Col[Annotated[Decimal, pgd.types.Numeric(10, 2)]] = pgd.col()


LOAD_PGDORM_TABLES: tuple[type[pgd.Table], ...] = (RoomStock,)


@dataclass(frozen=True, kw_only=True, slots=True)
class _TopChargeOut:
    charge_id: int
    description: str
    amount: Decimal


@dataclass(frozen=True, kw_only=True, slots=True)
class _TopBookingOut:
    booking_id: int
    reference_code: str
    nights: int
    charges: list[_TopChargeOut]


@dataclass(frozen=True, kw_only=True, slots=True)
class _TopGuestOut:
    guest_id: int
    first_name: str
    last_name: str
    bookings: list[_TopBookingOut]


@cache
def _prep_nested_top_n(limit: int) -> Any:
    return pgd.prepare(
        pgd.select(Guest)
        .include(
            pgd.include(
                Booking,
                alias="bookings",
                order_by=Booking.booking_id.desc(),
                limit=limit,
            ).include(
                pgd.include(
                    Charge,
                    alias="charges",
                    order_by=Charge.charge_id.asc(),
                )
            )
        )
        .order_by(Guest.guest_id.asc())
        .into(_TopGuestOut)
    )


_PREP_LOCK_STOCK = pgd.prepare(
    pgd.select(RoomStock).where(RoomStock.room_stock_id == pgd.param("sid", int)).for_update()
)
_PREP_DEC_STOCK = pgd.prepare(
    pgd.update(RoomStock)
    .set(free=RoomStock.free - 1)
    .where(RoomStock.room_stock_id == pgd.param("sid", int))
)

_PREP_DASH_GUEST = pgd.prepare(pgd.select(Guest).where(Guest.guest_id == pgd.param("gid", int)))
_PREP_DASH_RECENT_BKS = pgd.prepare(
    pgd.select(Booking)
    .columns(Booking.booking_id, Booking.reference_code)
    .where(Booking.guest_id == pgd.param("gid", int))
    .order_by(Booking.booking_id.desc())
    .limit(5)
)
_PREP_DASH_CHARGES = pgd.prepare(
    pgd.select(Charge)
    .columns(pgd.fn.count(), pgd.fn.coalesce(pgd.fn.sum(Charge.amount), Decimal("0.00")))
    .where(Charge.booking_id == pgd.param("bid", int))
)
_PREP_DASH_PAYMENTS = pgd.prepare(
    pgd.select(Payment)
    .columns(Payment.payment_id, Payment.amount)
    .where(Payment.booking_id == pgd.param("bid", int))
    .order_by(Payment.payment_id.asc())
)
_PREP_DASH_ROOM = pgd.prepare(
    pgd.select(RoomAssignment)
    .join(Room)
    .columns(Room.number, Room.floor)
    .where(RoomAssignment.booking_id == pgd.param("bid", int))
    .limit(1, allow_unordered=True, reason="unique booking room assignment")
)
_PREP_DASH_DORM = pgd.prepare(
    pgd.select(Dormitory)
    .join(Region)
    .columns(Dormitory.name, Region.code)
    .where(Dormitory.dormitory_id == pgd.param("did", int))
)


@cache
def _prep_dash_core() -> tuple[Any, Any]:
    from bench.adapters.pgdorm_adapter import DoorEvent, RateFeed

    events = pgd.prepare(
        pgd.select(DoorEvent)
        .columns(DoorEvent.door_event_id, DoorEvent.category)
        .order_by(DoorEvent.recorded_at.desc(), DoorEvent.door_event_id.desc())
        .limit(5)
    )
    feed = pgd.prepare(
        pgd.select(RateFeed)
        .columns(RateFeed.sku, RateFeed.rate)
        .where(RateFeed.sku == pgd.param("sku", str))
    )
    return events, feed


_TABLE_SCAN_NODES = frozenset(
    {"Seq Scan", "Index Scan", "Index Only Scan", "Bitmap Heap Scan", "Tid Scan"}
)


def _sum_plan_scan_rows(node: Any) -> int:
    total = 0
    if str(getattr(node, "node_type", "")) in _TABLE_SCAN_NODES:
        rows = getattr(node, "actual_rows", None)
        loops = getattr(node, "actual_loops", 1) or 1
        if rows is not None:
            total += round(float(rows) * int(loops))
    for child in getattr(node, "plans", ()):
        total += _sum_plan_scan_rows(child)
    return total


class PgdormLoadMixin:
    _pool: pgd.Pool | None

    async def stream_events(self, batch_size: int) -> StreamSummary:
        from bench.adapters.pgdorm_adapter import _PREP_BULK_READ_EVENTS

        assert self._pool is not None
        t0 = time.perf_counter_ns()
        first_batch_ms: float | None = None
        count = 0
        cats: set[str] = set()
        total = Decimal("0.00")
        async for batch in self._pool.stream(_PREP_BULK_READ_EVENTS.bind(), batch_size=batch_size):
            if first_batch_ms is None:
                first_batch_ms = (time.perf_counter_ns() - t0) / 1e6
            count += len(batch)
            for row in batch:
                cats.add(row.category)
                total += row.amount
        return StreamSummary(
            count=count,
            distinct_categories=len(cats),
            total_amount=total,
            first_batch_ms=first_batch_ms or 0.0,
        )

    async def seed_top_n_dataset(
        self, n_guests: int, bookings_per_guest: int, charges_per_booking: int
    ) -> None:
        assert self._pool is not None
        async with self._pool.transaction() as tx:
            for tbl in reversed(STAY_TABLES):
                await tx.execute(pgd.delete(tbl).allow_full_table(reason="benchmark reset"))
            guests = [
                Guest(first_name=f"Guest{g}", last_name=f"Dorm{g}", loyalty_tier_id=(g % 4) + 1)
                for g in range(n_guests)
            ]
            await tx.copy_in(Guest, guests)
            g_ids = list(
                await tx.scalars(
                    pgd.select(Guest).columns(Guest.guest_id).order_by(Guest.guest_id.asc())
                )
            )
            bookings = [
                Booking(
                    guest_id=gid,
                    reference_code=f"TN-{g_idx:03d}-{b:04d}",
                    status_id=int(BookingStatus.CONFIRMED),
                    nights=(b % 7) + 1,
                )
                for g_idx, gid in enumerate(g_ids)
                for b in range(bookings_per_guest)
            ]
            await tx.copy_in(Booking, bookings)
            b_ids = list(
                await tx.scalars(
                    pgd.select(Booking)
                    .columns(Booking.booking_id)
                    .order_by(Booking.booking_id.asc())
                )
            )
            charges = [
                Charge(
                    booking_id=bid,
                    description=f"Charge #{c}",
                    amount=Decimal(f"{20 + (c * 5)}.00"),
                )
                for bid in b_ids
                for c in range(charges_per_booking)
            ]
            await tx.copy_in(Charge, charges)

    async def query_nested_top_n(self, limit: int) -> Sequence[Any]:
        assert self._pool is not None
        return await self._pool.all(_prep_nested_top_n(limit).bind())

    async def explain_nested_top_n_rows(self, limit: int) -> int | None:
        assert self._pool is not None
        plan = await self._pool.explain(
            _prep_nested_top_n(limit).bind(),
            pgd.ExplainOptions(analyze=True, buffers=True),
        )
        return _sum_plan_scan_rows(plan.root)

    async def seed_room_stock(self, initial_free: int, price: Decimal) -> int:
        from bench.adapters.pgdorm_adapter import CheckoutBooking, CheckoutCharge

        assert self._pool is not None
        async with self._pool.transaction() as tx:
            await tx.execute(pgd.delete(CheckoutCharge).allow_full_table(reason="benchmark reset"))
            await tx.execute(pgd.delete(CheckoutBooking).allow_full_table(reason="benchmark reset"))
            await tx.execute(pgd.delete(RoomStock).allow_full_table(reason="benchmark reset"))
            row = await tx.one(
                pgd.insert(RoomStock)
                .values(RoomStock(sku="SUITE-HOT-001", free=initial_free, price=price))
                .returning(RoomStock.room_stock_id)
            )
        return int(row[0])

    async def read_room_stock_audit(self, stock_id: int) -> tuple[int, int, int]:
        from bench.adapters.pgdorm_adapter import CheckoutBooking, CheckoutCharge

        assert self._pool is not None
        async with self._pool.pipeline() as pipe:
            h_free = pipe.add(
                pgd.select(RoomStock)
                .columns(RoomStock.free)
                .where(RoomStock.room_stock_id == stock_id)
            )
            h_bk = pipe.add(pgd.select(CheckoutBooking).columns(pgd.fn.count()))
            h_ch = pipe.add(pgd.select(CheckoutCharge).columns(pgd.fn.count()))
        return int(h_free.one()[0]), int(h_bk.one()[0]), int(h_ch.one()[0])

    async def contended_book_one(self, stock_id: int, seq: int) -> int:
        from bench.adapters.pgdorm_adapter import _PREP_BOOKING, _PREP_CHARGE

        assert self._pool is not None
        async with self._pool.transaction() as tx:
            # RTT 1: acquire row lock & fetch current price.
            stock = await tx.one(_PREP_LOCK_STOCK.bind(sid=stock_id))
            booking, charges = compute_stock_booking(stock.price, seq)
            # RTT 2 (only 1 lock-held RTT): decrement stock + booking + 3 charges + COMMIT.
            async with tx.pipeline(commit=True) as pipe:
                pipe.add(_PREP_DEC_STOCK.bind(sid=stock_id))
                h_bk = pipe.add(
                    _PREP_BOOKING.bind(
                        ref=booking.reference_code,
                        guest=booking.guest_name,
                        nights=booking.nights,
                        total=booking.total_eur,
                    )
                )
                for c in charges:
                    pipe.add(
                        _PREP_CHARGE.bind(desc=c.description, qty=c.quantity, price=c.unit_price)
                    )
        return int(h_bk.one().checkout_booking_id)

    async def get_dashboard_seeds(self) -> DashboardSeeds:
        from bench.adapters.pgdorm_adapter import RateFeed

        assert self._pool is not None
        async with self._pool.pipeline() as pipe:
            h_g = pipe.add(
                pgd.select(Guest).columns(Guest.guest_id).order_by(Guest.guest_id.asc()).limit(1)
            )
            h_b = pipe.add(
                pgd.select(Booking)
                .columns(Booking.booking_id)
                .order_by(Booking.booking_id.asc())
                .limit(1)
            )
            h_d = pipe.add(
                pgd.select(Dormitory)
                .columns(Dormitory.dormitory_id)
                .order_by(Dormitory.dormitory_id.asc())
                .limit(1)
            )
            h_f = pipe.add(
                pgd.select(RateFeed).columns(RateFeed.sku).order_by(RateFeed.sku.asc()).limit(1)
            )
        return DashboardSeeds(
            guest_id=int(h_g.one()[0]),
            booking_id=int(h_b.one()[0]),
            dormitory_id=int(h_d.one()[0]),
            feed_sku=str(h_f.one()[0]),
        )

    async def dashboard_queries_seq(self, seeds: DashboardSeeds) -> DashboardSummary:
        assert self._pool is not None
        prep_events, prep_feed = _prep_dash_core()
        # All 8 independent indexed queries fused into 1 RTT on 1 pool connection.
        async with self._pool.pipeline() as pipe:
            h_guest = pipe.add(_PREP_DASH_GUEST.bind(gid=seeds.guest_id))
            h_bks = pipe.add(_PREP_DASH_RECENT_BKS.bind(gid=seeds.guest_id))
            h_ch = pipe.add(_PREP_DASH_CHARGES.bind(bid=seeds.booking_id))
            h_pm = pipe.add(_PREP_DASH_PAYMENTS.bind(bid=seeds.booking_id))
            h_rm = pipe.add(_PREP_DASH_ROOM.bind(bid=seeds.booking_id))
            h_dm = pipe.add(_PREP_DASH_DORM.bind(did=seeds.dormitory_id))
            h_ev = pipe.add(prep_events.bind())
            h_fd = pipe.add(prep_feed.bind(sku=seeds.feed_sku))
        guest = h_guest.one()
        ch_cnt, ch_tot = h_ch.one()
        rm_num, _rm_floor = h_rm.one()
        _dm_name, reg_code = h_dm.one()
        _sku, rate = h_fd.one()
        return DashboardSummary(
            guest_name=f"{guest.first_name} {guest.last_name}",
            recent_bookings=len(h_bks.all()),
            charge_count=int(ch_cnt),
            charge_total=Decimal(ch_tot),
            payment_count=len(h_pm.all()),
            room_number=str(rm_num),
            dorm_region=str(reg_code),
            recent_events=len(h_ev.all()),
            feed_rate=Decimal(rate),
        )
