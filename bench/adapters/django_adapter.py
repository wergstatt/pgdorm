"""Django ORM (psycopg v3, persistent connection) benchmark adapter."""

import os
from collections.abc import Sequence
from decimal import Decimal
from typing import Any, ClassVar
from urllib.parse import urlparse

os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"

import django
from django.conf import settings
from django.contrib.postgres.aggregates import JSONBAgg
from django.db import connection, models, transaction
from django.db.models import F, JSONField, OuterRef, Subquery, TextField, Value
from django.db.models.functions import Cast, Coalesce, JSONObject

from bench.adapters._common import rls_setup_ddl
from bench.adapters.everyday_django import DjangoEverydayMixin
from bench.adapters.load_django import DjangoLoadMixin, build_django_load_models
from bench.adapters.pg_native_django import DjangoNativeMixin, build_django_native_models
from bench.adapters.stay_django import DjangoStayMixin, build_django_stay_models
from bench.base import RLS_ROLE, MergeDelta, OrmAdapter
from bench.dataset import (
    BookingInput,
    ChargeInput,
    EventInput,
    FeedItemInput,
    TenantItemInput,
)


class DjangoAdapter(
    DjangoEverydayMixin, DjangoLoadMixin, DjangoNativeMixin, DjangoStayMixin, OrmAdapter
):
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

    def version(self) -> str:
        return django.get_version()

    async def connect(self, dsn: str, schema: str, *, max_size: int = 4) -> None:
        _ = max_size
        self._schema = schema
        parsed = urlparse(dsn)
        options = {
            "options": f"-c search_path={schema}",
            "server_side_binding": True,
        }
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
                        "OPTIONS": options,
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
                    "OPTIONS": options,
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
            ) = DjangoAdapter._cached_models
        connection.ensure_connection()

    def _define_models(self) -> None:
        class _DJEvent(models.Model):
            door_event_id = models.BigAutoField(primary_key=True)
            category = models.TextField()
            code = models.IntegerField()
            amount = models.DecimalField(max_digits=12, decimal_places=2)
            active = models.BooleanField()
            recorded_at = models.DateTimeField()

            class Meta:
                app_label = "bench"
                db_table = "door_event"
                indexes: ClassVar[list[models.Index]] = [
                    models.Index(
                        fields=["-recorded_at", "-door_event_id"],
                        name="idx_dj_door_event_keyset",
                    )
                ]

        class _DJBooking(models.Model):
            checkout_booking_id = models.BigAutoField(primary_key=True)
            reference_code = models.TextField()
            guest_name = models.TextField()
            nights = models.IntegerField()
            total_eur = models.DecimalField(max_digits=12, decimal_places=2)

            class Meta:
                app_label = "bench"
                db_table = "checkout_booking"

        class _DJCharge(models.Model):
            checkout_charge_id = models.BigAutoField(primary_key=True)
            checkout_booking = models.ForeignKey(
                _DJBooking,
                db_column="checkout_booking_id",
                related_name="charges",
                on_delete=models.CASCADE,
                db_index=True,
            )
            description = models.TextField()
            quantity = models.IntegerField()
            unit_price = models.DecimalField(max_digits=12, decimal_places=2)

            class Meta:
                app_label = "bench"
                db_table = "checkout_charge"

        class _DJFeedItem(models.Model):
            rate_feed_id = models.BigAutoField(primary_key=True)
            sku = models.TextField(unique=True)
            label = models.TextField()
            rate = models.DecimalField(max_digits=10, decimal_places=2)
            active = models.BooleanField()

            class Meta:
                app_label = "bench"
                db_table = "rate_feed"

        class _DJTenantItem(models.Model):
            front_desk_note_id = models.BigAutoField(primary_key=True)
            tenant_id = models.TextField()
            code = models.TextField(unique=True)
            balance = models.DecimalField(max_digits=12, decimal_places=2)

            class Meta:
                app_label = "bench"
                db_table = "front_desk_note"
                indexes: ClassVar[list[models.Index]] = [
                    models.Index(fields=["tenant_id", "code"], name="idx_front_desk_note_tc")
                ]

        self._Event = _DJEvent
        self._Booking = _DJBooking
        self._Charge = _DJCharge
        self._FeedItem = _DJFeedItem
        self._TenantItem = _DJTenantItem
        DjangoAdapter._cached_models = (
            _DJEvent,
            _DJBooking,
            _DJCharge,
            _DJFeedItem,
            _DJTenantItem,
        )

    async def setup_schema(self) -> None:
        models_to_create = (
            self._Event,
            self._Booking,
            self._Charge,
            self._FeedItem,
            self._TenantItem,
            *build_django_stay_models(),
            *build_django_native_models(),
            *build_django_load_models(),
        )
        with connection.cursor() as cur:
            cur.execute(f'DROP SCHEMA IF EXISTS "{self._schema}" CASCADE')
            cur.execute(f'CREATE SCHEMA "{self._schema}"')
            cur.execute(f'SET search_path TO "{self._schema}"')
        with connection.schema_editor() as editor:
            for model in models_to_create:
                editor.create_model(model)
        with connection.cursor() as cur:
            for stmt in rls_setup_ddl(self._schema):
                cur.execute(stmt)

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
                        checkout_booking_id=b.checkout_booking_id,
                        description=c.description,
                        quantity=c.quantity,
                        unit_price=c.unit_price,
                    )
                    for c in charges
                ]
            )
        return int(b.checkout_booking_id), len(charges)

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
        # Django's _batched_insert opens its own atomic block only when len(batches) > 1.
        self._Event.objects.bulk_create(objs)
        return len(rows)

    async def in_lookup_events(self, codes: list[int]) -> int:
        assert self._Event is not None
        return len(list(self._Event.objects.filter(code__in=codes)))

    async def bulk_read_events(self) -> Sequence[Any]:
        assert self._Event is not None
        return list(self._Event.objects.order_by("door_event_id"))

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
                    checkout_booking_id=b_obj.checkout_booking_id,
                    description=c.description,
                    quantity=c.quantity,
                    unit_price=c.unit_price,
                )
                for b_obj, (_, chs) in zip(bookings, items, strict=True)
                for c in chs
            ]
            self._Charge.objects.bulk_create(charges, batch_size=1000)

    async def seed_feed_items(self, rows: list[FeedItemInput]) -> None:
        assert self._FeedItem is not None
        objs = [
            self._FeedItem(sku=r.sku, label=r.label, rate=r.rate, active=r.active) for r in rows
        ]
        self._FeedItem.objects.bulk_create(objs, batch_size=1000)

    async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]:
        assert self._FeedItem is not None
        skus = [r.sku for r in feed]
        deltas: list[MergeDelta] = []
        to_update: list[Any] = []
        to_insert: list[Any] = []

        with transaction.atomic():
            existing: dict[str, tuple[int, Decimal]] = {
                sku: (pk, rate)
                for pk, sku, rate in self._FeedItem.objects.filter(sku__in=skus).values_list(
                    "rate_feed_id", "sku", "rate"
                )
            }
            for row in feed:
                if (prev := existing.get(row.sku)) is not None:
                    pk, old_rate = prev
                    deltas.append(("UPDATE", row.sku, Decimal(old_rate), row.rate))
                    to_update.append(
                        self._FeedItem(
                            rate_feed_id=pk,
                            label=row.label,
                            rate=row.rate,
                            active=row.active,
                        )
                    )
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
            rows = list(self._TenantItem.objects.order_by("front_desk_note_id"))
            self._TenantItem.objects.filter(code=target_code).update(balance=F("balance") + delta)
            updated: Any = self._TenantItem.objects.get(code=target_code)
        return len(rows), Decimal(updated.balance)

    async def nested_json_bookings(self) -> bytes:
        assert self._Booking is not None
        assert self._Charge is not None
        empty_array = Value([], output_field=JSONField())
        charges_sub = (
            self._Charge.objects.filter(checkout_booking_id=OuterRef("pk"))
            .values("checkout_booking_id")
            .annotate(
                items=JSONBAgg(
                    JSONObject(
                        checkout_charge_id=F("checkout_charge_id"),
                        description=F("description"),
                        quantity=F("quantity"),
                        unit_price=F("unit_price"),
                    ),
                    order_by="checkout_charge_id",
                )
            )
            .values("items")[:1]
        )
        raw_json: str = self._Booking.objects.annotate(
            obj=JSONObject(
                checkout_booking_id=F("checkout_booking_id"),
                reference_code=F("reference_code"),
                guest_name=F("guest_name"),
                nights=F("nights"),
                total_eur=F("total_eur"),
                charges=Coalesce(Subquery(charges_sub, output_field=JSONField()), empty_array),
            )
        ).aggregate(
            payload=Cast(
                JSONBAgg("obj", order_by="checkout_booking_id", default=empty_array),
                output_field=TextField(),
            )
        )["payload"]
        return raw_json.encode("utf-8")
