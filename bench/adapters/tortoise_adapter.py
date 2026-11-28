"""Tortoise ORM (asyncpg) benchmark adapter."""

import json
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlparse

import duckdb
import polars as pl
import tortoise
from tortoise import Tortoise, fields
from tortoise.expressions import F
from tortoise.models import Model
from tortoise.transactions import in_transaction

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


class _TEvent(Model):
    bench_event_id = fields.BigIntField(primary_key=True)
    category = fields.TextField()
    code = fields.IntField()
    amount = fields.DecimalField(max_digits=12, decimal_places=2)
    active = fields.BooleanField()
    recorded_at = fields.DatetimeField()

    class Meta:
        table = "bench_event"


class _TBooking(Model):
    bench_booking_id = fields.BigIntField(primary_key=True)
    reference_code = fields.TextField()
    guest_name = fields.TextField()
    nights = fields.IntField()
    total_eur = fields.DecimalField(max_digits=12, decimal_places=2)

    charges: fields.ReverseRelation[_TCharge]

    class Meta:
        table = "bench_booking"


class _TCharge(Model):
    bench_charge_id = fields.BigIntField(primary_key=True)
    bench_booking = fields.ForeignKeyField(
        "bench._TBooking",
        source_field="bench_booking_id",
        related_name="charges",
        on_delete=fields.CASCADE,
        db_index=True,
    )
    description = fields.TextField()
    quantity = fields.IntField()
    unit_price = fields.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        table = "bench_charge"


class _TFeedItem(Model):
    bench_feed_item_id = fields.BigIntField(primary_key=True)
    sku = fields.CharField(max_length=64, unique=True)
    label = fields.TextField()
    rate = fields.DecimalField(max_digits=10, decimal_places=2)
    active = fields.BooleanField()

    class Meta:
        table = "bench_feed_item"


class _TTenantItem(Model):
    bench_tenant_item_id = fields.BigIntField(primary_key=True)
    tenant_id = fields.CharField(max_length=64)
    code = fields.CharField(max_length=64, unique=True)
    balance = fields.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        table = "bench_tenant_item"
        indexes = (("tenant_id", "code"),)


class _TSkuSummary(Model):
    bench_sku_summary_id = fields.BigIntField(primary_key=True)
    bucket_key = fields.CharField(max_length=64, unique=True)
    event_count = fields.IntField()
    total_amount = fields.DecimalField(max_digits=14, decimal_places=2)
    avg_amount = fields.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        table = "bench_sku_summary"


def _json_default(obj: Any) -> str:
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, datetime):
        return obj.isoformat()
    raise TypeError(f"Unserializable type: {type(obj)}")


class TortoiseAdapter(OrmAdapter):
    name = "tortoise"
    label = "Tortoise ORM"
    driver = "asyncpg"

    def __init__(self) -> None:
        self._schema = ""

    def version(self) -> str:
        return tortoise.__version__

    async def connect(self, dsn: str, schema: str) -> None:
        self._schema = schema
        parsed = urlparse(dsn)
        config = {
            "connections": {
                "default": {
                    "engine": "tortoise.backends.asyncpg",
                    "credentials": {
                        "host": parsed.hostname or "127.0.0.1",
                        "port": parsed.port or 5432,
                        "user": parsed.username or "postgres",
                        "password": parsed.password or "",
                        "database": parsed.path.lstrip("/"),
                        "schema": schema,
                        "maxsize": 4,
                    },
                }
            },
            "apps": {
                "bench": {
                    "models": ["bench.adapters.tortoise_adapter"],
                    "default_connection": "default",
                }
            },
            "use_tz": True,
            "timezone": "UTC",
        }
        await Tortoise.init(config=config)

    async def setup_schema(self) -> None:
        conn = Tortoise.get_connection("default")
        await conn.execute_script(
            f'DROP SCHEMA IF EXISTS "{self._schema}" CASCADE; '
            f'CREATE SCHEMA "{self._schema}"; '
            f'SET search_path TO "{self._schema}";'
        )
        await Tortoise.generate_schemas()
        await conn.execute_script(
            f'GRANT USAGE ON SCHEMA "{self._schema}" TO {RLS_ROLE}; '
            f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA "{self._schema}" '
            f"TO {RLS_ROLE}; "
            f'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA "{self._schema}" TO {RLS_ROLE}; '
            f'ALTER TABLE "{self._schema}"."bench_tenant_item" ENABLE ROW LEVEL SECURITY; '
            f'ALTER TABLE "{self._schema}"."bench_tenant_item" FORCE ROW LEVEL SECURITY; '
            f'CREATE POLICY tenant_isolation ON "{self._schema}"."bench_tenant_item" '
            "USING (tenant_id = current_setting('app.tenant_id', true)) "
            "WITH CHECK (tenant_id = current_setting('app.tenant_id', true));"
        )

    async def close(self) -> None:
        await Tortoise.close_connections()

    async def clear_events(self) -> None:
        await _TEvent.all().delete()

    async def clear_bookings(self) -> None:
        await _TCharge.all().delete()
        await _TBooking.all().delete()

    async def clear_feed_items(self) -> None:
        await _TFeedItem.all().delete()

    async def tx_checkout(
        self, booking: BookingInput, charges: list[ChargeInput]
    ) -> tuple[int, int]:
        async with in_transaction():
            b = await _TBooking.create(
                reference_code=booking.reference_code,
                guest_name=booking.guest_name,
                nights=booking.nights,
                total_eur=booking.total_eur,
            )
            await _TCharge.bulk_create(
                [
                    _TCharge(
                        bench_booking_id=b.bench_booking_id,
                        description=c.description,
                        quantity=c.quantity,
                        unit_price=c.unit_price,
                    )
                    for c in charges
                ]
            )
        return int(b.bench_booking_id), len(charges)

    async def bulk_insert_events(self, rows: list[EventInput]) -> int:
        objs = [
            _TEvent(
                category=r.category,
                code=r.code,
                amount=r.amount,
                active=r.active,
                recorded_at=r.recorded_at,
            )
            for r in rows
        ]
        async with in_transaction():
            await _TEvent.bulk_create(objs)
        return len(rows)

    async def in_lookup_events(self, codes: list[int]) -> int:
        rows = await _TEvent.filter(code__in=codes)
        return len(rows)

    async def bulk_read_events(self) -> Sequence[Any]:
        return await _TEvent.all().order_by("bench_event_id")

    async def api_json_events(self, limit: int) -> bytes:
        rows = (
            await _TEvent.all()
            .order_by("bench_event_id")
            .limit(limit)
            .values("bench_event_id", "category", "code", "amount", "active", "recorded_at")
        )
        return json.dumps(rows, default=_json_default).encode("utf-8")

    async def seed_bookings_with_charges(
        self, items: list[tuple[BookingInput, list[ChargeInput]]]
    ) -> None:
        async with in_transaction():
            bookings = [
                _TBooking(
                    reference_code=b.reference_code,
                    guest_name=b.guest_name,
                    nights=b.nights,
                    total_eur=b.total_eur,
                )
                for b, _ in items
            ]
            await _TBooking.bulk_create(bookings, batch_size=500)
            loaded = await _TBooking.all().order_by("bench_booking_id")
            charges = [
                _TCharge(
                    bench_booking_id=b_obj.bench_booking_id,
                    description=c.description,
                    quantity=c.quantity,
                    unit_price=c.unit_price,
                )
                for b_obj, (_, chs) in zip(loaded, items, strict=True)
                for c in chs
            ]
            await _TCharge.bulk_create(charges, batch_size=1000)

    async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
        bookings = await _TBooking.all().prefetch_related("charges").order_by("bench_booking_id")
        return [(b.reference_code, len(b.charges)) for b in bookings]

    async def export_events_to_polars(self) -> pl.DataFrame:
        rows = (
            await _TEvent.all()
            .order_by("bench_event_id")
            .values("bench_event_id", "category", "code", "amount", "active", "recorded_at")
        )
        return pl.DataFrame(rows)

    async def ingest_events_from_polars(self, df: pl.DataFrame) -> int:
        objs = [_TEvent(**row) for row in df.iter_rows(named=True)]
        async with in_transaction():
            await _TEvent.bulk_create(objs)
        return df.height

    async def seed_feed_items(self, rows: list[FeedItemInput]) -> None:
        objs = [_TFeedItem(sku=r.sku, label=r.label, rate=r.rate, active=r.active) for r in rows]
        async with in_transaction():
            await _TFeedItem.bulk_create(objs, batch_size=1000)

    async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]:
        skus = [r.sku for r in feed]
        deltas: list[MergeDelta] = []
        to_update: list[_TFeedItem] = []
        to_insert: list[_TFeedItem] = []

        async with in_transaction():
            existing = {item.sku: item for item in await _TFeedItem.filter(sku__in=skus)}
            for row in feed:
                if (prev := existing.get(row.sku)) is not None:
                    deltas.append(("UPDATE", row.sku, Decimal(prev.rate), row.rate))
                    prev.label = row.label
                    prev.rate = row.rate
                    prev.active = row.active
                    to_update.append(prev)
                else:
                    deltas.append(("INSERT", row.sku, None, row.rate))
                    to_insert.append(
                        _TFeedItem(
                            sku=row.sku,
                            label=row.label,
                            rate=row.rate,
                            active=row.active,
                        )
                    )
            if to_update:
                await _TFeedItem.bulk_update(
                    to_update, fields=["label", "rate", "active"], batch_size=500
                )
            if to_insert:
                await _TFeedItem.bulk_create(to_insert, batch_size=1000)

        return deltas

    async def clear_tenant_items(self) -> None:
        await _TTenantItem.all().delete()

    async def seed_tenant_items(self, rows: list[TenantItemInput]) -> None:
        objs = [_TTenantItem(tenant_id=r.tenant_id, code=r.code, balance=r.balance) for r in rows]
        async with in_transaction():
            await _TTenantItem.bulk_create(objs)

    async def rls_tenant_request(
        self, tenant_id: str, target_code: str, delta: Decimal
    ) -> tuple[int, Decimal]:
        async with in_transaction() as conn:
            await conn.execute_query(
                "SELECT set_config('role', $1, true), set_config('app.tenant_id', $2, true)",
                [RLS_ROLE, tenant_id],
            )
            rows = await _TTenantItem.all().using_db(conn).order_by("bench_tenant_item_id")
            await (
                _TTenantItem.filter(code=target_code)
                .using_db(conn)
                .update(balance=F("balance") + delta)
            )
            updated = await _TTenantItem.get(code=target_code).using_db(conn)
        return len(rows), Decimal(updated.balance)

    async def nested_json_bookings(self) -> bytes:
        bookings = await _TBooking.all().prefetch_related("charges").order_by("bench_booking_id")
        payload = [
            {
                "bench_booking_id": b.bench_booking_id,
                "reference_code": b.reference_code,
                "guest_name": b.guest_name,
                "nights": b.nights,
                "total_eur": b.total_eur,
                "charges": [
                    {
                        "bench_charge_id": c.bench_charge_id,
                        "description": c.description,
                        "quantity": c.quantity,
                        "unit_price": c.unit_price,
                    }
                    for c in b.charges
                ],
            }
            for b in bookings
        ]
        return json.dumps(payload, default=_json_default).encode("utf-8")

    async def clear_summaries(self) -> None:
        await _TSkuSummary.all().delete()

    async def seed_summaries(self, rows: list[SummaryInput]) -> None:
        objs = [
            _TSkuSummary(
                bucket_key=r.bucket_key,
                event_count=r.event_count,
                total_amount=r.total_amount,
                avg_amount=r.avg_amount,
            )
            for r in rows
        ]
        async with in_transaction():
            await _TSkuSummary.bulk_create(objs)

    async def reverse_etl_duckdb(self, buckets_per_cat: int) -> list[SummaryRow]:
        events_df = await self.export_events_to_polars()
        con = duckdb.connect()
        try:
            events_rel = con.from_arrow(events_df.to_arrow())
            _ = events_rel
            dicts = con.sql(reverse_etl_duckdb_sql(buckets_per_cat)).pl().to_dicts()
        finally:
            con.close()
        objs = [_TSkuSummary(**d) for d in dicts]
        async with in_transaction() as conn:
            await _TSkuSummary.bulk_create(
                objs,
                on_conflict=["bucket_key"],
                update_fields=["event_count", "total_amount", "avg_amount"],
                using_db=conn,
            )
            rows = (
                await _TSkuSummary.all()
                .using_db(conn)
                .order_by("bucket_key")
                .values_list("bucket_key", "event_count", "total_amount")
            )
        return [(str(k), int(cnt), Decimal(tot)) for k, cnt, tot in rows]
