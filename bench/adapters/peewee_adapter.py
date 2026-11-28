"""Peewee (psycopg v3) benchmark adapter."""

import json
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlparse

import peewee as pw
import polars as pl

from bench.base import MergeDelta, OrmAdapter
from bench.dataset import BookingInput, ChargeInput, EventInput, FeedItemInput

_DB_PROXY = pw.DatabaseProxy()


class _PWBase(pw.Model):
    class Meta:
        database = _DB_PROXY


class _PWEvent(_PWBase):
    bench_event_id = pw.BigAutoField()
    category = pw.TextField()
    code = pw.IntegerField()
    amount = pw.DecimalField(max_digits=12, decimal_places=2)
    active = pw.BooleanField()
    recorded_at = pw.DateTimeField()

    class Meta:
        table_name = "bench_event"


class _PWBooking(_PWBase):
    bench_booking_id = pw.BigAutoField()
    reference_code = pw.TextField()
    guest_name = pw.TextField()
    nights = pw.IntegerField()
    total_eur = pw.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        table_name = "bench_booking"


class _PWCharge(_PWBase):
    bench_charge_id = pw.BigAutoField()
    bench_booking = pw.ForeignKeyField(
        _PWBooking,
        column_name="bench_booking_id",
        backref="charges",
        on_delete="CASCADE",
        index=True,
    )
    description = pw.TextField()
    quantity = pw.IntegerField()
    unit_price = pw.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        table_name = "bench_charge"


class _PWFeedItem(_PWBase):
    bench_feed_item_id = pw.BigAutoField()
    sku = pw.TextField(unique=True)
    label = pw.TextField()
    rate = pw.DecimalField(max_digits=10, decimal_places=2)
    active = pw.BooleanField()

    class Meta:
        table_name = "bench_feed_item"


def _json_default(obj: Any) -> str:
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, datetime):
        return obj.isoformat()
    raise TypeError(f"Unserializable type: {type(obj)}")


class PeeweeAdapter(OrmAdapter):
    name = "peewee"
    label = "Peewee"
    driver = "psycopg3"
    sync_orm = True

    def __init__(self) -> None:
        self._db: pw.PostgresqlDatabase | None = None
        self._schema = ""

    def version(self) -> str:
        return pw.__version__

    async def connect(self, dsn: str, schema: str) -> None:
        self._schema = schema
        parsed = urlparse(dsn)
        self._db = pw.PostgresqlDatabase(
            parsed.path.lstrip("/"),
            user=parsed.username,
            password=parsed.password,
            host=parsed.hostname or "127.0.0.1",
            port=parsed.port or 5432,
            prefer_psycopg3=True,
            options=f"-c search_path={schema}",
        )
        _DB_PROXY.initialize(self._db)
        self._db.connect()

    async def setup_schema(self) -> None:
        assert self._db is not None
        self._db.execute_sql(f'DROP SCHEMA IF EXISTS "{self._schema}" CASCADE')
        self._db.execute_sql(f'CREATE SCHEMA "{self._schema}"')
        self._db.execute_sql(f'SET search_path TO "{self._schema}"')
        self._db.create_tables([_PWEvent, _PWBooking, _PWCharge, _PWFeedItem])

    async def close(self) -> None:
        if self._db is not None:
            if not self._db.is_closed():
                self._db.close()
            self._db = None

    async def clear_events(self) -> None:
        _PWEvent.delete().execute()

    async def clear_bookings(self) -> None:
        _PWCharge.delete().execute()
        _PWBooking.delete().execute()

    async def clear_feed_items(self) -> None:
        _PWFeedItem.delete().execute()

    async def tx_checkout(
        self, booking: BookingInput, charges: list[ChargeInput]
    ) -> tuple[int, int]:
        assert self._db is not None
        with self._db.atomic():
            b = _PWBooking.create(
                reference_code=booking.reference_code,
                guest_name=booking.guest_name,
                nights=booking.nights,
                total_eur=booking.total_eur,
            )
            _PWCharge.insert_many(
                [
                    {
                        "bench_booking": b.bench_booking_id,
                        "description": c.description,
                        "quantity": c.quantity,
                        "unit_price": c.unit_price,
                    }
                    for c in charges
                ]
            ).execute()
        return int(b.bench_booking_id), len(charges)

    async def bulk_insert_events(self, rows: list[EventInput]) -> int:
        assert self._db is not None
        dicts = [
            {
                "category": r.category,
                "code": r.code,
                "amount": r.amount,
                "active": r.active,
                "recorded_at": r.recorded_at,
            }
            for r in rows
        ]
        with self._db.atomic():
            # 10k rows * 5 cols = 50,000 params (< 65,535 PG wire parameter limit).
            for batch in pw.chunked(dicts, 10_000):
                _PWEvent.insert_many(batch).execute()
        return len(rows)

    async def in_lookup_events(self, codes: list[int]) -> int:
        return len(list(_PWEvent.select().where(_PWEvent.code.in_(codes))))

    async def bulk_read_events(self) -> Sequence[Any]:
        return list(_PWEvent.select().order_by(_PWEvent.bench_event_id))

    async def api_json_events(self, limit: int) -> bytes:
        rows = list(_PWEvent.select().order_by(_PWEvent.bench_event_id).limit(limit).dicts())
        return json.dumps(rows, default=_json_default).encode("utf-8")

    async def seed_bookings_with_charges(
        self, items: list[tuple[BookingInput, list[ChargeInput]]]
    ) -> None:
        assert self._db is not None
        with self._db.atomic():
            booking_dicts = [
                {
                    "reference_code": b.reference_code,
                    "guest_name": b.guest_name,
                    "nights": b.nights,
                    "total_eur": b.total_eur,
                }
                for b, _ in items
            ]
            ids = [
                row[0]
                for row in _PWBooking.insert_many(booking_dicts)
                .returning(_PWBooking.bench_booking_id)
                .tuples()
                .execute()
            ]
            charge_dicts = [
                {
                    "bench_booking": bid,
                    "description": c.description,
                    "quantity": c.quantity,
                    "unit_price": c.unit_price,
                }
                for bid, (_, charges) in zip(ids, items, strict=True)
                for c in charges
            ]
            for batch in pw.chunked(charge_dicts, 1000):
                _PWCharge.insert_many(batch).execute()

    async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
        bookings = pw.prefetch(
            _PWBooking.select().order_by(_PWBooking.bench_booking_id),
            _PWCharge.select(),
        )
        return [(b.reference_code, len(b.charges)) for b in bookings]

    async def export_events_to_polars(self) -> pl.DataFrame:
        rows = list(_PWEvent.select().order_by(_PWEvent.bench_event_id).dicts())
        return pl.DataFrame(rows)

    async def ingest_events_from_polars(self, df: pl.DataFrame) -> int:
        assert self._db is not None
        dicts = df.to_dicts()
        with self._db.atomic():
            for batch in pw.chunked(dicts, 10_000):
                _PWEvent.insert_many(batch).execute()
        return df.height

    async def seed_feed_items(self, rows: list[FeedItemInput]) -> None:
        assert self._db is not None
        dicts = [{"sku": r.sku, "label": r.label, "rate": r.rate, "active": r.active} for r in rows]
        with self._db.atomic():
            for batch in pw.chunked(dicts, 1000):
                _PWFeedItem.insert_many(batch).execute()

    async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]:
        assert self._db is not None
        skus = [r.sku for r in feed]
        deltas: list[MergeDelta] = []
        to_update: list[_PWFeedItem] = []
        to_insert: list[dict[str, Any]] = []

        with self._db.atomic():
            existing = {
                item.sku: item for item in _PWFeedItem.select().where(_PWFeedItem.sku.in_(skus))
            }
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
                        {
                            "sku": row.sku,
                            "label": row.label,
                            "rate": row.rate,
                            "active": row.active,
                        }
                    )
            if to_update:
                _PWFeedItem.bulk_update(
                    to_update,
                    fields=[_PWFeedItem.label, _PWFeedItem.rate, _PWFeedItem.active],
                    batch_size=500,
                )
            if to_insert:
                for batch in pw.chunked(to_insert, 1000):
                    _PWFeedItem.insert_many(batch).execute()

        return deltas
