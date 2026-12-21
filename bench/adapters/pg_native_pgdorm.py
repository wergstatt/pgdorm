"""PostgreSQL-native expansion benchmarks mixin for pgdorm."""

import pgdorm as pg
from bench.dataset import EventInput

PG_NATIVE_TABLES: tuple[type[pg.Table], ...] = ()


class PgdormNativeMixin:
    _pool: pg.Pool | None

    async def copy_ingest_events(self, rows: list[EventInput]) -> int:
        from bench.adapters.pgdorm_adapter import DoorEvent

        assert self._pool is not None
        return await self._pool.copy_in(DoorEvent, rows, by_name=True)
