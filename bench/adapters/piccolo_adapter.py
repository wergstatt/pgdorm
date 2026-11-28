"""Piccolo ORM (asyncpg) benchmark adapter."""

import json
from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlparse

import duckdb
import piccolo
import polars as pl
from piccolo.columns import BigSerial, Boolean, ForeignKey, Integer, Numeric, Text, Timestamptz
from piccolo.engine.postgres import PostgresEngine
from piccolo.table import Table

from bench.base import RLS_ROLE, MergeDelta, OrmAdapter, SummaryRow
from bench.dataset import (
    BookingInput,
    ChargeInput,
    EventInput,
    FeedItemInput,
    SummaryInput,
    TenantItemInput,
    reverse_etl_duckdb_sql,
)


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
        self._TenantItem: Any = None
        self._SkuSummary: Any = None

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

        class _PTenantItem(Table, db=engine, tablename="bench_tenant_item"):
            bench_tenant_item_id = BigSerial(primary_key=True)
            tenant_id = Text(index=True)
            code = Text(unique=True)
            balance = Numeric(digits=(12, 2))

        class _PSkuSummary(Table, db=engine, tablename="bench_sku_summary"):
            bench_sku_summary_id = BigSerial(primary_key=True)
            bucket_key = Text(unique=True)
            event_count = Integer()
            total_amount = Numeric(digits=(14, 2))
            avg_amount = Numeric(digits=(12, 2))

        self._Event = _PEvent
        self._Booking = _PBooking
        self._Charge = _PCharge
        self._FeedItem = _PFeedItem
        self._TenantItem = _PTenantItem
        self._SkuSummary = _PSkuSummary

    async def setup_schema(self) -> None:
        assert self._engine is not None
        await self._engine.run_ddl(f'DROP SCHEMA IF EXISTS "{self._schema}" CASCADE')
        await self._engine.run_ddl(f'CREATE SCHEMA "{self._schema}"')
        for tbl in (
            self._Event,
            self._Booking,
            self._Charge,
            self._FeedItem,
            self._TenantItem,
            self._SkuSummary,
        ):
            await tbl.create_table(if_not_exists=True)
        await self._engine.run_ddl(f'GRANT USAGE ON SCHEMA "{self._schema}" TO {RLS_ROLE}')
        await self._engine.run_ddl(
            f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA "{self._schema}" '
            f"TO {RLS_ROLE}"
        )
        await self._engine.run_ddl(
            f'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA "{self._schema}" TO {RLS_ROLE}'
        )
        await self._engine.run_ddl(
            f'ALTER TABLE "{self._schema}"."bench_tenant_item" ENABLE ROW LEVEL SECURITY'
        )
        await self._engine.run_ddl(
            f'ALTER TABLE "{self._schema}"."bench_tenant_item" FORCE ROW LEVEL SECURITY'
        )
        await self._engine.run_ddl(
            f'CREATE POLICY tenant_isolation ON "{self._schema}"."bench_tenant_item" '
            "USING (tenant_id = current_setting('app.tenant_id', true)) "
            "WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
        )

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

    async def clear_tenant_items(self) -> None:
        await self._TenantItem.delete(force=True)

    async def seed_tenant_items(self, rows: list[TenantItemInput]) -> None:
        assert self._engine is not None
        objs = [
            self._TenantItem(tenant_id=r.tenant_id, code=r.code, balance=r.balance) for r in rows
        ]
        async with self._engine.transaction():
            await self._TenantItem.insert(*objs)

    async def rls_tenant_request(
        self, tenant_id: str, target_code: str, delta: Decimal
    ) -> tuple[int, Decimal]:
        assert self._engine is not None
        async with self._engine.transaction():
            await self._TenantItem.raw(
                "SELECT set_config('role', {}, true), set_config('app.tenant_id', {}, true)",
                RLS_ROLE,
                tenant_id,
            )
            rows = await self._TenantItem.objects().order_by(self._TenantItem.bench_tenant_item_id)
            target = next(r for r in rows if r.code == target_code)
            updated = (
                await self._TenantItem.update(
                    {self._TenantItem.balance: Decimal(target.balance) + delta}
                )
                .where(self._TenantItem.code == target_code)
                .returning(self._TenantItem.balance)
            )
        return len(rows), Decimal(updated[0]["balance"])

    async def nested_json_bookings(self) -> bytes:
        bookings = await self._Booking.select(
            self._Booking.bench_booking_id,
            self._Booking.reference_code,
            self._Booking.guest_name,
            self._Booking.nights,
            self._Booking.total_eur,
        ).order_by(self._Booking.bench_booking_id)
        ids = [b["bench_booking_id"] for b in bookings]
        charges = (
            await self._Charge.select(
                self._Charge.bench_charge_id,
                self._Charge.bench_booking_id,
                self._Charge.description,
                self._Charge.quantity,
                self._Charge.unit_price,
            )
            .where(self._Charge.bench_booking_id.is_in(ids))
            .order_by(self._Charge.bench_charge_id)
        )
        by_booking: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for ch in charges:
            bid = ch.pop("bench_booking_id")
            by_booking[bid].append(ch)
        for b in bookings:
            b["charges"] = by_booking[b["bench_booking_id"]]
        return json.dumps(bookings, default=_json_default).encode("utf-8")

    async def clear_summaries(self) -> None:
        await self._SkuSummary.delete(force=True)

    async def seed_summaries(self, rows: list[SummaryInput]) -> None:
        assert self._engine is not None
        objs = [
            self._SkuSummary(
                bucket_key=r.bucket_key,
                event_count=r.event_count,
                total_amount=r.total_amount,
                avg_amount=r.avg_amount,
            )
            for r in rows
        ]
        async with self._engine.transaction():
            await self._SkuSummary.insert(*objs)

    async def reverse_etl_duckdb(self, buckets_per_cat: int) -> list[SummaryRow]:
        assert self._engine is not None
        events_df = await self.export_events_to_polars()
        con = duckdb.connect()
        try:
            events_rel = con.from_arrow(events_df.to_arrow())
            _ = events_rel
            dicts = con.sql(reverse_etl_duckdb_sql(buckets_per_cat)).pl().to_dicts()
        finally:
            con.close()
        objs = [self._SkuSummary(**d) for d in dicts]
        async with self._engine.transaction():
            rows = (
                await self._SkuSummary.insert(*objs)
                .on_conflict(
                    target=self._SkuSummary.bucket_key,
                    action="DO UPDATE",
                    values=[
                        self._SkuSummary.event_count,
                        self._SkuSummary.total_amount,
                        self._SkuSummary.avg_amount,
                    ],
                )
                .returning(
                    self._SkuSummary.bucket_key,
                    self._SkuSummary.event_count,
                    self._SkuSummary.total_amount,
                )
            )
        return [
            (str(r["bucket_key"]), int(r["event_count"]), Decimal(r["total_amount"])) for r in rows
        ]
