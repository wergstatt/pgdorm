"""PostgreSQL-native expansion benchmarks mixin for Django ORM."""
# ruff: noqa: DJ001, DJ008

from collections.abc import Sequence
from functools import cache
from typing import Any, ClassVar

from django.db import models, transaction

from bench.adapters.pg_native_sa import (
    SaBookingM2mOut,
    _BookingCoreOut,
    _DormOut,
    _GuestOut,
    _PaymentOut,
    _RoomOut,
)
from bench.adapters.stay_django import build_django_stay_models
from bench.dataset import FeedItemInput
from bench.pg_native_dataset import (
    JobTaskInput,
    TariffQuoteInput,
    make_booking_companions,
)
from bench.stay_graph import BookingStatus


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

    return (DjJobTask, DjTariffQuote, DjBookingCompanion)


class DjangoNativeMixin:
    _FeedItem: Any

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
        task_m, _, _ = build_django_native_models()
        task_m.objects.all().delete()

    async def seed_job_tasks(self, tasks: list[JobTaskInput]) -> None:
        task_m, _, _ = build_django_native_models()
        with transaction.atomic():
            task_m.objects.bulk_create(
                [
                    task_m(queue_name=t.queue_name, payload=t.payload, state_code=t.state_code)
                    for t in tasks
                ]
            )

    async def reset_claimed_tasks(self) -> None:
        task_m, _, _ = build_django_native_models()
        task_m.objects.exclude(state_code=0).update(claimed_by=None, state_code=0)

    async def claim_job_batch(
        self, queue_name: str, worker_id: str, limit: int
    ) -> list[tuple[int, str]]:
        task_m, _, _ = build_django_native_models()
        with transaction.atomic():
            claimed = list(
                task_m.objects.select_for_update(skip_locked=True)
                .filter(queue_name=queue_name, state_code=0)
                .order_by("job_task_id")[:limit]
            )
            if not claimed:
                return []
            ids = [t.job_task_id for t in claimed]
            task_m.objects.filter(job_task_id__in=ids).update(claimed_by=worker_id, state_code=1)
        return [(int(t.job_task_id), str(t.payload)) for t in claimed]

    async def clear_booking_companions(self) -> None:
        _, _, comp_m = build_django_native_models()
        comp_m.objects.all().delete()

    async def seed_booking_companions(self, companions_per_booking: int) -> None:
        _, _, _, guest_m, bk_m, _, _, _ = build_django_stay_models()
        _, _, comp_m = build_django_native_models()
        bk_ids = list(bk_m.objects.order_by("booking_id").values_list("booking_id", flat=True))
        guest_ids = list(guest_m.objects.order_by("guest_id").values_list("guest_id", flat=True))
        pairs = make_booking_companions(len(bk_ids), len(guest_ids), companions_per_booking)
        with transaction.atomic():
            comp_m.objects.bulk_create(
                [comp_m(booking_id=bk_ids[b], guest_id=guest_ids[g]) for b, g in pairs]
            )

    async def load_nested_m2m_bookings(self) -> Sequence[Any]:
        _, _, _, _, _, asn_m, _, pm_m = build_django_stay_models()
        _, _, comp_m = build_django_native_models()
        asns = list(
            asn_m.objects.filter(booking__status_id=int(BookingStatus.CONFIRMED))
            .select_related("booking", "booking__guest", "room", "room__dormitory")
            .order_by("booking_id")
        )
        bk_ids = [a.booking_id for a in asns]
        pm_map: dict[int, list[Any]] = {}
        for pm in pm_m.objects.filter(booking_id__in=bk_ids).order_by("payment_id"):
            pm_map.setdefault(pm.booking_id, []).append(pm)
        comp_map: dict[int, list[Any]] = {}
        for link in (
            comp_m.objects.filter(booking_id__in=bk_ids)
            .select_related("guest")
            .order_by("guest_id")
        ):
            comp_map.setdefault(link.booking_id, []).append(link.guest)
        return [
            SaBookingM2mOut(
                booking=_BookingCoreOut.model_validate(a.booking),
                lead=_GuestOut.model_validate(a.booking.guest),
                room=_RoomOut.model_validate(a.room),
                dormitory=_DormOut.model_validate(a.room.dormitory),
                companions=[_GuestOut.model_validate(g) for g in comp_map.get(a.booking_id, [])],
                payments=[_PaymentOut.model_validate(p) for p in pm_map.get(a.booking_id, [])],
            )
            for a in asns
        ]

    async def clear_tariff_data(self) -> None:
        _, q_m, _ = build_django_native_models()
        q_m.objects.all().delete()

    async def seed_tariff_quotes(self, quotes: list[TariffQuoteInput]) -> None:
        _, q_m, _ = build_django_native_models()
        with transaction.atomic():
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
        _, q_m, _ = build_django_native_models()
        return list(q_m.objects.order_by("site_num", "-effective_at").distinct("site_num"))
