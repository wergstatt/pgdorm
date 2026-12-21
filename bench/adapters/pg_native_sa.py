"""PostgreSQL-native expansion benchmarks mixin for SQLAlchemy 2."""

from typing import Any

from sqlalchemy import BigInteger, Index, Integer, Text, delete, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Mapped, mapped_column

from bench.adapters.stay_sa import StaySaBase
from bench.dataset import FeedItemInput
from bench.pg_native_dataset import JobTaskInput


class SaJobTask(StaySaBase):
    __tablename__ = "job_task"
    __table_args__ = (Index("idx_sa_job_task_queue", "queue_name", "state_code", "job_task_id"),)

    job_task_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    queue_name: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[str] = mapped_column(Text, nullable=False)
    claimed_by: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    state_code: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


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

    async def clear_job_tasks(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(delete(SaJobTask))

    async def seed_job_tasks(self, tasks: list[JobTaskInput]) -> None:
        assert self._session_factory is not None
        dicts = [
            {"queue_name": t.queue_name, "payload": t.payload, "state_code": t.state_code}
            for t in tasks
        ]
        async with self._session_factory() as s, s.begin():
            await s.execute(insert(SaJobTask), dicts)

    async def reset_claimed_tasks(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(
                update(SaJobTask)
                .where(SaJobTask.state_code != 0)
                .values(claimed_by=None, state_code=0)
            )

    async def claim_job_batch(
        self, queue_name: str, worker_id: str, limit: int
    ) -> list[tuple[int, str]]:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            ids = list(
                (
                    await s.scalars(
                        select(SaJobTask.job_task_id)
                        .where(SaJobTask.queue_name == queue_name, SaJobTask.state_code == 0)
                        .order_by(SaJobTask.job_task_id)
                        .limit(limit)
                        .with_for_update(skip_locked=True)
                    )
                ).all()
            )
            if not ids:
                return []
            rows = (
                await s.execute(
                    update(SaJobTask)
                    .where(SaJobTask.job_task_id.in_(ids))
                    .values(claimed_by=worker_id, state_code=1)
                    .returning(SaJobTask.job_task_id, SaJobTask.payload)
                )
            ).all()
        return [(int(tid), str(p)) for tid, p in rows]
