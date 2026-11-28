"""Piccolo ORM (asyncpg) benchmark adapter."""

import json
from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlparse

import piccolo
import polars as pl
from piccolo.columns import BigSerial, Boolean, ForeignKey, Integer, Numeric, Text, Timestamptz
from piccolo.engine.postgres import PostgresEngine
from piccolo.table import Table

from bench.base import MergeDelta, OrmAdapter
from bench.dataset import BookingInput, ChargeInput, EventInput, FeedItemInput


def _json_default(obj: Any) -> str:
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, datetime):
        return obj.isoformat()
    raise TypeError(f"Unserializable type: {type(obj)}")


class PiccoloAdapter(OrmAdapter):
    name = "piccolo"
    label = "Piccolo ORM"
    driver = "asyncpg"

    def __init__(self) -> None:
        self._engine: PostgresEngine | None = None
        self._schema = ""
        self._Event: Any = None
        self._Booking: Any = None
        self._Charge: Any = None
        self._FeedItem: Any = None

    def version(self) -> str:
        return str(piccolo.__VERSION__)

    async def connect(self, dsn: str, schema: str) -> None:
        self._schema = schema
        parsed = urlparse(dsn)
        self._engine = PostgresEngine(
            config={
                "host": parsed.hostname or "127.0.0.1",
                "port": parsed.port or 5432,
                "user": parsed.username or "postgres",
                "password": parsed.password or "",
                "database": parsed.path.lstrip("/"),
                "server_settings": {"search_path": schema},
            }
        )
        await self._engine.start_connection_pool(min_size=1, max_size=4)
        engine = self._engine

        class _PEvent(Table, db=engine, tablename="bench_event"):
            bench_event_id = BigSerial(primary_key=True)
            category = Text()
            code = Integer()
            amount = Numeric(digits=(12, 2))
            active = Boolean()
            recorded_at = Timestamptz()

        class _PBooking(Table, db=engine, tablename="bench_booking"):
            bench_booking_id = BigSerial(primary_key=True)
            reference_code = Text()
            guest_name = Text()
            nights = Integer()
            total_eur = Numeric(digits=(12, 2))

        class _PCharge(Table, db=engine, tablename="bench_charge"):
            bench_charge_id = BigSerial(primary_key=True)
            bench_booking_id = ForeignKey(references=_PBooking, index=True)
            description = Text()
            quantity = Integer()
            unit_price = Numeric(digits=(12, 2))

        class _PFeedItem(Table, db=engine, tablename="bench_feed_item"):
            bench_feed_item_id = BigSerial(primary_key=True)
            sku = Text(unique=True)
            label = Text()
            rate = Numeric(digits=(10, 2))
            active = Boolean()

        self._Event = _PEvent
        self._Booking = _PBooking
        self._Charge = _PCharge
        self._FeedItem = _PFeedItem

    async def setup_schema(self) -> None:
        assert self._engine is not None
        await self._engine.run_ddl(f'DROP SCHEMA IF EXISTS "{self._schema}" CASCADE')
        await self._engine.run_ddl(f'CREATE SCHEMA "{self._schema}"')
        for tbl in (self._Event, self._Booking, self._Charge, self._FeedItem):
            await tbl.create_table(if_not_exists=True)

    async def close(self) -> None:
        if self._engine is not None:
            await self._engine.close_connection_pool()
            self._engine = None

    async def clear_events(self) -> None:
        await self._Event.delete(force=True)

    async def clear_bookings(self) -> None:
        await self._Charge.delete(force=True)
        await self._Booking.delete(force=True)

    async def clear_feed_items(self) -> None:
        await self._FeedItem.delete(force=True)

    async def tx_checkout(
        self, booking: BookingInput, charges: list[ChargeInput]
    ) -> tuple[int, int]:
        assert self._engine is not None
        async with self._engine.transaction():
            inserted = await self._Booking.insert(
                self._Booking(
                    reference_code=booking.reference_code,
                    guest_name=booking.guest_name,
                    nights=booking.nights,
                    total_eur=booking.total_eur,
                )
            ).returning(self._Booking.bench_booking_id)
            bid = int(inserted[0]["bench_booking_id"])
            await self._Charge.insert(
                *[
                    self._Charge(
                        bench_booking_id=bid,
                        description=c.description,
                        quantity=c.quantity,
                        unit_price=c.unit_price,
                    )
                    for c in charges
                ]
            )
        return bid, len(charges)

    async def bulk_insert_events(self, rows: list[EventInput]) -> int:
        assert self._engine is not None
        objs = [
            self._Event(
                category=r.category,
                code=r.code,
                amount=r.amount,
                active=r.active,
                recorded_at=r.recorded_at,
            )
            for r in rows
        ]
        async with self._engine.transaction():
            for i in range(0, len(objs), 6_000):
                await self._Event.insert(*objs[i : i + 6_000])
        return len(rows)

    async def in_lookup_events(self, codes: list[int]) -> int:
        rows = await self._Event.objects().where(self._Event.code.is_in(codes))
        return len(rows)

    async def bulk_read_events(self) -> Sequence[Any]:
        return await self._Event.objects().order_by(self._Event.bench_event_id)

    async def api_json_events(self, limit: int) -> bytes:
        rows = (
            await self._Event.select(
                self._Event.bench_event_id,
                self._Event.category,
                self._Event.code,
                self._Event.amount,
                self._Event.active,
                self._Event.recorded_at,
            )
            .order_by(self._Event.bench_event_id)
            .limit(limit)
        )
        return json.dumps(rows, default=_json_default).encode("utf-8")

    async def seed_bookings_with_charges(
        self, items: list[tuple[BookingInput, list[ChargeInput]]]
    ) -> None:
        assert self._engine is not None
        async with self._engine.transaction():
            inserted = await self._Booking.insert(
                *[
                    self._Booking(
                        reference_code=b.reference_code,
                        guest_name=b.guest_name,
                        nights=b.nights,
                        total_eur=b.total_eur,
                    )
                    for b, _ in items
                ]
            ).returning(self._Booking.bench_booking_id)
            charge_objs = [
                self._Charge(
                    bench_booking_id=int(b_row["bench_booking_id"]),
                    description=c.description,
                    quantity=c.quantity,
                    unit_price=c.unit_price,
                )
                for b_row, (_, chs) in zip(inserted, items, strict=True)
                for c in chs
            ]
            for i in range(0, len(charge_objs), 1000):
                await self._Charge.insert(*charge_objs[i : i + 1000])

    async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
        # Piccolo's idiomatic 2-query reverse-FK load (select parents, then children is_in).
        bookings = await self._Booking.objects().order_by(self._Booking.bench_booking_id)
        ids = [b.bench_booking_id for b in bookings]
        charges = await self._Charge.objects().where(self._Charge.bench_booking_id.is_in(ids))
        by_booking: dict[int, list[Any]] = defaultdict(list)
        for ch in charges:
            by_booking[ch.bench_booking_id].append(ch)
        return [(b.reference_code, len(by_booking[b.bench_booking_id])) for b in bookings]

    async def export_events_to_polars(self) -> pl.DataFrame:
        rows = await self._Event.select(
            self._Event.bench_event_id,
            self._Event.category,
            self._Event.code,
            self._Event.amount,
            self._Event.active,
            self._Event.recorded_at,
        ).order_by(self._Event.bench_event_id)
        return pl.DataFrame(rows)

    async def ingest_events_from_polars(self, df: pl.DataFrame) -> int:
        assert self._engine is not None
        objs = [self._Event(**row) for row in df.iter_rows(named=True)]
        async with self._engine.transaction():
            # 6,000 rows * 5 cols = 30,000 params (< asyncpg's 32,767 int16 parameter limit).
            for i in range(0, len(objs), 6_000):
                await self._Event.insert(*objs[i : i + 6_000])
        return df.height

    async def seed_feed_items(self, rows: list[FeedItemInput]) -> None:
        assert self._engine is not None
        objs = [
            self._FeedItem(sku=r.sku, label=r.label, rate=r.rate, active=r.active) for r in rows
        ]
        async with self._engine.transaction():
            for i in range(0, len(objs), 1000):
                await self._FeedItem.insert(*objs[i : i + 1000])

    async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]:
        assert self._engine is not None
        skus = [r.sku for r in feed]
        deltas: list[MergeDelta] = []
        upsert_objs: list[Any] = []

        async with self._engine.transaction():
            existing = {
                item.sku: item
                for item in await self._FeedItem.objects().where(self._FeedItem.sku.is_in(skus))
            }
            for row in feed:
                if (prev := existing.get(row.sku)) is not None:
                    deltas.append(("UPDATE", row.sku, Decimal(prev.rate), row.rate))
                else:
                    deltas.append(("INSERT", row.sku, None, row.rate))
                upsert_objs.append(
                    self._FeedItem(
                        sku=row.sku,
                        label=row.label,
                        rate=row.rate,
                        active=row.active,
                    )
                )
            for i in range(0, len(upsert_objs), 1000):
                await self._FeedItem.insert(*upsert_objs[i : i + 1000]).on_conflict(
                    target=self._FeedItem.sku,
                    action="DO UPDATE",
                    values=[
                        self._FeedItem.label,
                        self._FeedItem.rate,
                        self._FeedItem.active,
                    ],
                )

        return deltas
