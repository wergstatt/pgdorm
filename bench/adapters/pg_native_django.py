"""PostgreSQL-native expansion benchmarks mixin for Django ORM."""
# ruff: noqa: DJ001, DJ008

from functools import cache
from typing import Any, ClassVar

from django.db import models, transaction

from bench.dataset import FeedItemInput
from bench.pg_native_dataset import JobTaskInput


@cache
def build_django_native_models() -> tuple[Any, ...]:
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

    return (DjJobTask,)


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
        (task_m,) = build_django_native_models()
        task_m.objects.all().delete()

    async def seed_job_tasks(self, tasks: list[JobTaskInput]) -> None:
        (task_m,) = build_django_native_models()
        with transaction.atomic():
            task_m.objects.bulk_create(
                [
                    task_m(queue_name=t.queue_name, payload=t.payload, state_code=t.state_code)
                    for t in tasks
                ]
            )

    async def reset_claimed_tasks(self) -> None:
        (task_m,) = build_django_native_models()
        task_m.objects.exclude(state_code=0).update(claimed_by=None, state_code=0)

    async def claim_job_batch(
        self, queue_name: str, worker_id: str, limit: int
    ) -> list[tuple[int, str]]:
        (task_m,) = build_django_native_models()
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
