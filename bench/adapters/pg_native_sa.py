"""PostgreSQL-native expansion benchmarks mixin for SQLAlchemy 2."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from bench.dataset import FeedItemInput


class SaNativeMixin:
    _session_factory: Any
    _feed_item_cls: Any

    async def get_or_create_feed_items(self, batch: list[FeedItemInput]) -> list[tuple[int, str]]:
        assert self._session_factory is not None
        dicts = [
            {"sku": r.sku, "label": r.label, "rate": r.rate, "active": r.active} for r in batch
        ]
        skus = [r.sku for r in batch]
        tbl = self._feed_item_cls.__table__
        async with self._session_factory() as s, s.begin():
            await s.execute(
                pg_insert(tbl).on_conflict_do_nothing(index_elements=["sku"]),
                dicts,
            )
            rows = (
                await s.execute(select(tbl.c.rate_feed_id, tbl.c.sku).where(tbl.c.sku.in_(skus)))
            ).all()
        return [(int(rid), str(sku)) for rid, sku in rows]
