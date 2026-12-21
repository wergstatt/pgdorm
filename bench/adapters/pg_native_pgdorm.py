"""PostgreSQL-native expansion benchmarks mixin for pgdorm."""

import pgdorm as pg
from bench.dataset import EventInput, FeedItemInput

PG_NATIVE_TABLES: tuple[type[pg.Table], ...] = ()


class PgdormNativeMixin:
    _pool: pg.Pool | None

    async def copy_ingest_events(self, rows: list[EventInput]) -> int:
        from bench.adapters.pgdorm_adapter import DoorEvent

        assert self._pool is not None
        return await self._pool.copy_in(DoorEvent, rows, by_name=True)

    async def get_or_create_feed_items(self, batch: list[FeedItemInput]) -> list[tuple[int, str]]:
        from bench.adapters.pgdorm_adapter import RateFeed

        assert self._pool is not None
        rows = await self._pool.all(
            pg.insert_many(RateFeed, batch, by_name=True)
            .on_conflict_do_select(RateFeed.sku)
            .returning(RateFeed.rate_feed_id, RateFeed.sku)
        )
        return [(int(rid), str(sku)) for rid, sku in rows]
