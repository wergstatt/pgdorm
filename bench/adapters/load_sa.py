"""Streaming export, LATERAL top-N, contended lock, and dashboard mixin for SA-family ORMs."""

import asyncio
import time
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Integer,
    Numeric,
    Text,
    bindparam,
    delete,
    func,
    insert,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncEngine

from bench.dataset import DashboardSeeds, DashboardSummary, StreamSummary, compute_stock_booking
from bench.stay_graph import BookingStatus


@dataclass(frozen=True, kw_only=True, slots=True)
class _TopChargeRow:
    charge_id: int
    description: str
    amount: Decimal


@dataclass(frozen=True, kw_only=True, slots=True)
class _TopBookingRow:
    booking_id: int
    reference_code: str
    nights: int
    charges: list[_TopChargeRow]


@dataclass(frozen=True, kw_only=True, slots=True)
class _TopGuestRow:
    guest_id: int
    first_name: str
    last_name: str
    bookings: list[_TopBookingRow]


_TABLE_SCAN_NODES = frozenset(
    {"Seq Scan", "Index Scan", "Index Only Scan", "Bitmap Heap Scan", "Tid Scan"}
)


def _sum_json_plan_scan_rows(node: dict[str, Any]) -> int:
    total = 0
    if str(node.get("Node Type", "")) in _TABLE_SCAN_NODES:
        rows = node.get("Actual Rows")
        loops = node.get("Actual Loops", 1) or 1
        if rows is not None:
            total += round(float(rows) * int(loops))
    for child in node.get("Plans", ()):
        total += _sum_json_plan_scan_rows(child)
    return total


def _build_top_n_lateral_stmt(t_guest: Any, t_booking: Any, t_charge: Any, limit: int) -> Any:
    top_b = (
        select(
            t_booking.c.booking_id,
            t_booking.c.guest_id,
            t_booking.c.reference_code,
            t_booking.c.nights,
        )
        .where(t_booking.c.guest_id == t_guest.c.guest_id)
        .order_by(t_booking.c.booking_id.desc())
        .limit(limit)
        .lateral("top_b")
    )
    return (
        select(
            t_guest.c.guest_id,
            t_guest.c.first_name,
            t_guest.c.last_name,
            top_b.c.booking_id,
            top_b.c.reference_code,
            top_b.c.nights,
            t_charge.c.charge_id,
            t_charge.c.description,
            t_charge.c.amount,
        )
        .select_from(
            t_guest.outerjoin(top_b, text("true")).outerjoin(
                t_charge, t_charge.c.booking_id == top_b.c.booking_id
            )
        )
        .order_by(
            t_guest.c.guest_id.asc(),
            top_b.c.booking_id.desc(),
            t_charge.c.charge_id.asc(),
        )
    )


def _fold_top_n_rows(rows: Sequence[Any]) -> list[_TopGuestRow]:
    guests: dict[int, tuple[str, str, dict[int, tuple[str, int, list[_TopChargeRow]]]]] = {}
    for gid, fname, lname, bid, ref, nights, cid, desc, amt in rows:
        g_entry = guests.get(gid)
        if g_entry is None:
            g_entry = (fname, lname, {})
            guests[gid] = g_entry
        if bid is not None:
            b_map = g_entry[2]
            b_entry = b_map.get(bid)
            if b_entry is None:
                b_entry = (ref, nights, [])
                b_map[bid] = b_entry
            if cid is not None:
                b_entry[2].append(_TopChargeRow(charge_id=cid, description=desc, amount=amt))
    return [
        _TopGuestRow(
            guest_id=gid,
            first_name=fname,
            last_name=lname,
            bookings=[
                _TopBookingRow(booking_id=bid, reference_code=ref, nights=nights, charges=chs)
                for bid, (ref, nights, chs) in b_map.items()
            ],
        )
        for gid, (fname, lname, b_map) in guests.items()
    ]


def _build_contended_write_cte(t_stock: Any, t_bk: Any, t_ch: Any) -> Any:
    dec_cte = (
        update(t_stock)
        .where(t_stock.c.room_stock_id == bindparam("sid"))
        .values(free=t_stock.c.free - 1)
        .returning(t_stock.c.room_stock_id)
        .cte("dec")
    )
    bk_cte = (
        insert(t_bk)
        .from_select(
            ["reference_code", "guest_name", "nights", "total_eur"],
            select(
                bindparam("ref", type_=Text),
                bindparam("guest", type_=Text),
                bindparam("nights", type_=Integer),
                bindparam("total", type_=Numeric(12, 2)),
            ).select_from(dec_cte),
        )
        .returning(t_bk.c.checkout_booking_id)
        .cte("bk")
    )
    u = (
        func.unnest(
            bindparam("descs", type_=ARRAY(Text)),
            bindparam("qtys", type_=ARRAY(Integer)),
            bindparam("prices", type_=ARRAY(Numeric(12, 2))),
        )
        .table_valued("description", "quantity", "unit_price")
        .render_derived(name="u")
    )
    ch_cte = (
        insert(t_ch)
        .from_select(
            ["checkout_booking_id", "description", "quantity", "unit_price"],
            select(
                bk_cte.c.checkout_booking_id, u.c.description, u.c.quantity, u.c.unit_price
            ).select_from(bk_cte.join(u, text("true"))),
        )
        .returning(t_ch.c.checkout_charge_id)
        .cte("ch")
    )
    return (
        select(bk_cte.c.checkout_booking_id, func.count(ch_cte.c.checkout_charge_id))
        .select_from(bk_cte.join(ch_cte, text("true")))
        .group_by(bk_cte.c.checkout_booking_id)
    )


class SaCoreLoadMixin:
    """Shared Core/ORM load workloads for SQLAlchemy 2, SQLModel, and SQLDataclass."""

    _engine: AsyncEngine | None
    _autocommit_engine: AsyncEngine | None
    _session_factory: Any
    _event_cls: Any
    _load_tables: dict[str, Any]
    _use_sdc_stream: bool = False

    def _ac_engine(self) -> AsyncEngine:
        assert self._engine is not None
        if self._autocommit_engine is not None:
            return self._autocommit_engine
        return self._engine.execution_options(isolation_level="AUTOCOMMIT")

    async def _stream_sdc(self, batch_size: int) -> StreamSummary:
        assert self._engine is not None
        t0 = time.perf_counter_ns()
        first_batch_ms: float | None = None
        count = 0
        cats: set[str] = set()
        total = Decimal("0.00")
        t_ev = self._load_tables["event"]
        stmt = (
            select(t_ev)
            .order_by(t_ev.c.door_event_id.asc())
            .execution_options(yield_per=batch_size)
        )
        async with self._engine.connect() as conn:
            res = await conn.stream(stmt)
            keys = tuple(res.keys())
            validate = self._event_cls.__pydantic_validator__.validate_python
            async for part in res.partitions(batch_size):
                if first_batch_ms is None:
                    first_batch_ms = (time.perf_counter_ns() - t0) / 1e6
                objs = [validate(dict(zip(keys, row, strict=True))) for row in part]
                count += len(objs)
                for obj in objs:
                    cats.add(obj.category)
                    total += obj.amount
        return StreamSummary(
            count=count,
            distinct_categories=len(cats),
            total_amount=total,
            first_batch_ms=first_batch_ms or 0.0,
        )

    async def _stream_orm(self, batch_size: int) -> StreamSummary:
        assert self._session_factory is not None
        t0 = time.perf_counter_ns()
        first_batch_ms: float | None = None
        count = 0
        cats: set[str] = set()
        total = Decimal("0.00")
        stmt = (
            select(self._event_cls)
            .order_by(self._event_cls.door_event_id.asc())
            .execution_options(yield_per=batch_size)
        )
        async with self._session_factory() as s:
            res = await s.stream(stmt)
            async for part in res.scalars().partitions(batch_size):
                if first_batch_ms is None:
                    first_batch_ms = (time.perf_counter_ns() - t0) / 1e6
                count += len(part)
                for obj in part:
                    cats.add(obj.category)
                    total += obj.amount
        return StreamSummary(
            count=count,
            distinct_categories=len(cats),
            total_amount=total,
            first_batch_ms=first_batch_ms or 0.0,
        )

    async def stream_events(self, batch_size: int) -> StreamSummary:
        if self._use_sdc_stream:
            return await self._stream_sdc(batch_size)
        return await self._stream_orm(batch_size)

    async def seed_top_n_dataset(
        self, n_guests: int, bookings_per_guest: int, charges_per_booking: int
    ) -> None:
        assert self._engine is not None
        tbls = self._load_tables
        async with self._engine.begin() as conn:
            for key in (
                "stay_payment",
                "stay_charge",
                "stay_assign",
                "stay_booking",
                "stay_guest",
                "stay_room",
                "stay_dorm",
                "stay_region",
            ):
                if key in tbls:
                    await conn.execute(delete(tbls[key]))
            raw = await conn.get_raw_connection()
            apg = raw.driver_connection
            await apg.copy_records_to_table(
                "guest",
                records=[(f"Guest{g}", f"Dorm{g}", (g % 4) + 1) for g in range(n_guests)],
                columns=("first_name", "last_name", "loyalty_tier_id"),
            )
            g_ids = list(
                (
                    await conn.execute(
                        select(tbls["stay_guest"].c.guest_id).order_by(
                            tbls["stay_guest"].c.guest_id.asc()
                        )
                    )
                ).scalars()
            )
            status_val = int(BookingStatus.CONFIRMED)
            bk_recs = [
                (gid, f"TN-{g_idx:03d}-{b:04d}", status_val, (b % 7) + 1)
                for g_idx, gid in enumerate(g_ids)
                for b in range(bookings_per_guest)
            ]
            await apg.copy_records_to_table(
                "booking",
                records=bk_recs,
                columns=("guest_id", "reference_code", "status_id", "nights"),
            )
            b_ids = list(
                (
                    await conn.execute(
                        select(tbls["stay_booking"].c.booking_id).order_by(
                            tbls["stay_booking"].c.booking_id.asc()
                        )
                    )
                ).scalars()
            )
            ch_recs = [
                (bid, f"Charge #{c}", Decimal(f"{20 + (c * 5)}.00"))
                for bid in b_ids
                for c in range(charges_per_booking)
            ]
            await apg.copy_records_to_table(
                "charge",
                records=ch_recs,
                columns=("booking_id", "description", "amount"),
            )

    async def query_nested_top_n(self, limit: int) -> Sequence[Any]:
        tbls = self._load_tables
        stmt = _build_top_n_lateral_stmt(
            tbls["stay_guest"], tbls["stay_booking"], tbls["stay_charge"], limit
        )
        async with self._ac_engine().connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return _fold_top_n_rows(rows)

    async def explain_nested_top_n_rows(self, limit: int) -> int | None:
        assert self._engine is not None
        tbls = self._load_tables
        stmt = _build_top_n_lateral_stmt(
            tbls["stay_guest"], tbls["stay_booking"], tbls["stay_charge"], limit
        )
        compiled = stmt.compile(
            dialect=self._engine.dialect, compile_kwargs={"literal_binds": True}
        )
        async with self._ac_engine().connect() as conn:
            res = (
                await conn.exec_driver_sql(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {compiled}")
            ).scalar_one()
        plan = res[0]["Plan"] if isinstance(res, list) and res else {}
        return _sum_json_plan_scan_rows(plan) if plan else None

    async def seed_room_stock(self, initial_free: int, price: Decimal) -> int:
        assert self._engine is not None
        tbls = self._load_tables
        async with self._engine.begin() as conn:
            await conn.execute(delete(tbls["charge"]))
            await conn.execute(delete(tbls["booking"]))
            await conn.execute(delete(tbls["stock"]))
            sid = (
                await conn.execute(
                    insert(tbls["stock"])
                    .values(sku="SUITE-HOT-001", free=initial_free, price=price)
                    .returning(tbls["stock"].c.room_stock_id)
                )
            ).scalar_one()
        return int(sid)

    async def read_room_stock_audit(self, stock_id: int) -> tuple[int, int, int]:
        tbls = self._load_tables
        async with self._ac_engine().connect() as conn:
            free_v = (
                await conn.execute(
                    select(tbls["stock"].c.free).where(tbls["stock"].c.room_stock_id == stock_id)
                )
            ).scalar_one()
            bk_c = (
                await conn.execute(select(func.count()).select_from(tbls["booking"]))
            ).scalar_one()
            ch_c = (
                await conn.execute(select(func.count()).select_from(tbls["charge"]))
            ).scalar_one()
        return int(free_v), int(bk_c), int(ch_c)

    async def contended_book_one(self, stock_id: int, seq: int) -> int:
        assert self._engine is not None
        tbls = self._load_tables
        t_stock = tbls["stock"]
        write_stmt = tbls.get("_contended_write_stmt")
        if write_stmt is None:
            write_stmt = _build_contended_write_cte(t_stock, tbls["booking"], tbls["charge"])
            tbls["_contended_write_stmt"] = write_stmt
        async with self._engine.begin() as conn:
            price = (
                await conn.execute(
                    select(t_stock.c.price)
                    .where(t_stock.c.room_stock_id == stock_id)
                    .with_for_update()
                )
            ).scalar_one()
            booking, charges = compute_stock_booking(Decimal(price), seq)
            bid, _ = (
                await conn.execute(
                    write_stmt,
                    {
                        "sid": stock_id,
                        "ref": booking.reference_code,
                        "guest": booking.guest_name,
                        "nights": booking.nights,
                        "total": booking.total_eur,
                        "descs": [c.description for c in charges],
                        "qtys": [c.quantity for c in charges],
                        "prices": [c.unit_price for c in charges],
                    },
                )
            ).one()
        return int(bid)

    async def get_dashboard_seeds(self) -> DashboardSeeds:
        tbls = self._load_tables
        async with self._ac_engine().connect() as conn:
            gid = (
                await conn.execute(
                    select(tbls["stay_guest"].c.guest_id)
                    .order_by(tbls["stay_guest"].c.guest_id.asc())
                    .limit(1)
                )
            ).scalar_one()
            bid = (
                await conn.execute(
                    select(tbls["stay_booking"].c.booking_id)
                    .order_by(tbls["stay_booking"].c.booking_id.asc())
                    .limit(1)
                )
            ).scalar_one()
            did = (
                await conn.execute(
                    select(tbls["stay_dorm"].c.dormitory_id)
                    .order_by(tbls["stay_dorm"].c.dormitory_id.asc())
                    .limit(1)
                )
            ).scalar_one()
            sku = (
                await conn.execute(
                    select(tbls["feed"].c.sku).order_by(tbls["feed"].c.sku.asc()).limit(1)
                )
            ).scalar_one()
        return DashboardSeeds(
            guest_id=int(gid), booking_id=int(bid), dormitory_id=int(did), feed_sku=str(sku)
        )

    def _dash_stmts(self, seeds: DashboardSeeds) -> tuple[Any, ...]:
        tbls = self._load_tables
        t_g, t_b, t_c, t_p = (
            tbls["stay_guest"],
            tbls["stay_booking"],
            tbls["stay_charge"],
            tbls["stay_payment"],
        )
        t_a, t_r, t_d, t_reg = (
            tbls["stay_assign"],
            tbls["stay_room"],
            tbls["stay_dorm"],
            tbls["stay_region"],
        )
        t_ev, t_fd = tbls["event"], tbls["feed"]
        return (
            select(t_g.c.first_name, t_g.c.last_name).where(t_g.c.guest_id == seeds.guest_id),
            select(t_b.c.booking_id, t_b.c.reference_code)
            .where(t_b.c.guest_id == seeds.guest_id)
            .order_by(t_b.c.booking_id.desc())
            .limit(5),
            select(func.count(), func.coalesce(func.sum(t_c.c.amount), Decimal("0.00"))).where(
                t_c.c.booking_id == seeds.booking_id
            ),
            select(t_p.c.payment_id, t_p.c.amount)
            .where(t_p.c.booking_id == seeds.booking_id)
            .order_by(t_p.c.payment_id.asc()),
            select(t_r.c.number, t_r.c.floor)
            .select_from(t_a.join(t_r, t_a.c.room_id == t_r.c.room_id))
            .where(t_a.c.booking_id == seeds.booking_id)
            .limit(1),
            select(t_d.c.name, t_reg.c.code)
            .select_from(t_d.join(t_reg, t_d.c.region_id == t_reg.c.region_id))
            .where(t_d.c.dormitory_id == seeds.dormitory_id),
            select(t_ev.c.door_event_id, t_ev.c.category)
            .order_by(t_ev.c.recorded_at.desc(), t_ev.c.door_event_id.desc())
            .limit(5),
            select(t_fd.c.sku, t_fd.c.rate).where(t_fd.c.sku == seeds.feed_sku),
        )

    async def dashboard_queries_seq(self, seeds: DashboardSeeds) -> DashboardSummary:
        s1, s2, s3, s4, s5, s6, s7, s8 = self._dash_stmts(seeds)
        async with self._ac_engine().connect() as conn:
            g = (await conn.execute(s1)).one()
            bks = (await conn.execute(s2)).all()
            ch_cnt, ch_tot = (await conn.execute(s3)).one()
            pms = (await conn.execute(s4)).all()
            rm = (await conn.execute(s5)).one()
            dm = (await conn.execute(s6)).one()
            evs = (await conn.execute(s7)).all()
            fd = (await conn.execute(s8)).one()
        return DashboardSummary(
            guest_name=f"{g[0]} {g[1]}",
            recent_bookings=len(bks),
            charge_count=int(ch_cnt),
            charge_total=Decimal(ch_tot),
            payment_count=len(pms),
            room_number=str(rm[0]),
            dorm_region=str(dm[1]),
            recent_events=len(evs),
            feed_rate=Decimal(fd[1]),
        )

    async def dashboard_queries_gather(self, seeds: DashboardSeeds) -> DashboardSummary:
        s1, s2, s3, s4, s5, s6, s7, s8 = self._dash_stmts(seeds)
        ac = self._ac_engine()

        async def _one(stmt: Any) -> Any:
            async with ac.connect() as conn:
                return (await conn.execute(stmt)).one()

        async def _all(stmt: Any) -> list[Any]:
            async with ac.connect() as conn:
                return list((await conn.execute(stmt)).all())

        g, bks, ch, pms, rm, dm, evs, fd = await asyncio.gather(
            _one(s1),
            _all(s2),
            _one(s3),
            _all(s4),
            _one(s5),
            _one(s6),
            _all(s7),
            _one(s8),
        )
        return DashboardSummary(
            guest_name=f"{g[0]} {g[1]}",
            recent_bookings=len(bks),
            charge_count=int(ch[0]),
            charge_total=Decimal(ch[1]),
            payment_count=len(pms),
            room_number=str(rm[0]),
            dorm_region=str(dm[1]),
            recent_events=len(evs),
            feed_rate=Decimal(fd[1]),
        )
