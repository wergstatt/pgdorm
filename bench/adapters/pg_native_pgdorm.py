"""PostgreSQL-native expansion benchmarks mixin for pgdorm."""

import pgdorm as pg
from bench.dataset import EventInput, FeedItemInput
from bench.pg_native_dataset import JobTaskInput
from pgdorm import Col


class JobTask(pg.Table, schema="bench_pgdorm"):
    job_task_id: Col[int] = pg.pk()
    queue_name: Col[str]
    payload: Col[str]
    claimed_by: Col[str | None] = pg.col(default=None)
    state_code: Col[pg.Int4] = pg.col(default=0)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Index(cls.queue_name, cls.state_code, cls.job_task_id),)


PG_NATIVE_TABLES: tuple[type[pg.Table], ...] = (JobTask,)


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

    async def clear_job_tasks(self) -> None:
        assert self._pool is not None
        await self._pool.execute(pg.delete(JobTask).allow_full_table(reason="benchmark reset"))

    async def seed_job_tasks(self, tasks: list[JobTaskInput]) -> None:
        assert self._pool is not None
        await self._pool.execute(pg.insert_many(JobTask, tasks, by_name=True))

    async def reset_claimed_tasks(self) -> None:
        assert self._pool is not None
        await self._pool.execute(
            pg.update(JobTask)
            .set(claimed_by=pg.lit(None), state_code=0)
            .where(JobTask.state_code != 0)
        )

    async def claim_job_batch(
        self, queue_name: str, worker_id: str, limit: int
    ) -> list[tuple[int, str]]:
        assert self._pool is not None
        next_tasks = pg.cte(
            "next_tasks",
            pg.select(JobTask)
            .columns(JobTask.job_task_id)
            .where((JobTask.queue_name == queue_name) & (JobTask.state_code == 0))
            .order_by(JobTask.job_task_id.asc())
            .limit(limit)
            .for_update(skip_locked=True),
        )
        stmt = pg.with_(
            next_tasks,
            query=pg.update(JobTask)
            .from_(next_tasks)
            .set(claimed_by=worker_id, state_code=1)
            .where(JobTask.job_task_id == next_tasks[JobTask.job_task_id])
            .returning(JobTask.job_task_id, JobTask.payload),
        )
        rows = await self._pool.all(stmt)
        return [(int(tid), str(p)) for tid, p in rows]
