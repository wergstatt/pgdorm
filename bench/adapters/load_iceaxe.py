"""Nested top-N, contended lock, and 8-query dashboard mixin for Iceaxe."""

import asyncio
import json
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import asyncpg
from iceaxe import DBConnection, Field, TableBase, select, update
from iceaxe.sql_types import ColumnType

from bench.adapters.stay_iceaxe import (
    IxBooking,
    IxDormitory,
    IxGuest,
    IxPayment,
    IxRegion,
    IxRoom,
    IxRoomAssignment,
    IxStayCharge,
)
from bench.dataset import DashboardSeeds, DashboardSummary, compute_stock_booking
from bench.stay_graph import BookingStatus

LOAD_ICEAXE_SCHEMA_DDL: tuple[str, ...] = (
    "CREATE TABLE room_stock (room_stock_id BIGSERIAL PRIMARY KEY, "
    "sku TEXT NOT NULL UNIQUE, free INTEGER NOT NULL, price NUMERIC(10, 2) NOT NULL)",
)


class IxRoomStock(TableBase, autodetect=False):
    table_name = "room_stock"

    room_stock_id: int | None = Field(default=None, primary_key=True)
    sku: str = Field(unique=True)
    free: int
    price: Decimal = Field(explicit_type=ColumnType.NUMERIC)


@dataclass(frozen=True, kw_only=True, slots=True)
class _IxTopBooking:
    booking_id: int
    reference_code: str
    nights: int
    charges: list[IxStayCharge]


@dataclass(frozen=True, kw_only=True, slots=True)
class _IxTopGuest:
    guest_id: int
    first_name: str
    last_name: str
    bookings: list[_IxTopBooking]


_TABLE_SCAN_NODES = frozenset(
    {"Seq Scan", "Index Scan", "Index Only Scan", "Bitmap Heap Scan", "Tid Scan"}
)


def _sum_plan_scan_rows(node: dict[str, Any]) -> int:
    total = 0
    if str(node.get("Node Type", "")) in _TABLE_SCAN_NODES:
        rows = node.get("Actual Rows")
        loops = node.get("Actual Loops", 1) or 1
        if rows is not None:
            total += round(float(rows) * int(loops))
    for child in node.get("Plans", ()):
        total += _sum_plan_scan_rows(child)
    return total


class IxLoadMixin:
    _conn: DBConnection | None
    _pool: asyncpg.Pool | None

    async def seed_top_n_dataset(
        self, n_guests: int, bookings_per_guest: int, charges_per_booking: int
    ) -> None:
        assert self._conn is not None
        raw = self._conn.conn
        async with self._conn.transaction():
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
                await raw.execute(sql)
            await raw.copy_records_to_table(
                "guest",
                records=[(f"Guest{g}", f"Dorm{g}", (g % 4) + 1) for g in range(n_guests)],
                columns=("first_name", "last_name", "loyalty_tier_id"),
            )
            g_rows = await raw.fetch("SELECT guest_id FROM guest ORDER BY guest_id ASC")
            g_ids = [int(r["guest_id"]) for r in g_rows]
            status_val = int(BookingStatus.CONFIRMED)
            bk_recs = [
                (gid, f"TN-{g_idx:03d}-{b:04d}", status_val, (b % 7) + 1)
                for g_idx, gid in enumerate(g_ids)
                for b in range(bookings_per_guest)
            ]
            await raw.copy_records_to_table(
                "booking",
                records=bk_recs,
                columns=("guest_id", "reference_code", "status_id", "nights"),
            )
            b_rows = await raw.fetch("SELECT booking_id FROM booking ORDER BY booking_id ASC")
            b_ids = [int(r["booking_id"]) for r in b_rows]
            ch_recs = [
                (bid, f"Charge #{c}", Decimal(f"{20 + (c * 5)}.00"))
                for bid in b_ids
                for c in range(charges_per_booking)
            ]
            await raw.copy_records_to_table(
                "charge",
                records=ch_recs,
                columns=("booking_id", "description", "amount"),
            )

    async def query_nested_top_n(self, limit: int) -> Sequence[Any]:
        assert self._conn is not None
        guests = await self._conn.exec(select(IxGuest).order_by(IxGuest.guest_id, "ASC"))
        bookings = await self._conn.exec(select(IxBooking).order_by(IxBooking.booking_id, "DESC"))
        by_guest: dict[int, list[IxBooking]] = {}
        top_bk_ids: list[int] = []
        for b in bookings:
            bucket = by_guest.setdefault(b.guest_id, [])
            if len(bucket) < limit:
                bucket.append(b)
                assert b.booking_id is not None
                top_bk_ids.append(b.booking_id)
        charges = (
            await self._conn.exec(
                select(IxStayCharge)
                .where(IxStayCharge.booking_id.in_(top_bk_ids))
                .order_by(IxStayCharge.charge_id, "ASC")
            )
            if top_bk_ids
            else []
        )
        ch_by_bk: dict[int, list[IxStayCharge]] = {}
        for ch in charges:
            ch_by_bk.setdefault(ch.booking_id, []).append(ch)
        return [
            _IxTopGuest(
                guest_id=int(g.guest_id or 0),
                first_name=g.first_name,
                last_name=g.last_name,
                bookings=[
                    _IxTopBooking(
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

    async def explain_nested_top_n_rows(self, limit: int) -> int | None:
        _ = limit
        assert self._conn is not None
        raw = self._conn.conn
        total = 0
        for sql in (
            "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) SELECT * FROM guest ORDER BY guest_id ASC",
            "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) "
            "SELECT * FROM booking ORDER BY booking_id DESC",
        ):
            txt = await raw.fetchval(sql)
            plan = json.loads(txt)[0]["Plan"]
            total += _sum_plan_scan_rows(plan)
        return total

    async def seed_room_stock(self, initial_free: int, price: Decimal) -> int:
        assert self._conn is not None
        raw = self._conn.conn
        async with self._conn.transaction():
            await raw.execute("DELETE FROM checkout_charge")
            await raw.execute("DELETE FROM checkout_booking")
            await raw.execute("DELETE FROM room_stock")
            sid = await raw.fetchval(
                "INSERT INTO room_stock (sku, free, price) VALUES ($1, $2, $3) "
                "RETURNING room_stock_id",
                "SUITE-HOT-001",
                initial_free,
                price,
            )
        return int(sid)

    async def read_room_stock_audit(self, stock_id: int) -> tuple[int, int, int]:
        assert self._conn is not None
        raw = self._conn.conn
        free_v = await raw.fetchval(
            "SELECT free FROM room_stock WHERE room_stock_id = $1", stock_id
        )
        bk_c = await raw.fetchval("SELECT count(*) FROM checkout_booking")
        ch_c = await raw.fetchval("SELECT count(*) FROM checkout_charge")
        return int(free_v), int(bk_c), int(ch_c)

    async def contended_book_one(self, stock_id: int, seq: int) -> int:
        from bench.adapters.iceaxe_adapter import _IxBooking, _IxCharge

        assert self._pool is not None
        async with self._pool.acquire() as raw:
            conn = DBConnection(raw)
            async with conn.transaction():
                row = await raw.fetchrow(
                    "SELECT room_stock_id, free, price FROM room_stock "
                    "WHERE room_stock_id = $1 FOR UPDATE",
                    stock_id,
                )
                booking, charges = compute_stock_booking(Decimal(row["price"]), seq)
                await conn.exec(
                    update(IxRoomStock)
                    .set(IxRoomStock.free, int(row["free"]) - 1)
                    .where(IxRoomStock.room_stock_id == stock_id)
                )
                bk_obj = _IxBooking(
                    reference_code=booking.reference_code,
                    guest_name=booking.guest_name,
                    nights=booking.nights,
                    total_eur=booking.total_eur,
                )
                await conn.insert([bk_obj])
                bid = int(bk_obj.checkout_booking_id or 0)
                await conn.insert(
                    [
                        _IxCharge(
                            checkout_booking_id=bid,
                            description=c.description,
                            quantity=c.quantity,
                            unit_price=c.unit_price,
                        )
                        for c in charges
                    ]
                )
            return bid

    async def get_dashboard_seeds(self) -> DashboardSeeds:
        assert self._conn is not None
        raw = self._conn.conn
        gid = await raw.fetchval("SELECT guest_id FROM guest ORDER BY guest_id ASC LIMIT 1")
        bid = await raw.fetchval("SELECT booking_id FROM booking ORDER BY booking_id ASC LIMIT 1")
        did = await raw.fetchval(
            "SELECT dormitory_id FROM dormitory ORDER BY dormitory_id ASC LIMIT 1"
        )
        sku = await raw.fetchval("SELECT sku FROM rate_feed ORDER BY sku ASC LIMIT 1")
        return DashboardSeeds(
            guest_id=int(gid), booking_id=int(bid), dormitory_id=int(did), feed_sku=str(sku)
        )

    async def _dash_on_conn(self, conn: DBConnection, seeds: DashboardSeeds) -> DashboardSummary:
        from bench.adapters.iceaxe_adapter import _IxEvent, _IxFeedItem

        guest = (await conn.exec(select(IxGuest).where(IxGuest.guest_id == seeds.guest_id)))[0]
        bks = await conn.exec(
            select(IxBooking)
            .where(IxBooking.guest_id == seeds.guest_id)
            .order_by(IxBooking.booking_id, "DESC")
            .limit(5)
        )
        chs = await conn.exec(
            select(IxStayCharge).where(IxStayCharge.booking_id == seeds.booking_id)
        )
        pms = await conn.exec(
            select(IxPayment)
            .where(IxPayment.booking_id == seeds.booking_id)
            .order_by(IxPayment.payment_id, "ASC")
        )
        rm_rows = await conn.exec(
            select((IxRoomAssignment, IxRoom))
            .join(IxRoom, IxRoomAssignment.room_id == IxRoom.room_id)
            .where(IxRoomAssignment.booking_id == seeds.booking_id)
            .limit(1)
        )
        dm_rows = await conn.exec(
            select((IxDormitory, IxRegion))
            .join(IxRegion, IxDormitory.region_id == IxRegion.region_id)
            .where(IxDormitory.dormitory_id == seeds.dormitory_id)
        )
        evs = await conn.exec(
            select(_IxEvent)
            .order_by(_IxEvent.recorded_at, "DESC")
            .order_by(_IxEvent.door_event_id, "DESC")
            .limit(5)
        )
        fd = (await conn.exec(select(_IxFeedItem).where(_IxFeedItem.sku == seeds.feed_sku)))[0]
        return DashboardSummary(
            guest_name=f"{guest.first_name} {guest.last_name}",
            recent_bookings=len(bks),
            charge_count=len(chs),
            charge_total=sum((c.amount for c in chs), Decimal("0.00")),
            payment_count=len(pms),
            room_number=str(rm_rows[0][1].number),
            dorm_region=str(dm_rows[0][1].code),
            recent_events=len(evs),
            feed_rate=Decimal(fd.rate),
        )

    async def dashboard_queries_seq(self, seeds: DashboardSeeds) -> DashboardSummary:
        if self._pool is not None:
            async with self._pool.acquire() as raw:
                return await self._dash_on_conn(DBConnection(raw), seeds)
        assert self._conn is not None
        return await self._dash_on_conn(self._conn, seeds)

    async def dashboard_queries_gather(self, seeds: DashboardSeeds) -> DashboardSummary:
        from bench.adapters.iceaxe_adapter import _IxEvent, _IxFeedItem

        assert self._pool is not None

        async def _run(q: Any) -> Any:
            assert self._pool is not None
            async with self._pool.acquire() as raw:
                return await DBConnection(raw).exec(q)

        g_r, bks, chs, pms, rm_r, dm_r, evs, fd_r = await asyncio.gather(
            _run(select(IxGuest).where(IxGuest.guest_id == seeds.guest_id)),
            _run(
                select(IxBooking)
                .where(IxBooking.guest_id == seeds.guest_id)
                .order_by(IxBooking.booking_id, "DESC")
                .limit(5)
            ),
            _run(select(IxStayCharge).where(IxStayCharge.booking_id == seeds.booking_id)),
            _run(
                select(IxPayment)
                .where(IxPayment.booking_id == seeds.booking_id)
                .order_by(IxPayment.payment_id, "ASC")
            ),
            _run(
                select((IxRoomAssignment, IxRoom))
                .join(IxRoom, IxRoomAssignment.room_id == IxRoom.room_id)
                .where(IxRoomAssignment.booking_id == seeds.booking_id)
                .limit(1)
            ),
            _run(
                select((IxDormitory, IxRegion))
                .join(IxRegion, IxDormitory.region_id == IxRegion.region_id)
                .where(IxDormitory.dormitory_id == seeds.dormitory_id)
            ),
            _run(
                select(_IxEvent)
                .order_by(_IxEvent.recorded_at, "DESC")
                .order_by(_IxEvent.door_event_id, "DESC")
                .limit(5)
            ),
            _run(select(_IxFeedItem).where(_IxFeedItem.sku == seeds.feed_sku)),
        )
        guest = g_r[0]
        return DashboardSummary(
            guest_name=f"{guest.first_name} {guest.last_name}",
            recent_bookings=len(bks),
            charge_count=len(chs),
            charge_total=sum((c.amount for c in chs), Decimal("0.00")),
            payment_count=len(pms),
            room_number=str(rm_r[0][1].number),
            dorm_region=str(dm_r[0][1].code),
            recent_events=len(evs),
            feed_rate=Decimal(fd_r[0].rate),
        )
