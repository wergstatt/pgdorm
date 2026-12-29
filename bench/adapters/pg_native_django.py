"""PostgreSQL-native expansion benchmarks mixin for Django ORM."""
# ruff: noqa: DJ001, DJ008

from collections.abc import Sequence
from datetime import datetime
from functools import cache
from typing import Any, ClassVar

from django.contrib.postgres.fields import ArrayField
from django.db import models, transaction
from django.db.models import Q

from bench.adapters.pg_native_sa import (
    SaBookingM2mOut,
    _BookingCoreOut,
    _DormOut,
    _GuestOut,
    _PaymentOut,
    _RoomOut,
)
from bench.adapters.stay_django import build_django_stay_models
from bench.dataset import AuditEnvelopeInput, EnvelopePayload, FeedItemInput, FeedUpdateInput
from bench.pg_native_dataset import (
    JobTaskInput,
    TariffQuoteInput,
    make_booking_companions,
)
from bench.stay_graph import BookingStatus


class _EnvelopeJsonField(models.JSONField):
    def from_db_value(self, value: Any, expression: Any, connection: Any) -> Any:
        parsed = super().from_db_value(value, expression, connection)
        if parsed is None or isinstance(parsed, EnvelopePayload):
            return parsed
        return EnvelopePayload.model_validate(parsed)


@cache
def build_django_native_models() -> tuple[Any, ...]:
    _, _, _, dj_guest, dj_booking, _, _, _ = build_django_stay_models()

    class DjJobTask(models.Model):
        job_task_id = models.BigAutoField(primary_key=True)
        queue_name = models.TextField()
        payload = models.TextField()
        claimed_by = models.TextField(null=True, default=None)
        state_code = models.IntegerField(default=0)

        class Meta:
            app_label = "bench"
            db_table = "job_task"
            indexes: ClassVar[list[models.Index]] = [
                models.Index(
                    fields=["queue_name", "state_code", "job_task_id"],
                    name="idx_dj_job_task_queue",
                )
            ]

    class DjTariffQuote(models.Model):
        tariff_quote_id = models.BigAutoField(primary_key=True)
        site_num = models.IntegerField()
        effective_at = models.DateTimeField()
        nightly_rate = models.DecimalField(max_digits=10, decimal_places=2)

        class Meta:
            app_label = "bench"
            db_table = "tariff_quote"
            indexes: ClassVar[list[models.Index]] = [
                models.Index(fields=["site_num", "effective_at"], name="idx_dj_tariff_site_eff"),
            ]

    class DjBookingCompanion(models.Model):
        booking_companion_id = models.BigAutoField(primary_key=True)
        booking = models.ForeignKey(
            dj_booking, on_delete=models.CASCADE, db_column="booking_id", related_name="comp_links"
        )
        guest = models.ForeignKey(dj_guest, on_delete=models.CASCADE, db_column="guest_id")

        class Meta:
            app_label = "bench"
            db_table = "booking_companion"

    class DjAuditEnvelope(models.Model):
        audit_envelope_id = models.BigAutoField(primary_key=True)
        trace_id = models.UUIDField()
        source = models.TextField()
        severity = models.IntegerField()
        tags = ArrayField(models.TextField())
        payload = _EnvelopeJsonField()
        created_at = models.DateTimeField()

        class Meta:
            app_label = "bench"
            db_table = "audit_envelope"
            indexes: ClassVar[list[models.Index]] = [
                models.Index(fields=["source", "severity"], name="idx_dj_audit_env_src_sev"),
            ]

    return (DjJobTask, DjTariffQuote, DjBookingCompanion, DjAuditEnvelope)


class DjangoNativeMixin:
    _FeedItem: Any
    _Event: Any

    async def get_or_create_feed_items(self, batch: list[FeedItemInput]) -> list[tuple[int, str]]:
        assert self._FeedItem is not None
        objs = [
            self._FeedItem(sku=r.sku, label=r.label, rate=r.rate, active=r.active) for r in batch
        ]
        skus = [r.sku for r in batch]
        with transaction.atomic():
            self._FeedItem.objects.bulk_create(objs, ignore_conflicts=True)
            rows = list(
                self._FeedItem.objects.filter(sku__in=skus).values_list("rate_feed_id", "sku")
            )
        return [(int(rid), str(sku)) for rid, sku in rows]

    async def clear_job_tasks(self) -> None:
        task_m, _, _, _ = build_django_native_models()
        task_m.objects.all().delete()

    async def seed_job_tasks(self, tasks: list[JobTaskInput]) -> None:
        task_m, _, _, _ = build_django_native_models()
        task_m.objects.bulk_create(
            [
                task_m(queue_name=t.queue_name, payload=t.payload, state_code=t.state_code)
                for t in tasks
            ]
        )

    async def reset_claimed_tasks(self) -> None:
        task_m, _, _, _ = build_django_native_models()
        task_m.objects.exclude(state_code=0).update(claimed_by=None, state_code=0)

    async def claim_job_batch(
        self, queue_name: str, worker_id: str, limit: int
    ) -> list[tuple[int, str]]:
        task_m, _, _, _ = build_django_native_models()
        with transaction.atomic():
            claimed = list(
                task_m.objects.select_for_update(skip_locked=True)
                .filter(queue_name=queue_name, state_code=0)
                .order_by("job_task_id")
                .values_list("job_task_id", "payload")[:limit]
            )
            if not claimed:
                return []
            ids = [tid for tid, _ in claimed]
            task_m.objects.filter(job_task_id__in=ids).update(claimed_by=worker_id, state_code=1)
        return [(int(tid), str(payload)) for tid, payload in claimed]

    async def clear_booking_companions(self) -> None:
        _, _, comp_m, _ = build_django_native_models()
        comp_m.objects.all().delete()

    async def seed_booking_companions(self, companions_per_booking: int) -> None:
        _, _, _, guest_m, bk_m, _, _, _ = build_django_stay_models()
        _, _, comp_m, _ = build_django_native_models()
        bk_ids = list(bk_m.objects.order_by("booking_id").values_list("booking_id", flat=True))
        guest_ids = list(guest_m.objects.order_by("guest_id").values_list("guest_id", flat=True))
        pairs = make_booking_companions(len(bk_ids), len(guest_ids), companions_per_booking)
        comp_m.objects.bulk_create(
            [comp_m(booking_id=bk_ids[b], guest_id=guest_ids[g]) for b, g in pairs]
        )

    async def load_nested_m2m_bookings(self) -> Sequence[Any]:
        _, _, _, _, _, asn_m, _, pm_m = build_django_stay_models()
        _, _, comp_m, _ = build_django_native_models()
        asns = list(
            asn_m.objects.filter(booking__status_id=int(BookingStatus.CONFIRMED))
            .values(
                "booking_id",
                "booking__guest_id",
                "booking__reference_code",
                "booking__status_id",
                "booking__nights",
                "booking__guest__first_name",
                "booking__guest__last_name",
                "booking__guest__loyalty_tier_id",
                "room_id",
                "room__dormitory_id",
                "room__number",
                "room__floor",
                "room__dormitory__region_id",
                "room__dormitory__name",
            )
            .order_by("booking_id")
        )
        bk_ids = [r["booking_id"] for r in asns]
        pm_map: dict[int, list[_PaymentOut]] = {}
        for pm in (
            pm_m.objects.filter(booking_id__in=bk_ids)
            .values("payment_id", "booking_id", "payment_method_id", "amount")
            .order_by("payment_id")
        ):
            pm_map.setdefault(pm["booking_id"], []).append(_PaymentOut(**pm))
        comp_map: dict[int, list[_GuestOut]] = {}
        for link in (
            comp_m.objects.filter(booking_id__in=bk_ids)
            .values(
                "booking_id",
                "guest_id",
                "guest__first_name",
                "guest__last_name",
                "guest__loyalty_tier_id",
            )
            .order_by("guest_id")
        ):
            comp_map.setdefault(link["booking_id"], []).append(
                _GuestOut(
                    guest_id=link["guest_id"],
                    first_name=link["guest__first_name"],
                    last_name=link["guest__last_name"],
                    loyalty_tier_id=link["guest__loyalty_tier_id"],
                )
            )
        return [
            SaBookingM2mOut(
                booking=_BookingCoreOut(
                    booking_id=r["booking_id"],
                    guest_id=r["booking__guest_id"],
                    reference_code=r["booking__reference_code"],
                    status_id=r["booking__status_id"],
                    nights=r["booking__nights"],
                ),
                lead=_GuestOut(
                    guest_id=r["booking__guest_id"],
                    first_name=r["booking__guest__first_name"],
                    last_name=r["booking__guest__last_name"],
                    loyalty_tier_id=r["booking__guest__loyalty_tier_id"],
                ),
                room=_RoomOut(
                    room_id=r["room_id"],
                    dormitory_id=r["room__dormitory_id"],
                    number=r["room__number"],
                    floor=r["room__floor"],
                ),
                dormitory=_DormOut(
                    dormitory_id=r["room__dormitory_id"],
                    region_id=r["room__dormitory__region_id"],
                    name=r["room__dormitory__name"],
                ),
                companions=comp_map.get(r["booking_id"], []),
                payments=pm_map.get(r["booking_id"], []),
            )
            for r in asns
        ]

    async def clear_tariff_data(self) -> None:
        _, q_m, _, _ = build_django_native_models()
        q_m.objects.all().delete()

    async def seed_tariff_quotes(self, quotes: list[TariffQuoteInput]) -> None:
        _, q_m, _, _ = build_django_native_models()
        q_m.objects.bulk_create(
            [
                q_m(
                    site_num=q.site_num,
                    effective_at=q.effective_at,
                    nightly_rate=q.nightly_rate,
                )
                for q in quotes
            ],
            batch_size=2000,
        )

    async def query_latest_tariffs(self) -> Sequence[Any]:
        _, q_m, _, _ = build_django_native_models()
        return list(q_m.objects.order_by("site_num", "-effective_at").distinct("site_num"))

    async def list_feed_item_ids(self) -> list[int]:
        assert self._FeedItem is not None
        return [
            int(fid)
            for fid in self._FeedItem.objects.order_by("rate_feed_id").values_list(
                "rate_feed_id", flat=True
            )
        ]

    async def bulk_update_feed_items(self, updates: list[FeedUpdateInput]) -> int:
        assert self._FeedItem is not None
        objs = [
            self._FeedItem(
                rate_feed_id=u.rate_feed_id,
                label=u.label,
                rate=u.rate,
                active=u.active,
            )
            for u in updates
        ]
        with transaction.atomic():
            self._FeedItem.objects.bulk_update(objs, ["label", "rate", "active"], batch_size=500)
        return len(updates)

    async def keyset_paginate_events(self, pages: int, page_size: int) -> list[int]:
        assert self._Event is not None
        out: list[int] = []
        cursor: tuple[datetime, int] | None = None
        for _ in range(pages):
            qs = self._Event.objects.all()
            if cursor is not None:
                # Leading range bound lets PostgreSQL push recorded_at <= cursor into Index Cond.
                qs = qs.filter(recorded_at__lte=cursor[0]).filter(
                    Q(recorded_at__lt=cursor[0]) | Q(door_event_id__lt=cursor[1])
                )
            batch = list(qs.order_by("-recorded_at", "-door_event_id")[:page_size])
            if not batch:
                break
            out.extend(int(r.door_event_id) for r in batch)
            last = batch[-1]
            cursor = (last.recorded_at, int(last.door_event_id))
        return out

    async def clear_audit_envelopes(self) -> None:
        _, _, _, env_m = build_django_native_models()
        env_m.objects.all().delete()

    async def rich_types_roundtrip(self, rows: list[AuditEnvelopeInput]) -> Sequence[Any]:
        _, _, _, env_m = build_django_native_models()
        objs = [
            env_m(
                trace_id=r.trace_id,
                source=r.source,
                severity=r.severity,
                tags=r.tags,
                payload=r.payload,
                created_at=r.created_at,
            )
            for r in rows
        ]
        env_m.objects.bulk_create(objs, batch_size=1000)
        return list(
            env_m.objects.filter(source="desk", severity__gte=3).order_by("audit_envelope_id")
        )
