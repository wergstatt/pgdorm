"""Django ORM (psycopg v3, persistent connection) benchmark adapter."""

import json
import os
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any, ClassVar
from urllib.parse import urlparse

os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"

import django
import duckdb
import polars as pl
from django.conf import settings
from django.db import connection, models, transaction
from django.db.models import F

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


class DjangoAdapter(OrmAdapter):
    name = "django"
    label = "Django ORM"
    driver = "psycopg3"
    sync_orm = True

    _cached_models: tuple[type[models.Model], ...] | None = None

    def __init__(self) -> None:
        self._schema = ""
        self._Event: type[models.Model] | None = None
        self._Booking: type[models.Model] | None = None
        self._Charge: type[models.Model] | None = None
        self._FeedItem: type[models.Model] | None = None
        self._TenantItem: type[models.Model] | None = None
        self._SkuSummary: type[models.Model] | None = None

    def version(self) -> str:
        return django.get_version()

    async def connect(self, dsn: str, schema: str) -> None:
        self._schema = schema
        parsed = urlparse(dsn)
        if not settings.configured:
            settings.configure(
                INSTALLED_APPS=[],
                DATABASES={
                    "default": {
                        "ENGINE": "django.db.backends.postgresql",
                        "NAME": parsed.path.lstrip("/"),
                        "USER": parsed.username or "postgres",
                        "PASSWORD": parsed.password or "",
                        "HOST": parsed.hostname or "127.0.0.1",
                        "PORT": str(parsed.port or 5432),
                        "CONN_MAX_AGE": None,
                        "OPTIONS": {"options": f"-c search_path={schema}"},
                    }
                },
                USE_TZ=True,
                TIME_ZONE="UTC",
                DEFAULT_AUTO_FIELD="django.db.models.BigAutoField",
            )
            django.setup()
        else:
            connection.close()
            connection.settings_dict.update(
                {
                    "NAME": parsed.path.lstrip("/"),
                    "USER": parsed.username or "postgres",
                    "PASSWORD": parsed.password or "",
                    "HOST": parsed.hostname or "127.0.0.1",
                    "PORT": str(parsed.port or 5432),
                    "CONN_MAX_AGE": None,
                    "OPTIONS": {"options": f"-c search_path={schema}"},
                }
            )

        if DjangoAdapter._cached_models is None:
            self._define_models()
        else:
            (
                self._Event,
                self._Booking,
                self._Charge,
                self._FeedItem,
                self._TenantItem,
                self._SkuSummary,
            ) = DjangoAdapter._cached_models
        connection.ensure_connection()

    def _define_models(self) -> None:
        class _DJEvent(models.Model):
            bench_event_id = models.BigAutoField(primary_key=True)
            category = models.TextField()
            code = models.IntegerField()
            amount = models.DecimalField(max_digits=12, decimal_places=2)
            active = models.BooleanField()
            recorded_at = models.DateTimeField()

            class Meta:
                app_label = "bench"
                db_table = "bench_event"

        class _DJBooking(models.Model):
            bench_booking_id = models.BigAutoField(primary_key=True)
            reference_code = models.TextField()
            guest_name = models.TextField()
            nights = models.IntegerField()
            total_eur = models.DecimalField(max_digits=12, decimal_places=2)

            class Meta:
                app_label = "bench"
                db_table = "bench_booking"

        class _DJCharge(models.Model):
            bench_charge_id = models.BigAutoField(primary_key=True)
            bench_booking = models.ForeignKey(
                _DJBooking,
                db_column="bench_booking_id",
                related_name="charges",
                on_delete=models.CASCADE,
                db_index=True,
            )
            description = models.TextField()
            quantity = models.IntegerField()
            unit_price = models.DecimalField(max_digits=12, decimal_places=2)

            class Meta:
                app_label = "bench"
                db_table = "bench_charge"

        class _DJFeedItem(models.Model):
            bench_feed_item_id = models.BigAutoField(primary_key=True)
            sku = models.TextField(unique=True)
            label = models.TextField()
            rate = models.DecimalField(max_digits=10, decimal_places=2)
            active = models.BooleanField()

            class Meta:
                app_label = "bench"
                db_table = "bench_feed_item"

        class _DJTenantItem(models.Model):
            bench_tenant_item_id = models.BigAutoField(primary_key=True)
            tenant_id = models.TextField()
            code = models.TextField(unique=True)
            balance = models.DecimalField(max_digits=12, decimal_places=2)

            class Meta:
                app_label = "bench"
                db_table = "bench_tenant_item"
                indexes: ClassVar[list[models.Index]] = [
                    models.Index(fields=["tenant_id", "code"], name="idx_bench_tenant_item_tc")
                ]

        class _DJSkuSummary(models.Model):
            bench_sku_summary_id = models.BigAutoField(primary_key=True)
            bucket_key = models.TextField(unique=True)
            event_count = models.IntegerField()
            total_amount = models.DecimalField(max_digits=14, decimal_places=2)
            avg_amount = models.DecimalField(max_digits=12, decimal_places=2)

            class Meta:
                app_label = "bench"
                db_table = "bench_sku_summary"

        self._Event = _DJEvent
        self._Booking = _DJBooking
        self._Charge = _DJCharge
        self._FeedItem = _DJFeedItem
        self._TenantItem = _DJTenantItem
        self._SkuSummary = _DJSkuSummary
        DjangoAdapter._cached_models = (
            _DJEvent,
            _DJBooking,
            _DJCharge,
            _DJFeedItem,
            _DJTenantItem,
            _DJSkuSummary,
        )

    async def setup_schema(self) -> None:
        assert self._Event is not None
        assert self._Booking is not None
        assert self._Charge is not None
        assert self._FeedItem is not None
        assert self._TenantItem is not None
        assert self._SkuSummary is not None
        with connection.cursor() as cur:
            cur.execute(f'DROP SCHEMA IF EXISTS "{self._schema}" CASCADE')
            cur.execute(f'CREATE SCHEMA "{self._schema}"')
            cur.execute(f'SET search_path TO "{self._schema}"')
        with connection.schema_editor() as editor:
            editor.create_model(self._Event)
            editor.create_model(self._Booking)
            editor.create_model(self._Charge)
            editor.create_model(self._FeedItem)
            editor.create_model(self._TenantItem)
            editor.create_model(self._SkuSummary)
        with connection.cursor() as cur:
            cur.execute(f'GRANT USAGE ON SCHEMA "{self._schema}" TO {RLS_ROLE}')
            cur.execute(
                f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA "{self._schema}" '
                f"TO {RLS_ROLE}"
            )
            cur.execute(
                f'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA "{self._schema}" TO {RLS_ROLE}'
            )
            cur.execute(
                f'ALTER TABLE "{self._schema}"."bench_tenant_item" ENABLE ROW LEVEL SECURITY'
            )
            cur.execute(
                f'ALTER TABLE "{self._schema}"."bench_tenant_item" FORCE ROW LEVEL SECURITY'
            )
            cur.execute(
                f'CREATE POLICY tenant_isolation ON "{self._schema}"."bench_tenant_item" '
                "USING (tenant_id = current_setting('app.tenant_id', true)) "
                "WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
            )

    async def close(self) -> None:
        connection.close()

    async def clear_events(self) -> None:
        assert self._Event is not None
        self._Event.objects.all().delete()

    async def clear_bookings(self) -> None:
        assert self._Charge is not None
        assert self._Booking is not None
        self._Charge.objects.all().delete()
        self._Booking.objects.all().delete()

    async def clear_feed_items(self) -> None:
        assert self._FeedItem is not None
        self._FeedItem.objects.all().delete()

    async def tx_checkout(
        self, booking: BookingInput, charges: list[ChargeInput]
    ) -> tuple[int, int]:
        assert self._Booking is not None
        assert self._Charge is not None
        with transaction.atomic():
            b: Any = self._Booking.objects.create(
                reference_code=booking.reference_code,
                guest_name=booking.guest_name,
                nights=booking.nights,
                total_eur=booking.total_eur,
            )
            self._Charge.objects.bulk_create(
                [
                    self._Charge(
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
        assert self._Event is not None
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
        with transaction.atomic():
            self._Event.objects.bulk_create(objs)
        return len(rows)

    async def in_lookup_events(self, codes: list[int]) -> int:
        assert self._Event is not None
        return len(list(self._Event.objects.filter(code__in=codes)))

    async def bulk_read_events(self) -> Sequence[Any]:
        assert self._Event is not None
        return list(self._Event.objects.order_by("bench_event_id"))

    async def api_json_events(self, limit: int) -> bytes:
        assert self._Event is not None
        rows = list(
            self._Event.objects.order_by("bench_event_id").values(
                "bench_event_id", "category", "code", "amount", "active", "recorded_at"
            )[:limit]
        )
        return json.dumps(rows, default=_json_default).encode("utf-8")

    async def seed_bookings_with_charges(
        self, items: list[tuple[BookingInput, list[ChargeInput]]]
    ) -> None:
        assert self._Booking is not None
        assert self._Charge is not None
        with transaction.atomic():
            bookings: Any = self._Booking.objects.bulk_create(
                [
                    self._Booking(
                        reference_code=b.reference_code,
                        guest_name=b.guest_name,
                        nights=b.nights,
                        total_eur=b.total_eur,
                    )
                    for b, _ in items
                ]
            )
            charges = [
                self._Charge(
                    bench_booking_id=b_obj.bench_booking_id,
                    description=c.description,
                    quantity=c.quantity,
                    unit_price=c.unit_price,
                )
                for b_obj, (_, chs) in zip(bookings, items, strict=True)
                for c in chs
            ]
            self._Charge.objects.bulk_create(charges, batch_size=1000)

    async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
        assert self._Booking is not None
        bookings: Any = list(
            self._Booking.objects.prefetch_related("charges").order_by("bench_booking_id")
        )
        return [(b.reference_code, len(list(b.charges.all()))) for b in bookings]

    async def export_events_to_polars(self) -> pl.DataFrame:
        assert self._Event is not None
        rows = list(
            self._Event.objects.order_by("bench_event_id").values(
                "bench_event_id", "category", "code", "amount", "active", "recorded_at"
            )
        )
        return pl.DataFrame(rows)

    async def ingest_events_from_polars(self, df: pl.DataFrame) -> int:
        assert self._Event is not None
        objs = [self._Event(**row) for row in df.iter_rows(named=True)]
        with transaction.atomic():
            self._Event.objects.bulk_create(objs)
        return df.height

    async def seed_feed_items(self, rows: list[FeedItemInput]) -> None:
        assert self._FeedItem is not None
        objs = [
            self._FeedItem(sku=r.sku, label=r.label, rate=r.rate, active=r.active) for r in rows
        ]
        with transaction.atomic():
            self._FeedItem.objects.bulk_create(objs, batch_size=1000)

    async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]:
        assert self._FeedItem is not None
        skus = [r.sku for r in feed]
        deltas: list[MergeDelta] = []
        to_update: list[Any] = []
        to_insert: list[Any] = []

        with transaction.atomic():
            existing: dict[str, Any] = {
                item.sku: item for item in self._FeedItem.objects.filter(sku__in=skus)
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
                        self._FeedItem(
                            sku=row.sku,
                            label=row.label,
                            rate=row.rate,
                            active=row.active,
                        )
                    )
            if to_update:
                self._FeedItem.objects.bulk_update(
                    to_update, ["label", "rate", "active"], batch_size=500
                )
            if to_insert:
                self._FeedItem.objects.bulk_create(to_insert, batch_size=1000)

        return deltas

    async def clear_tenant_items(self) -> None:
        assert self._TenantItem is not None
        self._TenantItem.objects.all().delete()

    async def seed_tenant_items(self, rows: list[TenantItemInput]) -> None:
        assert self._TenantItem is not None
        objs = [
            self._TenantItem(tenant_id=r.tenant_id, code=r.code, balance=r.balance) for r in rows
        ]
        with transaction.atomic():
            self._TenantItem.objects.bulk_create(objs)

    async def rls_tenant_request(
        self, tenant_id: str, target_code: str, delta: Decimal
    ) -> tuple[int, Decimal]:
        assert self._TenantItem is not None
        with transaction.atomic():
            with connection.cursor() as cur:
                cur.execute(
                    "SELECT set_config('role', %s, true), set_config('app.tenant_id', %s, true)",
                    [RLS_ROLE, tenant_id],
                )
            rows = list(self._TenantItem.objects.order_by("bench_tenant_item_id"))
            self._TenantItem.objects.filter(code=target_code).update(balance=F("balance") + delta)
            updated: Any = self._TenantItem.objects.get(code=target_code)
        return len(rows), Decimal(updated.balance)

    async def nested_json_bookings(self) -> bytes:
        assert self._Booking is not None
        bookings: Any = list(
            self._Booking.objects.prefetch_related("charges").order_by("bench_booking_id")
        )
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
                    for c in b.charges.all()
                ],
            }
            for b in bookings
        ]
        return json.dumps(payload, default=_json_default).encode("utf-8")

    async def clear_summaries(self) -> None:
        assert self._SkuSummary is not None
        self._SkuSummary.objects.all().delete()

    async def seed_summaries(self, rows: list[SummaryInput]) -> None:
        assert self._SkuSummary is not None
        objs = [
            self._SkuSummary(
                bucket_key=r.bucket_key,
                event_count=r.event_count,
                total_amount=r.total_amount,
                avg_amount=r.avg_amount,
            )
            for r in rows
        ]
        with transaction.atomic():
            self._SkuSummary.objects.bulk_create(objs)

    async def reverse_etl_duckdb(self, buckets_per_cat: int) -> list[SummaryRow]:
        assert self._SkuSummary is not None
        events_df = await self.export_events_to_polars()
        con = duckdb.connect()
        try:
            events_rel = con.from_arrow(events_df.to_arrow())
            _ = events_rel
            dicts = con.sql(reverse_etl_duckdb_sql(buckets_per_cat)).pl().to_dicts()
        finally:
            con.close()
        objs = [self._SkuSummary(**d) for d in dicts]
        with transaction.atomic():
            self._SkuSummary.objects.bulk_create(
                objs,
                update_conflicts=True,
                unique_fields=["bucket_key"],
                update_fields=["event_count", "total_amount", "avg_amount"],
            )
            rows = list(
                self._SkuSummary.objects.order_by("bucket_key").values_list(
                    "bucket_key", "event_count", "total_amount"
                )
            )
        return [(str(k), int(cnt), Decimal(tot)) for k, cnt, tot in rows]
