"""PostgreSQL-native expansion benchmarks mixin for SQLModel."""

from typing import Any

import sqlalchemy as sa
from sqlalchemy import BigInteger, Column, Index, delete, insert, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlmodel import Field, SQLModel, col, select

from bench.dataset import FeedItemInput
from bench.pg_native_dataset import JobTaskInput


class SmJobTask(SQLModel, table=True):
    __tablename__ = "job_task"
    __table_args__ = (Index("idx_sm_job_task_queue", "queue_name", "state_code", "job_task_id"),)

    job_task_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    queue_name: str
    payload: str
    claimed_by: str | None = None
    state_code: int = 0


class SmNativeMixin:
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
                await s.execute(sa.select(tbl.c.rate_feed_id, tbl.c.sku).where(tbl.c.sku.in_(skus)))
            ).all()
        return [(int(rid), str(sku)) for rid, sku in rows]

    async def clear_job_tasks(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(delete(SmJobTask))

    async def seed_job_tasks(self, tasks: list[JobTaskInput]) -> None:
        assert self._session_factory is not None
        dicts = [
            {"queue_name": t.queue_name, "payload": t.payload, "state_code": t.state_code}
            for t in tasks
        ]
        async with self._session_factory() as s, s.begin():
            await s.execute(insert(SmJobTask), dicts)

    async def reset_claimed_tasks(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(
                update(SmJobTask)
                .where(col(SmJobTask.state_code) != 0)
                .values(claimed_by=None, state_code=0)
            )

    async def claim_job_batch(
        self, queue_name: str, worker_id: str, limit: int
    ) -> list[tuple[int, str]]:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            ids = list(
                (
                    await s.exec(
                        select(SmJobTask.job_task_id)
                        .where(
                            col(SmJobTask.queue_name) == queue_name,
                            col(SmJobTask.state_code) == 0,
                        )
                        .order_by(col(SmJobTask.job_task_id))
                        .limit(limit)
                        .with_for_update(skip_locked=True)
                    )
                ).all()
            )
            if not ids:
                return []
            rows = (
                await s.execute(
                    update(SmJobTask)
                    .where(col(SmJobTask.job_task_id).in_(ids))
                    .values(claimed_by=worker_id, state_code=1)
                    .returning(col(SmJobTask.job_task_id), col(SmJobTask.payload))
                )
            ).all()
        return [(int(tid), str(p)) for tid, p in rows]
