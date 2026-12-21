"""PostgreSQL-native expansion benchmarks mixin for Django ORM."""

from typing import Any

from django.db import transaction

from bench.dataset import FeedItemInput


def build_django_native_models() -> tuple[Any, ...]:
    return ()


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
